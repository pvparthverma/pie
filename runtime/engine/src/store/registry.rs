//! Per-(model, driver) store registry (kv_refact.md, `store/registry.rs`).
//!
//! Maps a model/driver pair to its owning `KvStore` and `RsStore` so
//! `pipeline::fire` and the WIT host resources resolve handles without each
//! component holding a direct store reference. Mirrors the retired
//! `arena::registry` shape: an append-only static keyed by `model_idx`
//! (lock-step with bootstrap model registration), each entry a `Vec` indexed
//! by driver ordinal.
//!
//! ## Locking discipline (required)
//! Lock a store **synchronously** for prepare/commit/abort and release it
//! **before** awaiting the driver — never across an `await`:
//! ```text
//! prepare: let mut kv = registry.kv.lock();   // sync
//!          kv.prepare_write(..)               // sync
//!          drop(kv);                          // unlock
//!          driver copies + launch, await      // no lock held
//! commit:  let mut kv = registry.kv.lock();   // re-lock
//!          kv.commit(prepared, ..)            // sync
//! ```

use std::any::Any;
use std::sync::{Arc, LazyLock, Mutex, RwLock};

use super::kv::KvStore;
use super::rs::RsStore;

/// The typed stores for one (model, driver).
#[derive(Clone)]
pub struct Stores {
    pub kv: Arc<Mutex<KvStore>>,
    pub kv_executor: KvStoreExecutor,
    pub rs: Arc<Mutex<RsStore>>,
    /// Tokens per KV page for this model/driver.
    pub kv_page_size: u32,
}

type KvJobValue = Box<dyn Any + Send>;
type KvJobResult = Result<KvJobValue, String>;
type KvOperation = Box<dyn FnOnce(&mut KvStore) -> KvJobResult + Send + 'static>;

struct KvJob {
    operation: KvOperation,
    response: tokio::sync::oneshot::Sender<KvJobResult>,
}

#[derive(Clone)]
/// Asynchronous flat-combining executor for short KV-store mutations. Callers
/// must preserve per-WorkingSet FIFO order; the pipeline finalizer awaits each
/// FIFO entry before submitting its successor.
pub struct KvStoreExecutor {
    tx: crossbeam::channel::Sender<KvJob>,
    #[cfg(test)]
    max_batch_observed: Arc<std::sync::atomic::AtomicUsize>,
    #[cfg(test)]
    worker_gate: Arc<(Mutex<bool>, std::sync::Condvar)>,
}

impl KvStoreExecutor {
    const MAX_BATCH: usize = 256;

    fn new(store: Arc<Mutex<KvStore>>) -> Self {
        let (tx, rx) = crossbeam::channel::unbounded::<KvJob>();
        #[cfg(test)]
        let max_batch_observed = Arc::new(std::sync::atomic::AtomicUsize::new(0));
        #[cfg(test)]
        let worker_max_batch = Arc::clone(&max_batch_observed);
        #[cfg(test)]
        let worker_gate = Arc::new((Mutex::new(false), std::sync::Condvar::new()));
        #[cfg(test)]
        let thread_gate = Arc::clone(&worker_gate);
        std::thread::Builder::new()
            .name("pie-kv-finalize".to_string())
            .spawn(move || {
                while let Ok(first) = rx.recv() {
                    #[cfg(test)]
                    {
                        let (gate, ready) = &*thread_gate;
                        let mut paused = gate.lock().unwrap();
                        while *paused {
                            paused = ready.wait(paused).unwrap();
                        }
                    }
                    let mut jobs = Vec::with_capacity(Self::MAX_BATCH);
                    jobs.push(first);
                    while jobs.len() < Self::MAX_BATCH {
                        match rx.try_recv() {
                            Ok(job) => jobs.push(job),
                            Err(crossbeam::channel::TryRecvError::Empty) => break,
                            Err(crossbeam::channel::TryRecvError::Disconnected) => break,
                        }
                    }
                    #[cfg(test)]
                    worker_max_batch.fetch_max(jobs.len(), std::sync::atomic::Ordering::Relaxed);
                    let mut guard = match store.lock() {
                        Ok(guard) => guard,
                        Err(_) => {
                            for job in jobs {
                                let _ = job
                                    .response
                                    .send(Err("KV store mutex is poisoned".to_string()));
                            }
                            while let Ok(job) = rx.try_recv() {
                                let _ = job.response.send(Err(
                                    "KV executor stopped after store poisoning".to_string(),
                                ));
                            }
                            return;
                        }
                    };
                    let mut completed = Vec::with_capacity(jobs.len());
                    for job in jobs {
                        let outcome = (job.operation)(&mut guard);
                        completed.push((job.response, outcome));
                    }
                    drop(guard);
                    for (response, outcome) in completed {
                        let _ = response.send(outcome);
                    }
                }
            })
            .expect("spawn KV finalizer");
        Self {
            tx,
            #[cfg(test)]
            max_batch_observed,
            #[cfg(test)]
            worker_gate,
        }
    }

    pub async fn execute<T>(
        &self,
        operation: impl FnOnce(&mut KvStore) -> Result<T, String> + Send + 'static,
    ) -> Result<T, String>
    where
        T: Send + 'static,
    {
        let (response, result) = tokio::sync::oneshot::channel();
        self.tx
            .send(KvJob {
                operation: Box::new(move |store| {
                    operation(store).map(|value| Box::new(value) as KvJobValue)
                }),
                response,
            })
            .map_err(|_| "KV executor is unavailable".to_string())?;
        let value = result
            .await
            .map_err(|_| "KV executor stopped before responding".to_string())??;
        value
            .downcast::<T>()
            .map(|value| *value)
            .map_err(|_| "KV executor returned an unexpected result type".to_string())
    }

    #[cfg(test)]
    pub fn pending_jobs(&self) -> usize {
        self.tx.len()
    }

    #[cfg(test)]
    pub fn max_batch_observed(&self) -> usize {
        self.max_batch_observed
            .load(std::sync::atomic::Ordering::Relaxed)
    }

    #[cfg(test)]
    pub fn pause_worker(&self) {
        *self.worker_gate.0.lock().unwrap() = true;
    }

    #[cfg(test)]
    pub fn resume_worker(&self) {
        *self.worker_gate.0.lock().unwrap() = false;
        self.worker_gate.1.notify_all();
    }
}

static REGISTRY: LazyLock<boxcar::Vec<RwLock<Vec<Option<Stores>>>>> =
    LazyLock::new(boxcar::Vec::new);

/// Test convenience: register a model with no host swap pages. Production
/// bootstrap always sizes swap explicitly via [`register_model_with_swap`].
#[cfg(test)]
pub fn register_model(kv_page_size: u32, num_kv_pages: &[usize], num_rs_slots: &[usize]) -> usize {
    register_model_with_swap(
        kv_page_size,
        num_kv_pages,
        &vec![0; num_kv_pages.len()],
        num_rs_slots,
    )
}

/// Register a model's per-driver stores at bootstrap. Capacities come from
/// the driver-preallocated static pools. Returns the assigned model index.
pub fn register_model_with_swap(
    kv_page_size: u32,
    num_kv_pages: &[usize],
    num_host_pages: &[usize],
    num_rs_slots: &[usize],
) -> usize {
    let stores: Vec<Option<Stores>> = (0..num_kv_pages.len())
        .map(|d| {
            let kv = Arc::new(Mutex::new(KvStore::new_with_swap(
                num_kv_pages[d] as u32,
                num_host_pages.get(d).copied().unwrap_or(0) as u32,
                rand::random::<[u8; 32]>(),
            )));
            Some(Stores {
                kv_executor: KvStoreExecutor::new(Arc::clone(&kv)),
                kv,
                rs: Arc::new(Mutex::new(RsStore::new(
                    num_rs_slots.get(d).copied().unwrap_or(0) as u32,
                ))),
                kv_page_size,
            })
        })
        .collect();
    REGISTRY.push(RwLock::new(stores))
}

pub fn register_driver_with_swap(
    model_idx: usize,
    driver_idx: usize,
    kv_page_size: u32,
    base_page: u32,
    num_kv_pages: usize,
    num_host_pages: usize,
    num_rs_slots: usize,
) -> anyhow::Result<()> {
    let model = REGISTRY
        .get(model_idx)
        .ok_or_else(|| anyhow::anyhow!("store registry: unknown model {model_idx}"))?;
    let mut stores = model.write().unwrap();
    if stores.len() <= driver_idx {
        stores.resize_with(driver_idx + 1, || None);
    }
    anyhow::ensure!(
        stores[driver_idx].is_none(),
        "store registry: driver {driver_idx} is already registered for model {model_idx}"
    );
    if let Some(existing) = stores.iter().flatten().next() {
        anyhow::ensure!(
            existing.kv_page_size == kv_page_size,
            "store registry: KV page size {kv_page_size} does not match model {model_idx} page size {}",
            existing.kv_page_size
        );
    }
    let kv = Arc::new(Mutex::new(KvStore::new_with_swap_range(
        base_page,
        num_kv_pages as u32,
        num_host_pages as u32,
        rand::random::<[u8; 32]>(),
    )));
    stores[driver_idx] = Some(Stores {
        kv_executor: KvStoreExecutor::new(Arc::clone(&kv)),
        kv,
        rs: Arc::new(Mutex::new(RsStore::new(num_rs_slots as u32))),
        kv_page_size,
    });
    Ok(())
}

pub fn unregister_driver(model_idx: usize, driver_idx: usize) -> anyhow::Result<()> {
    let model = REGISTRY
        .get(model_idx)
        .ok_or_else(|| anyhow::anyhow!("store registry: unknown model {model_idx}"))?;
    let mut stores = model.write().unwrap();
    let slot = stores.get_mut(driver_idx).ok_or_else(|| {
        anyhow::anyhow!("store registry: unknown driver {driver_idx} for model {model_idx}")
    })?;
    anyhow::ensure!(
        slot.take().is_some(),
        "store registry: driver {driver_idx} for model {model_idx} is already unregistered"
    );
    Ok(())
}

/// The stores for `(model_idx, driver_idx)`; cheap `Arc` clones. Panics if
/// never registered — a bootstrap wiring bug, not a runtime condition.
pub fn get(model_idx: usize, driver_idx: usize) -> Stores {
    try_get(model_idx, driver_idx).unwrap_or_else(|| {
        panic!("store registry: no stores for model {model_idx} driver {driver_idx}")
    })
}

pub fn try_get(model_idx: usize, driver_idx: usize) -> Option<Stores> {
    REGISTRY
        .get(model_idx)?
        .read()
        .unwrap()
        .get(driver_idx)
        .cloned()
        .flatten()
}

pub fn all_for_model(model_idx: usize) -> Vec<Stores> {
    REGISTRY
        .get(model_idx)
        .map(|stores| stores.read().unwrap().iter().flatten().cloned().collect())
        .unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dynamic_store_slots_unregister_without_reusing_driver_ids() {
        let model = register_model(16, &[8], &[0]);
        register_driver_with_swap(model, 1, 16, 10, 4, 0, 0).unwrap();
        assert!(try_get(model, 1).is_some());
        unregister_driver(model, 1).unwrap();
        assert!(try_get(model, 1).is_none());
        register_driver_with_swap(model, 2, 16, 20, 4, 0, 0).unwrap();
        assert!(try_get(model, 2).is_some());
    }

    #[test]
    fn dynamic_store_slots_allow_global_driver_id_gaps() {
        let model = register_model(16, &[8], &[0]);
        register_driver_with_swap(model, 4, 16, 40, 4, 0, 0).unwrap();
        assert!(try_get(model, 1).is_none());
        assert!(try_get(model, 3).is_none());
        assert!(try_get(model, 4).is_some());
        assert_eq!(all_for_model(model).len(), 2);
    }
}
