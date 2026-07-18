use std::sync::LazyLock;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};

use anyhow::{Result, ensure};
use crossbeam_queue::ArrayQueue;
use serde::Serialize;

use crate::inferlet::process::ProcessId;

const CAPACITY: usize = 2048;

#[derive(Clone, Debug, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum RoundtripRow {
    ProcessPoll {
        process_id: ProcessId,
        spawn_us: u64,
        first_poll_us: u64,
    },
    ProgramLookup {
        process_id: ProcessId,
        component_send_us: u64,
        component_received_us: u64,
        manifest_send_us: u64,
        manifest_received_us: u64,
    },
    SessionSend {
        message_kind: &'static str,
        event_kind: Option<String>,
        capacity_before: usize,
        started_us: u64,
        finished_us: u64,
        success: bool,
    },
}

static ACTIVE: AtomicBool = AtomicBool::new(false);
static DROPPED: AtomicU64 = AtomicU64::new(0);
static ROWS: LazyLock<ArrayQueue<RoundtripRow>> =
    LazyLock::new(|| ArrayQueue::new(CAPACITY));

pub fn enabled() -> bool {
    static ENABLED: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    *ENABLED.get_or_init(|| {
        std::env::var("PIE_N11_ROUNDTRIP")
            .is_ok_and(|value| !value.is_empty() && value != "0")
    })
}

pub fn start() -> Result<()> {
    ensure!(enabled(), "PIE_N11_ROUNDTRIP is disabled");
    while ROWS.pop().is_some() {}
    DROPPED.store(0, Ordering::Relaxed);
    ACTIVE.store(true, Ordering::Release);
    Ok(())
}

pub fn stamp() -> Option<u64> {
    (enabled() && ACTIVE.load(Ordering::Acquire))
        .then(crate::scheduler::fire_timing_now_us)
}

pub fn record(row: RoundtripRow) {
    if ROWS.push(row).is_err() {
        DROPPED.fetch_add(1, Ordering::Relaxed);
    }
}

pub fn take() -> Result<Vec<RoundtripRow>> {
    ACTIVE.store(false, Ordering::Release);
    let dropped = DROPPED.swap(0, Ordering::Relaxed);
    ensure!(dropped == 0, "N11 roundtrip ledger dropped {dropped} rows");
    Ok(std::iter::from_fn(|| ROWS.pop()).collect())
}
