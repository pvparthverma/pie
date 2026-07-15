#pragma once

#include <cstdint>
#include <cstring>
#include <span>

#include "pie_native/ptir/trace.hpp"

namespace pie_native::ptir::descriptor {

inline constexpr std::uint8_t kPortEmbedTokens = 0;
inline constexpr std::uint8_t kPortEmbedIndptr = 1;
inline constexpr std::uint8_t kPortPositions = 2;
inline constexpr std::uint8_t kPortPages = 3;
inline constexpr std::uint8_t kPortPageIndptr = 4;
inline constexpr std::uint8_t kPortKvLen = 5;
inline constexpr std::uint8_t kPortWSlot = 6;
inline constexpr std::uint8_t kPortWOff = 7;
inline constexpr std::uint8_t kPortReadout = 8;
inline constexpr std::uint8_t kPortAttnMask = 9;

inline bool is_device_geometry_trace(const Trace& trace) {
    bool has_write_desc = false;
    ChannelId pages_channel = 0;
    bool has_pages = false;
    for (const PortBinding& binding : trace.ports) {
        if (binding.is_const) continue;
        if (binding.port == kPortWSlot || binding.port == kPortWOff) {
            has_write_desc = true;
        } else if (binding.port == kPortPages) {
            pages_channel = binding.channel;
            has_pages = true;
        }
    }
    if (!has_write_desc ||
        !has_pages ||
        pages_channel >= trace.channels.size()) {
        return false;
    }
    const auto& dims = trace.channels[pages_channel].type.shape.dims;
    return dims.size() == 2 && dims[1] > 1;
}

inline bool stage_puts_channel(const Trace& trace, ChannelId channel) {
    for (const Stage& stage : trace.stages) {
        for (const ChannelPut& put : stage.puts) {
            if (put.channel == channel) return true;
        }
    }
    return false;
}

inline bool const_u32_port(
    const PortBinding& binding,
    std::span<const std::uint32_t> expected = {}) {
    if (!binding.is_const ||
        binding.const_type.dtype != DType::U32 ||
        binding.const_type.shape.dims.size() != 1) {
        return false;
    }
    if (expected.empty()) {
        return binding.const_type.shape.dims[0] * sizeof(std::uint32_t) ==
            binding.const_data.size();
    }
    if (binding.const_type.shape.dims[0] != expected.size() ||
        binding.const_data.size() != expected.size_bytes()) {
        return false;
    }
    for (std::size_t index = 0; index < expected.size(); ++index) {
        std::uint32_t actual = 0;
        std::memcpy(
            &actual,
            binding.const_data.data() +
                index * sizeof(std::uint32_t),
            sizeof(actual));
        if (actual != expected[index]) return false;
    }
    return true;
}

// A single-lane decode can own its complete explicit geometry without using
// the beam page-lease protocol. Once every required descriptor channel is
// re-published by the program, later fires must resolve the live/pending cells
// instead of replaying the host-side seed geometry.
inline bool is_loop_carried_explicit_geometry_trace(const Trace& trace) {
    constexpr std::uint8_t required[] = {
        kPortEmbedTokens,
        kPortPositions,
        kPortPages,
        kPortPageIndptr,
        kPortKvLen,
        kPortWSlot,
        kPortWOff,
    };
    for (const std::uint8_t port : required) {
        bool produced = false;
        for (const PortBinding& binding : trace.ports) {
            if (binding.port != port || binding.is_const) continue;
            produced = stage_puts_channel(trace, binding.channel);
            break;
        }
        if (!produced) return false;
    }
    return true;
}

// Bind-time verifier for the shape-derived single-lane decode envelope.
// Token and KV-length values are device-carried; positions may be const,
// device-carried, or derived from KV length. Page layout remains host-owned.
inline bool is_decode_envelope_trace(const Trace& trace) {
    const PortBinding* token = nullptr;
    const PortBinding* kv_len = nullptr;
    const PortBinding* positions = nullptr;
    for (const PortBinding& binding : trace.ports) {
        switch (binding.port) {
            case kPortEmbedTokens:
                if (binding.is_const || token != nullptr) return false;
                token = &binding;
                break;
            case kPortKvLen:
                if (binding.is_const || kv_len != nullptr) return false;
                kv_len = &binding;
                break;
            case kPortEmbedIndptr:
                {
                    constexpr std::uint32_t expected[] = {0, 1};
                    if (!const_u32_port(binding, expected)) return false;
                }
                break;
            case kPortPositions:
                if (binding.is_const) {
                    if (!const_u32_port(binding) ||
                        binding.const_type.shape.dims[0] != 1) {
                        return false;
                    }
                } else {
                    if (positions != nullptr) return false;
                    positions = &binding;
                }
                break;
            case kPortReadout:
                {
                    constexpr std::uint32_t expected[] = {0};
                    if (!const_u32_port(binding, expected)) return false;
                }
                break;
            default:
                return false;
        }
    }
    if (token == nullptr || kv_len == nullptr ||
        token->channel >= trace.channels.size() ||
        kv_len->channel >= trace.channels.size()) {
        return false;
    }
    const auto& token_type = trace.channels[token->channel].type;
    const auto& kv_len_type = trace.channels[kv_len->channel].type;
    if ((token_type.dtype != DType::I32 &&
         token_type.dtype != DType::U32) ||
        token_type.shape.dims.size() != 1 ||
        token_type.shape.dims[0] != 1 ||
        kv_len_type.dtype != DType::U32 ||
        kv_len_type.shape.dims.size() != 1 ||
        kv_len_type.shape.dims[0] != 1 ||
        !stage_puts_channel(trace, token->channel) ||
        !stage_puts_channel(trace, kv_len->channel)) {
        return false;
    }
    if (positions != nullptr) {
        if (positions->channel >= trace.channels.size()) return false;
        const auto& position_type =
            trace.channels[positions->channel].type;
        if (position_type.dtype != DType::U32 ||
            position_type.shape.dims.size() != 1 ||
            position_type.shape.dims[0] != 1) {
            return false;
        }
    }
    for (const Channel& channel : trace.channels) {
        if (channel.extern_dir >= 0) return false;
    }
    for (const Stage& stage : trace.stages) {
        if (stage.kind == StageKind::OnAttnProj ||
            stage.kind == StageKind::OnAttn) {
            return false;
        }
    }
    for (const Value& value : trace.values) {
        if (value.source == ValueSource::Intrinsic &&
            (value.intrinsic == Intrinsic::MtpLogits ||
             value.intrinsic == Intrinsic::MtpDrafts)) {
            return false;
        }
    }
    return true;
}

inline bool requires_descriptor_resolution(const Trace& trace) {
    return is_device_geometry_trace(trace) ||
           is_loop_carried_explicit_geometry_trace(trace);
}

inline std::uint32_t last_page_len(
    std::uint32_t length,
    std::uint32_t page_size) {
    return length == 0 || page_size == 0
               ? 0
               : ((length - 1) % page_size) + 1;
}

}  // namespace pie_native::ptir::descriptor
