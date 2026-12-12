#include "vt_codec.h"
#include "h264.hpp"
#include <VideoToolbox/VideoToolbox.h>
#include <algorithm>
#include <cstring>
#include <exception>
#include <mutex>
#include <stdexcept>
#include <string>

namespace beamer::video {
namespace {
void check(OSStatus s, const char* op) {
    if (s) throw std::runtime_error(std::string(op) + ": " + std::to_string(s));
}
PixelBuffer retain(CVPixelBufferRef p) {
    if (!p) return {};
    CVPixelBufferRetain(p);
    return PixelBuffer(p, [](CVPixelBufferRef b) { CVPixelBufferRelease(b); });
}
CFDictionaryRef dictionary(const void* key, const void* value) {
    return CFDictionaryCreate(nullptr, &key, &value, 1, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
}
void number(VTSessionRef session, CFStringRef key, int value) {
    auto n = CFNumberCreate(nullptr, kCFNumberIntType, &value);
    auto s = VTSessionSetProperty(session, key, n);
    CFRelease(n);
    char name[128] = {};
    CFStringGetCString(key, name, sizeof(name), kCFStringEncodingUTF8);
    check(s, name);
}
bool hardware(VTSessionRef session, CFStringRef key) {
    CFTypeRef value = nullptr;
    auto s = VTSessionCopyProperty(session, key, nullptr, &value);
    bool result = !s && value && CFEqual(value, kCFBooleanTrue);
    if (value) CFRelease(value);
    return result;
}
bool attachment(CVPixelBufferRef p, CFStringRef key, CFStringRef expected) {
    CFTypeRef value = nullptr;
    if (__builtin_available(macOS 12.0, *)) {
        value = CVBufferCopyAttachment(p, key, nullptr);
    } else {
        // The borrowed API is needed on the older desktop deployment target.
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
        value = CVBufferGetAttachment(p, key, nullptr);
#pragma clang diagnostic pop
        if (value) CFRetain(value);
    }
    bool result = value && CFEqual(value, expected);
    if (value) CFRelease(value);
    return result;
}
}

struct VTCodec::Impl {
    int w, h, fps, bitrate;
    VTCompressionSessionRef encoder = nullptr;
    VTDecompressionSessionRef decoder = nullptr;
    CMVideoFormatDescriptionRef format = nullptr;
    std::mutex mutex;
    std::vector<uint8_t> encoded;
    PixelBuffer decoded;
    OSStatus callback_status = noErr;
    std::exception_ptr callback_exception;
    bool encode_need_idr = true, decode_need_idr = true, encode_require_idr = true, closed = false;
    int64_t last_frame = -1;

    Impl(int width, int height, int rate, int bps) : w(width), h(height), fps(rate), bitrate(bps) {
        if (w < 2 || h < 2 || w % 2 || h % 2 || std::max(w, h) > 1920 || std::min(w, h) > 1080
            || fps < 1 || fps > 30 || bps < 1 || bps > 8000000)
            throw std::invalid_argument("VT configuration outside video-v1");
        try { create_encoder(); } catch (...) { close(); throw; }
    }
    ~Impl() { close(); }
    void close() {
        closed = true;
        if (encoder) { VTCompressionSessionInvalidate(encoder); CFRelease(encoder); encoder = nullptr; }
        if (decoder) { VTDecompressionSessionInvalidate(decoder); CFRelease(decoder); decoder = nullptr; }
        if (format) { CFRelease(format); format = nullptr; }
        encoded.clear(); decoded.reset(); callback_exception = nullptr; callback_status = noErr;
        encode_need_idr = true; decode_need_idr = true; last_frame = -1;
    }
    void create_encoder() {
        auto spec = dictionary(kVTVideoEncoderSpecification_RequireHardwareAcceleratedVideoEncoder, kCFBooleanTrue);
        auto s = VTCompressionSessionCreate(nullptr, w, h, kCMVideoCodecType_H264, spec, nullptr,
                                             nullptr, compressed, this, &encoder);
        CFRelease(spec); check(s, "VTCompressionSessionCreate hardware");
        check(VTSessionSetProperty(encoder, kVTCompressionPropertyKey_RealTime, kCFBooleanTrue), "VT realtime");
        check(VTSessionSetProperty(encoder, kVTCompressionPropertyKey_AllowFrameReordering, kCFBooleanFalse), "VT no reorder");
        check(VTSessionSetProperty(encoder, kVTCompressionPropertyKey_ProfileLevel, kVTProfileLevel_H264_ConstrainedBaseline_AutoLevel), "VT constrained baseline");
        check(VTSessionSetProperty(encoder, kVTCompressionPropertyKey_ColorPrimaries, kCVImageBufferColorPrimaries_ITU_R_709_2), "VT primaries");
        check(VTSessionSetProperty(encoder, kVTCompressionPropertyKey_TransferFunction, kCVImageBufferTransferFunction_ITU_R_709_2), "VT transfer");
        check(VTSessionSetProperty(encoder, kVTCompressionPropertyKey_YCbCrMatrix, kCVImageBufferYCbCrMatrix_ITU_R_709_2), "VT matrix");
        number(encoder, kVTCompressionPropertyKey_AverageBitRate, bitrate);
        number(encoder, kVTCompressionPropertyKey_ExpectedFrameRate, fps);
        number(encoder, kVTCompressionPropertyKey_MaxKeyFrameInterval, fps * 2);
        check(VTCompressionSessionPrepareToEncodeFrames(encoder), "VT prepare");
        if (!hardware(encoder, kVTCompressionPropertyKey_UsingHardwareAcceleratedVideoEncoder))
            throw std::runtime_error("VT hardware encoder not confirmed");
    }
    static void compressed(void* context, void*, OSStatus status, VTEncodeInfoFlags flags, CMSampleBufferRef sample) noexcept {
        auto& self = *static_cast<Impl*>(context);
        std::lock_guard<std::mutex> lock(self.mutex);
        try {
            if (status) { self.callback_status = status; return; }
            if (flags & kVTEncodeInfo_FrameDropped) throw std::runtime_error("VT encode frame dropped");
            if (!sample) throw std::runtime_error("VT encode missing sample");
            if (!CMSampleBufferDataIsReady(sample)) throw std::runtime_error("VT encode sample data not ready");
            auto f = CMSampleBufferGetFormatDescription(sample);
            size_t count = 0, size = 0; int length_size = 0;
            const uint8_t* parameter = nullptr;
            check(CMVideoFormatDescriptionGetH264ParameterSetAtIndex(f, 0, &parameter, &size, &count, &length_size), "VT SPS");
            if (length_size != 4 || count != 2) throw std::runtime_error("VT parameter layout");
            auto data = CMSampleBufferGetDataBuffer(sample);
            size_t total = CMBlockBufferGetDataLength(data);
            if (!total || total > max_access_unit) throw std::runtime_error("VT AU limit");
            std::vector<uint8_t> avcc(total);
            check(CMBlockBufferCopyDataBytes(data, 0, total, avcc.data()), "VT AVCC copy");
            std::vector<uint8_t> out;
            std::string parameter_metadata;
            bool idr = false;
            for (size_t at = 0; at < total;) {
                if (total - at < 4) throw std::runtime_error("VT AVCC length");
                size_t len = (uint32_t(avcc[at]) << 24) | (uint32_t(avcc[at + 1]) << 16)
                           | (uint32_t(avcc[at + 2]) << 8) | avcc[at + 3];
                at += 4;
                if (!len || len > total - at) throw std::runtime_error("VT AVCC bounds");
                idr |= (avcc[at] & 31) == 5;
                out.insert(out.end(), {0, 0, 0, 1}); out.insert(out.end(), avcc.begin() + at, avcc.begin() + at + len); at += len;
            }
            if (idr) {
                std::vector<uint8_t> header;
                for (size_t i = 0; i < count; ++i) {
                    check(CMVideoFormatDescriptionGetH264ParameterSetAtIndex(f, i, &parameter, &size, nullptr, nullptr), "VT parameter");
                    if (size > 256) throw std::runtime_error("VT parameter bound");
                    if (size >= 4 && (parameter[0] & 31) == 7) {
                        parameter_metadata = "; SPS header=" + std::to_string(parameter[0])
                            + " profile=" + std::to_string(parameter[1])
                            + " constraints=" + std::to_string(parameter[2])
                            + " level=" + std::to_string(parameter[3]);
                    }
                    header.insert(header.end(), {0, 0, 0, 1}); header.insert(header.end(), parameter, parameter + size);
                }
                out.insert(out.begin(), header.begin(), header.end());
            }
            if (!validate_access_unit(out.data(), out.size(), self.w, self.h, self.encode_require_idr))
                throw std::runtime_error("VT output outside negotiated subset" + parameter_metadata);
            if (!self.encoded.empty()) throw std::runtime_error("VT output queue bound");
            self.encoded = std::move(out);
        } catch (...) { self.callback_exception = std::current_exception(); self.encoded.clear(); }
    }
    static void decompressed(void* context, void*, OSStatus status, VTDecodeInfoFlags, CVImageBufferRef image, CMTime, CMTime) noexcept {
        auto& self = *static_cast<Impl*>(context);
        std::lock_guard<std::mutex> lock(self.mutex);
        try {
            if (status || !image || CVPixelBufferGetWidth(image) != unsigned(self.w)
                || CVPixelBufferGetHeight(image) != unsigned(self.h)
                || CVPixelBufferGetPixelFormatType(image) != kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
                || self.decoded) { self.callback_status = status ? status : -1; return; }
            self.decoded = retain(image);
        } catch (...) { self.callback_exception = std::current_exception(); }
    }
};

VTCodec::VTCodec(int w, int h, int fps, int bps) : impl_(new Impl(w, h, fps, bps)) {}
VTCodec::~VTCodec() = default;
PixelBuffer VTCodec::allocate() {
    auto& s = *impl_;
    if (s.closed) throw std::runtime_error("VT codec closed");
    CVPixelBufferRef p = nullptr;
    int fmt = kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange;
    check(CVPixelBufferCreate(nullptr, s.w, s.h, fmt, nullptr, &p), "CVPixelBufferCreate");
    auto out = retain(p); CVPixelBufferRelease(p);
    CVBufferSetAttachment(p, kCVImageBufferColorPrimariesKey, kCVImageBufferColorPrimaries_ITU_R_709_2, kCVAttachmentMode_ShouldPropagate);
    CVBufferSetAttachment(p, kCVImageBufferTransferFunctionKey, kCVImageBufferTransferFunction_ITU_R_709_2, kCVAttachmentMode_ShouldPropagate);
    CVBufferSetAttachment(p, kCVImageBufferYCbCrMatrixKey, kCVImageBufferYCbCrMatrix_ITU_R_709_2, kCVAttachmentMode_ShouldPropagate);
    return out;
}
std::vector<uint8_t> VTCodec::encode(const PixelBuffer& buffer, int64_t frame, bool force_idr) {
    auto& s = *impl_;
    try {
    if (s.closed || !s.encoder || !buffer || frame < 0 || frame <= s.last_frame || frame > INT64_MAX / 1000
        || CVPixelBufferGetWidth(buffer.get()) != unsigned(s.w) || CVPixelBufferGetHeight(buffer.get()) != unsigned(s.h)
        || CVPixelBufferGetPixelFormatType(buffer.get()) != kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
        || !attachment(buffer.get(), kCVImageBufferColorPrimariesKey, kCVImageBufferColorPrimaries_ITU_R_709_2)
        || !attachment(buffer.get(), kCVImageBufferTransferFunctionKey, kCVImageBufferTransferFunction_ITU_R_709_2)
        || !attachment(buffer.get(), kCVImageBufferYCbCrMatrixKey, kCVImageBufferYCbCrMatrix_ITU_R_709_2))
        throw std::invalid_argument("VT input bound/state");
    s.callback_status = noErr; s.callback_exception = nullptr; s.encoded.clear();
    s.encode_require_idr = force_idr || s.encode_need_idr;
    auto options = dictionary(kVTEncodeFrameOptionKey_ForceKeyFrame, (force_idr || s.encode_need_idr) ? kCFBooleanTrue : kCFBooleanFalse);
    auto status = VTCompressionSessionEncodeFrame(s.encoder, buffer.get(), CMTimeMake(frame, s.fps), CMTimeMake(1, s.fps), options, nullptr, nullptr);
    CFRelease(options); check(status, "VT encode");
    check(VTCompressionSessionCompleteFrames(s.encoder, kCMTimeInvalid), "VT complete");
    if (s.callback_exception) std::rethrow_exception(s.callback_exception);
    check(s.callback_status, "VT encode callback");
    if (s.encoded.empty()) throw std::runtime_error("VT no output");
    s.last_frame = frame;
    s.encode_need_idr = false;
    return std::move(s.encoded);
    } catch (...) { s.close(); throw; }
}
PixelBuffer VTCodec::decode(const std::vector<uint8_t>& bytes) {
    auto& s = *impl_;
    try {
    if (s.closed) throw std::runtime_error("VT codec closed");
    if (!validate_access_unit(bytes.data(), bytes.size(), s.w, s.h, s.decode_need_idr))
        throw std::invalid_argument("VT rejected H.264 subset");
    std::vector<uint8_t> avcc, sps, pps;
    for (size_t pos = 0; pos < bytes.size();) {
        size_t begin = pos + start_code(bytes.data(), bytes.size(), pos), end = begin;
        while (end < bytes.size() && !start_code(bytes.data(), bytes.size(), end)) ++end;
        auto type = bytes[begin] & 31; size_t size = end - begin;
        if (type == 7) sps.assign(bytes.begin() + begin, bytes.begin() + end);
        else if (type == 8) pps.assign(bytes.begin() + begin, bytes.begin() + end);
        else {
            for (int shift = 24; shift >= 0; shift -= 8) avcc.push_back(uint8_t(size >> shift));
            avcc.insert(avcc.end(), bytes.begin() + begin, bytes.begin() + end);
        }
        pos = end;
    }
    if (!sps.empty()) {
        if (s.decoder) { VTDecompressionSessionInvalidate(s.decoder); CFRelease(s.decoder); s.decoder = nullptr; }
        if (s.format) { CFRelease(s.format); s.format = nullptr; }
        const uint8_t* sets[] = {sps.data(), pps.data()}; const size_t sizes[] = {sps.size(), pps.size()};
        check(CMVideoFormatDescriptionCreateFromH264ParameterSets(nullptr, 2, sets, sizes, 4, &s.format), "VT H264 format");
        auto spec = dictionary(kVTVideoDecoderSpecification_RequireHardwareAcceleratedVideoDecoder, kCFBooleanTrue);
        int pix = kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange;
        auto pixel = CFNumberCreate(nullptr, kCFNumberIntType, &pix);
        auto attrs = dictionary(kCVPixelBufferPixelFormatTypeKey, pixel);
        VTDecompressionOutputCallbackRecord cb = {Impl::decompressed, &s};
        auto status = VTDecompressionSessionCreate(nullptr, s.format, spec, attrs, &cb, &s.decoder);
        CFRelease(spec); CFRelease(attrs); CFRelease(pixel); check(status, "VT hardware decoder");
        if (!hardware(s.decoder, kVTDecompressionPropertyKey_UsingHardwareAcceleratedVideoDecoder))
            throw std::runtime_error("VT hardware decoder not confirmed");
        check(VTSessionSetProperty(s.decoder, kVTDecompressionPropertyKey_RealTime, kCFBooleanTrue), "VT decode realtime");
    }
    if (!s.decoder) throw std::runtime_error("VT no decoder configuration");
    CMBlockBufferRef block = nullptr; CMSampleBufferRef sample = nullptr;
    check(CMBlockBufferCreateWithMemoryBlock(nullptr, nullptr, avcc.size(), nullptr, nullptr, 0, avcc.size(), 0, &block), "VT decode block");
    auto status = CMBlockBufferReplaceDataBytes(avcc.data(), block, 0, avcc.size());
    if (!status) { size_t size = avcc.size(); status = CMSampleBufferCreateReady(nullptr, block, s.format, 1, 0, nullptr, 1, &size, &sample); }
    CFRelease(block); check(status, "VT decode sample");
    s.callback_status = noErr; s.callback_exception = nullptr; s.decoded.reset();
    status = VTDecompressionSessionDecodeFrame(s.decoder, sample, 0, nullptr, nullptr);
    CFRelease(sample); check(status, "VT decode");
    check(VTDecompressionSessionWaitForAsynchronousFrames(s.decoder), "VT decode wait");
    if (s.callback_exception) std::rethrow_exception(s.callback_exception);
    check(s.callback_status, "VT decode callback");
    if (!s.decoded) throw std::runtime_error("VT no decoded output");
    s.decode_need_idr = false;
    return std::move(s.decoded);
    } catch (...) { s.close(); throw; }
}
void VTCodec::reset() { impl_->close(); }
}
