#pragma once

#include <algorithm>
#include <cstdint>
#include <optional>

namespace beamer::video_win {

struct PixelGeometry {
    uint32_t width{};
    uint32_t height{};
};

inline int32_t scale_dpi(int32_t logical, uint32_t dpi) noexcept {
    const int64_t value = int64_t(logical) * dpi;
    const int64_t rounded = value >= 0 ? value + 48 : value - 48;
    return static_cast<int32_t>(rounded / 96);
}

inline std::optional<PixelGeometry> aspect_fit_even(uint32_t width, uint32_t height,
                                                    uint32_t bound_width,
                                                    uint32_t bound_height) noexcept {
    if (!width || !height || !bound_width || !bound_height) return std::nullopt;
    const double scale = std::min(1.0, std::min(double(bound_width) / width,
                                                double(bound_height) / height));
    const uint32_t output_width = uint32_t(width * scale) & ~1u;
    const uint32_t output_height = uint32_t(height * scale) & ~1u;
    if (!output_width || !output_height) return std::nullopt;
    return PixelGeometry{output_width, output_height};
}

struct RectI {
    int32_t left{};
    int32_t top{};
    int32_t right{};
    int32_t bottom{};
};

inline bool valid_rect(RectI rect) noexcept {
    return rect.right > rect.left && rect.bottom > rect.top;
}

inline bool intersects(RectI a, RectI b) noexcept {
    return a.left < b.right && b.left < a.right
        && a.top < b.bottom && b.top < a.bottom;
}

inline bool place_outside(RectI bounds, int32_t width, int32_t height,
                          RectI first, RectI second, RectI& placed) noexcept {
    if (!valid_rect(bounds) || !valid_rect(first) || !valid_rect(second)
        || width <= 0 || height <= 0 || width > bounds.right - bounds.left
        || height > bounds.bottom - bounds.top) return false;
    const RectI candidates[]{
        {bounds.left, bounds.top, bounds.left + width, bounds.top + height},
        {bounds.right - width, bounds.top, bounds.right, bounds.top + height},
        {bounds.left, bounds.bottom - height, bounds.left + width, bounds.bottom},
        {bounds.right - width, bounds.bottom - height, bounds.right, bounds.bottom}};
    for (const auto candidate : candidates) {
        if (!intersects(candidate, first) && !intersects(candidate, second)) {
            placed = candidate;
            return true;
        }
    }
    return false;
}

} // namespace beamer::video_win
