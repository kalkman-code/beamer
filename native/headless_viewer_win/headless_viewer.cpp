#define NOMINMAX
#include <windows.h>
#include <dwmapi.h>
#include <gst/app/gstappsrc.h>
#include <gst/gst.h>
#include <gst/d3d11/gstd3d11device.h>
#include <gst/video/videooverlay.h>
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <cstdint>
#include <cstring>
#include <mutex>
#include <string>
#include <thread>
#include <utility>

#define BH_EXPORT extern "C" __declspec(dllexport)

namespace {
struct Rect { int x, y, width, height; };
struct Viewer {
    HWND window{};
    GstElement* pipeline{};
    GstElement* source{};
    GstElement* sink{};
    std::string output, edge, codec;
    uint32_t expected_width{}, expected_height{};
    Rect full{}, seam{};
    guint64 next_serial{};
    std::atomic<GstClockTime> keyframe_pts{0};
    std::atomic<GstClockTime> latest_decoded_pts{0};
    std::atomic<GstClockTime> latest_present_pts{0};
    std::atomic<bool> decoded_keyframe{false}, gpu_ready{false};
    std::atomic<bool> transition_done{false}, closing{false};
    std::atomic<uint32_t> transition_frames{0};
    std::atomic<uint64_t> transition_elapsed_ns{0};
    std::thread animation;
    std::thread owner;
    std::mutex lock;
    std::condition_variable frame_applied;
    std::condition_variable owner_ready;
    uint64_t request_id{}, applied_id{};
    bool animation_failed{};
    bool owner_started{}, owner_window_created{};
    DWORD owner_thread_id{};
};

constexpr UINT kApplyRegionMessage = WM_APP + 37;
constexpr UINT kSetRegionMessage = WM_APP + 38;
constexpr UINT kShowWindowMessage = WM_APP + 39;
constexpr UINT kStopOwnerMessage = WM_APP + 40;

BOOL CALLBACK monitor_rect(HMONITOR monitor, HDC, LPRECT bounds, LPARAM data) {
    auto* pair = reinterpret_cast<std::pair<std::string, Rect*>*>(data);
    MONITORINFOEXA info{};
    info.cbSize = sizeof(info);
    if (GetMonitorInfoA(monitor, &info) && pair->first == info.szDevice) {
        *pair->second = {bounds->left, bounds->top, bounds->right - bounds->left,
                         bounds->bottom - bounds->top};
        return FALSE;
    }
    return TRUE;
}

std::string hardware_decoder(const char* codec) {
    const bool hevc = std::strcmp(codec, "hevc") == 0;
    const char* d3d = hevc ? "d3d11h265dec" : "d3d11h264dec";
    const char* nv = hevc ? "nvh265dec" : "nvh264dec";
    GstElementFactory* factory = gst_element_factory_find(d3d);
    if (factory) { gst_object_unref(factory); return d3d; }
    factory = gst_element_factory_find(nv);
    if (factory) { gst_object_unref(factory); return nv; }
    return {};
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

void present_callback(GstElement*, GstObject* object, gpointer, gpointer opaque) {
    auto* viewer = static_cast<Viewer*>(opaque);
    if (!GST_IS_D3D11_DEVICE(object)) return;
    const GstClockTime keyframe = viewer->keyframe_pts.load(std::memory_order_acquire);
    if (keyframe == 0 || !viewer->decoded_keyframe.load(std::memory_order_acquire)
            || viewer->latest_present_pts.load(std::memory_order_acquire) < keyframe
            || viewer->gpu_ready.load(std::memory_order_acquire)) return;
    GstD3D11Fence* fence = gst_d3d11_device_create_fence(GST_D3D11_DEVICE(object));
    if (!fence) return;
    const gboolean signalled = gst_d3d11_fence_signal(fence);
    const gboolean complete = signalled && gst_d3d11_fence_wait(fence);
    gst_d3d11_fence_unref(fence);
    if (complete) viewer->gpu_ready.store(true, std::memory_order_release);
}

bool set_region(Viewer* viewer, double progress);

LRESULT CALLBACK overlay_proc(HWND hwnd, UINT message, WPARAM wparam, LPARAM lparam) {
    auto* viewer = reinterpret_cast<Viewer*>(GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (message == WM_NCCREATE) {
        auto* create = reinterpret_cast<CREATESTRUCTW*>(lparam);
        viewer = static_cast<Viewer*>(create->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(viewer));
    }
    if (message == kApplyRegionMessage && viewer) {
        const auto request = static_cast<uint64_t>(wparam);
        const auto progress = static_cast<double>(lparam) / 1'000'000.0;
        bool current{};
        {
            std::lock_guard guard(viewer->lock);
            current = request == viewer->request_id;
        }
        const bool applied = current && !viewer->closing.load(std::memory_order_acquire)
            && set_region(viewer, progress);
        if (current && !applied && !viewer->closing.load(std::memory_order_acquire)) {
            ShowWindow(hwnd, SW_HIDE);
            viewer->transition_done.store(true, std::memory_order_release);
        }
        {
            std::lock_guard guard(viewer->lock);
            if (request == viewer->request_id) {
                viewer->animation_failed = !applied;
                viewer->applied_id = request;
            }
        }
        viewer->frame_applied.notify_all();
        return 0;
    }
    if (message == kSetRegionMessage && viewer)
        return set_region(viewer, static_cast<double>(wparam) / 1'000'000.0) ? 1 : 0;
    if (message == kShowWindowMessage && viewer) {
        const BOOL positioned = SetWindowPos(hwnd, HWND_TOPMOST, viewer->full.x, viewer->full.y,
            viewer->full.width, viewer->full.height, SWP_NOACTIVATE | SWP_SHOWWINDOW);
        ShowWindow(hwnd, SW_SHOWNOACTIVATE);
        return positioned ? 1 : 0;
    }
    if (message == kStopOwnerMessage) {
        DestroyWindow(hwnd);
        PostQuitMessage(0);
        return 0;
    }
    if (message == WM_NCHITTEST) return HTTRANSPARENT;
    if (message == WM_MOUSEACTIVATE) return MA_NOACTIVATE;
    return DefWindowProcW(hwnd, message, wparam, lparam);
}

bool create_window(Viewer* viewer) {
    viewer->owner = std::thread([viewer] {
        viewer->owner_thread_id = GetCurrentThreadId();
        MSG initial{};
        PeekMessageW(&initial, nullptr, WM_USER, WM_USER, PM_NOREMOVE);
        static std::once_flag once;
        std::call_once(once, [] {
            WNDCLASSEXW cls{};
            cls.cbSize = sizeof(cls);
            cls.lpfnWndProc = overlay_proc;
            cls.hInstance = GetModuleHandleW(nullptr);
            cls.lpszClassName = L"BeamerHeadlessViewer";
            cls.hbrBackground = static_cast<HBRUSH>(GetStockObject(BLACK_BRUSH));
            RegisterClassExW(&cls);
        });
        viewer->window = CreateWindowExW(WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE |
            WS_EX_TRANSPARENT, L"BeamerHeadlessViewer", L"Beamer Headless Viewer", WS_POPUP,
            viewer->full.x, viewer->full.y, viewer->full.width, viewer->full.height,
            nullptr, nullptr, GetModuleHandleW(nullptr), viewer);
        {
            std::lock_guard guard(viewer->lock);
            viewer->owner_window_created = viewer->window != nullptr;
            viewer->owner_started = true;
        }
        viewer->owner_ready.notify_all();
        if (!viewer->window) return;
        MSG message{};
        while (GetMessageW(&message, nullptr, 0, 0) > 0) {
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
    });
    std::unique_lock guard(viewer->lock);
    viewer->owner_ready.wait(guard, [viewer] { return viewer->owner_started; });
    return viewer->owner_window_created;
}

bool set_region(Viewer* viewer, double progress) {
    const bool vertical = viewer->edge == "left" || viewer->edge == "right";
    const int width = vertical ? std::max(1, static_cast<int>(std::lround(viewer->full.width * progress)))
                               : viewer->full.width;
    const int height = vertical ? viewer->full.height
        : std::max(1, static_cast<int>(std::lround(viewer->full.height * progress)));
    int left = 0, top = 0, right = viewer->full.width, bottom = viewer->full.height;
    if (viewer->edge == "left") right = width;
    else if (viewer->edge == "right") left = viewer->full.width - width;
    else if (viewer->edge == "top") bottom = height;
    else top = viewer->full.height - height;
    HRGN region = CreateRectRgn(left, top, right, bottom);
    if (!region) return false;
    if (SetWindowRgn(viewer->window, region, TRUE) == 0) {
        DeleteObject(region);
        return false;
    }
    return true;
}

void animate(Viewer* viewer, double from, double to, double seconds) {
    viewer->transition_done.store(false, std::memory_order_release);
    viewer->transition_frames.store(0, std::memory_order_release);
    viewer->transition_elapsed_ns.store(0, std::memory_order_release);
    viewer->animation_failed = false;
    viewer->animation = std::thread([viewer, from, to, seconds] {
        using clock = std::chrono::steady_clock;
        const auto started = clock::now();
        for (;;) {
            const auto now = clock::now();
            const double t = std::clamp(std::chrono::duration<double>(now - started).count() / seconds, 0.0, 1.0);
            const double e = 1.0 - std::pow(1.0 - t, 4.0);
            const double progress = from + (to - from) * e;
            if (viewer->closing.load(std::memory_order_acquire)) return;
            uint64_t request{};
            {
                std::lock_guard guard(viewer->lock);
                if (viewer->closing.load(std::memory_order_acquire)) return;
                request = ++viewer->request_id;
            }
            const auto encoded = static_cast<LPARAM>(std::lround(progress * 1'000'000.0));
            if (!PostMessageW(viewer->window, kApplyRegionMessage, static_cast<WPARAM>(request), encoded)) {
                viewer->transition_done.store(true, std::memory_order_release);
                return;
            }
            {
                std::unique_lock guard(viewer->lock);
                viewer->frame_applied.wait(guard, [viewer, request] {
                    return viewer->applied_id >= request
                        || viewer->closing.load(std::memory_order_acquire);
                });
                if (viewer->closing.load(std::memory_order_acquire)) return;
                if (viewer->animation_failed) return;
            }
            if (FAILED(DwmFlush())) return;
            viewer->transition_frames.fetch_add(1, std::memory_order_release);
            if (t >= 1.0) break;
        }
        viewer->transition_elapsed_ns.store(
            static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(
                clock::now() - started).count()), std::memory_order_release);
        viewer->transition_done.store(true, std::memory_order_release);
    });
}

void cancel_animation(Viewer* viewer) {
    {
        std::lock_guard guard(viewer->lock);
        viewer->closing.store(true, std::memory_order_release);
        ++viewer->request_id;
    }
    viewer->frame_applied.notify_all();
    if (viewer->animation.joinable()) viewer->animation.join();
    viewer->closing.store(false, std::memory_order_release);
}

void release_native(Viewer* viewer) {
    cancel_animation(viewer);
    if (viewer->pipeline) gst_element_set_state(viewer->pipeline, GST_STATE_NULL);
    if (viewer->pipeline) gst_object_unref(viewer->pipeline);
    if (viewer->source) gst_object_unref(viewer->source);
    if (viewer->sink) gst_object_unref(viewer->sink);
    if (viewer->window) PostMessageW(viewer->window, kStopOwnerMessage, 0, 0);
    else if (viewer->owner_thread_id) PostThreadMessageW(viewer->owner_thread_id, WM_QUIT, 0, 0);
    if (viewer->owner.joinable()) viewer->owner.join();
    viewer->window = nullptr;
    viewer->pipeline = viewer->source = viewer->sink = nullptr;
}
}

BH_EXPORT void* BHVCreate(const char* output, uint32_t width, uint32_t height, uint32_t scale,
                          uint32_t x, uint32_t y, uint32_t visible_width, uint32_t visible_height,
                          uint32_t cadence, const char* codec, const char* edge) {
    if (!output || !*output || !codec || (std::strcmp(codec, "hevc") && std::strcmp(codec, "h264")) || !edge
        || width == 0 || height == 0 || scale < 1 || scale > 2 || (cadence != 30 && cadence != 60)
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
    return viewer;
}

BH_EXPORT bool BHVPrepare(void* handle) {
    auto* viewer = static_cast<Viewer*>(handle);
    if (!viewer || viewer->pipeline || viewer->owner.joinable()) return false;
    if (!gst_is_initialized()) gst_init(nullptr, nullptr);
    if (hardware_decoder(viewer->codec.c_str()).empty()) return false;
    std::pair<std::string, Rect*> target{viewer->output, &viewer->full};
    EnumDisplayMonitors(nullptr, nullptr, monitor_rect, reinterpret_cast<LPARAM>(&target));
    if (viewer->full.width <= 0 || viewer->full.height <= 0
            ) return false;
    const std::wstring device(viewer->output.begin(), viewer->output.end());
    DEVMODEW current_mode{};
    current_mode.dmSize = sizeof(current_mode);
    if (!EnumDisplaySettingsW(device.c_str(), ENUM_CURRENT_SETTINGS, &current_mode)
            || current_mode.dmPelsWidth != viewer->expected_width
            || current_mode.dmPelsHeight != viewer->expected_height) return false;
    viewer->seam = viewer->full;
    if (viewer->edge == "left") viewer->seam.width = 1;
    else if (viewer->edge == "right") { viewer->seam.x += viewer->full.width - 1; viewer->seam.width = 1; }
    else if (viewer->edge == "top") viewer->seam.height = 1;
    else { viewer->seam.y += viewer->full.height - 1; viewer->seam.height = 1; }
    if (!create_window(viewer)) return false;
    const double seam = 1.0 / (viewer->edge == "left" || viewer->edge == "right"
        ? viewer->full.width : viewer->full.height);
    if (!SendMessageW(viewer->window, kSetRegionMessage,
                      static_cast<WPARAM>(std::lround(seam * 1'000'000.0)), 0)) return false;
    const std::string decoder = hardware_decoder(viewer->codec.c_str());
    const std::string parser = viewer->codec == "hevc" ? "h265parse" : "h264parse";
    const std::string pipeline = "appsrc name=source ! " + parser + " ! " + decoder + " name=decoder" +
        " ! d3d11videosink name=video sync=false qos=false";
    GError* error = nullptr;
    viewer->pipeline = gst_parse_launch(pipeline.c_str(), &error);
    if (error) { g_error_free(error); return false; }
    viewer->source = gst_bin_get_by_name(GST_BIN(viewer->pipeline), "source");
    viewer->sink = gst_bin_get_by_name(GST_BIN(viewer->pipeline), "video");
    if (!viewer->source || !viewer->sink || !GST_IS_VIDEO_OVERLAY(viewer->sink)) return false;
    if (g_signal_lookup("present", G_OBJECT_TYPE(viewer->sink)) != 0) {
        g_object_set(viewer->sink, "emit-present", TRUE, nullptr);
        g_signal_connect(viewer->sink, "present", G_CALLBACK(present_callback), viewer);
    } else {
        return false;
    }
    GstCaps* caps = gst_caps_new_simple(viewer->codec == "hevc" ? "video/x-h265" : "video/x-h264",
                                        "stream-format", G_TYPE_STRING, "byte-stream",
                                        "alignment", G_TYPE_STRING, "au", nullptr);
    g_object_set(viewer->source, "is-live", TRUE, "format", GST_FORMAT_TIME,
                 "block", FALSE, "do-timestamp", FALSE, "max-bytes", static_cast<guint64>(8 * 1024 * 1024),
                 "caps", caps, nullptr);
    gst_caps_unref(caps);
    gst_video_overlay_set_window_handle(GST_VIDEO_OVERLAY(viewer->sink),
                                        reinterpret_cast<guintptr>(viewer->window));
    GstElement* decoder_element = gst_bin_get_by_name(GST_BIN(viewer->pipeline), "decoder");
    GstPad* pad = decoder_element ? gst_element_get_static_pad(decoder_element, "src") : nullptr;
    if (pad) { gst_pad_add_probe(pad, GST_PAD_PROBE_TYPE_BUFFER, decoded_probe, viewer, nullptr); gst_object_unref(pad); }
    if (decoder_element) gst_object_unref(decoder_element);
    GstPad* sink_pad = gst_element_get_static_pad(viewer->sink, "sink");
    if (sink_pad) {
        gst_pad_add_probe(sink_pad, GST_PAD_PROBE_TYPE_BUFFER, sink_probe, viewer, nullptr);
        gst_object_unref(sink_pad);
    }
    return gst_element_set_state(viewer->pipeline, GST_STATE_PLAYING) != GST_STATE_CHANGE_FAILURE;
}

BH_EXPORT uint32_t BHVSubmit(void* handle, const void* data, size_t size, bool keyframe,
                             uint64_t timestamp, uint64_t serial) {
    auto* viewer = static_cast<Viewer*>(handle);
    if (!viewer || !viewer->source || !data || size == 0 || size > 4 * 1024 * 1024 || serial <= viewer->next_serial)
        return 0;
    viewer->next_serial = serial;
    if (keyframe) {
        viewer->keyframe_pts.store(timestamp, std::memory_order_release);
        viewer->decoded_keyframe.store(false, std::memory_order_release);
        viewer->gpu_ready.store(false, std::memory_order_release);
    }
    GstBuffer* buffer = gst_buffer_new_allocate(nullptr, size, nullptr);
    if (!buffer) return 0;
    gst_buffer_fill(buffer, 0, data, size);
    GST_BUFFER_PTS(buffer) = timestamp;
    GST_BUFFER_DTS(buffer) = timestamp;
    GST_BUFFER_OFFSET(buffer) = serial;
    if (!keyframe) GST_BUFFER_FLAG_SET(buffer, GST_BUFFER_FLAG_DELTA_UNIT);
    return gst_app_src_push_buffer(GST_APP_SRC(viewer->source), buffer) == GST_FLOW_OK ? 1 : 0;
}

BH_EXPORT uint32_t BHVPoll(void* handle) {
    auto* viewer = static_cast<Viewer*>(handle);
    if (!viewer) return 0;
    const GstClockTime keyframe = viewer->keyframe_pts.load(std::memory_order_acquire);
    if (keyframe == 0 || !viewer->decoded_keyframe.load(std::memory_order_acquire)
        || viewer->latest_decoded_pts.load(std::memory_order_acquire) < keyframe
        || viewer->latest_present_pts.load(std::memory_order_acquire) < keyframe
        || !viewer->gpu_ready.load(std::memory_order_acquire)) return 0;
    return 6;
}

BH_EXPORT bool BHVOpen(void* handle) {
    auto* viewer = static_cast<Viewer*>(handle);
    if (!viewer || !viewer->window || BHVPoll(viewer) != 6) return false;
    cancel_animation(viewer);
    if (!SendMessageW(viewer->window, kShowWindowMessage, 0, 0)) return false;
    animate(viewer, 1.0 / (viewer->edge == "left" || viewer->edge == "right"
        ? viewer->full.width : viewer->full.height), 1.0, 0.24);
    return true;
}

BH_EXPORT void BHVClose(void* handle, bool immediate) {
    auto* viewer = static_cast<Viewer*>(handle);
    if (!viewer) return;
    cancel_animation(viewer);
    if (immediate || !viewer->window) { viewer->transition_done.store(true, std::memory_order_release); return; }
    animate(viewer, 1.0, 1.0 / (viewer->edge == "left" || viewer->edge == "right"
        ? viewer->full.width : viewer->full.height), 0.18);
}

BH_EXPORT bool BHVTransitionComplete(void* handle) {
    auto* viewer = static_cast<Viewer*>(handle);
    return viewer && viewer->transition_done.load(std::memory_order_acquire);
}

BH_EXPORT bool BHVTransitionStats(void* handle, uint32_t* frames, uint64_t* elapsed_ns) {
    auto* viewer = static_cast<Viewer*>(handle);
    if (!viewer || !frames || !elapsed_ns || !viewer->transition_done.load(std::memory_order_acquire))
        return false;
    *frames = viewer->transition_frames.load(std::memory_order_acquire);
    *elapsed_ns = viewer->transition_elapsed_ns.load(std::memory_order_acquire);
    return true;
}

BH_EXPORT void BHVDestroy(void* handle) {
    auto* viewer = static_cast<Viewer*>(handle);
    if (!viewer) return;
    release_native(viewer);
    delete viewer;
}
