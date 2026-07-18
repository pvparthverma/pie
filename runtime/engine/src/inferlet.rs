//! Inferlet program management, instantiation, and process execution.
//!
//! - [`process`]: spawn/list/attach/terminate a running guest instance.
//! - [`program`]: install/add a guest program (WASM component + manifest).
//! - `host`: the `pie:inferlet` WIT boundary (bindgen! + `Host*` impls) —
//!   internal wiring only, never named by external callers.
//! - `linker`/`python`/`sandbox`: component linking, Python guest support,
//!   filesystem/network policy — internal.

use std::future::Future;
use std::sync::LazyLock;

pub(crate) mod host;
pub(crate) mod linker;
pub mod process;
pub mod program;
pub(crate) mod python;
pub(crate) mod sandbox;

pub use process::ProcessId;
pub(crate) use process::{ProcessCtx, ProcessEvent};
pub(crate) use program::Manifest;
pub use program::ProgramName;
pub(crate) use sandbox::InstancePolicy;

#[derive(serde::Serialize)]
pub(crate) struct N10ProcessTaskLedger {
    pub process_id: ProcessId,
    pub task_spawned_us: u64,
    pub task_first_poll_us: u64,
    pub spawn_to_first_poll_us: u64,
}

#[derive(serde::Serialize)]
pub(crate) struct N10LinkerTaskLedger {
    pub process_id: ProcessId,
    pub message_enqueued_us: u64,
    pub actor_started_us: u64,
    pub actor_mailbox_wait_us: u64,
    pub task_spawned_us: u64,
    pub task_first_poll_us: u64,
    pub spawn_to_first_poll_us: u64,
    pub program_hop_count: u64,
    pub program_hop_total_us: u64,
    pub program_component_lookup_us: u64,
    pub program_manifest_lookup_us: u64,
    pub program_dependency_component_lookup_us: u64,
}

static N10_PROCESS_TASK_LEDGER: LazyLock<crossbeam_queue::SegQueue<N10ProcessTaskLedger>> =
    LazyLock::new(crossbeam_queue::SegQueue::new);
static N10_LINKER_TASK_LEDGER: LazyLock<crossbeam_queue::SegQueue<N10LinkerTaskLedger>> =
    LazyLock::new(crossbeam_queue::SegQueue::new);

pub(crate) fn record_n10_process_task(row: N10ProcessTaskLedger) {
    N10_PROCESS_TASK_LEDGER.push(row);
}

pub(crate) fn record_n10_linker_task(row: N10LinkerTaskLedger) {
    N10_LINKER_TASK_LEDGER.push(row);
}

pub(crate) fn take_n10_process_tasks() -> Vec<N10ProcessTaskLedger> {
    std::iter::from_fn(|| N10_PROCESS_TASK_LEDGER.pop()).collect()
}

pub(crate) fn take_n10_linker_tasks() -> Vec<N10LinkerTaskLedger> {
    std::iter::from_fn(|| N10_LINKER_TASK_LEDGER.pop()).collect()
}

static BIRTH_RUNTIME: LazyLock<Option<tokio::runtime::Runtime>> = LazyLock::new(|| {
    let threads = match std::env::var("PIE_BIRTH_RT") {
        Ok(value) => {
            let threads = value
                .parse::<usize>()
                .expect("PIE_BIRTH_RT must be a positive integer");
            assert!(threads > 0, "PIE_BIRTH_RT must be a positive integer");
            threads
        }
        Err(std::env::VarError::NotPresent) => return None,
        Err(error) => panic!("failed to read PIE_BIRTH_RT: {error}"),
    };
    Some(
        tokio::runtime::Builder::new_multi_thread()
            .worker_threads(threads)
            .thread_name("pie-birth")
            .enable_all()
            .build()
            .expect("failed to build PIE_BIRTH_RT runtime"),
    )
});

pub(crate) fn spawn_birth<F>(future: F) -> tokio::task::JoinHandle<F::Output>
where
    F: Future + Send + 'static,
    F::Output: Send + 'static,
{
    match BIRTH_RUNTIME.as_ref() {
        Some(runtime) => runtime.spawn(future),
        None => tokio::spawn(future),
    }
}
