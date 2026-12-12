#include "capture_win.h"
#include <windows.graphics.capture.interop.h>
#include <windows.graphics.directx.direct3d11.interop.h>
#include <shobjidl_core.h>
#include <dwmapi.h>
#include <iostream>
#include <thread>
#include <cmath>
#include <vector>

using namespace winrt;
using namespace winrt::Windows::Graphics::Capture;
using namespace winrt::Windows::Graphics::DirectX;
namespace native = beamer::video_win;

namespace {
int failures{};
void require(bool value, char const* name) {
    std::cout << name << "=" << (value ? "pass" : "FAIL") << "\n";
    if (!value) ++failures;
}
void hr(char const* name, HRESULT value) {
    std::cout << name << "=0x" << std::hex << uint32_t(value) << std::dec << "\n";
}
int gpu_probe() {
    native::CaptureAdapter disabled;
    try { disabled.pick(nullptr); require(false, "production_picker_disabled_before_ui"); }
    catch (hresult_error const& error) { require(error.code() == E_NOTIMPL, "production_picker_disabled_before_ui"); }
    try { disabled.start(nullptr, "synthetic-display", "synthetic-session"); require(false, "production_start_disabled"); }
    catch (hresult_error const& error) { require(error.code() == E_NOTIMPL, "production_start_disabled"); }
    auto device = native::create_device();
    native::SurfaceStore store(device);
    D3D11_TEXTURE2D_DESC desc{};
    desc.Width = 4; desc.Height = 2; desc.MipLevels = 1; desc.ArraySize = 1;
    desc.Format = DXGI_FORMAT_R16G16B16A16_FLOAT; desc.SampleDesc.Count = 1;
    desc.Usage = D3D11_USAGE_DEFAULT;
    // The rightmost column is deliberately outside ContentSize.
    uint16_t data[]{0,0,0,0x3c00, 0x3c00,0x3c00,0x3c00,0x3c00, 0x4400,0x4400,0x4400,0x3c00, 0x7bff,0,0,0x3c00,
                    0,0,0,0x3c00, 0x3c00,0x3c00,0x3c00,0x3c00, 0x4400,0x4400,0x4400,0x3c00, 0x7bff,0,0,0x3c00};
    D3D11_SUBRESOURCE_DATA initial{data, 4 * 8, 0};
    com_ptr<ID3D11Texture2D> source;
    check_hresult(device->CreateTexture2D(&desc, &initial, source.put()));
    auto a = store.convert(source.get(), 3, 2, 7, 123, native::ColourMode::HdrReinhard);
    auto b = store.convert(source.get(), 3, 2, 7, 124, native::ColourMode::HdrReinhard);
    auto c = store.convert(source.get(), 3, 2, 7, 125, native::ColourMode::HdrReinhard);
    require(a.serial && b.serial && c.serial, "three_native_slots");
    require(!store.convert(source.get(), 3, 2, 7, 126, native::ColourMode::HdrReinhard).serial, "fourth_surface_dropped");
    require(!store.borrow({a.serial, 8, 3, 2, 123}, [](auto) {}), "wrong_generation_rejected");
    bool pixels_ok{}, crop_ok{};
    require(store.borrow(a, [&](ID3D11Texture2D* output) {
        D3D11_TEXTURE2D_DESC staging_desc{}; output->GetDesc(&staging_desc);
        crop_ok = staging_desc.Width == 2 && staging_desc.Height == 2;
        staging_desc.Usage = D3D11_USAGE_STAGING; staging_desc.BindFlags = 0;
        staging_desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        com_ptr<ID3D11Texture2D> staging;
        check_hresult(device->CreateTexture2D(&staging_desc, nullptr, staging.put()));
        com_ptr<ID3D11DeviceContext> context; device->GetImmediateContext(context.put());
        context->CopyResource(staging.get(), output);
        D3D11_MAPPED_SUBRESOURCE mapped{};
        check_hresult(context->Map(staging.get(), 0, D3D11_MAP_READ, 0, &mapped));
        pixels_ok = true;
        for (int y = 0; y < 2; ++y) for (int x = 0; x < 2; ++x) {
            double linear = x == 0 ? 0 : 0.8;
            double expected = linear < 0.018 ? 4.5 * linear : 1.099 * std::pow(linear, 0.45) - 0.099;
            auto pixel = static_cast<uint8_t*>(mapped.pData) + y * mapped.RowPitch + x * 4;
            for (int channel = 0; channel < 3; ++channel)
                pixels_ok &= std::abs(int(pixel[channel]) - std::lround(expected * 255)) <= 2;
            pixels_ok &= pixel[3] == 255;
        }
        context->Unmap(staging.get(), 0);
    }), "native_borrow");
    require(crop_ok, "content_size_crop"); require(pixels_ok, "gpu_scrgb_to_bt709");
    require(!store.borrow(a, [](auto) {}), "consumed_ticket_rejected");
    store.clear(); require(!store.borrow(b, [](auto) {}), "stop_discards_surface");
    auto sdr = store.convert(source.get(), 4, 2, 9, 127, native::ColourMode::Sdr);
    require(store.borrow(sdr, [&](ID3D11Texture2D* output) {
        D3D11_TEXTURE2D_DESC sd{}; output->GetDesc(&sd);
        sd.Usage = D3D11_USAGE_STAGING; sd.BindFlags = 0; sd.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        com_ptr<ID3D11Texture2D> staging; check_hresult(device->CreateTexture2D(&sd, nullptr, staging.put()));
        com_ptr<ID3D11DeviceContext> context; device->GetImmediateContext(context.put());
        context->CopyResource(staging.get(), output);
        D3D11_MAPPED_SUBRESOURCE mapped{}; check_hresult(context->Map(staging.get(), 0, D3D11_MAP_READ, 0, &mapped));
        auto white = static_cast<uint8_t*>(mapped.pData) + 4;
        require(white[0] == 255 && white[1] == 255 && white[2] == 255, "sdr_reference_white_preserved");
        context->Unmap(staging.get(), 0);
    }), "sdr_native_borrow");
    auto expired = store.convert(source.get(), 3, 2, 9, 127, native::ColourMode::Sdr);
    std::this_thread::sleep_for(std::chrono::milliseconds(140));
    require(!store.borrow(expired, [](auto) {}), "lease_expired");
    try { store.convert(source.get(), 5, 2, 9, 128, native::ColourMode::Sdr); require(false, "invalid_crop_rejected"); }
    catch (hresult_error const&) { require(true, "invalid_crop_rejected"); }
    try { store.convert(source.get(), 3, 2, 9, 128, native::ColourMode::Unknown); require(false, "unknown_colour_rejected"); }
    catch (hresult_error const&) { require(true, "unknown_colour_rejected"); }
    return failures;
}

// Never switch desktops; this thread owns the only target HWND in session 0.
void private_probe(HDESK desktop) {
    if (!SetThreadDesktop(desktop)) { hr("set_private_desktop", HRESULT_FROM_WIN32(GetLastError())); ++failures; return; }
    init_apartment(apartment_type::single_threaded);
    struct ApartmentScope { ~ApartmentScope() { uninit_apartment(); } } apartment_scope;
    HWND window = CreateWindowExW(0, L"STATIC", L"Beamer synthetic capture target", WS_OVERLAPPEDWINDOW,
                                  0, 0, 160, 96, nullptr, nullptr, GetModuleHandleW(nullptr), nullptr);
    if (!window) { ++failures; return; }
    struct WindowScope { HWND value; ~WindowScope() { if (value) DestroyWindow(value); } } window_scope{window};
    BOOL composition{}; hr("dwm_composition", DwmIsCompositionEnabled(&composition));
    std::cout << "composition=" << (composition ? "true" : "false") << "\n";
    BOOL affinity = SetWindowDisplayAffinity(window, WDA_EXCLUDEFROMCAPTURE);
    std::cout << "protected_affinity_set=" << (affinity ? "true" : "false") << "\n";
    DWORD readback{}; BOOL got = GetWindowDisplayAffinity(window, &readback);
    std::cout << "protected_affinity_readback=" << (got ? readback : 0) << "\n";
    try {
        GraphicsCapturePicker picker;
        hr("picker_owner_initialise", picker.as<IInitializeWithWindow>()->Initialize(window));
        // Activation and owner init are measured; never invoke picker UI here.
    } catch (hresult_error const& error) { hr("picker_owner_error", error.code()); }
    bool supported{};
    try { supported = GraphicsCaptureSession::IsSupported(); std::cout << "wgc_supported=" << supported << "\n"; }
    catch (hresult_error const& error) { hr("wgc_support_error", error.code()); }
    int captured{};
    if (supported && affinity && got && readback == WDA_EXCLUDEFROMCAPTURE && composition) {
        try {
            auto interop = get_activation_factory<GraphicsCaptureItem, IGraphicsCaptureItemInterop>();
            GraphicsCaptureItem item{nullptr};
            check_hresult(interop->CreateForWindow(window, guid_of<GraphicsCaptureItem>(), put_abi(item)));
            auto device = native::create_device();
            auto pool = Direct3D11CaptureFramePool::CreateFreeThreaded(native::runtime_device(device.get()),
                DirectXPixelFormat::R16G16B16A16Float, 2, item.Size());
            auto session = pool.CreateCaptureSession(item);
            session.StartCapture();
            auto end = std::chrono::steady_clock::now() + std::chrono::milliseconds(500);
            while (std::chrono::steady_clock::now() < end) {
                if (auto frame = pool.TryGetNextFrame()) { ++captured; frame.Close(); }
                MSG message{}; while (PeekMessageW(&message, nullptr, 0, 0, PM_REMOVE)) { TranslateMessage(&message); DispatchMessageW(&message); }
                std::this_thread::sleep_for(std::chrono::milliseconds(10));
            }
            session.Close(); pool.Close();
        } catch (hresult_error const& error) { hr("synthetic_capture_error", error.code()); }
    }
    std::cout << "synthetic_frames=" << captured << "\nprotection_pixel_acceptance=pending\n";
    require(DestroyWindow(window) != 0, "synthetic_window_destroyed");
    window_scope.value = nullptr;
}
}

int main(int argc, char** argv) {
    if (argc != 2 || (std::string(argv[1]) != "--gpu-synthetic" && std::string(argv[1]) != "--session0-private")) {
        std::cerr << "Use --gpu-synthetic or --session0-private; no interactive mode exists.\n"; return 2;
    }
    try {
        require(!native::production_capture_enabled, "production_sender_disabled");
        if (std::string(argv[1]) == "--gpu-synthetic") return gpu_probe() ? 1 : 0;
        DWORD session{};
        if (!ProcessIdToSessionId(GetCurrentProcessId(), &session) || session != 0) {
            std::cerr << "Private desktop probe is restricted to session 0.\n"; return 2;
        }
        std::cout << "session=" << session << "\n";
        HANDLE token{}; TOKEN_ELEVATION elevation{}; DWORD bytes{};
        if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) return 2;
        bool queried = GetTokenInformation(token, TokenElevation, &elevation, sizeof(elevation), &bytes);
        GetTokenInformation(token, TokenUser, nullptr, 0, &bytes);
        std::vector<BYTE> user(bytes);
        bool user_known = bytes && GetTokenInformation(token, TokenUser, user.data(), bytes, &bytes);
        CloseHandle(token);
        if (!user_known) return 2;
        auto sid = reinterpret_cast<TOKEN_USER*>(user.data())->User.Sid;
        if (IsWellKnownSid(sid, WinLocalSystemSid) || IsWellKnownSid(sid, WinLocalServiceSid)
            || IsWellKnownSid(sid, WinNetworkServiceSid)) {
            std::cerr << "Capture fixture refuses service tokens.\n"; return 2;
        }
        std::cout << "elevated=" << (queried && elevation.TokenIsElevated ? "true" : "false_or_unknown") << "\n";
        require(!native::normal_desktop(native::observe_desktop()), "session0_capture_gate_denied");
        auto desktop_name = L"BeamerPipSynthetic-" + std::to_wstring(GetCurrentProcessId());
        HDESK desktop = CreateDesktopW(desktop_name.c_str(), nullptr, nullptr, 0,
            DESKTOP_CREATEWINDOW | DESKTOP_READOBJECTS | DESKTOP_WRITEOBJECTS, nullptr);
        if (!desktop) { hr("create_private_desktop", HRESULT_FROM_WIN32(GetLastError())); return 1; }
        std::thread worker([&] {
            try { private_probe(desktop); }
            catch (hresult_error const& error) { hr("private_probe_error", error.code()); ++failures; }
            catch (std::exception const&) { std::cout << "private_probe_exception=true\n"; ++failures; }
        }); worker.join();
        require(CloseDesktop(desktop) != 0, "private_desktop_closed");
        std::cout << "sender_eligible=false\n";
        return failures ? 1 : 0;
    } catch (hresult_error const& error) { hr("native_probe_error", error.code()); return 1; }
    catch (std::exception const& error) { std::cerr << error.what() << "\n"; return 1; }
}
