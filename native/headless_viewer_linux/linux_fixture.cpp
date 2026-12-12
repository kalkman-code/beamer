#include <gst/app/gstappsink.h>
#include <gst/gst.h>
#include <QGuiApplication>
#include <QScreen>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <thread>

extern "C" {
void* BHVCreate(const char*, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t,
                uint32_t, uint32_t, uint32_t, const char*, const char*);
bool BHVPrepare(void*);
uint32_t BHVSubmit(void*, const void*, size_t, bool, uint64_t, uint64_t);
uint32_t BHVPoll(void*);
bool BHVOpen(void*);
void BHVClose(void*, bool);
bool BHVTransitionComplete(void*);
void BHVDestroy(void*);
uint64_t BHVPresentationCount(void*);
const char* BHVDecoderName(void*);
bool BHVHardwareDecodeActive(void*);
const char* BHVPrepareError(void*);
}

namespace {
bool submit_synthetic_frames(void* viewer) {
    GError* error = nullptr;
    GstElement* pipeline = gst_parse_launch(
        "videotestsrc is-live=true pattern=smpte ! video/x-raw,width=3200,height=1800,framerate=30/1 "
        "! openh264enc gop-size=30 ! h264parse config-interval=-1 "
        "! video/x-h264,stream-format=byte-stream,alignment=au ! appsink name=encoded sync=false",
        &error);
    if (!pipeline || error) {
        if (error) { std::fprintf(stderr, "synthetic encoder: %s\n", error->message); g_error_free(error); }
        if (pipeline) gst_object_unref(pipeline);
        return false;
    }
    GstElement* sink_element = gst_bin_get_by_name(GST_BIN(pipeline), "encoded");
    GstAppSink* sink = sink_element ? GST_APP_SINK(sink_element) : nullptr;
    if (!sink || gst_element_set_state(pipeline, GST_STATE_PLAYING) == GST_STATE_CHANGE_FAILURE) {
        if (sink_element) gst_object_unref(sink_element);
        gst_element_set_state(pipeline, GST_STATE_NULL);
        gst_object_unref(pipeline);
        return false;
    }

    bool submitted = false;
    for (uint64_t serial = 1; serial <= 60 && !submitted; ++serial) {
        GstSample* sample = gst_app_sink_try_pull_sample(sink, 100 * GST_MSECOND);
        if (sample) {
            GstBuffer* buffer = gst_sample_get_buffer(sample);
            GstMapInfo map{};
            if (buffer && gst_buffer_map(buffer, &map, GST_MAP_READ)) {
                const bool keyframe = !GST_BUFFER_FLAG_IS_SET(buffer, GST_BUFFER_FLAG_DELTA_UNIT);
                const uint64_t timestamp = serial * GST_SECOND / 30;
                submitted = BHVSubmit(viewer, map.data, map.size, keyframe, timestamp, serial) == 1;
                gst_buffer_unmap(buffer, &map);
            }
            gst_sample_unref(sample);
        }
        QCoreApplication::processEvents();
    }
    gst_element_set_state(pipeline, GST_STATE_NULL);
    gst_object_unref(sink_element);
    gst_object_unref(pipeline);
    return submitted;
}

bool wait_for_transition(void* viewer, int timeout_ms) {
    const auto until = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
    while (std::chrono::steady_clock::now() < until) {
        QCoreApplication::processEvents();
        if (BHVTransitionComplete(viewer)) return true;
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    return false;
}
}

int main(int argc, char** argv) {
    QGuiApplication app(argc, argv);
    gst_init(nullptr, nullptr);
    QScreen* target = nullptr;
    for (QScreen* screen : QGuiApplication::screens())
        if (screen->name() == "eDP-1") target = screen;
    if (!target || target->size().width() * target->devicePixelRatio() != 3200
        || target->size().height() * target->devicePixelRatio() != 1800) {
        std::fprintf(stderr, "eDP-1 is not the expected 3200x1800 output\n");
        return 2;
    }
    std::printf("output=eDP-1 mode=%dx%d refresh=%.3fHz\n", 3200, 1800, target->refreshRate());
    std::printf("qt_platform=%s WAYLAND_DISPLAY=%s\n", QGuiApplication::platformName().toUtf8().constData(),
                std::getenv("WAYLAND_DISPLAY") ? std::getenv("WAYLAND_DISPLAY") : "(unset)");

    void* viewer = BHVCreate("eDP-1", 3200, 1800, 2, 0, 0, 3200, 1800, 30, "h264", "left");
    if (!viewer) { std::fprintf(stderr, "BHVCreate rejected the measured output\n"); return 3; }
    if (!BHVPrepare(viewer)) {
        std::fprintf(stderr, "BHVPrepare did not select eDP-1 and start the viewer: %s\n", BHVPrepareError(viewer));
        BHVDestroy(viewer);
        return 4;
    }
    if (!submit_synthetic_frames(viewer)) {
        std::fprintf(stderr, "synthetic H.264 fixture was not accepted\n");
        BHVDestroy(viewer);
        return 5;
    }
    const auto ready_until = std::chrono::steady_clock::now() + std::chrono::seconds(8);
    while (std::chrono::steady_clock::now() < ready_until && (BHVPoll(viewer) & 6) != 6) {
        QCoreApplication::processEvents();
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    if ((BHVPoll(viewer) & 6) != 6 || !BHVOpen(viewer)) {
        std::fprintf(stderr, "decoded fixture did not pass the GPU presentation fence\n");
        BHVDestroy(viewer);
        return 6;
    }
    const uint64_t open_frames_before = BHVPresentationCount(viewer);
    const auto open_started = std::chrono::steady_clock::now();
    if (!wait_for_transition(viewer, 1000)) {
        std::fprintf(stderr, "open transition did not finish on compositor frames\n");
        BHVDestroy(viewer);
        return 7;
    }
    const double open_ms = std::chrono::duration<double, std::milli>(
        std::chrono::steady_clock::now() - open_started).count();
    const uint64_t open_frames = BHVPresentationCount(viewer) - open_frames_before;
    BHVClose(viewer, false);
    const uint64_t close_frames_before = BHVPresentationCount(viewer);
    const auto close_started = std::chrono::steady_clock::now();
    if (!wait_for_transition(viewer, 1000)) {
        std::fprintf(stderr, "close transition did not finish on compositor frames\n");
        BHVDestroy(viewer);
        return 8;
    }
    const double close_ms = std::chrono::duration<double, std::milli>(
        std::chrono::steady_clock::now() - close_started).count();
    const uint64_t close_frames = BHVPresentationCount(viewer) - close_frames_before;
    std::printf("synthetic=H264@30 decoder=%s decode_path=%s gpu_fence=ready open=%.2fms/%llu-presents close=%.2fms/%llu-presents actual_refresh=%.3fHz\n",
                BHVDecoderName(viewer), BHVHardwareDecodeActive(viewer) ? "hardware" : "software",
                open_ms, static_cast<unsigned long long>(open_frames), close_ms,
                static_cast<unsigned long long>(close_frames), target->refreshRate());
    BHVDestroy(viewer);
    return 0;
}
