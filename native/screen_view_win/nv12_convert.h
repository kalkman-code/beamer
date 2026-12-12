#pragma once

#include <cstddef>
#include <cstdint>
#include <initializer_list>
#include <vector>

namespace beamer::video_win {

inline bool bgra_to_nv12(const uint8_t* bgra, size_t row_pitch, uint32_t width,
                         uint32_t height, std::vector<uint8_t>& output) {
    output.clear();
    if (!bgra || width < 2 || height < 2 || (width & 1) || (height & 1)
        || width > 1920 || height > 1920 || uint64_t(width) * height > 1920ull * 1080
        || row_pitch < size_t(width) * 4) return false;

    const size_t pixels = size_t(width) * height;
    output.resize(pixels + pixels / 2);
    auto clamp_byte = [](double value) {
        if (value <= 0) return uint8_t{0};
        if (value >= 255) return uint8_t{255};
        return static_cast<uint8_t>(value + 0.5);
    };
    const size_t chroma_offset = pixels;
    for (uint32_t y = 0; y < height; ++y) {
        const auto* row = bgra + size_t(y) * row_pitch;
        for (uint32_t x = 0; x < width; ++x) {
            const auto* pixel = row + size_t(x) * 4;
            const double b = pixel[0], g = pixel[1], r = pixel[2];
            const double luma = 0.2126 * r + 0.7152 * g + 0.0722 * b;
            output[size_t(y) * width + x] = clamp_byte(16.0 + 219.0 * luma / 255.0);
        }
    }
    for (uint32_t y = 0; y < height; y += 2) {
        const auto* row0 = bgra + size_t(y) * row_pitch;
        const auto* row1 = row0 + row_pitch;
        for (uint32_t x = 0; x < width; x += 2) {
            double cb = 0, cr = 0;
            for (const auto* row : {row0, row1}) {
                for (uint32_t dx = 0; dx < 2; ++dx) {
                    const auto* pixel = row + size_t(x + dx) * 4;
                    const double b = pixel[0] / 255.0, g = pixel[1] / 255.0, r = pixel[2] / 255.0;
                    cb += -0.114572 * r - 0.385428 * g + 0.5 * b;
                    cr += 0.5 * r - 0.454153 * g - 0.045847 * b;
                }
            }
            const size_t offset = chroma_offset + size_t(y / 2) * width + x;
            output[offset] = clamp_byte(128.0 + 224.0 * cb / 4.0);
            output[offset + 1] = clamp_byte(128.0 + 224.0 * cr / 4.0);
        }
    }
    return true;
}

}
