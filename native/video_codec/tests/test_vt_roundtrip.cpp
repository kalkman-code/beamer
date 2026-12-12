#include "../vt_codec.h"
#include "../h264.hpp"
#include <CoreVideo/CoreVideo.h>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <stdexcept>

namespace {
constexpr int width = 640, height = 360;

void check(bool value, const char* reason) {
    if (!value) throw std::runtime_error(reason);
}

void fill(const beamer::video::PixelBuffer& buffer) {
    check(CVPixelBufferLockBaseAddress(buffer.get(), 0) == kCVReturnSuccess, "input lock");
    auto* y = static_cast<unsigned char*>(CVPixelBufferGetBaseAddressOfPlane(buffer.get(), 0));
    auto* uv = CVPixelBufferGetBaseAddressOfPlane(buffer.get(), 1);
    const auto stride = CVPixelBufferGetBytesPerRowOfPlane(buffer.get(), 0);
    for (int row = 0; row < height; ++row) {
        for (int column = 0; column < width; ++column)
            y[row * stride + column] = 32 + (column >= width / 2 ? 64 : 0)
                + (row >= height / 2 ? 128 : 0);
    }
    std::memset(uv, 128, CVPixelBufferGetBytesPerRowOfPlane(buffer.get(), 1) * height / 2);
    check(CVPixelBufferUnlockBaseAddress(buffer.get(), 0) == kCVReturnSuccess, "input unlock");
}

void pixels(const beamer::video::PixelBuffer& buffer) {
    check(buffer && CVPixelBufferGetWidth(buffer.get()) == width
        && CVPixelBufferGetHeight(buffer.get()) == height, "decoded geometry");
    check(CVPixelBufferLockBaseAddress(buffer.get(), kCVPixelBufferLock_ReadOnly)
        == kCVReturnSuccess, "decoded lock");
    const auto* y = static_cast<unsigned char*>(CVPixelBufferGetBaseAddressOfPlane(buffer.get(), 0));
    const auto stride = CVPixelBufferGetBytesPerRowOfPlane(buffer.get(), 0);
    bool correct = true;
    for (int row = 0; row < 2; ++row) {
        for (int column = 0; column < 2; ++column) {
            const auto observed = y[(height / 4 + row * height / 2) * stride
                + width / 4 + column * width / 2];
            correct &= std::abs(int(observed) - (32 + column * 64 + row * 128)) <= 12;
        }
    }
    check(CVPixelBufferUnlockBaseAddress(buffer.get(), kCVPixelBufferLock_ReadOnly)
        == kCVReturnSuccess, "decoded unlock");
    check(correct, "decoded quadrant luma/orientation");
}
}

int main() {
    try {
        beamer::video::VTCodec codec(width, height, 30, 2000000);
        auto input = codec.allocate();
        fill(input);
        const auto began = std::chrono::steady_clock::now();
        for (int frame = 0; frame < 6; ++frame) {
            auto encoded = codec.encode(input, frame, frame == 0 || frame == 3);
            check(beamer::video::validate_access_unit(encoded.data(), encoded.size(),
                width, height, frame == 0 || frame == 3), "encoded negotiated subset");
            pixels(codec.decode(encoded));
            std::printf("frame=%d bytes=%zu decoded=640x360 luma=pass\n", frame, encoded.size());
        }
        codec.reset();
        bool terminal = false;
        try { codec.allocate(); } catch (const std::runtime_error&) { terminal = true; }
        check(terminal, "reset admitted new pixels");
        const auto elapsed = std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::steady_clock::now() - began).count();
        std::printf("PASS VT hardware round-trip: 6 synthetic frames, IDR renewal, terminal reset; %lld ms\n",
            static_cast<long long>(elapsed));
        return 0;
    } catch (const std::exception& error) {
        std::fprintf(stderr, "FAIL VT round-trip: %s\n", error.what());
        return 1;
    }
}
