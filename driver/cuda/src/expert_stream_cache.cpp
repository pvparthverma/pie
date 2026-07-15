#include "expert_stream_cache.hpp"

#include <fcntl.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <cstring>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <unordered_map>

#include "cuda_check.hpp"
#include "loader/checkpoint_source.hpp"

namespace pie_cuda_driver {

namespace {

constexpr std::uint64_t kSectionAlign = 256;

std::uint64_t align_up(std::uint64_t v, std::uint64_t a)
{
    return (v + a - 1) / a * a;
}

std::string expert_tensor_name(int layer, int expert, int section)
{
    return "layers." + std::to_string(layer) + ".ffn.experts." +
           std::to_string(expert) + "." + kExpertSectionSuffix[section];
}

}  // namespace

// ── StreamedExpertTable ─────────────────────────────────────────────

std::uint64_t StreamedExpertTable::payload_bytes_per_expert() const noexcept
{
    std::uint64_t total = 0;
    for (const auto bytes : section_bytes) total += bytes;
    return total;
}

std::uint64_t StreamedExpertTable::total_payload_bytes() const noexcept
{
    return payload_bytes_per_expert() * extents.size();
}

const StreamedExpertExtents& StreamedExpertTable::at(int layer, int expert) const
{
    if (layer < 0 || layer >= num_layers || expert < 0 ||
        expert >= num_experts) {
        throw std::out_of_range(
            "StreamedExpertTable::at(" + std::to_string(layer) + ", " +
            std::to_string(expert) + ") outside " +
            std::to_string(num_layers) + "x" + std::to_string(num_experts));
    }
    return extents[static_cast<std::size_t>(layer) *
                       static_cast<std::size_t>(num_experts) +
                   static_cast<std::size_t>(expert)];
}

StreamedExpertTable build_streamed_expert_table(
    const CheckpointSource& source,
    int num_layers,
    int num_experts)
{
    if (num_layers <= 0 || num_experts <= 0) {
        throw std::runtime_error(
            "expert streaming: invalid expert grid " +
            std::to_string(num_layers) + "x" + std::to_string(num_experts));
    }

    StreamedExpertTable table;
    table.num_layers = num_layers;
    table.num_experts = num_experts;
    table.extents.resize(static_cast<std::size_t>(num_layers) *
                         static_cast<std::size_t>(num_experts));

    std::unordered_map<std::string, std::uint32_t> shard_index;
    bool first = true;
    for (int layer = 0; layer < num_layers; ++layer) {
        for (int expert = 0; expert < num_experts; ++expert) {
            auto& entry =
                table.extents[static_cast<std::size_t>(layer) *
                                  static_cast<std::size_t>(num_experts) +
                              static_cast<std::size_t>(expert)];
            for (int s = 0; s < kExpertSectionCount; ++s) {
                const std::string name = expert_tensor_name(layer, expert, s);
                if (!source.contains(name)) {
                    throw std::runtime_error(
                        "expert streaming: checkpoint is missing routed "
                        "expert tensor '" + name + "'");
                }
                const TensorStorageInfo storage = source.storage_info(name);
                if (storage.path.empty() || storage.nbytes == 0) {
                    throw std::runtime_error(
                        "expert streaming: tensor '" + name +
                        "' has no absolute file extent");
                }
                if (first) {
                    table.section_bytes[static_cast<std::size_t>(s)] =
                        storage.nbytes;
                } else if (table.section_bytes[static_cast<std::size_t>(s)] !=
                           storage.nbytes) {
                    throw std::runtime_error(
                        "expert streaming: non-uniform section size for '" +
                        name + "' (" + std::to_string(storage.nbytes) +
                        " vs " +
                        std::to_string(
                            table.section_bytes[static_cast<std::size_t>(s)]) +
                        " bytes)");
                }
                const std::string path = storage.path.string();
                auto [it, inserted] = shard_index.try_emplace(
                    path, static_cast<std::uint32_t>(table.shard_paths.size()));
                if (inserted) {
                    table.shard_paths.push_back(storage.path);
                }
                entry.sections[static_cast<std::size_t>(s)] =
                    ExpertSectionExtent{
                        .shard = it->second,
                        .file_offset = storage.file_offset,
                    };
            }
            first = false;
        }
    }
    return table;
}

// ── ExpertSlotIndex ─────────────────────────────────────────────────

ExpertSlotIndex::ExpertSlotIndex(int num_layers, int num_experts, int num_slots)
    : num_layers_(num_layers), num_experts_(num_experts)
{
    if (num_layers <= 0 || num_experts <= 0 || num_slots <= 0) {
        throw std::invalid_argument(
            "ExpertSlotIndex: layers/experts/slots must be positive");
    }
    slot_of_.assign(static_cast<std::size_t>(num_layers) *
                        static_cast<std::size_t>(num_experts),
                    -1);
    slots_.resize(static_cast<std::size_t>(num_slots));
}

std::size_t ExpertSlotIndex::key(int layer, int expert) const
{
    if (layer < 0 || layer >= num_layers_ || expert < 0 ||
        expert >= num_experts_) {
        throw std::out_of_range(
            "ExpertSlotIndex: (" + std::to_string(layer) + ", " +
            std::to_string(expert) + ") outside " +
            std::to_string(num_layers_) + "x" + std::to_string(num_experts_));
    }
    return static_cast<std::size_t>(layer) *
               static_cast<std::size_t>(num_experts_) +
           static_cast<std::size_t>(expert);
}

int ExpertSlotIndex::find(int layer, int expert) const
{
    return slot_of_[key(layer, expert)];
}

void ExpertSlotIndex::touch_and_pin(int slot)
{
    auto& s = slots_.at(static_cast<std::size_t>(slot));
    s.age = ++tick_;
    s.pinned = true;
}

ExpertSlotIndex::Acquired ExpertSlotIndex::acquire(int layer, int expert)
{
    const std::size_t k = key(layer, expert);

    // Victim = min age among unpinned slots. Free slots carry age 0 and
    // therefore always win over any touched slot.
    int victim = -1;
    std::uint64_t best_age = std::numeric_limits<std::uint64_t>::max();
    for (int i = 0; i < num_slots(); ++i) {
        const auto& s = slots_[static_cast<std::size_t>(i)];
        if (s.pinned) continue;
        if (s.age < best_age) {
            best_age = s.age;
            victim = i;
        }
    }
    if (victim < 0) {
        throw std::runtime_error(
            "ExpertSlotIndex: all " + std::to_string(num_slots()) +
            " slots pinned by the current batch — batch larger than cache");
    }

    auto& s = slots_[static_cast<std::size_t>(victim)];
    Acquired out{.slot = victim, .evicted = s.layer >= 0};
    if (out.evicted) {
        slot_of_[key(s.layer, s.expert)] = -1;
        ++evictions_;
    }
    s.layer = layer;
    s.expert = expert;
    s.age = ++tick_;
    s.pinned = true;
    slot_of_[k] = victim;
    return out;
}

void ExpertSlotIndex::unpin_all()
{
    for (auto& s : slots_) s.pinned = false;
}

// ── ExpertStreamCache ───────────────────────────────────────────────

ExpertStreamCache::ExpertStreamCache(StreamedExpertTable table,
                                     std::uint64_t budget_bytes,
                                     bool verbose)
    : table_(std::move(table)), verbose_(verbose)
{
    if (table_.empty()) {
        throw std::runtime_error("expert streaming: empty extent table");
    }

    std::uint64_t offset = 0;
    for (int s = 0; s < kExpertSectionCount; ++s) {
        section_offsets_[static_cast<std::size_t>(s)] = offset;
        offset = align_up(
            offset + table_.section_bytes[static_cast<std::size_t>(s)],
            kSectionAlign);
    }
    slot_stride_ = align_up(offset, kSectionAlign);

    const std::uint64_t total_experts = table_.extents.size();
    const std::uint64_t budget_slots = budget_bytes / slot_stride_;
    if (budget_slots == 0) {
        throw std::runtime_error(
            "expert streaming: cache budget " + std::to_string(budget_bytes) +
            " B cannot fit one expert slot (" + std::to_string(slot_stride_) +
            " B); raise [model].expert_cache_gb");
    }
    const int num_slots = static_cast<int>(
        std::min<std::uint64_t>(budget_slots, total_experts));
    index_ = ExpertSlotIndex(table_.num_layers, table_.num_experts, num_slots);

    CUDA_CHECK(cudaMalloc(
        &slab_, slot_stride_ * static_cast<std::uint64_t>(num_slots)));

    shard_fds_.reserve(table_.shard_paths.size());
    for (const auto& path : table_.shard_paths) {
        const int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
        if (fd < 0) {
            throw std::runtime_error(
                "expert streaming: failed to open shard '" + path.string() +
                "': " + std::strerror(errno));
        }
        shard_fds_.push_back(fd);
    }

    CUDA_CHECK(cudaStreamCreateWithFlags(&upload_stream_,
                                         cudaStreamNonBlocking));
    for (int b = 0; b < 2; ++b) {
        CUDA_CHECK(cudaMallocHost(
            reinterpret_cast<void**>(&staging_[static_cast<std::size_t>(b)]),
            slot_stride_));
        CUDA_CHECK(cudaEventCreateWithFlags(
            &staging_done_[static_cast<std::size_t>(b)],
            cudaEventDisableTiming));
    }

    if (verbose_) {
        std::cerr << "[pie-driver-cuda] expert stream cache: "
                  << num_slots << "/" << total_experts << " slots x "
                  << (slot_stride_ / (1024 * 1024)) << " MiB (slab "
                  << (slab_bytes() / (1024 * 1024)) << " MiB, payload "
                  << (table_.payload_bytes_per_expert() / (1024 * 1024))
                  << " MiB/expert, " << table_.shard_paths.size()
                  << " shards)\n";
    }
}

ExpertStreamCache::~ExpertStreamCache()
{
    // Best-effort teardown — never throw from a destructor.
    for (int b = 0; b < 2; ++b) {
        if (staging_done_[static_cast<std::size_t>(b)] != nullptr) {
            cudaEventDestroy(staging_done_[static_cast<std::size_t>(b)]);
        }
        if (staging_[static_cast<std::size_t>(b)] != nullptr) {
            cudaFreeHost(staging_[static_cast<std::size_t>(b)]);
        }
    }
    if (upload_stream_ != nullptr) {
        cudaStreamDestroy(upload_stream_);
    }
    if (slab_ != nullptr) {
        cudaFree(slab_);
    }
    for (const int fd : shard_fds_) {
        if (fd >= 0) ::close(fd);
    }
}

ExpertSectionPointers ExpertStreamCache::slot_pointers(int slot) const
{
    ExpertSectionPointers out;
    const auto* base = static_cast<const std::uint8_t*>(slot_base(slot));
    for (int s = 0; s < kExpertSectionCount; ++s) {
        out.section[static_cast<std::size_t>(s)] =
            base + section_offsets_[static_cast<std::size_t>(s)];
    }
    return out;
}

void ExpertStreamCache::read_expert_to_staging(int layer,
                                               int expert,
                                               std::uint8_t* buf)
{
    const StreamedExpertExtents& e = table_.at(layer, expert);
    for (int s = 0; s < kExpertSectionCount; ++s) {
        const ExpertSectionExtent& ext =
            e.sections[static_cast<std::size_t>(s)];
        const int fd = shard_fds_.at(ext.shard);
        std::uint8_t* dst = buf + section_offsets_[static_cast<std::size_t>(s)];
        std::uint64_t remaining =
            table_.section_bytes[static_cast<std::size_t>(s)];
        std::uint64_t off = ext.file_offset;
        while (remaining > 0) {
            const ssize_t n = ::pread(
                fd, dst, static_cast<std::size_t>(remaining),
                static_cast<off_t>(off));
            if (n < 0) {
                if (errno == EINTR) continue;
                throw std::runtime_error(
                    "expert streaming: pread failed for '" +
                    expert_tensor_name(layer, expert, s) + "': " +
                    std::strerror(errno));
            }
            if (n == 0) {
                throw std::runtime_error(
                    "expert streaming: unexpected EOF reading '" +
                    expert_tensor_name(layer, expert, s) + "'");
            }
            dst += n;
            off += static_cast<std::uint64_t>(n);
            remaining -= static_cast<std::uint64_t>(n);
        }
        stats_.bytes_read += table_.section_bytes[static_cast<std::size_t>(s)];
    }
}

void ExpertStreamCache::ensure_resident(int layer,
                                        std::span<const int> experts,
                                        cudaStream_t compute_stream,
                                        std::vector<ExpertSectionPointers>& out)
{
    out.assign(experts.size(), ExpertSectionPointers{});
    if (experts.empty()) return;
    if (static_cast<int>(experts.size()) > num_slots()) {
        throw std::runtime_error(
            "expert streaming: ensure_resident batch of " +
            std::to_string(experts.size()) + " experts exceeds the cache's " +
            std::to_string(num_slots()) + " slots — callers must chunk");
    }

    index_.unpin_all();

    // Pass 1: hits. Pin them so this batch's misses can't evict them.
    std::vector<std::size_t> miss_positions;
    for (std::size_t i = 0; i < experts.size(); ++i) {
        const int slot = index_.find(layer, experts[i]);
        if (slot >= 0) {
            index_.touch_and_pin(slot);
            out[i] = slot_pointers(slot);
            ++stats_.hits;
        } else {
            miss_positions.push_back(i);
        }
    }
    if (miss_positions.empty()) return;

    // Misses overwrite victim slots that earlier-enqueued kernels may still
    // be reading. Drain the compute stream once before the first upload.
    CUDA_CHECK(cudaStreamSynchronize(compute_stream));

    int buf = 0;
    for (const std::size_t i : miss_positions) {
        const int expert = experts[i];
        const auto acquired = index_.acquire(layer, expert);

        const auto wait_start = std::chrono::steady_clock::now();
        CUDA_CHECK(cudaEventSynchronize(
            staging_done_[static_cast<std::size_t>(buf)]));
        stats_.upload_wait_ms +=
            std::chrono::duration<double, std::milli>(
                std::chrono::steady_clock::now() - wait_start)
                .count();

        const auto read_start = std::chrono::steady_clock::now();
        read_expert_to_staging(layer, expert,
                               staging_[static_cast<std::size_t>(buf)]);
        stats_.pread_ms +=
            std::chrono::duration<double, std::milli>(
                std::chrono::steady_clock::now() - read_start)
                .count();

        CUDA_CHECK(cudaMemcpyAsync(
            slot_base(acquired.slot), staging_[static_cast<std::size_t>(buf)],
            slot_stride_, cudaMemcpyHostToDevice, upload_stream_));
        CUDA_CHECK(cudaEventRecord(
            staging_done_[static_cast<std::size_t>(buf)], upload_stream_));

        out[i] = slot_pointers(acquired.slot);
        ++stats_.misses;
        buf ^= 1;
    }

    const auto sync_start = std::chrono::steady_clock::now();
    CUDA_CHECK(cudaStreamSynchronize(upload_stream_));
    stats_.upload_wait_ms +=
        std::chrono::duration<double, std::milli>(
            std::chrono::steady_clock::now() - sync_start)
            .count();
}

ExpertStreamCache::Stats ExpertStreamCache::stats() const
{
    Stats s = stats_;
    s.evictions = index_.evictions();
    return s;
}

void ExpertStreamCache::log_stats(const char* tag) const
{
    const Stats s = stats();
    const std::uint64_t lookups = s.hits + s.misses;
    std::cerr << "[pie-driver-cuda] expert stream cache (" << tag << "): "
              << s.hits << "/" << lookups << " hits, " << s.misses
              << " misses, " << s.evictions << " evictions, "
              << (s.bytes_read / (1024 * 1024)) << " MiB read, pread "
              << static_cast<int>(s.pread_ms) << " ms, upload wait "
              << static_cast<int>(s.upload_wait_ms) << " ms\n";
}

}  // namespace pie_cuda_driver
