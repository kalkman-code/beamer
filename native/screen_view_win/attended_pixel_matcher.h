#pragma once
#include "attended_frame_oracle.h"
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>

namespace beamer::video_win {
struct AttendedPixelRect { int32_t left{}, top{}, right{}, bottom{}; };
struct AttendedPixelBounds { uint32_t left{}, top{}, right{}, bottom{}; };
struct AttendedBgraView {
    uint8_t const* pixels{};
    size_t size{};
    uint32_t width{}, height{};
    size_t stride{};
};
struct AttendedFp16View {
    uint16_t const* pixels{};
    size_t size{};
    uint32_t width{}, height{};
    size_t stride{};
};

inline bool valid_pixel_storage(uint32_t width, uint32_t height, size_t stride,
                                size_t size, size_t bytes_per_pixel,
                                size_t storage_limit) noexcept {
    const uint64_t row = uint64_t(width) * bytes_per_pixel;
    if (!width || !height || row > storage_limit || stride < row
        || stride > storage_limit || size > storage_limit || size < row) return false;
    return size_t(height - 1) <= (size - size_t(row)) / stride;
}

inline bool matches_record_geometry(uint32_t width, uint32_t height,
                                    AttendedFrameRecord const& record) noexcept {
    return (width == record.source_width && height == record.source_height)
        || (width == record.output_width && height == record.output_height);
}

inline float half_to_float(uint16_t bits) noexcept {
    const uint32_t sign = uint32_t(bits & 0x8000u) << 16;
    const uint32_t exponent = (bits >> 10) & 0x1fu;
    const uint32_t mantissa = bits & 0x3ffu;
    uint32_t value{};
    if (!exponent) {
        if (!mantissa) value = sign;
        else {
            uint32_t normalized = mantissa;
            int32_t shift = 0;
            while ((normalized & 0x400u) == 0) { normalized <<= 1; ++shift; }
            normalized &= 0x3ffu;
            value = sign | (uint32_t(127 - 14 - shift) << 23) | (normalized << 13);
        }
    } else if (exponent == 0x1fu) {
        value = sign | 0x7f800000u | (mantissa << 13);
    } else {
        value = sign | ((exponent + 112u) << 23) | (mantissa << 13);
    }
    float result{};
    std::memcpy(&result, &value, sizeof(result));
    return result;
}

inline uint64_t pattern_seed(uint64_t nonce, uint64_t generation, uint64_t display_identity,
                             uint32_t phase, uint32_t marker, uint64_t sequence) noexcept {
    uint64_t seed = nonce ^ (generation * 0x9e3779b97f4a7c15ull)
        ^ (display_identity * 0xd6e8feb86659fd93ull)
        ^ (uint64_t(phase) << 32) ^ (uint64_t(marker) << 24) ^ sequence;
    seed ^= seed >> 30;
    seed *= 0xbf58476d1ce4e5b9ull;
    seed ^= seed >> 27;
    seed *= 0x94d049bb133111ebull;
    return seed ^ (seed >> 31);
}
inline bool pattern_bit(uint64_t nonce, uint64_t generation, uint64_t display_identity,
                        uint32_t phase, uint32_t marker, uint64_t sequence,
                        uint32_t index) noexcept {
    const auto seed = pattern_seed(nonce, generation, display_identity, phase, marker, sequence);
    const auto checksum = seed ^ (seed >> 7) ^ (seed << 13)
        ^ (uint64_t(marker) << 48) ^ sequence;
    const auto bits = index < 24 ? seed : checksum;
    const auto bit_index = index < 24 ? index : index - 24;
    return ((bits >> bit_index) & 1u) != 0;
}
inline bool map_attended_roi(AttendedPixelRect roi, AttendedPixelRect display,
                            uint32_t width, uint32_t height,
                            AttendedPixelBounds& result) noexcept {
    const int64_t source_width = int64_t(display.right) - display.left;
    const int64_t source_height = int64_t(display.bottom) - display.top;
    if (source_width <= 0 || source_height <= 0 || roi.left >= roi.right
        || roi.top >= roi.bottom || roi.left < display.left || roi.top < display.top
        || roi.right > display.right || roi.bottom > display.bottom) return false;
    result.left = static_cast<uint32_t>(((int64_t(roi.left) - display.left) * width) / source_width);
    result.right = static_cast<uint32_t>(((int64_t(roi.right) - display.left) * width) / source_width);
    result.top = static_cast<uint32_t>(((int64_t(roi.top) - display.top) * height) / source_height);
    result.bottom = static_cast<uint32_t>(((int64_t(roi.bottom) - display.top) * height) / source_height);
    return result.right <= width && result.bottom <= height
        && result.right >= result.left && result.bottom >= result.top
        && result.right - result.left >= 24 && result.bottom - result.top >= 24;
}
inline bool attended_pattern_visible(AttendedBgraView view, AttendedPixelBounds bounds,
                                     AttendedFrameRecord const& record,
                                     uint32_t marker) noexcept {
    for (uint32_t cell = 0; cell < 64; ++cell) {
        const auto col = cell % 8;
        const auto row = cell / 8;
        const auto x = bounds.left + (bounds.right - bounds.left) * (col * 2 + 1) / 16;
        const auto y = bounds.top + (bounds.bottom - bounds.top) * (row * 2 + 1) / 16;
        auto const* p = view.pixels + size_t(y) * view.stride + size_t(x) * 4;
        const uint32_t bit_index = cell < 32 ? cell : cell - 32;
        const bool bit = pattern_bit(record.run_nonce, record.source_generation,
            record.display_identity, record.phase_ordinal, marker, record.marker_sequence, bit_index);
        const bool expected_white = cell < 32 ? bit : !bit;
        const bool white = p[0] > 180 && p[1] > 180 && p[2] > 180;
        const bool black = p[0] < 60 && p[1] < 60 && p[2] < 60;
        if (expected_white ? !white : !black) return false;
    }
    return true;
}
inline bool attended_black_region(AttendedBgraView view, AttendedPixelBounds bounds) noexcept {
    // A sampling grid can miss protected pixels between its sample points.
    for (uint32_t y = bounds.top; y < bounds.bottom; ++y)
        for (uint32_t x = bounds.left; x < bounds.right; ++x) {
        auto const* p = view.pixels + size_t(y) * view.stride + size_t(x) * 4;
        if (p[0] > 12 || p[1] > 12 || p[2] > 12) return false;
    }
    return true;
}
inline AttendedFrameObservation inspect_attended_bgra(
    AttendedBgraView view, AttendedFrameRecord const& record) noexcept {
    constexpr size_t output_limit = size_t(1920) * 1080 * 4;
    constexpr size_t raw_limit = size_t(3840) * 2160 * 4 + 1024 * 1024;
    const bool raw = view.width == record.source_width && view.height == record.source_height;
    const size_t limit = raw ? raw_limit : output_limit;
    if (!view.pixels || !record.source_width || !record.source_height
        || record.source_width > 3840 || record.source_height > 2160
        || uint64_t(record.source_width) * record.source_height > uint64_t(3840) * 2160
        || !record.output_width || !record.output_height
        || record.output_width > 1920 || record.output_height > 1080
        || uint64_t(record.output_width) * record.output_height > uint64_t(1920) * 1080
        || view.width > (raw ? 3840u : 1920u)
        || view.height > (raw ? 2160u : 1080u)
        || !valid_pixel_storage(view.width, view.height, view.stride, view.size, 4, limit)
        || !matches_record_geometry(view.width, view.height, record)
        || record.phase_ordinal >= static_cast<uint32_t>(AttendedPhase::count)) return {};
    const AttendedPixelRect display{record.display_left, record.display_top,
                                    record.display_right, record.display_bottom};
    if (int64_t(display.right) - display.left != record.source_width
        || int64_t(display.bottom) - display.top != record.source_height) return {};
    AttendedPixelBounds reference{}, candidate{};
    if (!map_attended_roi({record.reference_left, record.reference_top,
                          record.reference_right, record.reference_bottom},
                         display, view.width, view.height, reference)
        || !map_attended_roi({record.roi_left, record.roi_top, record.roi_right, record.roi_bottom},
                             display, view.width, view.height, candidate)) return {};
    const bool reference_present = attended_pattern_visible(view, reference, record, 1);
    const auto phase = static_cast<AttendedPhase>(record.phase_ordinal);
    const bool candidate_expected = phase == AttendedPhase::baseline
        || phase == AttendedPhase::monitor_post || phase == AttendedPhase::excluded_post;
    const bool candidate_present = candidate_expected
        ? attended_pattern_visible(view, candidate, record, 2)
        : !attended_black_region(view, candidate);
    return {reference_present, candidate_present, true, true};
}

inline bool finite_fp16_view(AttendedFp16View view) noexcept {
    for (uint32_t y = 0; y < view.height; ++y) {
        auto const* row = reinterpret_cast<uint16_t const*>(
            reinterpret_cast<uint8_t const*>(view.pixels) + size_t(y) * view.stride);
        for (uint32_t x = 0; x < view.width; ++x)
            for (uint32_t channel = 0; channel < 4; ++channel)
                if (((row[size_t(x) * 4 + channel] >> 10) & 0x1fu) == 0x1fu) return false;
    }
    return true;
}

inline bool attended_fp16_pattern_visible(AttendedFp16View view, AttendedPixelBounds bounds,
                                          AttendedFrameRecord const& record,
                                          uint32_t marker) noexcept {
    for (uint32_t cell = 0; cell < 64; ++cell) {
        const auto col = cell % 8;
        const auto row = cell / 8;
        const auto x = bounds.left + (bounds.right - bounds.left) * (col * 2 + 1) / 16;
        const auto y = bounds.top + (bounds.bottom - bounds.top) * (row * 2 + 1) / 16;
        auto const* pixel = reinterpret_cast<uint16_t const*>(
            reinterpret_cast<uint8_t const*>(view.pixels) + size_t(y) * view.stride)
            + size_t(x) * 4;
        const uint32_t bit_index = cell < 32 ? cell : cell - 32;
        const bool bit = pattern_bit(record.run_nonce, record.source_generation,
            record.display_identity, record.phase_ordinal, marker, record.marker_sequence, bit_index);
        const bool expected_white = cell < 32 ? bit : !bit;
        const bool white = half_to_float(pixel[0]) > 0.7f && half_to_float(pixel[1]) > 0.7f
            && half_to_float(pixel[2]) > 0.7f;
        const bool black = half_to_float(pixel[0]) < 0.1f && half_to_float(pixel[1]) < 0.1f
            && half_to_float(pixel[2]) < 0.1f;
        if (expected_white ? !white : !black) return false;
    }
    return true;
}

inline bool attended_fp16_black_region(AttendedFp16View view,
                                       AttendedPixelBounds bounds) noexcept {
    for (uint32_t y = bounds.top; y < bounds.bottom; ++y) {
        auto const* row = reinterpret_cast<uint16_t const*>(
            reinterpret_cast<uint8_t const*>(view.pixels) + size_t(y) * view.stride);
        for (uint32_t x = bounds.left; x < bounds.right; ++x) {
            auto const* pixel = row + size_t(x) * 4;
            if (half_to_float(pixel[0]) > 0.1f || half_to_float(pixel[1]) > 0.1f
                || half_to_float(pixel[2]) > 0.1f) return false;
        }
    }
    return true;
}

inline AttendedFrameObservation inspect_attended_fp16(
    AttendedFp16View view, AttendedFrameRecord const& record) noexcept {
    constexpr size_t raw_limit = size_t(3840) * 2160 * 8 + 1024 * 1024;
    if (!view.pixels || view.width > 3840 || view.height > 2160
        || uint64_t(view.width) * view.height > uint64_t(3840) * 2160
        || !valid_pixel_storage(view.width, view.height, view.stride, view.size, 8, raw_limit)
        || view.width != record.source_width || view.height != record.source_height
        || !record.output_width || !record.output_height
        || record.output_width > 1920 || record.output_height > 1080
        || uint64_t(record.output_width) * record.output_height > uint64_t(1920) * 1080
        || record.phase_ordinal >= static_cast<uint32_t>(AttendedPhase::count)
        || !finite_fp16_view(view)) return {};
    const AttendedPixelRect display{record.display_left, record.display_top,
                                    record.display_right, record.display_bottom};
    if (int64_t(display.right) - display.left != record.source_width
        || int64_t(display.bottom) - display.top != record.source_height) return {};
    AttendedPixelBounds reference{}, candidate{};
    if (!map_attended_roi({record.reference_left, record.reference_top,
                          record.reference_right, record.reference_bottom},
                         display, view.width, view.height, reference)
        || !map_attended_roi({record.roi_left, record.roi_top, record.roi_right, record.roi_bottom},
                             display, view.width, view.height, candidate)) return {};
    const bool reference_present = attended_fp16_pattern_visible(view, reference, record, 1);
    const auto phase = static_cast<AttendedPhase>(record.phase_ordinal);
    const bool candidate_expected = phase == AttendedPhase::baseline
        || phase == AttendedPhase::monitor_post || phase == AttendedPhase::excluded_post;
    const bool candidate_present = candidate_expected
        ? attended_fp16_pattern_visible(view, candidate, record, 2)
        : !attended_fp16_black_region(view, candidate);
    return {reference_present, candidate_present, true, true};
}
}
