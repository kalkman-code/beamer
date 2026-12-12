#pragma once

#include <cmath>
#include <cstdint>
#include <limits>

namespace headless_viewer {

struct SafeViewport {
    uint32_t x;
    uint32_t y;
    uint32_t width;
    uint32_t height;
};

inline bool insetPixels(double points, double scale, uint32_t *pixels) {
    if (!pixels || !std::isfinite(points) || points < 0 || !std::isfinite(scale) || scale <= 0) return false;
    double measured = points * scale;
    double rounded = std::round(measured);
    if (!std::isfinite(measured) || std::abs(measured - rounded) > 1e-7
            || rounded > std::numeric_limits<uint32_t>::max()) return false;
    *pixels = static_cast<uint32_t>(rounded);
    return true;
}

inline bool computeSafeViewport(uint32_t outputWidth, uint32_t outputHeight, double scale,
                                double left, double top, double right, double bottom,
                                uint32_t visibleWidth, uint32_t visibleHeight,
                                SafeViewport *viewport) {
    if (!viewport || !outputWidth || !outputHeight || !visibleWidth || !visibleHeight) return false;
    SafeViewport result{};
    uint32_t topPixels = 0, rightPixels = 0, bottomPixels = 0;
    if (!insetPixels(left, scale, &result.x) || !insetPixels(top, scale, &topPixels)
            || !insetPixels(right, scale, &rightPixels) || !insetPixels(bottom, scale, &bottomPixels))
        return false;
    if (result.x >= outputWidth || rightPixels >= outputWidth - result.x
            || topPixels >= outputHeight || bottomPixels >= outputHeight - topPixels) return false;
    result.y = topPixels;
    result.width = outputWidth - result.x - rightPixels;
    result.height = outputHeight - topPixels - bottomPixels;
    if (result.width != visibleWidth || result.height != visibleHeight) return false;
    *viewport = result;
    return true;
}

}
