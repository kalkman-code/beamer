#include "capture_win.h"
#include <wtsapi32.h>
#include <shobjidl_core.h>
#include <windows.graphics.directx.direct3d11.interop.h>
#include <d3dcompiler.h>
#include <dxgi.h>
#include <vector>
#include <memory>
#include <stdexcept>
#include <limits>

using namespace winrt;
using namespace winrt::Windows::Graphics::Capture;
using namespace winrt::Windows::Graphics::DirectX;
using namespace winrt::Windows::Graphics::DirectX::Direct3D11;
namespace beamer::video_win {
namespace {
bool default_desktop(HDESK desktop) {
    wchar_t name[256]{};
    DWORD needed{};
    return desktop && GetUserObjectInformationW(desktop, UOI_NAME, name, sizeof(name), &needed)
        && _wcsicmp(name, L"Default") == 0;
}
bool same_session_user(DWORD session) {
    HANDLE token{};
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) return false;
    DWORD needed{};
    GetTokenInformation(token, TokenUser, nullptr, 0, &needed);
    std::vector<BYTE> user(needed);
    bool ok = needed && GetTokenInformation(token, TokenUser, user.data(), needed, &needed);
    CloseHandle(token);
    if (!ok) return false;
    auto sid = reinterpret_cast<TOKEN_USER*>(user.data())->User.Sid;
    if (IsWellKnownSid(sid, WinLocalSystemSid) || IsWellKnownSid(sid, WinLocalServiceSid)
        || IsWellKnownSid(sid, WinNetworkServiceSid)) return false;
    LPWSTR name{}, domain{};
    DWORD bytes{};
    if (!WTSQuerySessionInformationW(WTS_CURRENT_SERVER_HANDLE, session, WTSUserName, &name, &bytes))
        return false;
    std::wstring account = name ? name : L"";
    WTSFreeMemory(name);
    if (account.empty()) return false;
    if (!WTSQuerySessionInformationW(WTS_CURRENT_SERVER_HANDLE, session, WTSDomainName, &domain, &bytes))
        return false;
    std::wstring qualified = std::wstring(domain ? domain : L"") + L"\\" + account;
    WTSFreeMemory(domain);
    DWORD sid_size{}, domain_size{};
    SID_NAME_USE use{};
    LookupAccountNameW(nullptr, qualified.c_str(), nullptr, &sid_size, nullptr, &domain_size, &use);
    if (!sid_size || !domain_size) return false;
    std::vector<BYTE> session_sid(sid_size);
    std::vector<wchar_t> sid_domain(domain_size);
    return LookupAccountNameW(nullptr, qualified.c_str(), session_sid.data(), &sid_size,
        sid_domain.data(), &domain_size, &use) && EqualSid(sid, session_sid.data());
}
com_ptr<ID3DBlob> shader(char const* source, char const* entry, char const* target) {
    com_ptr<ID3DBlob> code, errors;
    check_hresult(D3DCompile(source, strlen(source), "beamer-pipwin", nullptr, nullptr,
        entry, target, D3DCOMPILE_ENABLE_STRICTNESS, 0, code.put(), errors.put()));
    return code;
}
constexpr char shaders[] = R"(
Texture2D<float4> input_texture : register(t0);
cbuffer Size : register(b0) { float2 output_size; float hdr; float padding; };
float4 vs(uint id : SV_VertexID) : SV_Position {
    return float4(id == 2 ? 3 : -1, id == 1 ? 3 : -1, 0, 1);
}
float4 ps(float4 position : SV_Position) : SV_Target {
    uint width, height;
    input_texture.GetDimensions(width, height);
    float3 c = input_texture.Load(int3(uint2(position.xy * float2(width, height) / output_size), 0)).rgb;
    if (!all(isfinite(c))) return float4(0, 0, 0, 1);
    c = max(c, 0);
    float luma = dot(c, float3(0.2126, 0.7152, 0.0722));
    c = saturate(c / (1 + hdr * luma));
    float3 encoded = lerp(4.5 * c, 1.099 * pow(c, 0.45) - 0.099, step(0.018, c));
    return float4(saturate(encoded), 1);
}
)";
}

DesktopObservation observe_desktop() noexcept {
    DesktopObservation result{};
    try {
        DWORD session{};
        if (!ProcessIdToSessionId(GetCurrentProcessId(), &session)) return result;
        result.interactive = session != 0;
        result.same_session = session == WTSGetActiveConsoleSessionId();
        LPWSTR buffer{};
        DWORD bytes{};
        if (!WTSQuerySessionInformationW(WTS_CURRENT_SERVER_HANDLE, session, WTSSessionInfoEx,
                                         &buffer, &bytes)) return result;
        if (bytes < sizeof(WTSINFOEXW)) { WTSFreeMemory(buffer); return result; }
        auto info = reinterpret_cast<WTSINFOEXW*>(buffer);
        bool valid = info->Level == 1 && info->Data.WTSInfoExLevel1.SessionId == session;
        result.active = valid && info->Data.WTSInfoExLevel1.SessionState == WTSActive;
        result.unlocked = valid && info->Data.WTSInfoExLevel1.SessionFlags == WTS_SESSIONSTATE_UNLOCK;
        WTSFreeMemory(buffer);
        HDESK input = OpenInputDesktop(0, FALSE, DESKTOP_READOBJECTS);
        result.input_default = default_desktop(input);
        if (input) CloseDesktop(input);
        HDESK thread_desktop = GetThreadDesktop(GetCurrentThreadId());
        BOOL receives_input{};
        DWORD desktop_needed{};
        result.thread_default = default_desktop(thread_desktop)
            && GetUserObjectInformationW(thread_desktop, UOI_IO, &receives_input, sizeof(receives_input), &desktop_needed)
            && receives_input;
        USEROBJECTFLAGS flags{};
        DWORD needed{};
        bool visible = GetUserObjectInformationW(GetProcessWindowStation(), UOI_FLAGS,
                                                 &flags, sizeof(flags), &needed)
                       && (flags.dwFlags & WSF_VISIBLE);
        result.same_user = same_session_user(session);
        result.display_present = GetSystemMetrics(SM_CMONITORS) > 0;
        result.queries_ok = valid && visible && result.same_user && result.input_default && result.thread_default;
    } catch (...) { return {}; }
    return result;
}

com_ptr<ID3D11Device> create_device() {
    com_ptr<ID3D11Device> device;
    D3D_FEATURE_LEVEL obtained{};
    D3D_FEATURE_LEVEL levels[]{D3D_FEATURE_LEVEL_11_0};
    check_hresult(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr,
        D3D11_CREATE_DEVICE_BGRA_SUPPORT, levels, 1, D3D11_SDK_VERSION, device.put(), &obtained, nullptr));
    return device;
}
IDirect3DDevice runtime_device(ID3D11Device* device) {
    com_ptr<IDXGIDevice> dxgi;
    check_hresult(device->QueryInterface(dxgi.put()));
    com_ptr<IInspectable> inspectable;
    check_hresult(CreateDirect3D11DeviceFromDXGIDevice(dxgi.get(), inspectable.put()));
    return inspectable.as<IDirect3DDevice>();
}

SurfaceStore::SurfaceStore(com_ptr<ID3D11Device> device) : device_(std::move(device)) {
    device_->GetImmediateContext(context_.put());
    auto vs = shader(shaders, "vs", "vs_5_0"), ps = shader(shaders, "ps", "ps_5_0");
    check_hresult(device_->CreateVertexShader(vs->GetBufferPointer(), vs->GetBufferSize(), nullptr, vertex_.put()));
    check_hresult(device_->CreatePixelShader(ps->GetBufferPointer(), ps->GetBufferSize(), nullptr, pixel_.put()));
    reaper_ = std::jthread([this](std::stop_token stop) {
        while (!stop.stop_requested()) {
            std::this_thread::sleep_for(std::chrono::milliseconds(10));
            expire();
        }
    });
}
SurfaceStore::~SurfaceStore() { reaper_.request_stop(); if (reaper_.joinable()) reaper_.join(); clear(); }
void SurfaceStore::erase(Slot& slot) noexcept {
    if (slot.view) { float black[4]{0, 0, 0, 1}; context_->ClearRenderTargetView(slot.view.get(), black); }
    slot = {};
}
void SurfaceStore::clear() noexcept {
    std::scoped_lock lock(mutex_);
    for (auto& slot : slots_) erase(slot);
    if (context_) { context_->ClearState(); context_->Flush(); }
}
void SurfaceStore::expire() noexcept {
    std::scoped_lock lock(mutex_);
    expire_locked();
}
void SurfaceStore::expire_locked() noexcept {
    auto now = std::chrono::steady_clock::now();
    for (auto& slot : slots_) if (slot.texture && now >= slot.deadline) erase(slot);
}
SurfaceTicket SurfaceStore::convert(ID3D11Texture2D* source, uint32_t width, uint32_t height,
                                    uint64_t generation, int64_t capture_100ns, ColourMode colour,
                                    uint32_t bound_width, uint32_t bound_height) {
    std::scoped_lock lock(mutex_);
    expire_locked();
    if ((colour != ColourMode::Sdr && colour != ColourMode::HdrReinhard) ||
        !bound_width || !bound_height || bound_width > 1920 || bound_height > 1920 ||
        uint64_t(bound_width) * bound_height > 1920 * 1080 ||
        !source || !width || !height || width > 8192 || height > 8192 ||
        uint64_t(width) * height > 33554432 || next_serial_ == std::numeric_limits<uint64_t>::max())
        throw hresult_invalid_argument();
    D3D11_TEXTURE2D_DESC desc{};
    source->GetDesc(&desc);
    if (desc.Format != DXGI_FORMAT_R16G16B16A16_FLOAT || width > desc.Width || height > desc.Height
        || desc.ArraySize != 1 || desc.SampleDesc.Count != 1) throw hresult_invalid_argument();
    Slot* slot{};
    for (auto& candidate : slots_) if (!candidate.texture) { slot = &candidate; break; }
    if (!slot) return {};
    desc.Width = width; desc.Height = height; desc.MipLevels = 1;
    desc.Usage = D3D11_USAGE_DEFAULT; desc.CPUAccessFlags = 0; desc.MiscFlags = 0;
    desc.BindFlags = D3D11_BIND_SHADER_RESOURCE;
    com_ptr<ID3D11Texture2D> cropped;
    check_hresult(device_->CreateTexture2D(&desc, nullptr, cropped.put()));
    D3D11_BOX box{0, 0, 0, width, height, 1};
    context_->CopySubresourceRegion(cropped.get(), 0, 0, 0, 0, source, 0, &box);
    com_ptr<ID3D11ShaderResourceView> input;
    check_hresult(device_->CreateShaderResourceView(cropped.get(), nullptr, input.put()));
    double scale = std::min(1.0, std::min(double(bound_width) / width, double(bound_height) / height));
    uint32_t output_width = uint32_t(width * scale) & ~1u;
    uint32_t output_height = uint32_t(height * scale) & ~1u;
    if (!output_width || !output_height) throw hresult_invalid_argument();
    desc.Width = output_width; desc.Height = output_height;
    desc.Format = DXGI_FORMAT_B8G8R8A8_UNORM; desc.BindFlags = D3D11_BIND_RENDER_TARGET;
    check_hresult(device_->CreateTexture2D(&desc, nullptr, slot->texture.put()));
    check_hresult(device_->CreateRenderTargetView(slot->texture.get(), nullptr, slot->view.put()));
    float output_size[]{float(output_width), float(output_height), colour == ColourMode::HdrReinhard ? 1.0f : 0.0f, 0};
    D3D11_BUFFER_DESC constants_desc{};
    constants_desc.ByteWidth = sizeof(output_size); constants_desc.Usage = D3D11_USAGE_IMMUTABLE;
    constants_desc.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
    D3D11_SUBRESOURCE_DATA constants_data{output_size, 0, 0};
    com_ptr<ID3D11Buffer> constants;
    check_hresult(device_->CreateBuffer(&constants_desc, &constants_data, constants.put()));
    auto constant = constants.get();
    context_->PSSetConstantBuffers(0, 1, &constant);
    D3D11_VIEWPORT viewport{0, 0, float(output_width), float(output_height), 0, 1};
    context_->RSSetViewports(1, &viewport);
    auto output = slot->view.get(); auto srv = input.get();
    context_->OMSetRenderTargets(1, &output, nullptr);
    context_->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    context_->VSSetShader(vertex_.get(), nullptr, 0); context_->PSSetShader(pixel_.get(), nullptr, 0);
    context_->PSSetShaderResources(0, 1, &srv);
    context_->Draw(3, 0);
    context_->ClearState();
    check_hresult(device_->GetDeviceRemovedReason());
    slot->ticket = {next_serial_++, generation, output_width, output_height, capture_100ns};
    slot->deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(100);
    return slot->ticket;
}
bool SurfaceStore::borrow(SurfaceTicket ticket, std::function<void(ID3D11Texture2D*)> const& codec) {
    std::scoped_lock lock(mutex_);
    expire_locked();
    for (auto& slot : slots_) if (slot.texture && ticket.serial && slot.ticket.serial == ticket.serial
        && slot.ticket.generation == ticket.generation) {
        try { codec(slot.texture.get()); } catch (...) { erase(slot); throw; }
        erase(slot);
        return true;
    }
    return false;
}

CaptureAdapter::CaptureAdapter() = default;
CaptureAdapter::~CaptureAdapter() { stop(); }
winrt::Windows::Foundation::IAsyncOperation<GraphicsCaptureItem> CaptureAdapter::pick(HWND local_owner) {
    if (!production_capture_enabled) throw hresult_not_implemented();
    if (!normal_desktop(observe_desktop())) throw hresult_access_denied();
    DWORD pid{};
    GetWindowThreadProcessId(local_owner, &pid);
    if (!IsWindow(local_owner) || pid != GetCurrentProcessId()) throw hresult_invalid_argument();
    GraphicsCapturePicker picker;
    check_hresult(picker.as<IInitializeWithWindow>()->Initialize(local_owner));
    return picker.PickSingleItemAsync();
}
void CaptureAdapter::start(GraphicsCaptureItem const& locally_picked, std::string const& display_id,
                           std::string const& native_session_id, ColourMode colour,
                           uint32_t bound_width, uint32_t bound_height) {
    std::scoped_lock lock(mutex_);
    stop_locked();
    if (!production_capture_enabled) throw hresult_not_implemented();
    if (colour != ColourMode::Sdr && colour != ColourMode::HdrReinhard) throw hresult_invalid_argument();
    if (!bound_width || !bound_height || bound_width > 1920 || bound_height > 1920
        || uint64_t(bound_width) * bound_height > 1920 * 1080) throw hresult_invalid_argument();
    // Job 11 must establish display-only picker identity and local approval before this gate can change.
    if (!locally_picked || !fence_.observe(observe_desktop()) || !fence_.approve(display_id, native_session_id))
        throw hresult_access_denied();
    try {
        if (!GraphicsCaptureSession::IsSupported()) throw hresult_not_implemented();
        item_ = locally_picked; display_id_ = display_id; native_id_ = native_session_id; colour_ = colour;
        bound_width_ = bound_width; bound_height_ = bound_height;
        closed_ = std::make_shared<std::atomic_bool>(false);
        closed_token_ = item_.Closed([closed = closed_](auto const&, auto const&) { closed->store(true); });
        auto size = item_.Size(); width_ = size.Width; height_ = size.Height;
        if (!width_ || !height_ || width_ > 8192 || height_ > 8192 || uint64_t(width_) * height_ > 33554432)
            throw hresult_invalid_argument();
        device_ = create_device(); runtime_device_ = runtime_device(device_.get());
        surfaces_ = std::make_unique<SurfaceStore>(device_);
        pool_ = Direct3D11CaptureFramePool::CreateFreeThreaded(runtime_device_,
            DirectXPixelFormat::R16G16B16A16Float, 2, size);
        session_ = pool_.CreateCaptureSession(item_);
        session_.StartCapture();
    } catch (...) { stop_locked(); throw; }
}
bool CaptureAdapter::refresh_locked() noexcept {
    if ((closed_ && closed_->load()) || !fence_.observe(observe_desktop()) || !fence_.active()) {
        stop_locked(); return false;
    }
    return true;
}
SurfaceTicket CaptureAdapter::poll() {
    std::scoped_lock lock(mutex_);
    if (!refresh_locked() || !pool_) return {};
    try {
        surfaces_->expire();
        auto frame = pool_.TryGetNextFrame();
        if (!frame) return {};
        auto size = frame.ContentSize();
        if (size.Width != int(width_) || size.Height != int(height_)) {
            frame.Close(); stop_locked(); return {};
        }
        com_ptr<ID3D11Texture2D> texture;
        check_hresult(frame.Surface().as<::Windows::Graphics::DirectX::Direct3D11::IDirect3DDxgiInterfaceAccess>()
            ->GetInterface(__uuidof(ID3D11Texture2D), texture.put_void()));
        auto ticket = surfaces_->convert(texture.get(), width_, height_, fence_.generation(), frame.SystemRelativeTime().count(),
                                         colour_, bound_width_, bound_height_);
        texture = nullptr;
        frame.Close();
        if (!refresh_locked()) return {};
        return ticket;
    } catch (...) { stop_locked(); throw; }
}
bool CaptureAdapter::borrow(SurfaceTicket ticket, std::function<void(ID3D11Texture2D*)> const& codec) {
    std::scoped_lock lock(mutex_);
    if (!refresh_locked() || !surfaces_ || !fence_.permit(ticket.generation, display_id_, native_id_)) return false;
    try { return surfaces_->borrow(ticket, codec); } catch (...) { stop_locked(); throw; }
}
void CaptureAdapter::stop_locked() noexcept {
    fence_.revoke();
    if (closed_) closed_->store(true);
    try { if (item_ && closed_token_.value) item_.Closed(closed_token_); } catch (...) {}
    closed_token_ = {}; closed_.reset();
    if (surfaces_) surfaces_->clear();
    try { if (session_) session_.Close(); } catch (...) {}
    try { if (pool_) pool_.Close(); } catch (...) {}
    session_ = nullptr; pool_ = nullptr; item_ = nullptr; surfaces_.reset();
    runtime_device_ = nullptr; device_ = nullptr; display_id_.clear(); native_id_.clear();
    colour_ = ColourMode::Unknown;
}
void CaptureAdapter::stop() noexcept { std::scoped_lock lock(mutex_); stop_locked(); }
void CaptureAdapter::invalidate(UINT message, WPARAM detail) noexcept {
    if (message == WM_WTSSESSION_CHANGE || message == WM_DISPLAYCHANGE || message == WM_POWERBROADCAST
        || message == WM_DEVICECHANGE || message == WM_DESTROY || message == WM_CLOSE) {
        (void)detail;
        stop();
    }
}
}
