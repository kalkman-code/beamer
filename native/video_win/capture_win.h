#pragma once
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <d3d11.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Graphics.Capture.h>
#include <winrt/Windows.Graphics.DirectX.Direct3D11.h>
#include <array>
#include <chrono>
#include <functional>
#include <mutex>
#include <memory>
#include <atomic>
#include <thread>
#include <string>
#include "capture_policy.h"

namespace beamer::video_win {
inline constexpr bool production_capture_enabled = false;
DesktopObservation observe_desktop() noexcept;
enum class ColourMode { Unknown, Sdr, HdrReinhard };

struct SurfaceTicket {
    uint64_t serial{}, generation{};
    uint32_t width{}, height{};
    int64_t capture_100ns{};
};

// No COM surface escapes the native lease store. The codec borrows synchronously.
class SurfaceStore {
public:
    explicit SurfaceStore(winrt::com_ptr<ID3D11Device> device);
    SurfaceTicket convert(ID3D11Texture2D* source, uint32_t width, uint32_t height,
                          uint64_t generation, int64_t capture_100ns, ColourMode colour,
                          uint32_t bound_width = 1920, uint32_t bound_height = 1080);
    bool borrow(SurfaceTicket ticket, std::function<void(ID3D11Texture2D*)> const& codec);
    void clear() noexcept;
    void expire() noexcept;
    ~SurfaceStore();
private:
    struct Slot {
        winrt::com_ptr<ID3D11Texture2D> texture;
        winrt::com_ptr<ID3D11RenderTargetView> view;
        SurfaceTicket ticket;
        std::chrono::steady_clock::time_point deadline;
    };
    void erase(Slot&) noexcept;
    void expire_locked() noexcept;
    std::mutex mutex_;
    std::jthread reaper_;
    winrt::com_ptr<ID3D11Device> device_;
    winrt::com_ptr<ID3D11DeviceContext> context_;
    winrt::com_ptr<ID3D11VertexShader> vertex_;
    winrt::com_ptr<ID3D11PixelShader> pixel_;
    std::array<Slot, 3> slots_;
    uint64_t next_serial_{1};
};

// Owned and called by one native media worker; Stop and borrow serialise on mutex_.
class CaptureAdapter {
public:
    CaptureAdapter();
    ~CaptureAdapter();
    winrt::Windows::Foundation::IAsyncOperation<winrt::Windows::Graphics::Capture::GraphicsCaptureItem>
        pick(HWND local_owner);
    void start(winrt::Windows::Graphics::Capture::GraphicsCaptureItem const& locally_picked,
               std::string const& display_id, std::string const& native_session_id,
               ColourMode colour = ColourMode::Unknown,
               uint32_t bound_width = 640, uint32_t bound_height = 360);
    SurfaceTicket poll();
    bool borrow(SurfaceTicket, std::function<void(ID3D11Texture2D*)> const& codec);
    void stop() noexcept;
    void invalidate(UINT message, WPARAM detail) noexcept;
private:
    void stop_locked() noexcept;
    bool refresh_locked() noexcept;
    std::mutex mutex_;
    CaptureFence fence_;
    std::string display_id_, native_id_;
    winrt::com_ptr<ID3D11Device> device_;
    winrt::Windows::Graphics::DirectX::Direct3D11::IDirect3DDevice runtime_device_{nullptr};
    winrt::Windows::Graphics::Capture::GraphicsCaptureItem item_{nullptr};
    winrt::Windows::Graphics::Capture::Direct3D11CaptureFramePool pool_{nullptr};
    winrt::Windows::Graphics::Capture::GraphicsCaptureSession session_{nullptr};
    std::unique_ptr<SurfaceStore> surfaces_;
    uint32_t width_{}, height_{};
    uint32_t bound_width_{640}, bound_height_{360};
    ColourMode colour_{ColourMode::Unknown};
    std::shared_ptr<std::atomic_bool> closed_;
    winrt::event_token closed_token_{};
};

winrt::com_ptr<ID3D11Device> create_device();
winrt::Windows::Graphics::DirectX::Direct3D11::IDirect3DDevice runtime_device(ID3D11Device*);
}
