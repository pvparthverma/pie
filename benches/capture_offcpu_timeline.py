#!/usr/bin/python3
"""Capture per-thread off-CPU intervals and emit a 5 ms worker timeline."""

from __future__ import annotations

import argparse
import csv
import os
import time
from collections import Counter
from pathlib import Path

from bcc import BPF


BPF_TEMPLATE = r"""
#include <uapi/linux/ptrace.h>
#include <linux/sched.h>

struct event_t {
    u32 pid;
    u32 tgid;
    u64 start_ns;
    u64 end_ns;
    int user_stack_id;
    int kernel_stack_id;
    char name[TASK_COMM_LEN];
};

BPF_HASH(start, u32, u64);
BPF_STACK_TRACE(stack_traces, 32768);
BPF_PERF_OUTPUT(events);

int oncpu(struct pt_regs *ctx, struct task_struct *prev) {
    u32 previous_pid = prev->pid;
    u32 previous_tgid = prev->tgid;
    if (previous_tgid == TARGET_TGID) {
        u64 now = bpf_ktime_get_ns();
        start.update(&previous_pid, &now);
    }

    u64 id = bpf_get_current_pid_tgid();
    u32 pid = id;
    u32 tgid = id >> 32;
    if (tgid != TARGET_TGID) {
        return 0;
    }
    u64 *started = start.lookup(&pid);
    if (started == 0) {
        return 0;
    }
    struct event_t event = {};
    event.pid = pid;
    event.tgid = tgid;
    event.start_ns = *started;
    event.end_ns = bpf_ktime_get_ns();
    event.user_stack_id = stack_traces.get_stackid(
        ctx, BPF_F_USER_STACK
    );
    event.kernel_stack_id = stack_traces.get_stackid(ctx, 0);
    bpf_get_current_comm(&event.name, sizeof(event.name));
    start.delete(&pid);
    events.perf_submit(ctx, &event, sizeof(event));
    return 0;
}
"""


def classify(user_frames: list[str], kernel_frames: list[str]) -> str:
    user = " ".join(user_frames)
    kernel = " ".join(kernel_frames)
    if "futures_executor" in user and (
        "drain_settled" in user or "block_on" in user
    ):
        return "block_on_drain"
    if any(
        token in user
        for token in (
            "KvStore",
            "store2kv",
            "kv_working_set",
            "KvLifecycle",
            "preemption",
            "reclaim",
        )
    ) and any(
        token in user.lower()
        for token in ("mutex", "lock", "maybe_release", "working_set")
    ):
        return "kv_mutex"
    if (
        not user
        or user.strip() == "syscall"
        or "epoll_wait" in user
        or "mio4poll" in user
    ) and any(token in kernel for token in ("futex", "ep_poll", "schedule")):
        return "idle_park"
    return "other_block"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--trigger", type=Path, required=True)
    parser.add_argument("--stop", type=Path, required=True)
    parser.add_argument("--interval-ms", type=int, default=5)
    parser.add_argument("--window-ms", type=int, default=500)
    parser.add_argument("--all-threads", action="store_true")
    parser.add_argument("--intervals-csv", type=Path, required=True)
    parser.add_argument("--timeline-csv", type=Path, required=True)
    args = parser.parse_args()

    program = BPF_TEMPLATE.replace("TARGET_TGID", str(args.pid))
    bpf = BPF(text=program)
    bpf.attach_kprobe(
        event_re=r"^finish_task_switch$|^finish_task_switch\.isra\.\d$",
        fn_name="oncpu",
    )
    stack_traces = bpf["stack_traces"]
    raw_events: list[tuple[int, int, int, int, int, str]] = []

    def on_event(_cpu: int, data: int, _size: int) -> None:
        event = bpf["events"].event(data)
        raw_events.append(
            (
                int(event.pid),
                int(event.start_ns),
                int(event.end_ns),
                int(event.user_stack_id),
                int(event.kernel_stack_id),
                event.name.decode("utf-8", "replace"),
            )
        )

    bpf["events"].open_perf_buffer(on_event, page_cnt=256)
    print("READY", flush=True)
    trigger_ns: int | None = None
    stop_seen_ns: int | None = None
    while True:
        bpf.perf_buffer_poll(timeout=5)
        if trigger_ns is None and args.trigger.exists():
            trigger_ns = int(BPF.monotonic_time())
            task_tids = sorted(
                int(path.name)
                for path in Path(f"/proc/{args.pid}/task").iterdir()
            )
            if args.all_threads:
                sampled_threads = task_tids
            else:
                sampled_threads = sorted(
                    tid
                    for tid in task_tids
                    if Path(f"/proc/{args.pid}/task/{tid}/comm").read_text().strip()
                    == "tokio-rt-worker"
                )[:16]
        if trigger_ns is not None and args.stop.exists():
            if stop_seen_ns is None:
                stop_seen_ns = time.monotonic_ns()
            elif time.monotonic_ns() - stop_seen_ns >= 200_000_000:
                break

    assert trigger_ns is not None
    if not args.all_threads:
        assert len(sampled_threads) == 16, sampled_threads
    interval_rows = []
    intervals_by_tid: dict[int, list[dict[str, object]]] = {
        tid: [] for tid in sampled_threads
    }
    for pid, start_ns, end_ns, user_stack_id, kernel_stack_id, name in raw_events:
        if pid not in intervals_by_tid:
            continue
        user_frames = (
            [
                bpf.sym(address, args.pid).decode("utf-8", "replace")
                for address in stack_traces.walk(user_stack_id)
            ]
            if user_stack_id >= 0
            else []
        )
        kernel_frames = (
            [
                bpf.ksym(address).decode("utf-8", "replace")
                for address in stack_traces.walk(kernel_stack_id)
            ]
            if kernel_stack_id >= 0
            else []
        )
        category = classify(user_frames, kernel_frames)
        row = {
            "tid": pid,
            "thread_name": name,
            "start_ms": (start_ns - trigger_ns) / 1_000_000,
            "end_ms": (end_ns - trigger_ns) / 1_000_000,
            "duration_ms": (end_ns - start_ns) / 1_000_000,
            "category": category,
            "user_stack": " | ".join(user_frames),
            "kernel_stack": " | ".join(kernel_frames),
        }
        interval_rows.append(row)
        intervals_by_tid[pid].append(row)
    for rows in intervals_by_tid.values():
        rows.sort(key=lambda row: float(row["start_ms"]))

    timeline_rows = []
    for start_ms in range(0, args.window_ms, args.interval_ms):
        center_ms = start_ms + args.interval_ms / 2
        counts = Counter()
        for tid in sampled_threads:
            interval = next(
                (
                    row
                    for row in intervals_by_tid[tid]
                    if float(row["start_ms"]) <= center_ms < float(row["end_ms"])
                ),
                None,
            )
            counts[
                str(interval["category"]) if interval else "on_cpu"
            ] += 1
        timeline_rows.append(
            {
                "start_ms": start_ms,
                "end_ms": start_ms + args.interval_ms,
                "on_cpu": counts["on_cpu"],
                "idle_park": counts["idle_park"],
                "block_on_drain": counts["block_on_drain"],
                "kv_mutex": counts["kv_mutex"],
                "other_block": counts["other_block"],
            }
        )

    def write_csv(path: Path, rows: list[dict[str, object]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(
                stream,
                fieldnames=list(rows[0]),
                lineterminator="\n",
            )
            writer.writeheader()
            writer.writerows(rows)

    write_csv(args.intervals_csv, interval_rows)
    write_csv(args.timeline_csv, timeline_rows)


if __name__ == "__main__":
    main()
