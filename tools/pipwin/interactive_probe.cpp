#include "capture_win.h"
#include <windows.graphics.capture.interop.h>
#include <windows.graphics.directx.direct3d11.interop.h>
#include <shobjidl_core.h>
#include <dwmapi.h>
#include <dxgi1_6.h>
#include <fstream>
#include <iostream>
#include <vector>

using namespace winrt;
using namespace winrt::Windows::Graphics::Capture;
using namespace winrt::Windows::Graphics::DirectX;
namespace native = beamer::video_win;
namespace {
int failures{};
void require(bool value, char const* name) {
    std::cout << name << '=' << (value ? "pass" : "FAIL") << '\n';
    if (!value) ++failures;
}
void hr(char const* name, HRESULT value) {
    std::cout << name << "=0x" << std::hex << uint32_t(value) << std::dec << '\n';
}
void pump(int milliseconds) {
    auto end = std::chrono::steady_clock::now() + std::chrono::milliseconds(milliseconds);
    do {
        MSG message{};
        while (PeekMessageW(&message, nullptr, 0, 0, PM_REMOVE)) {
            TranslateMessage(&message); DispatchMessageW(&message);
        }
        Sleep(5);
    } while (std::chrono::steady_clock::now() < end);
}
LRESULT CALLBACK paint(HWND window, UINT message, WPARAM wp, LPARAM lp) {
    if (message == WM_PAINT) {
        PAINTSTRUCT ps{}; HDC dc = BeginPaint(window, &ps);
        RECT bounds{}; GetClientRect(window, &bounds);
        COLORREF colours[]{RGB(255,0,0), RGB(0,255,0), RGB(0,0,255), RGB(255,255,255)};
        for (int i = 0; i < 4; ++i) {
            RECT patch{(i % 2) * bounds.right / 2, (i / 2) * bounds.bottom / 2,
                (i % 2 + 1) * bounds.right / 2, (i / 2 + 1) * bounds.bottom / 2};
            HBRUSH brush = CreateSolidBrush(colours[i]);
            FillRect(dc, &patch, brush); DeleteObject(brush);
        }
        EndPaint(window, &ps); return 0;
    }
    return DefWindowProcW(window, message, wp, lp);
}
struct Window {
    HWND value{};
    Window() {
        value = CreateWindowExW(WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            L"BeamerPipwin2Synthetic", L"Beamer PIPWIN2 synthetic target", WS_POPUP,
            80, 80, 320, 192, nullptr, nullptr, GetModuleHandleW(nullptr), nullptr);
        if (!value) throw hresult_error(HRESULT_FROM_WIN32(GetLastError()));
        ShowWindow(value, SW_SHOWNOACTIVATE); UpdateWindow(value); pump(250);
    }
    ~Window() { if (value) DestroyWindow(value); }
};
struct Pixels { bool black{true}, pattern{true}; };
Pixels inspect(ID3D11Device* device, ID3D11Texture2D* texture) {
    D3D11_TEXTURE2D_DESC desc{}; texture->GetDesc(&desc);
    if (desc.Format != DXGI_FORMAT_B8G8R8A8_UNORM || desc.Width != 320 || desc.Height != 192)
        throw hresult_invalid_argument();
    desc.Usage = D3D11_USAGE_STAGING; desc.BindFlags = 0;
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    com_ptr<ID3D11Texture2D> staging;
    check_hresult(device->CreateTexture2D(&desc, nullptr, staging.put()));
    com_ptr<ID3D11DeviceContext> context; device->GetImmediateContext(context.put());
    context->CopyResource(staging.get(), texture);
    D3D11_MAPPED_SUBRESOURCE mapped{};
    check_hresult(context->Map(staging.get(), 0, D3D11_MAP_READ, 0, &mapped));
    Pixels result;
    // Inspect only the owned borderless HWND's interior; no frame bytes are saved.
    for (UINT y = 8; y < 184; ++y) for (UINT x = 8; x < 312; ++x) {
        auto pixel = static_cast<uint8_t const*>(mapped.pData) + y * mapped.RowPitch + x * 4;
        result.black &= pixel[0] <= 2 && pixel[1] <= 2 && pixel[2] <= 2;
        if (x == 160 || y == 96) continue;
        int patch = (y >= 96 ? 2 : 0) + (x >= 160 ? 1 : 0);
        for (int channel = 0; channel < 3; ++channel) {
            bool high = patch == 3 || channel == 2 - patch;
            result.pattern &= high ? pixel[channel] >= 100 : pixel[channel] <= 10;
        }
    }
    context->Unmap(staging.get(), 0); return result;
}
void colour_metadata(HWND window) {
    com_ptr<IDXGIFactory1> factory; check_hresult(CreateDXGIFactory1(__uuidof(IDXGIFactory1), factory.put_void()));
    HMONITOR monitor = MonitorFromWindow(window, MONITOR_DEFAULTTONULL);
    for (UINT a = 0;; ++a) {
        com_ptr<IDXGIAdapter1> adapter;
        if (factory->EnumAdapters1(a, adapter.put()) == DXGI_ERROR_NOT_FOUND) break;
        for (UINT o = 0;; ++o) {
            com_ptr<IDXGIOutput> output;
            if (adapter->EnumOutputs(o, output.put()) == DXGI_ERROR_NOT_FOUND) break;
            DXGI_OUTPUT_DESC desc{}; check_hresult(output->GetDesc(&desc));
            if (desc.Monitor != monitor) continue;
            DXGI_OUTPUT_DESC1 advanced{}; check_hresult(output.as<IDXGIOutput6>()->GetDesc1(&advanced));
            std::cout << "fixture_monitor_colourspace=" << advanced.ColorSpace
                << "\nfixture_monitor_bits=" << advanced.BitsPerColor << '\n';
            return;
        }
    }
    std::cout << "fixture_monitor_metadata=unavailable\n";
}
void capture(DWORD protection) {
    bool protected_window = protection != WDA_NONE;
    std::cout << "fixture=" << (protection == WDA_EXCLUDEFROMCAPTURE ? "excluded" : protected_window ? "protected_black" : "ordinary") << '\n';
    Window window;
    if (!protected_window) colour_metadata(window.value);
    if (protected_window) {
        check_bool(SetWindowDisplayAffinity(window.value, protection));
        DWORD affinity{}; check_bool(GetWindowDisplayAffinity(window.value, &affinity));
        require(affinity == protection, "protected_affinity_readback");
        if (affinity != protection) return;
        DwmFlush(); pump(250);
    }
    GraphicsCaptureItem item{nullptr};
    Direct3D11CaptureFramePool pool{nullptr};
    GraphicsCaptureSession session{nullptr};
    bool protection_denial_stage = true;
    auto close = [&] {
        if (session) { session.Close(); session = nullptr; }
        if (pool) { pool.Close(); }
    };
    try {
        DWORD owner{}; GetWindowThreadProcessId(window.value, &owner);
        require(owner == GetCurrentProcessId(), "target_owned_by_probe");
        if (owner != GetCurrentProcessId()) return;
        auto interop = get_activation_factory<GraphicsCaptureItem, IGraphicsCaptureItemInterop>();
        check_hresult(interop->CreateForWindow(window.value, guid_of<GraphicsCaptureItem>(), put_abi(item)));
        protection_denial_stage = false;
        require(item.Size().Width == 320 && item.Size().Height == 192, "owned_window_dimensions");
        if (item.Size().Width != 320 || item.Size().Height != 192) return;
        auto device = native::create_device();
        native::SurfaceStore surfaces(device);
        native::CaptureFence fence;
        require(fence.observe(native::observe_desktop()) && fence.approve("owned-window", "synthetic-fixture"), "fixture_gate_approved");
        if (!fence.active()) return;
        pool = Direct3D11CaptureFramePool::CreateFreeThreaded(native::runtime_device(device.get()),
            DirectXPixelFormat::R16G16B16A16Float, 2, item.Size());
        session = pool.CreateCaptureSession(item);
        session.IsCursorCaptureEnabled(false);
        protection_denial_stage = true;
        session.StartCapture();
        protection_denial_stage = false;
        std::cout << "capture_colour_policy=SDR_fixture_not_HDR_acceptance\n";
        int frames{}, patterns{}; bool all_black = true;
        native::SurfaceTicket stale{};
        std::chrono::steady_clock::time_point stale_created;
        auto end = std::chrono::steady_clock::now() + std::chrono::seconds(2);
        while (std::chrono::steady_clock::now() < end) {
            if (!fence.observe(native::observe_desktop())) { require(false, "desktop_remained_safe"); break; }
            InvalidateRect(window.value, nullptr, FALSE); UpdateWindow(window.value); pump(25);
            protection_denial_stage = true;
            auto frame = pool.TryGetNextFrame();
            protection_denial_stage = false;
            if (!frame) continue;
            if (stale.serial) { surfaces.borrow(stale, [](auto) {}); stale = {}; }
            auto size = frame.ContentSize();
            if (size.Width != 320 || size.Height != 192) { frame.Close(); require(false, "content_size_unchanged"); break; }
            com_ptr<ID3D11Texture2D> texture;
            check_hresult(frame.Surface().as<::Windows::Graphics::DirectX::Direct3D11::IDirect3DDxgiInterfaceAccess>()
                ->GetInterface(__uuidof(ID3D11Texture2D), texture.put_void()));
            auto ticket = surfaces.convert(texture.get(), 320, 192, fence.generation(), frame.SystemRelativeTime().count(), native::ColourMode::Sdr);
            // Retain a separate lease for the Stop check before returning the WGC frame.
            stale_created = std::chrono::steady_clock::now();
            stale = surfaces.convert(texture.get(), 320, 192, fence.generation(), frame.SystemRelativeTime().count(), native::ColourMode::Sdr);
            texture = nullptr; frame.Close();
            require(surfaces.borrow(ticket, [&](auto output) {
                auto pixels = inspect(device.get(), output);
                all_black &= pixels.black; if (pixels.pattern) ++patterns;
            }), "captured_surface_borrow");
            ++frames;
            if (protected_window && !all_black) break;
        }
        std::cout << "captured_frames=" << frames << "\npattern_frames=" << patterns << '\n';
        if (protection == WDA_EXCLUDEFROMCAPTURE && frames == 0)
            std::cout << "excluded_window_result=no_frames_not_pixel_acceptance\n";
        else require(protected_window ? frames > 0 && all_black : patterns >= 2,
                protected_window ? "protected_pixels_black" : "ordinary_pattern_survives");
        auto generation = fence.generation();
        fence.revoke(); surfaces.clear();
        auto clear_age = std::chrono::steady_clock::now() - stale_created;
        if (frames) require(stale.serial && clear_age < std::chrono::milliseconds(100), "stop_cleared_before_lease_expiry");
        close();
        require(!fence.permit(generation, "owned-window", "synthetic-fixture"), "stop_generation_revoked");
        if (frames) require(stale.serial && !surfaces.borrow(stale, [](auto) {}), "stop_captured_lease_rejected");
        require(fence.observe(native::observe_desktop()) && !fence.active(), "safe_observation_does_not_resume");
        try { pool.TryGetNextFrame(); require(false, "closed_pool_rejects_poll"); }
        catch (hresult_error const& error) { hr("closed_pool_hresult", error.code()); require(error.code() == RO_E_CLOSED, "closed_pool_rejects_poll"); }
    } catch (hresult_error const& error) {
        hr("fixture_capture_hresult", error.code());
        require(protected_window && protection_denial_stage && error.code() == E_ACCESSDENIED, "protected_capture_denied");
        close();
    } catch (...) { close(); throw; }
}
void picker_probe() {
    Window owner;
    ShowWindow(owner.value, SW_SHOW); SetForegroundWindow(owner.value); pump(250);
    std::cout << "picker_owner_foreground=" << (GetForegroundWindow() == owner.value) << '\n';
    std::cout << "picker_acceptance_requires_terminal_cancel=true\n";
    try {
        GraphicsCapturePicker picker;
        check_hresult(picker.as<IInitializeWithWindow>()->Initialize(owner.value));
        auto operation = picker.PickSingleItemAsync();
        pump(1500);
        std::cout << "picker_initial_status=" << int(operation.Status()) << '\n';
        bool cancel_requested = operation.Status() == winrt::Windows::Foundation::AsyncStatus::Started;
        std::cout << "picker_cancel_requested=" << cancel_requested << '\n';
        if (cancel_requested) operation.Cancel();
        pump(1500);
        std::cout << "picker_after_cancel_status=" << int(operation.Status()) << '\n';
        if (operation.Status() == winrt::Windows::Foundation::AsyncStatus::Error) hr("picker_operation_hresult", operation.ErrorCode());
        if (operation.Status() == winrt::Windows::Foundation::AsyncStatus::Completed) {
            auto selected = operation.GetResults();
            std::cout << "picker_returned_item=" << bool(selected) << '\n';
            std::cout << "picker_acceptance=" << (!selected && cancel_requested ? "cancelled" : "blocked_no_selection_or_cancel_proof") << '\n';
            // A picker result is never passed to capture: it could name a real source.
        }
        else std::cout << "picker_acceptance=" << (operation.Status() == winrt::Windows::Foundation::AsyncStatus::Canceled ? "cancelled" : "blocked") << '\n';
        std::cout << "picker_selected_source_captured=false\n";
    } catch (hresult_error const& error) { hr("picker_hresult", error.code()); std::cout << "picker_acceptance=blocked\n"; }
}
}
int WINAPI wWinMain(HINSTANCE, HINSTANCE, PWSTR command, int) {
    // A fixed suffix selects only a log label; no input can select a capture source.
    std::wstring mode(command);
    bool stop_only = mode == L"normal-stop" || mode == L"elevated-stop";
    bool elevated_expected = mode == L"elevated" || mode == L"elevated-stop";
    if (!elevated_expected && mode != L"normal" && mode != L"normal-stop") return 2;
    wchar_t executable[MAX_PATH]{}; GetModuleFileNameW(nullptr, executable, MAX_PATH);
    std::wstring path(executable); path.resize(path.find_last_of(L"\\/") + 1);
    std::ofstream log(path + L"interactive-" + mode + L".log");
    if (!log) return 2;
    auto previous = std::cout.rdbuf(log.rdbuf()); std::cout << std::unitbuf;
    try {
        SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        init_apartment(apartment_type::single_threaded);
        DWORD session{}; check_bool(ProcessIdToSessionId(GetCurrentProcessId(), &session));
        std::cout << "session=" << session << "\nproduction_capture_enabled=" << native::production_capture_enabled << '\n';
        HANDLE token{}; check_bool(OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token));
        TOKEN_ELEVATION elevation{}; DWORD bytes{};
        BOOL known = GetTokenInformation(token, TokenElevation, &elevation, sizeof(elevation), &bytes); CloseHandle(token);
        check_bool(known);
        std::cout << "elevated=" << elevation.TokenIsElevated << '\n';
        require(bool(elevation.TokenIsElevated) == elevated_expected, "requested_integrity");
        require(!native::production_capture_enabled, "production_remains_disabled");
        require(native::normal_desktop(native::observe_desktop()), "positive_normal_desktop_gate");
        if (!native::normal_desktop(native::observe_desktop())) throw hresult_access_denied();
        BOOL composition{}; check_hresult(DwmIsCompositionEnabled(&composition)); require(composition, "dwm_composited");
        require(GraphicsCaptureSession::IsSupported(), "wgc_supported");
        WNDCLASSW cls{}; cls.lpfnWndProc = paint; cls.hInstance = GetModuleHandleW(nullptr); cls.lpszClassName = L"BeamerPipwin2Synthetic";
        check_bool(RegisterClassW(&cls));
        capture(WDA_NONE);
        if (!stop_only) { capture(WDA_MONITOR); capture(WDA_EXCLUDEFROMCAPTURE); picker_probe(); }
        require(UnregisterClassW(cls.lpszClassName, cls.hInstance) != 0, "owned_windows_destroyed");
        uninit_apartment();
    } catch (hresult_error const& error) { hr("probe_hresult", error.code()); ++failures; }
    catch (...) { std::cout << "probe_exception=true\n"; ++failures; }
    std::cout << "failures=" << failures << "\ncompleted=true\n";
    std::cout.rdbuf(previous); return failures ? 1 : 0;
}
