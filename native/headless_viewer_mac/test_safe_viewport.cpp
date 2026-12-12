#include "safe_viewport.hpp"

#include <cstdio>
#include <limits>
#include <initializer_list>

int main() {
    headless_viewer::SafeViewport viewport{};
    uint32_t pixels = 99;
    for (double invalid : {-1.0, std::numeric_limits<double>::infinity(),
                           std::numeric_limits<double>::quiet_NaN()}) {
        if (headless_viewer::insetPixels(invalid, 2, &pixels) || pixels != 99) return 1;
    }
    for (double scale : {0.0, -1.0, std::numeric_limits<double>::infinity()}) {
        if (headless_viewer::insetPixels(1, scale, &pixels)) return 1;
    }
    if (headless_viewer::insetPixels(1, 1, nullptr)
            || headless_viewer::insetPixels(4294967296.0, 1, &pixels)
            || headless_viewer::insetPixels(1e308, 2, &pixels)) return 1;
    if (!headless_viewer::computeSafeViewport(100, 80, 1.5, 2, 4, 6, 8, 88, 62, &viewport)
            || viewport.x != 3 || viewport.y != 6 || viewport.width != 88 || viewport.height != 62)
        return 1;
    for (unsigned side = 0; side < 4; ++side) {
        double insets[4] = {};
        insets[side] = side % 2 == 0 ? 100 : 80;
        if (headless_viewer::computeSafeViewport(100, 80, 1, insets[0], insets[1],
                insets[2], insets[3], 1, 1, &viewport)) return 1;
        insets[side] = -1;
        if (headless_viewer::computeSafeViewport(100, 80, 1, insets[0], insets[1],
                insets[2], insets[3], 1, 1, &viewport)) return 1;
    }
    if (headless_viewer::computeSafeViewport(100, 80, 1, 0, 0, 0, 0, 100, 80, nullptr)
            || headless_viewer::computeSafeViewport(0, 80, 1, 0, 0, 0, 0, 100, 80, &viewport)
            || headless_viewer::computeSafeViewport(100, 0, 1, 0, 0, 0, 0, 100, 80, &viewport)
            || headless_viewer::computeSafeViewport(100, 80, 1, 0, 0, 0, 0, 0, 80, &viewport)
            || headless_viewer::computeSafeViewport(100, 80, 1, 0, 0, 0, 0, 100, 0, &viewport)) return 1;
    if (!headless_viewer::computeSafeViewport(3456, 2234, 2.0, 0, 32, 0, 0,
                                               3456, 2170, &viewport)) {
        std::fputs("notch-safe viewport was rejected\n", stderr);
        return 1;
    }
    if (viewport.x != 0 || viewport.y != 64 || viewport.width != 3456 || viewport.height != 2170) {
        std::fputs("notch-safe viewport pixel geometry is wrong\n", stderr);
        return 1;
    }
    if (headless_viewer::computeSafeViewport(3456, 2234, 2.0, 0, 0, 0, 0,
                                             3456, 2170, &viewport)) {
        std::fputs("mismatched safe viewport dimensions were accepted\n", stderr);
        return 1;
    }
    if (headless_viewer::computeSafeViewport(3456, 2234, 2.0, 0, 31.25, 0, 0,
                                             3456, 2171, &viewport)) {
        std::fputs("fractional pixel inset was accepted\n", stderr);
        return 1;
    }
    return 0;
}
