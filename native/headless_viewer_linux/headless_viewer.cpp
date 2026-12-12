#include <QGuiApplication>
#include <QImage>
#include <QMetaObject>
#include <QOpenGLFunctions>
#include <QOpenGLWindow>
#include <QPainter>
#include <QScreen>
#include <QSurfaceFormat>
#include <QElapsedTimer>
#include <QThread>
#include <gst/app/gstappsrc.h>
#include <gst/gst.h>
#include <gst/gl/gstglcontext.h>
#include <gst/video/videooverlay.h>
#include <gst/video/video.h>
#include <gst/app/gstappsink.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/Xrandr.h>
#include <atomic>
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <mutex>
#include <condition_variable>
#include <cstdlib>
#include <vector>
#include <string>
#include <thread>
#include <utility>
#define BH_EXPORT extern "C" __attribute__((visibility("default")))

namespace {
struct Rect { int x, y, width, height; };
class WaylandWindow;

struct Viewer {
    Display* display{};
    Window window{};
    GstElement* pipeline{};
    GstElement* source{};
    GstElement* sink{};
    GstGLContext* gl_context{};
    GstPad* decoder_output{};
    std::string output;
    std::string edge;
    std::string codec;
    std::string decoder_name;
    std::string prepare_error;
    uint32_t expected_width{}, expected_height{};
    uint32_t cadence{};
    Rect full{}, seam{};
    guint64 keyframe_rendered{};
    guint64 next_serial{};
    std::atomic<GstClockTime> keyframe_pts{0};
    std::atomic<GstClockTime> latest_decoded_pts{0};
    std::atomic<GstClockTime> latest_present_pts{0};
    std::atomic<bool> decoded_keyframe{false}, gpu_ready{false};
    std::atomic<bool> transition_done{false};
    std::atomic<bool> closing{false};
    std::thread animation;
    std::mutex lock;
    bool wayland{};
    WaylandWindow* wayland_window{};
    GstElement* appsink{};
    std::mutex frame_lock;
    QImage latest_image;
    GstClockTime image_pts{GST_CLOCK_TIME_NONE};
    GstClockTime drawn_pts{GST_CLOCK_TIME_NONE};
    GstClockTime presented_pts{GST_CLOCK_TIME_NONE};
    std::atomic<bool> wayland_transition_done{false};
    std::atomic<bool> wayland_gpu_ready{false};
    std::atomic<bool> wayland_decoded_keyframe{false};
    std::atomic<uint64_t> wayland_presented_frames{0};
    QElapsedTimer transition_clock;
    Rect animation_from{}, animation_to{};
    double animation_seconds{};
    bool animation_active{};
    bool animation_opening{};
    bool hardware_decode{};
};

class WaylandWindow final : public QOpenGLWindow, protected QOpenGLFunctions {
public:
    explicit WaylandWindow(Viewer* viewer) : viewer_(viewer) {
        connect(this, &QOpenGLWindow::frameSwapped, this, [this] {
            viewer_->wayland_presented_frames.fetch_add(1, std::memory_order_relaxed);
            std::lock_guard<std::mutex> guard(viewer_->frame_lock);
            if (GST_CLOCK_TIME_IS_VALID(viewer_->drawn_pts)
                    && (!GST_CLOCK_TIME_IS_VALID(viewer_->presented_pts)
                        || viewer_->drawn_pts > viewer_->presented_pts))
                viewer_->presented_pts = viewer_->drawn_pts;
            const GstClockTime keyframe = viewer_->keyframe_pts.load(std::memory_order_acquire);
            if (keyframe != 0 && viewer_->presented_pts >= keyframe
                    && viewer_->wayland_decoded_keyframe.load(std::memory_order_acquire)
                    && viewer_->wayland_gpu_ready.load(std::memory_order_acquire))
                viewer_->gpu_ready.store(true, std::memory_order_release);
            if (viewer_->animation_active && viewer_->transition_clock.elapsed() >= viewer_->animation_seconds * 1000.0) {
                viewer_->animation_active = false;
                viewer_->wayland_transition_done.store(true, std::memory_order_release);
                if (!viewer_->animation_opening) hide();
            }
            if (viewer_->animation_active) requestUpdate();
        });
    }

    void paintGL() override {
        initializeOpenGLFunctions();
        glClearColor(0.0f, 0.0f, 0.0f, 0.0f);
        glClear(GL_COLOR_BUFFER_BIT);
        Rect rect = current_rect();
        const qreal ratio = devicePixelRatio();
        QRectF target(rect.x / ratio, rect.y / ratio, rect.width / ratio, rect.height / ratio);
        QImage image;
        GstClockTime pts = GST_CLOCK_TIME_NONE;
        {
            std::lock_guard<std::mutex> guard(viewer_->frame_lock);
            image = viewer_->latest_image;
            pts = viewer_->image_pts;
        }
        if (!image.isNull()) {
            QPainter painter(this);
            painter.setRenderHint(QPainter::SmoothPixmapTransform, false);
            painter.drawImage(target, image);
            painter.end();
            glFinish();
            std::lock_guard<std::mutex> guard(viewer_->frame_lock);
            viewer_->drawn_pts = pts;
            const GstClockTime keyframe = viewer_->keyframe_pts.load(std::memory_order_acquire);
            if (keyframe != 0 && pts == keyframe
                    && viewer_->wayland_decoded_keyframe.load(std::memory_order_acquire))
                viewer_->wayland_gpu_ready.store(true, std::memory_order_release);
        }
    }

    void begin_transition(Rect from, Rect to, double seconds, bool opening) {
        if (opening) showFullScreen();
        viewer_->animation_from = from;
        viewer_->animation_to = to;
        viewer_->animation_seconds = seconds;
        viewer_->animation_opening = opening;
        viewer_->wayland_transition_done.store(false, std::memory_order_release);
        viewer_->animation_active = true;
        viewer_->transition_clock.restart();
        requestUpdate();
    }

private:
    Rect current_rect() const {
        if (!viewer_->animation_active) return viewer_->animation_to.width ? viewer_->animation_to : viewer_->seam;
        const double t = std::clamp(viewer_->transition_clock.elapsed() / (viewer_->animation_seconds * 1000.0), 0.0, 1.0);
        const double e = 1.0 - std::pow(1.0 - t, 4.0);
        const Rect& a = viewer_->animation_from;
        const Rect& b = viewer_->animation_to;
        return {static_cast<int>(std::lround(a.x + (b.x - a.x) * e)),
                static_cast<int>(std::lround(a.y + (b.y - a.y) * e)),
                std::max(1, static_cast<int>(std::lround(a.width + (b.width - a.width) * e))),
                std::max(1, static_cast<int>(std::lround(a.height + (b.height - a.height) * e)))};
    }
    Viewer* viewer_;
};

bool is_wayland_session() {
    return QGuiApplication::instance() && QGuiApplication::platformName() == "wayland";
}

std::string hardware_decoder(const char* codec);

QScreen* exact_screen(Viewer* viewer) {
    for (QScreen* screen : QGuiApplication::screens()) {
        if (screen->name() != QString::fromStdString(viewer->output)) continue;
        const qreal ratio = screen->devicePixelRatio();
        if (qRound(screen->geometry().width() * ratio) != static_cast<int>(viewer->expected_width)
                || qRound(screen->geometry().height() * ratio) != static_cast<int>(viewer->expected_height)) return nullptr;
        return screen;
    }
    return nullptr;
}

GstFlowReturn new_sample(GstAppSink* sink, gpointer opaque) {
    auto* viewer = static_cast<Viewer*>(opaque);
    GstSample* sample = gst_app_sink_pull_sample(sink);
    if (!sample) return GST_FLOW_EOS;
    GstBuffer* buffer = gst_sample_get_buffer(sample);
    GstVideoInfo info{};
    GstVideoFrame frame{};
    GstCaps* caps = gst_sample_get_caps(sample);
    QImage image;
    if (buffer && caps && gst_video_info_from_caps(&info, caps)
            && gst_video_frame_map(&frame, &info, buffer, GST_MAP_READ)) {
        const int width = GST_VIDEO_INFO_WIDTH(&info);
        const int height = GST_VIDEO_INFO_HEIGHT(&info);
        image = QImage(width, height, QImage::Format_RGBA8888);
        const auto* source = static_cast<const uint8_t*>(GST_VIDEO_FRAME_PLANE_DATA(&frame, 0));
        const int stride = GST_VIDEO_FRAME_PLANE_STRIDE(&frame, 0);
        for (int row = 0; row < height; ++row)
            std::memcpy(image.scanLine(row), source + row * stride, static_cast<size_t>(width) * 4);
        gst_video_frame_unmap(&frame);
    }
    if (!image.isNull()) {
        std::lock_guard<std::mutex> guard(viewer->frame_lock);
        const GstClockTime sample_pts = GST_BUFFER_PTS(buffer);
        const GstClockTime keyframe = viewer->keyframe_pts.load(std::memory_order_acquire);
        const bool waiting_for_keyframe = keyframe != 0
            && !viewer->gpu_ready.load(std::memory_order_acquire);
        if (GST_CLOCK_TIME_IS_VALID(sample_pts) && (!waiting_for_keyframe || sample_pts == keyframe)) {
            viewer->image_pts = sample_pts;
            viewer->latest_image = std::move(image);
        }
        if (keyframe != 0 && sample_pts == keyframe)
            viewer->wayland_decoded_keyframe.store(true, std::memory_order_release);
    }
    if (viewer->wayland_window) {
        WaylandWindow* window = viewer->wayland_window;
        QMetaObject::invokeMethod(window, [window] { window->requestUpdate(); }, Qt::QueuedConnection);
    }
    gst_sample_unref(sample);
    return GST_FLOW_OK;
}

bool prepare_wayland(Viewer* viewer) {
    QGuiApplication* app = qobject_cast<QGuiApplication*>(QCoreApplication::instance());
    if (!app || app->thread() != QThread::currentThread()
            || QGuiApplication::platformName() != "wayland") {
        viewer->prepare_error = "Qt app thread or platform mismatch: "
            + QGuiApplication::platformName().toStdString();
        return false;
    }
    QScreen* screen = exact_screen(viewer);
    if (!screen || screen->refreshRate() < 1.0) {
        viewer->prepare_error = "exact screen selection or refresh-rate check failed";
        return false;
    }
    const qreal ratio = screen->devicePixelRatio();
    viewer->full = {0, 0, static_cast<int>(viewer->expected_width), static_cast<int>(viewer->expected_height)};
    viewer->seam = viewer->full;
    if (viewer->edge == "left") viewer->seam.width = 1;
    else if (viewer->edge == "right") { viewer->seam.x = viewer->full.width - 1; viewer->seam.width = 1; }
    else if (viewer->edge == "top") viewer->seam.height = 1;
    else { viewer->seam.y = viewer->full.height - 1; viewer->seam.height = 1; }

    QSurfaceFormat format;
    format.setAlphaBufferSize(8);
    format.setSwapBehavior(QSurfaceFormat::DoubleBuffer);
    viewer->wayland_window = new WaylandWindow(viewer);
    viewer->wayland_window->setFormat(format);
    viewer->wayland_window->setScreen(screen);
    viewer->wayland_window->setFlags(Qt::FramelessWindowHint | Qt::WindowStaysOnTopHint
        | Qt::WindowDoesNotAcceptFocus | Qt::WindowTransparentForInput);
    viewer->wayland_window->showFullScreen();
    app->processEvents();
    auto configured_for_screen = [viewer, screen, ratio] {
        return viewer->wayland_window->screen() == screen
            && viewer->wayland_window->isExposed()
            && qRound(viewer->wayland_window->width() * ratio) == viewer->full.width
            && qRound(viewer->wayland_window->height() * ratio) == viewer->full.height;
    };
    QElapsedTimer configure_wait;
    configure_wait.start();
    while (!configured_for_screen() && configure_wait.elapsed() < 1000) {
        app->processEvents();
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    if (!configured_for_screen()) {
        QScreen* current = viewer->wayland_window->screen();
        viewer->prepare_error = "Wayland fullscreen configure timeout after "
            + std::to_string(configure_wait.elapsed()) + "ms: window="
            + std::to_string(viewer->wayland_window->width()) + "x"
            + std::to_string(viewer->wayland_window->height()) + " dpr="
            + std::to_string(viewer->wayland_window->devicePixelRatio()) + " exposed="
            + std::to_string(viewer->wayland_window->isExposed()) + " screen="
            + (current ? current->name().toStdString() : "(null)") + " target="
            + std::to_string(screen->geometry().width()) + "x"
            + std::to_string(screen->geometry().height()) + " dpr="
            + std::to_string(screen->devicePixelRatio());
        return false;
    }

    const std::string decoder = hardware_decoder(viewer->codec.c_str());
    if (decoder.empty() && viewer->codec == "hevc") {
        viewer->prepare_error = "no hardware HEVC decoder";
        return false;
    }
    std::string selected_decoder = decoder;
    if (selected_decoder.empty()) {
        for (const char* candidate : {"avdec_h264", "openh264dec"}) {
            GstElementFactory* factory = gst_element_factory_find(candidate);
            if (factory) {
                selected_decoder = candidate;
                gst_object_unref(factory);
                break;
            }
        }
    }
    if (selected_decoder.empty()) {
        viewer->prepare_error = "no supported H.264 decoder";
        return false;
    }
    viewer->decoder_name = selected_decoder;
    viewer->hardware_decode = !decoder.empty();
    const std::string parser = viewer->codec == "hevc" ? "h265parse" : "h264parse";
    const std::string pipeline = "appsrc name=source ! " + parser + " ! " + selected_decoder
        + " name=decoder ! videoconvert ! video/x-raw,format=RGBA ! appsink name=video";
    GError* error = nullptr;
    viewer->pipeline = gst_parse_launch(pipeline.c_str(), &error);
    if (error) {
        viewer->prepare_error = error->message;
        g_error_free(error);
        return false;
    }
    viewer->source = gst_bin_get_by_name(GST_BIN(viewer->pipeline), "source");
    viewer->appsink = gst_bin_get_by_name(GST_BIN(viewer->pipeline), "video");
    if (!viewer->source || !viewer->appsink || !GST_IS_APP_SINK(viewer->appsink)) {
        viewer->prepare_error = "GStreamer appsrc/appsink elements were not created";
        return false;
    }
    GstCaps* caps = gst_caps_new_simple(viewer->codec == "hevc" ? "video/x-h265" : "video/x-h264",
        "stream-format", G_TYPE_STRING, "byte-stream", "alignment", G_TYPE_STRING, "au",
        "width", G_TYPE_INT, static_cast<int>(viewer->expected_width),
        "height", G_TYPE_INT, static_cast<int>(viewer->expected_height),
        "framerate", GST_TYPE_FRACTION, static_cast<int>(viewer->cadence), 1, nullptr);
    g_object_set(viewer->source, "is-live", TRUE, "format", GST_FORMAT_TIME,
        "block", FALSE, "do-timestamp", FALSE, "max-bytes", static_cast<guint64>(8 * 1024 * 1024),
        "caps", caps, nullptr);
    gst_caps_unref(caps);
    gst_app_sink_set_drop(GST_APP_SINK(viewer->appsink), TRUE);
    gst_app_sink_set_max_buffers(GST_APP_SINK(viewer->appsink), 1);
    GstAppSinkCallbacks callbacks{};
    callbacks.new_sample = new_sample;
    gst_app_sink_set_callbacks(GST_APP_SINK(viewer->appsink), &callbacks, viewer, nullptr);
    if (gst_element_set_state(viewer->pipeline, GST_STATE_PLAYING) == GST_STATE_CHANGE_FAILURE) {
        viewer->prepare_error = "GStreamer pipeline could not enter PLAYING state";
        return false;
    }
    return true;
}

bool output_rect(Display* display, const std::string& output, Rect& result) {
    XRRScreenResources* resources = XRRGetScreenResourcesCurrent(display, DefaultRootWindow(display));
    if (!resources) return false;
    bool found = false;
    for (int i = 0; i < resources->noutput; ++i) {
        XRROutputInfo* info = XRRGetOutputInfo(display, resources, resources->outputs[i]);
        if (!info) continue;
        if (info->connection == RR_Connected && output == info->name && info->crtc != None) {
            XRRCrtcInfo* crtc = XRRGetCrtcInfo(display, resources, info->crtc);
            if (crtc) {
                result = {static_cast<int>(crtc->x), static_cast<int>(crtc->y),
                          static_cast<int>(crtc->width), static_cast<int>(crtc->height)};
                found = true;
                XRRFreeCrtcInfo(crtc);
            }
        }
        XRRFreeOutputInfo(info);
        if (found) break;
    }
    XRRFreeScreenResources(resources);
    return found;
}

std::string hardware_decoder(const char* codec) {
    const char* hevc[] = {"vah265dec", "nvh265dec", "v4l2slh265dec", "vaapih265dec"};
    const char* h264[] = {"vah264dec", "nvh264dec", "v4l2h264dec", "vaapih264dec"};
    const char** names = std::strcmp(codec, "hevc") == 0 ? hevc : h264;
    const size_t count = 4;
    for (size_t i = 0; i < count; ++i) {
        const char* name = names[i];
        GstElementFactory* factory = gst_element_factory_find(name);
        if (factory) { gst_object_unref(factory); return name; }
    }
    return {};
}

guint64 rendered_frames(GstElement* sink) {
    GstStructure* stats = nullptr;
    g_object_get(sink, "stats", &stats, nullptr);
    guint64 rendered = 0;
    if (stats) {
        gst_structure_get_uint64(stats, "rendered", &rendered);
        gst_structure_free(stats);
    }
    return rendered;
}

void finish_gl_commands(GstGLContext* context, gpointer done) {
    auto finish = reinterpret_cast<void (*)()>(gst_gl_context_get_proc_address(context, "glFinish"));
    if (finish) {
        finish();
        *static_cast<bool*>(done) = true;
    }
}

void wait_display_frame(GstGLContext* context, gpointer waited) {
    using WaitForVideoSync = int (*)(int, int, unsigned int*);
    auto wait = reinterpret_cast<WaitForVideoSync>(
        gst_gl_context_get_proc_address(context, "glXWaitVideoSyncSGI"));
    if (!wait) return;
    unsigned int count = 0;
    *static_cast<bool*>(waited) = wait(1, 0, &count) == 0;
}

bool wait_for_display_frame(Viewer* viewer) {
    if (!viewer->gl_context) g_object_get(viewer->sink, "context", &viewer->gl_context, nullptr);
    if (!viewer->gl_context) return false;
    bool waited = false;
    gst_gl_context_thread_add(viewer->gl_context, wait_display_frame, &waited);
    return waited;
}

GstPadProbeReturn decoded_probe(GstPad*, GstPadProbeInfo* info, gpointer opaque) {
    auto* viewer = static_cast<Viewer*>(opaque);
    if ((GST_PAD_PROBE_INFO_TYPE(info) & GST_PAD_PROBE_TYPE_BUFFER) != 0) {
        GstBuffer* buffer = GST_PAD_PROBE_INFO_BUFFER(info);
        if (buffer && GST_CLOCK_TIME_IS_VALID(GST_BUFFER_PTS(buffer))) {
            const GstClockTime pts = GST_BUFFER_PTS(buffer);
            viewer->latest_decoded_pts.store(pts, std::memory_order_release);
            if (pts == viewer->keyframe_pts.load(std::memory_order_acquire))
                viewer->decoded_keyframe.store(true, std::memory_order_release);
        }
    }
    return GST_PAD_PROBE_OK;
}

GstPadProbeReturn sink_probe(GstPad*, GstPadProbeInfo* info, gpointer opaque) {
    auto* viewer = static_cast<Viewer*>(opaque);
    if ((GST_PAD_PROBE_INFO_TYPE(info) & GST_PAD_PROBE_TYPE_BUFFER) != 0) {
        GstBuffer* buffer = GST_PAD_PROBE_INFO_BUFFER(info);
        if (buffer && GST_CLOCK_TIME_IS_VALID(GST_BUFFER_PTS(buffer)))
            viewer->latest_present_pts.store(GST_BUFFER_PTS(buffer), std::memory_order_release);
    }
    return GST_PAD_PROBE_OK;
}

void set_rect(Viewer* viewer, const Rect& rect) {
    XMoveResizeWindow(viewer->display, viewer->window, rect.x, rect.y,
                      static_cast<unsigned>(rect.width), static_cast<unsigned>(rect.height));
    XRaiseWindow(viewer->display, viewer->window);
    XFlush(viewer->display);
}

void animate(Viewer* viewer, Rect from, Rect to, double seconds) {
    viewer->transition_done.store(false, std::memory_order_release);
    viewer->animation = std::thread([viewer, from, to, seconds] {
        using clock = std::chrono::steady_clock;
        const auto started = clock::now();
        for (;;) {
            if (!wait_for_display_frame(viewer)) return;
            const auto now = clock::now();
            const double t = std::clamp(std::chrono::duration<double>(now - started).count() / seconds, 0.0, 1.0);
            const double e = 1.0 - std::pow(1.0 - t, 4.0);
            Rect r{static_cast<int>(std::lround(from.x + (to.x - from.x) * e)),
                   static_cast<int>(std::lround(from.y + (to.y - from.y) * e)),
                   std::max(1, static_cast<int>(std::lround(from.width + (to.width - from.width) * e))),
                   std::max(1, static_cast<int>(std::lround(from.height + (to.height - from.height) * e)))};
            {
                std::lock_guard<std::mutex> guard(viewer->lock);
                if (viewer->closing.load(std::memory_order_acquire)) return;
                set_rect(viewer, r);
            }
            if (t >= 1.0) break;
        }
        viewer->transition_done.store(true, std::memory_order_release);
    });
}

void release_native(Viewer* viewer) {
    if (viewer->animation.joinable()) {
        viewer->closing.store(true, std::memory_order_release);
        viewer->animation.join();
    }
    if (viewer->wayland) {
        if (viewer->pipeline) gst_element_set_state(viewer->pipeline, GST_STATE_NULL);
        if (viewer->pipeline) gst_object_unref(viewer->pipeline);
        if (viewer->source) gst_object_unref(viewer->source);
        if (viewer->appsink) gst_object_unref(viewer->appsink);
        if (viewer->wayland_window) {
            viewer->wayland_window->hide();
            delete viewer->wayland_window;
        }
        viewer->pipeline = viewer->source = viewer->appsink = nullptr;
        viewer->wayland_window = nullptr;
        return;
    }
    if (viewer->pipeline) gst_element_set_state(viewer->pipeline, GST_STATE_NULL);
    if (viewer->pipeline) gst_object_unref(viewer->pipeline);
    if (viewer->source) gst_object_unref(viewer->source);
    if (viewer->sink) gst_object_unref(viewer->sink);
    if (viewer->gl_context) gst_object_unref(viewer->gl_context);
    if (viewer->decoder_output) gst_object_unref(viewer->decoder_output);
    if (viewer->display && viewer->window) XDestroyWindow(viewer->display, viewer->window);
    if (viewer->display) XCloseDisplay(viewer->display);
    viewer->pipeline = viewer->source = viewer->sink = nullptr;
    viewer->gl_context = nullptr;
    viewer->decoder_output = nullptr;
    viewer->window = 0;
    viewer->display = nullptr;
}
}

BH_EXPORT void* BHVCreate(const char* output, uint32_t width, uint32_t height, uint32_t scale,
                          uint32_t x, uint32_t y, uint32_t visible_width, uint32_t visible_height,
                          uint32_t cadence, const char* codec, const char* edge) {
        if (!output || !*output || !codec || (std::strcmp(codec, "hevc") && std::strcmp(codec, "h264")) || !edge
        || width == 0 || height == 0 || scale < 1 || scale > 2
        || (cadence != 30 && cadence != 60)
        || visible_width == 0 || visible_height == 0 || x + visible_width > width || y + visible_height > height
        || visible_width % scale != 0 || visible_height % scale != 0
        || (std::strcmp(codec, "h264") == 0 && cadence != 30)) return nullptr;
    if (std::strcmp(edge, "left") && std::strcmp(edge, "right") &&
        std::strcmp(edge, "top") && std::strcmp(edge, "bottom")) return nullptr;
    auto* viewer = new Viewer();
    viewer->output = output;
    viewer->edge = edge;
    viewer->codec = codec;
    viewer->expected_width = width;
    viewer->expected_height = height;
    viewer->cadence = cadence;
    viewer->wayland = is_wayland_session();
    return viewer;
}

BH_EXPORT bool BHVPrepare(void* handle) {
    auto* viewer = static_cast<Viewer*>(handle);
    if (!viewer || viewer->pipeline) return false;
    if (!gst_is_initialized()) gst_init(nullptr, nullptr);
    if (viewer->wayland) return prepare_wayland(viewer);
    XInitThreads();
    const std::string decoder = hardware_decoder(viewer->codec.c_str());
    if (decoder.empty()) return false;
    viewer->decoder_name = decoder;
    viewer->hardware_decode = true;
    viewer->display = XOpenDisplay(nullptr);
    if (!viewer->display || !output_rect(viewer->display, viewer->output, viewer->full)
            || viewer->full.width != static_cast<int>(viewer->expected_width)
            || viewer->full.height != static_cast<int>(viewer->expected_height)) return false;
    viewer->seam = viewer->full;
    if (viewer->edge == "left") { viewer->seam.width = 1; }
    else if (viewer->edge == "right") { viewer->seam.x += viewer->full.width - 1; viewer->seam.width = 1; }
    else if (viewer->edge == "top") { viewer->seam.height = 1; }
    else { viewer->seam.y += viewer->full.height - 1; viewer->seam.height = 1; }
    XSetWindowAttributes attrs{};
    attrs.override_redirect = True;
    attrs.background_pixel = BlackPixel(viewer->display, DefaultScreen(viewer->display));
    viewer->window = XCreateWindow(viewer->display, DefaultRootWindow(viewer->display),
        viewer->seam.x, viewer->seam.y, viewer->seam.width, viewer->seam.height, 0,
        CopyFromParent, InputOutput, CopyFromParent, CWBackPixel | CWOverrideRedirect, &attrs);
    if (!viewer->window) return false;
    XMapRaised(viewer->display, viewer->window);
    XFlush(viewer->display);

    const std::string parser = viewer->codec == "hevc" ? "h265parse" : "h264parse";
    const std::string pipeline = "appsrc name=source ! " + parser + " ! " + decoder +
        " name=decoder ! glupload ! glcolorconvert ! glimagesink name=video sync=false qos=false";
    GError* error = nullptr;
    viewer->pipeline = gst_parse_launch(pipeline.c_str(), &error);
    if (error) { g_error_free(error); return false; }
    viewer->source = gst_bin_get_by_name(GST_BIN(viewer->pipeline), "source");
    viewer->sink = gst_bin_get_by_name(GST_BIN(viewer->pipeline), "video");
    if (!viewer->source || !viewer->sink || !GST_IS_VIDEO_OVERLAY(viewer->sink)) return false;
    GstCaps* caps = gst_caps_new_simple(viewer->codec == "hevc" ? "video/x-h265" : "video/x-h264",
                                        "stream-format", G_TYPE_STRING, "byte-stream",
                                        "alignment", G_TYPE_STRING, "au", nullptr);
    g_object_set(viewer->source, "is-live", TRUE, "format", GST_FORMAT_TIME,
                 "block", FALSE, "do-timestamp", FALSE, "max-bytes", static_cast<guint64>(8 * 1024 * 1024),
                 "caps", caps, nullptr);
    gst_caps_unref(caps);
    gst_video_overlay_set_window_handle(GST_VIDEO_OVERLAY(viewer->sink), viewer->window);
    GstElement* decoder_element = gst_bin_get_by_name(GST_BIN(viewer->pipeline), "decoder");
    GstPad* decoder_src = decoder_element ? gst_element_get_static_pad(decoder_element, "src") : nullptr;
    if (decoder_src) {
        gst_pad_add_probe(decoder_src, GST_PAD_PROBE_TYPE_BUFFER, decoded_probe, viewer, nullptr);
        gst_object_unref(decoder_src);
    }
    if (decoder_element) gst_object_unref(decoder_element);
    GstPad* sink_pad = gst_element_get_static_pad(viewer->sink, "sink");
    if (sink_pad) {
        gst_pad_add_probe(sink_pad, GST_PAD_PROBE_TYPE_BUFFER, sink_probe, viewer, nullptr);
        gst_object_unref(sink_pad);
    }
    GstStateChangeReturn state = gst_element_set_state(viewer->pipeline, GST_STATE_PLAYING);
    if (state == GST_STATE_CHANGE_FAILURE) return false;
    for (int attempt = 0; attempt < 20 && !viewer->gl_context; ++attempt) {
        g_object_get(viewer->sink, "context", &viewer->gl_context, nullptr);
        if (!viewer->gl_context) std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    if (!viewer->gl_context) return false;
    bool paced = false;
    gst_gl_context_thread_add(viewer->gl_context, wait_display_frame, &paced);
    return paced;
}

BH_EXPORT uint32_t BHVSubmit(void* handle, const void* data, size_t size, bool keyframe,
                             uint64_t timestamp, uint64_t serial) {
    auto* viewer = static_cast<Viewer*>(handle);
    if (!viewer) return 0;
    std::lock_guard<std::mutex> guard(viewer->lock);
    if (!viewer->source || !data || size == 0 || size > 4 * 1024 * 1024 || serial <= viewer->next_serial)
        return 0;
    viewer->next_serial = serial;
    if (keyframe) {
        viewer->keyframe_pts.store(timestamp, std::memory_order_release);
        viewer->decoded_keyframe.store(false, std::memory_order_release);
        viewer->gpu_ready.store(false, std::memory_order_release);
        viewer->wayland_decoded_keyframe.store(false, std::memory_order_release);
        viewer->wayland_gpu_ready.store(false, std::memory_order_release);
        {
            std::lock_guard<std::mutex> frame_guard(viewer->frame_lock);
            viewer->presented_pts = GST_CLOCK_TIME_NONE;
            viewer->drawn_pts = GST_CLOCK_TIME_NONE;
        }
    viewer->keyframe_rendered = viewer->sink ? rendered_frames(viewer->sink) : 0;
    }
    GstBuffer* buffer = gst_buffer_new_allocate(nullptr, size, nullptr);
    if (!buffer) return 0;
    gst_buffer_fill(buffer, 0, data, size);
    GST_BUFFER_PTS(buffer) = timestamp;
    GST_BUFFER_DTS(buffer) = timestamp;
    GST_BUFFER_OFFSET(buffer) = serial;
    if (!keyframe) GST_BUFFER_FLAG_SET(buffer, GST_BUFFER_FLAG_DELTA_UNIT);
    GstFlowReturn flow = gst_app_src_push_buffer(GST_APP_SRC(viewer->source), buffer);
    return flow == GST_FLOW_OK ? 1 : 0;
}

BH_EXPORT uint32_t BHVPoll(void* handle) {
    auto* viewer = static_cast<Viewer*>(handle);
    if (!viewer) return 0;
    std::lock_guard<std::mutex> guard(viewer->lock);
    if (viewer->wayland) {
        const GstClockTime keyframe = viewer->keyframe_pts.load(std::memory_order_acquire);
        if (keyframe == 0 || !viewer->wayland_decoded_keyframe.load(std::memory_order_acquire)
                || !viewer->gpu_ready.load(std::memory_order_acquire)) return 0;
        std::lock_guard<std::mutex> frame_guard(viewer->frame_lock);
        return GST_CLOCK_TIME_IS_VALID(viewer->presented_pts) && viewer->presented_pts >= keyframe ? 6 : 0;
    }
    const GstClockTime keyframe = viewer->keyframe_pts.load(std::memory_order_acquire);
    if (!viewer->sink || keyframe == 0 || !viewer->decoded_keyframe.load(std::memory_order_acquire)
        || viewer->latest_decoded_pts.load(std::memory_order_acquire) < keyframe
        || viewer->latest_present_pts.load(std::memory_order_acquire) < keyframe)
        return 0;
    if (rendered_frames(viewer->sink) <= viewer->keyframe_rendered) return 0;
    if (!viewer->gpu_ready.load(std::memory_order_acquire)) {
        if (!viewer->gl_context) g_object_get(viewer->sink, "context", &viewer->gl_context, nullptr);
        if (!viewer->gl_context) return 0;
        bool complete = false;
        gst_gl_context_thread_add(viewer->gl_context, finish_gl_commands, &complete);
        if (!complete) return 0;
        viewer->gpu_ready.store(true, std::memory_order_release);
    }
    return 6;
}

BH_EXPORT bool BHVOpen(void* handle) {
    auto* viewer = static_cast<Viewer*>(handle);
    if (!viewer) return false;
    if (viewer->wayland) {
        if (!viewer->wayland_window || BHVPoll(viewer) != 6) return false;
        viewer->wayland_window->begin_transition(viewer->seam, viewer->full, 0.24, true);
        return true;
    }
    if (!viewer->window || !viewer->sink || BHVPoll(viewer) != 6) return false;
    viewer->closing.store(true, std::memory_order_release);
    if (viewer->animation.joinable()) viewer->animation.join();
    viewer->closing.store(false, std::memory_order_release);
    animate(viewer, viewer->seam, viewer->full, 0.24);
    return true;
}

BH_EXPORT void BHVClose(void* handle, bool immediate) {
    auto* viewer = static_cast<Viewer*>(handle);
    if (!viewer) return;
    if (viewer->wayland) {
        if (immediate || !viewer->wayland_window) {
            viewer->animation_active = false;
            viewer->wayland_transition_done.store(true, std::memory_order_release);
            if (viewer->wayland_window) viewer->wayland_window->hide();
            return;
        }
        viewer->wayland_window->begin_transition(viewer->full, viewer->seam, 0.18, false);
        return;
    }
    viewer->closing.store(true, std::memory_order_release);
    if (viewer->animation.joinable()) viewer->animation.join();
    viewer->closing.store(false, std::memory_order_release);
    if (immediate || !viewer->window) {
        viewer->transition_done.store(true, std::memory_order_release);
        return;
    }
    animate(viewer, viewer->full, viewer->seam, 0.18);
}

BH_EXPORT bool BHVTransitionComplete(void* handle) {
    auto* viewer = static_cast<Viewer*>(handle);
    return viewer && (viewer->wayland
        ? viewer->wayland_transition_done.load(std::memory_order_acquire)
        : viewer->transition_done.load(std::memory_order_acquire));
}

BH_EXPORT uint64_t BHVPresentationCount(void* handle) {
    auto* viewer = static_cast<Viewer*>(handle);
    return viewer && viewer->wayland
        ? viewer->wayland_presented_frames.load(std::memory_order_relaxed) : 0;
}

BH_EXPORT const char* BHVDecoderName(void* handle) {
    auto* viewer = static_cast<Viewer*>(handle);
    return viewer ? viewer->decoder_name.c_str() : "";
}

BH_EXPORT const char* BHVPrepareError(void* handle) {
    auto* viewer = static_cast<Viewer*>(handle);
    return viewer ? viewer->prepare_error.c_str() : "invalid viewer";
}

BH_EXPORT bool BHVHardwareDecodeActive(void* handle) {
    auto* viewer = static_cast<Viewer*>(handle);
    return viewer && viewer->hardware_decode;
}

BH_EXPORT void BHVDestroy(void* handle) {
    auto* viewer = static_cast<Viewer*>(handle);
    if (!viewer) return;
    release_native(viewer);
    delete viewer;
}
