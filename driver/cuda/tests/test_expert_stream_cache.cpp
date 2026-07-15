// Host-only unit tests for the SSD expert-streaming bookkeeping:
// ExpertSlotIndex (LRU slot map) and build_streamed_expert_table (extent
// scan). No GPU required — the ExpertStreamCache device paths are covered
// by the end-to-end streaming run.

#include "expert_stream_cache.hpp"

#include <cassert>
#include <cstdint>
#include <iostream>
#include <map>
#include <stdexcept>
#include <string>
#include <vector>

#include "loader/checkpoint_source.hpp"

namespace {

using pie_cuda_driver::CheckpointSource;
using pie_cuda_driver::ExpertSlotIndex;
using pie_cuda_driver::StreamedExpertTable;
using pie_cuda_driver::TensorInfo;
using pie_cuda_driver::TensorStorageInfo;
using pie_cuda_driver::build_streamed_expert_table;
using pie_cuda_driver::kExpertSectionCount;
using pie_cuda_driver::kExpertSectionSuffix;

#define CHECK(cond)                                                      \
    do {                                                                 \
        if (!(cond)) {                                                   \
            std::cerr << "FAILED at " << __FILE__ << ":" << __LINE__     \
                      << ": " #cond "\n";                                \
            std::exit(1);                                                \
        }                                                                \
    } while (0)

template <typename Fn>
bool throws(Fn&& fn)
{
    try {
        fn();
    } catch (const std::exception&) {
        return true;
    }
    return false;
}

// ── ExpertSlotIndex ─────────────────────────────────────────────────

void test_slot_index_fills_free_slots_first()
{
    ExpertSlotIndex idx(/*num_layers=*/2, /*num_experts=*/4, /*num_slots=*/3);
    CHECK(idx.find(0, 0) == -1);

    const auto a = idx.acquire(0, 0);
    const auto b = idx.acquire(0, 1);
    const auto c = idx.acquire(1, 2);
    CHECK(!a.evicted && !b.evicted && !c.evicted);
    CHECK(a.slot != b.slot && b.slot != c.slot && a.slot != c.slot);
    CHECK(idx.find(0, 0) == a.slot);
    CHECK(idx.find(0, 1) == b.slot);
    CHECK(idx.find(1, 2) == c.slot);
    CHECK(idx.evictions() == 0);
}

void test_slot_index_evicts_lru()
{
    ExpertSlotIndex idx(1, 8, 2);
    const auto a = idx.acquire(0, 0);  // age 1
    const auto b = idx.acquire(0, 1);  // age 2
    idx.unpin_all();

    idx.touch_and_pin(a.slot);  // expert 0 now newest; expert 1 is LRU
    idx.unpin_all();

    const auto c = idx.acquire(0, 2);
    CHECK(c.evicted);
    CHECK(c.slot == b.slot);      // expert 1's slot reused
    CHECK(idx.find(0, 1) == -1);  // old mapping gone
    CHECK(idx.find(0, 0) == a.slot);
    CHECK(idx.find(0, 2) == c.slot);
    CHECK(idx.evictions() == 1);
}

void test_slot_index_pins_protect_current_batch()
{
    ExpertSlotIndex idx(1, 8, 2);
    const auto a = idx.acquire(0, 0);
    const auto b = idx.acquire(0, 1);
    // Both pinned: nothing can be evicted.
    CHECK(throws([&] { idx.acquire(0, 2); }));

    idx.unpin_all();
    idx.touch_and_pin(b.slot);  // pin only b; a is the sole candidate
    const auto c = idx.acquire(0, 2);
    CHECK(c.slot == a.slot);
    CHECK(idx.find(0, 0) == -1);
    CHECK(idx.find(0, 1) == b.slot);
}

void test_slot_index_rejects_out_of_range()
{
    ExpertSlotIndex idx(2, 4, 2);
    CHECK(throws([&] { (void)idx.find(2, 0); }));
    CHECK(throws([&] { (void)idx.find(0, 4); }));
    CHECK(throws([&] { (void)idx.acquire(-1, 0); }));
}

// ── build_streamed_expert_table ─────────────────────────────────────

// Synthetic checkpoint: L layers × E experts × 6 sections laid out
// back-to-back across two shards, plus a decoy non-expert tensor.
class FakeSource final : public CheckpointSource {
public:
    FakeSource(int num_layers, int num_experts)
    {
        // w1/w3: 64 B weight + 8 B scale; w2: 32 B weight + 4 B scale.
        const std::uint64_t bytes[kExpertSectionCount] = {64, 8, 32, 4, 64, 8};
        std::uint64_t offset = 4096;  // pretend header
        for (int l = 0; l < num_layers; ++l) {
            for (int e = 0; e < num_experts; ++e) {
                for (int s = 0; s < kExpertSectionCount; ++s) {
                    const std::string name =
                        "layers." + std::to_string(l) + ".ffn.experts." +
                        std::to_string(e) + "." + kExpertSectionSuffix[s];
                    TensorStorageInfo info;
                    info.path = (l % 2 == 0) ? "/snap/model-00001.safetensors"
                                             : "/snap/model-00002.safetensors";
                    info.shard_id = static_cast<std::uint32_t>(l % 2);
                    info.file_offset = offset;
                    info.nbytes = bytes[s];
                    offset += bytes[s];
                    storage_[name] = info;
                }
            }
        }
        TensorStorageInfo decoy;
        decoy.path = "/snap/model-00001.safetensors";
        decoy.file_offset = 0;
        decoy.nbytes = 128;
        storage_["layers.0.ffn.shared_experts.w1.weight"] = decoy;
    }

    std::map<std::string, TensorStorageInfo>& storage() { return storage_; }

    std::vector<std::string> tensor_names() const override
    {
        std::vector<std::string> names;
        names.reserve(storage_.size());
        for (const auto& [name, _] : storage_) names.push_back(name);
        return names;
    }
    std::size_t num_tensors() const noexcept override
    {
        return storage_.size();
    }
    const TensorInfo& info(const std::string&) const override
    {
        static TensorInfo unused{};
        return unused;
    }
    bool contains(const std::string& name) const noexcept override
    {
        return storage_.count(name) > 0;
    }
    TensorStorageInfo storage_info(const std::string& name) const override
    {
        return storage_.at(name);
    }

private:
    std::map<std::string, TensorStorageInfo> storage_;
};

void test_table_records_extents_and_shards()
{
    FakeSource source(/*num_layers=*/3, /*num_experts=*/2);
    const StreamedExpertTable table =
        build_streamed_expert_table(source, 3, 2);

    CHECK(table.num_layers == 3);
    CHECK(table.num_experts == 2);
    CHECK(table.extents.size() == 6);
    CHECK(table.shard_paths.size() == 2);
    CHECK(table.section_bytes[0] == 64);  // w1.weight
    CHECK(table.section_bytes[1] == 8);   // w1.scale
    CHECK(table.section_bytes[2] == 32);  // w2.weight
    CHECK(table.section_bytes[3] == 4);   // w2.scale
    CHECK(table.payload_bytes_per_expert() == 64 + 8 + 32 + 4 + 64 + 8);
    CHECK(table.total_payload_bytes() ==
          table.payload_bytes_per_expert() * 6);

    // Spot-check one extent against the fake source's layout.
    const auto& e = table.at(1, 1);
    const auto expected = source.storage_info("layers.1.ffn.experts.1.w2.weight");
    CHECK(e.sections[2].file_offset == expected.file_offset);
    CHECK(table.shard_paths[e.sections[2].shard] == expected.path);

    // Layer 1 lives on shard 2, layer 0 on shard 1.
    CHECK(table.at(0, 0).sections[0].shard !=
          table.at(1, 0).sections[0].shard);

    CHECK(throws([&] { (void)table.at(3, 0); }));
    CHECK(throws([&] { (void)table.at(0, 2); }));
}

void test_table_rejects_missing_tensor()
{
    FakeSource source(2, 2);
    source.storage().erase("layers.1.ffn.experts.0.w3.scale");
    CHECK(throws([&] { (void)build_streamed_expert_table(source, 2, 2); }));
}

void test_table_rejects_non_uniform_sizes()
{
    FakeSource source(2, 2);
    source.storage().at("layers.1.ffn.experts.1.w1.weight").nbytes = 128;
    CHECK(throws([&] { (void)build_streamed_expert_table(source, 2, 2); }));
}

void test_table_rejects_empty_grid()
{
    FakeSource source(1, 1);
    CHECK(throws([&] { (void)build_streamed_expert_table(source, 0, 1); }));
    CHECK(throws([&] { (void)build_streamed_expert_table(source, 1, 0); }));
}

}  // namespace

int main()
{
    test_slot_index_fills_free_slots_first();
    test_slot_index_evicts_lru();
    test_slot_index_pins_protect_current_batch();
    test_slot_index_rejects_out_of_range();
    test_table_records_extents_and_shards();
    test_table_rejects_missing_tensor();
    test_table_rejects_non_uniform_sizes();
    test_table_rejects_empty_grid();
    std::cout << "expert_stream_cache: all tests passed\n";
    return 0;
}
