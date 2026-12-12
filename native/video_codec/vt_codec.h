#pragma once
#include <CoreVideo/CoreVideo.h>
#include <cstdint>
#include <memory>
#include <vector>

namespace beamer::video {
using PixelBuffer = std::shared_ptr<__CVBuffer>;

// Single worker-thread owner. No capture, consent or presentation is performed.
// Output pixels remain retained until the caller releases its PixelBuffer.
class VTCodec {
    struct Impl;
    std::unique_ptr<Impl> impl_;
public:
    VTCodec(int width, int height, int fps, int bitrate);
    ~VTCodec();
    VTCodec(const VTCodec&) = delete;
    VTCodec& operator=(const VTCodec&) = delete;
    PixelBuffer allocate();
    std::vector<uint8_t> encode(const PixelBuffer&, int64_t frame_number, bool force_idr);
    PixelBuffer decode(const std::vector<uint8_t>&);
    // Terminal close at epoch/revocation. Construct a new instance for new media.
    void reset();
};
}
