#include <gst/gst.h>
#include <gst/app/gstappsink.h>
#include <vector>
#include <memory>
#include "../video_codec/h264.hpp"

#ifdef _WIN32
#define BV_EXPORT extern "C" __declspec(dllexport)
#else
#define BV_EXPORT extern "C"
#endif

namespace {
struct Source {
    GstElement* pipeline = nullptr;
    GstAppSink* sink = nullptr;
    std::vector<uint8_t> output;
    uint32_t width = 0, height = 0;
    bool first = true, failed = false;
    ~Source() {
        if (pipeline) gst_element_set_state(pipeline, GST_STATE_NULL);
        if (sink) gst_object_unref(sink);
        if (pipeline) gst_object_unref(pipeline);
    }
    bool healthy() {
        if (failed) return false;
        GstBus* bus = gst_element_get_bus(pipeline);
        GstMessage* message = gst_bus_pop_filtered(bus,
            GstMessageType(GST_MESSAGE_ERROR | GST_MESSAGE_EOS));
        gst_object_unref(bus);
        if (message) { gst_message_unref(message); failed = true; }
        return !failed;
    }
};
}

BV_EXPORT void* BVEncodedPrepare(const char* pipeline, uint32_t width, uint32_t height) try {
    if (!pipeline || !width || !height || width % 2 || height % 2
            || std::max(width, height) > 1920 || std::min(width, height) > 1080) return nullptr;
    gst_init(nullptr, nullptr);
    GError* error = nullptr;
    auto source = std::make_unique<Source>();
    source->pipeline = gst_parse_launch(pipeline, &error);
    if (error) { g_error_free(error); return nullptr; }
    if (!source->pipeline) return nullptr;
    source->sink = GST_APP_SINK(gst_bin_get_by_name(GST_BIN(source->pipeline), "phone_video"));
    if (!source->sink) return nullptr;
    gst_app_sink_set_max_buffers(source->sink, 1);
    gst_app_sink_set_drop(source->sink, true);
    source->width = width; source->height = height;
    return source.release();
} catch (...) { return nullptr; }

BV_EXPORT int BVEncodedAvailable(int windows) try {
    gst_init(nullptr, nullptr);
    const char* common[] = {"queue", "videoconvert", "videoscale", "videorate", "h264parse", "appsink"};
    for (const char* name : common) {
        GstElementFactory* factory = gst_element_factory_find(name);
        if (!factory) return 0;
        gst_object_unref(factory);
    }
    const char* sourceName = windows ? "d3d11screencapturesrc" : "pipewiresrc";
    const char* encoderName = windows ? "mfh264enc" : "vah264enc";
    GstElementFactory* source = gst_element_factory_find(sourceName);
    GstElementFactory* encoder = gst_element_factory_find(encoderName);
    bool present = source && encoder;
    if (source) gst_object_unref(source);
    if (encoder) gst_object_unref(encoder);
    return present ? 1 : 0;
} catch (...) { return 0; }

BV_EXPORT int BVEncodedStart(void* raw) try {
    auto* source = static_cast<Source*>(raw);
    return source && !source->failed
        && gst_element_set_state(source->pipeline, GST_STATE_PLAYING) != GST_STATE_CHANGE_FAILURE;
} catch (...) { return 0; }

BV_EXPORT int BVEncodedPoll(void* raw, const uint8_t** bytes, size_t* count,
                            uint64_t* captured_ns, int* keyframe) try {
    auto* source = static_cast<Source*>(raw);
    if (!source || !bytes || !count || !captured_ns || !keyframe || !source->healthy()) return -1;
    std::unique_ptr<GstSample, decltype(&gst_sample_unref)> sample(
        gst_app_sink_try_pull_sample(source->sink, 50 * GST_MSECOND), gst_sample_unref);
    if (!sample) return source->healthy() ? 0 : -1;
    GstBuffer* buffer = gst_sample_get_buffer(sample.get());
    const auto length = buffer ? gst_buffer_get_size(buffer) : 0;
    bool ok = buffer && length && length <= beamer::video::max_access_unit
        && GST_CLOCK_TIME_IS_VALID(GST_BUFFER_PTS(buffer));
    if (ok) {
        source->output.resize(length);
        ok = gst_buffer_extract(buffer, 0, source->output.data(), length) == length;
        bool idr = false;
        for (size_t offset = 0; offset < length; ++offset) {
            auto prefix = beamer::video::start_code(source->output.data(), length, offset);
            if (prefix && offset + prefix < length && (source->output[offset+prefix] & 31) == 5) idr = true;
        }
        ok = ok && beamer::video::validate_access_unit(source->output.data(), length,
            source->width, source->height, source->first || idr)
            && idr == !GST_BUFFER_FLAG_IS_SET(buffer, GST_BUFFER_FLAG_DELTA_UNIT);
        if (ok) {
            *bytes = source->output.data(); *count = length;
            *captured_ns = GST_BUFFER_PTS(buffer); *keyframe = idr ? 1 : 0;
            source->first = false;
        }
    }
    if (!ok) { source->output.clear(); source->failed = true; return -1; }
    return 1;
} catch (...) {
    auto* source = static_cast<Source*>(raw);
    if (source) { source->failed = true; source->output.clear(); }
    return -1;
}

BV_EXPORT void BVEncodedStop(void* raw) try { delete static_cast<Source*>(raw); } catch (...) {}
