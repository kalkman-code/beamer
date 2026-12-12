#include "capture_win.h"
#include "attended_geometry.h"
#include "attended_pixel_matcher.h"
#include <wtsapi32.h>
#include <shobjidl_core.h>
#include <windows.graphics.directx.direct3d11.interop.h>
#include <d3dcompiler.h>
#include <dxgi1_6.h>
#include <windows.graphics.capture.interop.h>
#include <vector>
#include <memory>
#include <stdexcept>
#include <limits>
#include <optional>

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
struct MonitorSearch {
    HMONITOR primary{};
    unsigned count{};
};
BOOL CALLBACK find_primary_monitor(HMONITOR monitor, HDC, LPRECT, LPARAM data) {
    auto search = reinterpret_cast<MonitorSearch*>(data);
    MONITORINFOEXW info{};
    info.cbSize = sizeof(info);
    if (GetMonitorInfoW(monitor, &info) && (info.dwFlags & MONITORINFOF_PRIMARY)) {
        search->primary = monitor;
        ++search->count;
    }
    return TRUE;
}
std::string utf8(std::wstring const& value) {
    if (value.empty()) return {};
    int size = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, value.data(),
        static_cast<int>(value.size()), nullptr, 0, nullptr, nullptr);
    if (size <= 0 || size > 2048) return {};
    std::string result(static_cast<size_t>(size), '\0');
    if (WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, value.data(),
        static_cast<int>(value.size()), result.data(), size, nullptr, nullptr) != size) return {};
    return result;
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

std::wstring PrimaryDisplay::stable_id() const {
    if (!monitor || gdi_name.empty() || target_device_path.empty()) return {};
    return gdi_name + L"|" + target_device_path + L"|"
        + std::to_wstring(source_adapter.HighPart) + L":"
        + std::to_wstring(source_adapter.LowPart) + L":" + std::to_wstring(source_id) + L"|"
        + std::to_wstring(target_adapter.HighPart) + L":"
        + std::to_wstring(target_adapter.LowPart) + L":" + std::to_wstring(target_id);
}

std::optional<PrimaryDisplay> observe_primary_display() noexcept {
    try {
        MonitorSearch monitors{};
        if (!EnumDisplayMonitors(nullptr, nullptr, find_primary_monitor,
                                 reinterpret_cast<LPARAM>(&monitors))
            || monitors.count != 1 || !monitors.primary) return std::nullopt;
        MONITORINFOEXW monitor_info{};
        monitor_info.cbSize = sizeof(monitor_info);
        if (!GetMonitorInfoW(monitors.primary, &monitor_info)
            || (monitor_info.dwFlags & MONITORINFOF_PRIMARY) == 0
            || _wcsicmp(monitor_info.szDevice, L"\\\\.\\DISPLAY1") != 0) return std::nullopt;

        UINT32 path_count{}, mode_count{};
        if (GetDisplayConfigBufferSizes(QDC_ONLY_ACTIVE_PATHS, &path_count, &mode_count) != ERROR_SUCCESS
            || path_count == 0 || path_count > 64 || mode_count > 256) return std::nullopt;
        std::vector<DISPLAYCONFIG_PATH_INFO> paths(path_count);
        std::vector<DISPLAYCONFIG_MODE_INFO> modes(mode_count);
        if (QueryDisplayConfig(QDC_ONLY_ACTIVE_PATHS, &path_count, paths.data(), &mode_count,
                               modes.data(), nullptr) != ERROR_SUCCESS) return std::nullopt;
        std::optional<PrimaryDisplay> selected;
        for (UINT32 index = 0; index < path_count; ++index) {
            auto const& path = paths[index];
            DISPLAYCONFIG_SOURCE_DEVICE_NAME source{};
            source.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME;
            source.header.size = sizeof(source);
            source.header.adapterId = path.sourceInfo.adapterId;
            source.header.id = path.sourceInfo.id;
            if (DisplayConfigGetDeviceInfo(&source.header) != ERROR_SUCCESS
                || _wcsicmp(source.viewGdiDeviceName, monitor_info.szDevice) != 0) continue;
            DISPLAYCONFIG_TARGET_DEVICE_NAME target{};
            target.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME;
            target.header.size = sizeof(target);
            target.header.adapterId = path.targetInfo.adapterId;
            target.header.id = path.targetInfo.id;
            if (!path.targetInfo.targetAvailable || DisplayConfigGetDeviceInfo(&target.header) != ERROR_SUCCESS
                || target.monitorDevicePath[0] == L'\0') return std::nullopt;
            if (selected) return std::nullopt;
            selected = PrimaryDisplay{monitors.primary, monitor_info.szDevice,
                target.monitorDevicePath, path.sourceInfo.adapterId, path.sourceInfo.id,
                path.targetInfo.adapterId, path.targetInfo.id};
        }
        if (!selected || selected->stable_id().empty()) return std::nullopt;
        return selected;
    } catch (...) { return std::nullopt; }
}

ColourMode observe_colour(PrimaryDisplay const& selected) noexcept {
    try {
        auto before = observe_primary_display();
        if (!before || before->stable_id() != selected.stable_id()
            || before->monitor != selected.monitor) return ColourMode::Unknown;
        com_ptr<IDXGIFactory1> factory;
        if (FAILED(CreateDXGIFactory1(IID_PPV_ARGS(factory.put())))) return ColourMode::Unknown;
        std::optional<ColourMode> result;
        for (UINT adapter_index = 0;; ++adapter_index) {
            com_ptr<IDXGIAdapter1> adapter;
            HRESULT hr = factory->EnumAdapters1(adapter_index, adapter.put());
            if (hr == DXGI_ERROR_NOT_FOUND) break;
            if (FAILED(hr)) return ColourMode::Unknown;
            DXGI_ADAPTER_DESC1 adapter_desc{};
            if (FAILED(adapter->GetDesc1(&adapter_desc))) return ColourMode::Unknown;
            if (adapter_desc.AdapterLuid.HighPart != selected.target_adapter.HighPart
                || adapter_desc.AdapterLuid.LowPart != selected.target_adapter.LowPart) continue;
            for (UINT output_index = 0;; ++output_index) {
                com_ptr<IDXGIOutput> output;
                hr = adapter->EnumOutputs(output_index, output.put());
                if (hr == DXGI_ERROR_NOT_FOUND) break;
                if (FAILED(hr)) return ColourMode::Unknown;
                DXGI_OUTPUT_DESC output_desc{};
                if (FAILED(output->GetDesc(&output_desc))) return ColourMode::Unknown;
                if (output_desc.Monitor != selected.monitor) continue;
                com_ptr<IDXGIOutput6> output6;
                DXGI_OUTPUT_DESC1 colour_desc{};
                if (FAILED(output->QueryInterface(IID_PPV_ARGS(output6.put())))
                    || FAILED(output6->GetDesc1(&colour_desc)) || result) return ColourMode::Unknown;
                if (colour_desc.BitsPerColor < 8) return ColourMode::Unknown;
                switch (colour_desc.ColorSpace) {
                case DXGI_COLOR_SPACE_RGB_FULL_G22_NONE_P709:
                    result = ColourMode::Sdr;
                    break;
                case DXGI_COLOR_SPACE_RGB_FULL_G10_NONE_P709:
                case DXGI_COLOR_SPACE_RGB_FULL_G2084_NONE_P2020:
                case DXGI_COLOR_SPACE_RGB_STUDIO_G2084_NONE_P2020:
                    if (colour_desc.BitsPerColor < 10) return ColourMode::Unknown;
                    result = ColourMode::HdrReinhard;
                    break;
                default:
                    return ColourMode::Unknown;
                }
            }
        }
        auto after = observe_primary_display();
        if (!result || !after || after->stable_id() != selected.stable_id()
            || after->monitor != selected.monitor) return ColourMode::Unknown;
        return *result;
    } catch (...) { return ColourMode::Unknown; }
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
                                    uint64_t generation, uint64_t observation_generation,
                                    int64_t capture_100ns, ColourMode colour,
                                    uint32_t bound_width, uint32_t bound_height,
                                    AttendedPlanSnapshot const* attended_plan,
                                    AttendedObservationLedger* attended_ledger) {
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
    const auto output_geometry = aspect_fit_even(width, height, bound_width, bound_height);
    if (!output_geometry) throw hresult_invalid_argument();
    const uint32_t output_width = output_geometry->width;
    const uint32_t output_height = output_geometry->height;
    if (attended_plan || attended_ledger) {
        if (!attended_plan || !attended_ledger || capture_100ns < 0
            || attended_plan->plan.generation != observation_generation
            || uint64_t(capture_100ns) > UINT64_MAX / 100) {
            if (attended_ledger) attended_ledger->record_unmeasured();
            throw hresult_access_denied();
        }
        AttendedPlanSnapshot source_plan{};
        bool current_phase{};
        if (!attended_ledger->resolve_plan(observation_generation,
                static_cast<uint64_t>(capture_100ns), source_plan, current_phase)) {
            if (attended_plan->plan.phase == 0
                && uint64_t(capture_100ns) < attended_plan->plan.phase_boundary_100ns) return {};
            attended_ledger->record_unmeasured();
            throw hresult_access_denied();
        }
        if (source_plan.plan.source_width != width || source_plan.plan.source_height != height
            || source_plan.plan.output_width != output_width
            || source_plan.plan.output_height != output_height) {
            attended_ledger->record_unmeasured();
            throw hresult_access_denied();
        }
        auto staging_desc = desc;
        staging_desc.Width = width;
        staging_desc.Height = height;
        staging_desc.MipLevels = 1;
        staging_desc.Usage = D3D11_USAGE_STAGING;
        staging_desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        staging_desc.MiscFlags = 0;
        staging_desc.BindFlags = 0;
        com_ptr<ID3D11Texture2D> raw_staging;
        check_hresult(device_->CreateTexture2D(&staging_desc, nullptr, raw_staging.put()));
        const D3D11_BOX raw_box{0, 0, 0, width, height, 1};
        context_->CopySubresourceRegion(raw_staging.get(), 0, 0, 0, 0, source, 0, &raw_box);
        D3D11_MAPPED_SUBRESOURCE mapped{};
        const HRESULT mapped_result = context_->Map(raw_staging.get(), 0, D3D11_MAP_READ, 0, &mapped);
        if (FAILED(mapped_result)) {
            raw_staging = nullptr;
            attended_ledger->record_unmeasured();
            throw hresult_error(mapped_result);
        }
        const uint64_t raw_bytes = uint64_t(mapped.RowPitch) * height;
        AttendedFrameRecord record{};
        record.request = 1;
        record.run_nonce = source_plan.plan.nonce;
        record.source_generation = source_plan.plan.generation;
        record.captured_ns = uint64_t(capture_100ns) * 100;
        record.display_identity = source_plan.plan.display_identity;
        record.phase_boundary_ns = source_plan.plan.phase_boundary_100ns * 100;
        record.marker_sequence = source_plan.plan.marker_sequence;
        record.phase_ordinal = source_plan.plan.phase;
        record.source_width = width;
        record.source_height = height;
        record.output_width = output_width;
        record.output_height = output_height;
        record.display_left = source_plan.plan.display.left;
        record.display_top = source_plan.plan.display.top;
        record.display_right = source_plan.plan.display.right;
        record.display_bottom = source_plan.plan.display.bottom;
        record.roi_left = source_plan.plan.candidate.left;
        record.roi_top = source_plan.plan.candidate.top;
        record.roi_right = source_plan.plan.candidate.right;
        record.roi_bottom = source_plan.plan.candidate.bottom;
        record.reference_left = source_plan.plan.reference.left;
        record.reference_top = source_plan.plan.reference.top;
        record.reference_right = source_plan.plan.reference.right;
        record.reference_bottom = source_plan.plan.reference.bottom;
        const auto observed = raw_bytes <= size_t(3840) * 2160 * 8 + 1024 * 1024
            ? inspect_attended_fp16({static_cast<uint16_t const*>(mapped.pData),
                static_cast<size_t>(raw_bytes), width, height, mapped.RowPitch}, record)
            : AttendedFrameObservation{};
        context_->Unmap(raw_staging.get(), 0);
        mapped.pData = nullptr;
        raw_staging = nullptr;
        if (!observed.bounds_valid || !observed.identity_valid) {
            attended_ledger->record_unmeasured();
            throw hresult_access_denied();
        }
        AttendedSourceObservationV1 metadata{};
        metadata.size = sizeof(metadata);
        metadata.version = attended_observation_version;
        metadata.native_plan_id = source_plan.native_plan_id;
        metadata.captured_100ns = static_cast<uint64_t>(capture_100ns);
        metadata.generation = observation_generation;
        metadata.source_width = width;
        metadata.source_height = height;
        metadata.output_width = output_width;
        metadata.output_height = output_height;
        metadata.raw_reference_marker = observed.reference_marker;
        metadata.raw_candidate_present = observed.candidate_marker;
        metadata.raw_black_region = source_plan.plan.phase == 1 || source_plan.plan.phase == 3
            ? !observed.candidate_marker : 0;
        metadata.valid = 1;
        if (!attended_ledger->observe_raw(metadata)) throw hresult_access_denied();
        if (!current_phase || source_plan.native_plan_id != attended_plan->native_plan_id) {
            if (current_phase && !attended_ledger->mark_surface_dropped(observation_generation,
                    static_cast<uint64_t>(capture_100ns)))
                throw hresult_access_denied();
            return {};
        }
    }
    Slot* slot{};
    for (auto& candidate : slots_) if (!candidate.texture) { slot = &candidate; break; }
    if (!slot) {
        if (attended_ledger && attended_plan
            && !attended_ledger->mark_surface_dropped(observation_generation,
                uint64_t(capture_100ns)))
            throw hresult_access_denied();
        return {};
    }
    desc.Width = width; desc.Height = height; desc.MipLevels = 1;
    desc.Usage = D3D11_USAGE_DEFAULT; desc.CPUAccessFlags = 0; desc.MiscFlags = 0;
    desc.BindFlags = D3D11_BIND_SHADER_RESOURCE;
    com_ptr<ID3D11Texture2D> cropped;
    check_hresult(device_->CreateTexture2D(&desc, nullptr, cropped.put()));
    D3D11_BOX box{0, 0, 0, width, height, 1};
    context_->CopySubresourceRegion(cropped.get(), 0, 0, 0, 0, source, 0, &box);
    com_ptr<ID3D11ShaderResourceView> input;
    check_hresult(device_->CreateShaderResourceView(cropped.get(), nullptr, input.put()));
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
void CaptureAdapter::start(PrimaryDisplay const& selected,
                           std::string const& native_session_id, ColourMode colour,
                           uint32_t bound_width, uint32_t bound_height) {
    std::scoped_lock lock(mutex_);
    stop_locked();
#if !defined(BSV_ACCEPTANCE_BUILD)
    if (!production_capture_enabled) throw hresult_not_implemented();
#endif
    if (colour != ColourMode::Sdr && colour != ColourMode::HdrReinhard) throw hresult_invalid_argument();
    if (!bound_width || !bound_height || bound_width > 1920 || bound_height > 1920
        || uint64_t(bound_width) * bound_height > 1920 * 1080) throw hresult_invalid_argument();
    auto current = observe_primary_display();
    auto display_id = utf8(selected.stable_id());
    if (!current || current->stable_id() != selected.stable_id()
        || current->monitor != selected.monitor || display_id.empty()
        || observe_colour(selected) != colour
        || !fence_.observe(observe_desktop()) || !fence_.approve(display_id, native_session_id))
        throw hresult_access_denied();
    try {
        if (!GraphicsCaptureSession::IsSupported()) throw hresult_not_implemented();
        auto interop = get_activation_factory<GraphicsCaptureItem, IGraphicsCaptureItemInterop>();
        check_hresult(interop->CreateForMonitor(selected.monitor, guid_of<GraphicsCaptureItem>(),
                                                put_abi(item_)));
        selected_display_ = selected;
        display_id_ = std::move(display_id); native_id_ = native_session_id; colour_ = colour;
        bound_width_ = bound_width; bound_height_ = bound_height;
        colour_observed_at_ = std::chrono::steady_clock::now();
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
    auto display = observe_primary_display();
    if ((closed_ && closed_->load()) || !display
        || display->stable_id() != selected_display_.stable_id()
        || display->monitor != selected_display_.monitor
        || !fence_.observe(observe_desktop()) || !fence_.active()) {
        stop_locked(); return false;
    }
    auto now = std::chrono::steady_clock::now();
    if (now - colour_observed_at_ >= std::chrono::milliseconds(250)) {
        auto colour = observe_colour(selected_display_);
        colour_observed_at_ = now;
        if (colour != colour_) { stop_locked(); return false; }
    }
    return true;
}
SurfaceTicket CaptureAdapter::poll(AttendedPlanSnapshot const* attended_plan,
                                   AttendedObservationLedger* attended_ledger) {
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
        auto ticket = surfaces_->convert(texture.get(), width_, height_, fence_.generation(),
            attended_plan ? attended_plan->plan.generation : fence_.generation(),
            frame.SystemRelativeTime().count(), colour_, bound_width_, bound_height_,
            attended_plan, attended_ledger);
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
bool CaptureAdapter::validate_output(uint64_t generation) {
    std::scoped_lock lock(mutex_);
    return refresh_locked() && item_ && pool_ && session_ && surfaces_
        && fence_.permit(generation, display_id_, native_id_);
}
bool CaptureAdapter::validate_active() {
    std::scoped_lock lock(mutex_);
    return refresh_locked() && item_ && pool_ && session_ && surfaces_ && fence_.active();
}
bool CaptureAdapter::active() noexcept {
    std::scoped_lock lock(mutex_);
    return fence_.active() && bool(item_) && bool(pool_) && bool(session_);
}
com_ptr<ID3D11Device> CaptureAdapter::device() noexcept {
    std::scoped_lock lock(mutex_);
    return device_;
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
    selected_display_ = {};
    colour_ = ColourMode::Unknown;
    colour_observed_at_ = {};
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
