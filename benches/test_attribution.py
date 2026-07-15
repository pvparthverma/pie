from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from analyze_nsys import covered_ns, merge_intervals
from common import resolve_local_model
from run_text_compare import extract_fire_timing


def membership_hash(*logical_fire_ids: int) -> int:
    value = 14_695_981_039_346_656_037
    for logical_fire_id in logical_fire_ids:
        value = ((value ^ logical_fire_id) * 1_099_511_628_211) & ((1 << 64) - 1)
    return value


def timing_line(record: dict) -> str:
    return f"[pie-fire-timing] {json.dumps(record)}\n"


def measured_trace(hash_value: int) -> str:
    warmup = {
        "event": "process_instantiated",
        "process_id": "warmup",
        "instantiate_started_us": 0,
        "instantiate_finished_us": 1,
        "instantiate_us": 1,
    }
    lifecycle = [
        {
            "event": "process_instantiated",
            "process_id": "measured",
            "instantiate_started_us": 1,
            "instantiate_finished_us": 3,
            "instantiate_us": 2,
        },
        {
            "event": "forward_pass_bound",
            "process_id": "measured",
            "instance_id": 9,
            "bind_started_us": 4,
            "bind_finished_us": 6,
            "bind_us": 2,
            "channel_register_us": 1,
        },
    ]
    late_completion = [
        {
            "event": "scheduler_wave",
            "wave_id": 100,
            "fire_count": 1,
            "membership_hash": hash_value,
            "native_complete_us": 10,
            "batch_build_us": 2,
        },
        {
            "event": "scheduler_fire",
            "wave_id": 100,
            "logical_fire_id": 7,
            "instance_id": 9,
            "process_id": "measured",
            "sampled_rows": 1,
            "outcome": "committed",
            "submitted_us": 7,
            "native_complete_us": 10,
            "prepare_us": 3,
        },
        {
            "event": "cuda_submit",
            "wave_id": 100,
            "fire_count": 1,
            "membership_hash": hash_value,
            "descriptor_resolve_us": 3,
            "host_total_us": 4,
        },
        {
            "event": "cuda_settled",
            "wave_id": 100,
            "fire_count": 1,
            "membership_hash": hash_value,
            "finish_to_settle_us": 5,
        },
    ]
    return (
        timing_line(warmup)
        + "[pie-bench] measured-start\n"
        + "".join(map(timing_line, lifecycle))
        + "[pie-bench] measured-end\n"
        + "".join(map(timing_line, late_completion))
    )


class FireTimingTests(unittest.TestCase):
    def test_late_records_are_selected_by_process_identity(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / "run.log"
            artifact = root / "timing.ndjson"
            log.write_text(measured_trace(membership_hash(7)))

            summary = extract_fire_timing(log, artifact, expected_processes=1)

            self.assertEqual(summary["records"], 6)
            self.assertEqual(
                summary["stage_us"]["descriptor_resolve_us"]["median"],
                3.0,
            )
            self.assertEqual(summary["correlation"]["membership"]["mismatches"], 0)
            self.assertEqual(summary["ttft"]["processes"], 1)
            self.assertEqual(
                summary["ttft"]["stage_us"]["ttft_us"]["median"],
                9.0,
            )
            self.assertEqual(
                summary["stage_us"]["channel_register_us"]["median"],
                1.0,
            )

    def test_membership_corruption_fails_loudly(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / "run.log"
            log.write_text(measured_trace(membership_hash(8)))

            with self.assertRaisesRegex(RuntimeError, "membership"):
                extract_fire_timing(
                    log,
                    root / "timing.ndjson",
                    expected_processes=1,
                )

    def test_incomplete_measured_process_set_fails_loudly(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / "run.log"
            log.write_text(measured_trace(membership_hash(7)))

            with self.assertRaisesRegex(RuntimeError, "process count"):
                extract_fire_timing(
                    log,
                    root / "timing.ndjson",
                    expected_processes=2,
                )


class NsysIntervalTests(unittest.TestCase):
    def test_interval_union_and_clipped_coverage(self) -> None:
        merged = merge_intervals(((5, 10), (1, 3), (2, 7), (12, 14)))
        self.assertEqual(merged, [(1, 10), (12, 14)])
        self.assertEqual(covered_ns(merged, 4, 13), 7)
        self.assertEqual(merge_intervals(((1, 2), (2, 3))), [(1, 2), (2, 3)])


class ModelResolutionTests(unittest.TestCase):
    def test_repo_id_resolves_through_pinned_cache_ref(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            repository = cache / "models--owner--model"
            snapshot = repository / "snapshots" / "abc123"
            snapshot.mkdir(parents=True)
            (repository / "refs").mkdir()
            (repository / "refs" / "main").write_text("abc123\n")
            environment = {
                **os.environ,
                "HF_HUB_CACHE": str(cache),
                "HF_HOME": str(cache / "unused"),
            }
            with patch.dict(os.environ, environment, clear=True):
                self.assertEqual(
                    resolve_local_model("owner/model"),
                    str(snapshot.resolve()),
                )


if __name__ == "__main__":
    unittest.main()
