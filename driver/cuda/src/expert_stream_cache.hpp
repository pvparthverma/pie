#pragma once

// SSD expert streaming for routed MoE experts (DeepSeek-V4).
//
// When `[model].ssd_stream_experts` is on, the Rust weight-loader compiler
// skips every routed-expert tensor, so none of them exist in GPU memory
// after load. Instead:
//
//   * `build_streamed_expert_table` records each expert's six safetensors
//     file extents (w1/w2/w3 × weight/scale) while the checkpoint source is
//     still open at load time.
//   * `ExpertStreamCache` owns one bounded GPU slab carved into fixed-size
//     expert slots plus per-shard O_RDONLY fds. At forward time, after the
//     router top-k is known, `ensure_resident` pages the selected experts
//     in on demand (`pread` → pinned staging → async H2D) with plain LRU
//     eviction and returns per-section device pointers.
//
// Scope (v1): on-demand only — no prefetch, no popularity preload, tp=1.
// The table/slot bookkeeping (`ExpertSlotIndex`) is host-only so it can be
// unit-tested without a GPU.

#include <array>
#include <cstdint>
#include <filesystem>
#include <span>
#include <string>
#include <vector>

#include <cuda_runtime.h>

namespace pie_cuda_driver {

class CheckpointSource;

// Fixed per-expert section order. Matches DeepSeek-V4's
// `layers.{L}.ffn.experts.{E}.{w1,w2,w3}.{weight,scale}` naming.
inline constexpr int kExpertSectionCount = 6;
enum ExpertSection : int {
    kExpertW1 = 0,
    kExpertW1Scale = 1,
    kExpertW2 = 2,
    kExpertW2Scale = 3,
    kExpertW3 = 4,
    kExpertW3Scale = 5,
};
inline constexpr const char* kExpertSectionSuffix[kExpertSectionCount] = {
    "w1.weight", "w1.scale", "w2.weight", "w2.scale", "w3.weight", "w3.scale",
};

struct ExpertSectionExtent {
    std::uint32_t shard = 0;        // index into StreamedExpertTable::shard_paths
    std::uint64_t file_offset = 0;  // absolute byte offset within the shard
};

struct StreamedExpertExtents {
    std::array<ExpertSectionExtent, kExpertSectionCount> sections{};
};

// Per-(layer, expert) file extents for every streamed expert, recorded at
// load time. Section byte sizes are uniform across all experts (validated
// by the builder), so one slot layout serves the whole model.
struct StreamedExpertTable {
    int num_layers = 0;
    int num_experts = 0;
    std::array<std::uint64_t, kExpertSectionCount> section_bytes{};
    std::vector<std::filesystem::path> shard_paths;
    std::vector<StreamedExpertExtents> extents;  // [num_layers * num_experts]

    bool empty() const noexcept { return extents.empty(); }
    std::uint64_t payload_bytes_per_expert() const noexcept;
    std::uint64_t total_payload_bytes() const noexcept;
    const StreamedExpertExtents& at(int layer, int expert) const;
};

// Scan the checkpoint for the routed-expert tensors of a DeepSeek-V4 shaped
// model and record their file extents. Throws if any of the
// `num_layers × num_experts × 6` tensors is missing, has no absolute
// storage location, or if section sizes differ between experts.
StreamedExpertTable build_streamed_expert_table(
    const CheckpointSource& source,
    int num_layers,
    int num_experts);

// Host-only LRU slot bookkeeping for the expert slab: a flat
// [num_layers × num_experts] → slot map plus per-slot back-references and
// ages. Free slots have age 0 and are therefore picked before any touched
// slot; ties broken by lowest slot id. Slots pinned by the current
// `ensure_resident` batch are never chosen as victims.
class ExpertSlotIndex {
public:
    ExpertSlotIndex() = default;
    ExpertSlotIndex(int num_layers, int num_experts, int num_slots);

    int num_slots() const noexcept { return static_cast<int>(slots_.size()); }

    // Slot currently holding (layer, expert), or -1.
    int find(int layer, int expert) const;

    // LRU-touch a slot and pin it for the current batch.
    void touch_and_pin(int slot);

    // Map (layer, expert) to a slot: a free slot if any, else the LRU
    // unpinned slot (evicting its previous mapping). Touches + pins the
    // returned slot. Throws if every slot is pinned.
    struct Acquired {
        int slot = -1;
        bool evicted = false;
    };
    Acquired acquire(int layer, int expert);

    // Release the pins taken by the current batch.
    void unpin_all();

    std::uint64_t evictions() const noexcept { return evictions_; }

private:
    std::size_t key(int layer, int expert) const;

    int num_layers_ = 0;
    int num_experts_ = 0;
    std::vector<std::int32_t> slot_of_;  // [num_layers * num_experts], -1 = absent

    struct Slot {
        std::int32_t layer = -1;
        std::int32_t expert = -1;
        std::uint64_t age = 0;  // 0 = never used (free wins LRU)
        bool pinned = false;
    };
    std::vector<Slot> slots_;
    std::uint64_t tick_ = 0;
    std::uint64_t evictions_ = 0;
};

// Device pointers for one resident expert, in section order.
struct ExpertSectionPointers {
    std::array<const void*, kExpertSectionCount> section{};

    const std::uint8_t* w1() const { return static_cast<const std::uint8_t*>(section[kExpertW1]); }
    const std::uint8_t* w1_scale() const { return static_cast<const std::uint8_t*>(section[kExpertW1Scale]); }
    const std::uint8_t* w2() const { return static_cast<const std::uint8_t*>(section[kExpertW2]); }
    const std::uint8_t* w2_scale() const { return static_cast<const std::uint8_t*>(section[kExpertW2Scale]); }
    const std::uint8_t* w3() const { return static_cast<const std::uint8_t*>(section[kExpertW3]); }
    const std::uint8_t* w3_scale() const { return static_cast<const std::uint8_t*>(section[kExpertW3Scale]); }
};

// Bounded GPU cache of streamed expert weights. Single-threaded (the one
// forward thread); `ensure_resident` blocks until every requested expert
// is resident and its uploads have landed.
class ExpertStreamCache {
public:
    // `budget_bytes` bounds the slab; the slot count is clamped to
    // [1, num_layers × num_experts]. Throws if the budget cannot fit one
    // slot, a shard cannot be opened, or CUDA allocation fails.
    ExpertStreamCache(StreamedExpertTable table,
                      std::uint64_t budget_bytes,
                      bool verbose);
    ~ExpertStreamCache();

    ExpertStreamCache(const ExpertStreamCache&) = delete;
    ExpertStreamCache& operator=(const ExpertStreamCache&) = delete;

    int num_slots() const noexcept { return index_.num_slots(); }
    std::uint64_t slot_stride_bytes() const noexcept { return slot_stride_; }
    std::uint64_t slab_bytes() const noexcept {
        return slot_stride_ * static_cast<std::uint64_t>(num_slots());
    }
    const StreamedExpertTable& table() const noexcept { return table_; }

    // Make every expert in `experts` (all from `layer`) resident and return
    // its device section pointers in `out` (resized to `experts.size()`,
    // same order). At most `num_slots()` experts per call. Misses first
    // synchronize `compute_stream` so no in-flight kernel can still be
    // reading a victim slot, then stream `pread` → pinned staging → H2D on
    // a dedicated upload stream (double-buffered) and block until done.
    void ensure_resident(int layer,
                         std::span<const int> experts,
                         cudaStream_t compute_stream,
                         std::vector<ExpertSectionPointers>& out);

    struct Stats {
        std::uint64_t hits = 0;
        std::uint64_t misses = 0;
        std::uint64_t evictions = 0;
        std::uint64_t bytes_read = 0;
        double pread_ms = 0.0;
        double upload_wait_ms = 0.0;
    };
    Stats stats() const;
    void log_stats(const char* tag) const;

private:
    void* slot_base(int slot) const noexcept {
        return static_cast<std::uint8_t*>(slab_) +
               static_cast<std::uint64_t>(slot) * slot_stride_;
    }
    ExpertSectionPointers slot_pointers(int slot) const;
    // pread one expert's six sections into pinned staging buffer `buf`
    // (placed at the slot-layout section offsets).
    void read_expert_to_staging(int layer, int expert, std::uint8_t* buf);

    StreamedExpertTable table_;
    ExpertSlotIndex index_;
    std::array<std::uint64_t, kExpertSectionCount> section_offsets_{};
    std::uint64_t slot_stride_ = 0;

    void* slab_ = nullptr;
    std::vector<int> shard_fds_;

    // Double-buffered pinned staging + dedicated upload stream.
    std::array<std::uint8_t*, 2> staging_{{nullptr, nullptr}};
    std::array<cudaEvent_t, 2> staging_done_{{nullptr, nullptr}};
    cudaStream_t upload_stream_ = nullptr;

    Stats stats_;
    bool verbose_ = false;
};

}  // namespace pie_cuda_driver
