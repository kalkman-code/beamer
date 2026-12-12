#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <shellapi.h>
#include <shlobj.h>
#include <roapi.h>
#include <strsafe.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Foundation.Collections.h>
#include <winrt/Windows.Data.Json.h>
#include <algorithm>
#include <atomic>
#include <string>
#include <vector>

#include "shell_copy.h"

using namespace winrt::Windows::Data::Json;
namespace {
std::wstring menu_title(const beamto::ShellCopy& copy) {
    std::wstring title = copy.menu;
#ifdef BEAMER_ALPHA
    title += L" (Alpha)";
#endif
    return title;
}

// Classic IContextMenu deliberately avoids a package identity or background app launch.
const CLSID kClass = {0x6aa7c967, 0x4055, 0x4387, {0xb6, 0x5e, 0x21, 0xe0, 0x54, 0x3c, 0x17, 0x4e}};
constexpr size_t kMaxFrame = 1048576;
constexpr size_t kMaxPaths = 256;
constexpr size_t kMaxPeers = 64;
HMODULE module;
std::atomic<long> objects{0};

struct Runtime {
    Runtime() {
        HRESULT result = RoInitialize(RO_INIT_SINGLETHREADED);
        if (result == RPC_E_CHANGED_MODE) result = RoInitialize(RO_INIT_MULTITHREADED);
        winrt::check_hresult(result);
    }
    ~Runtime() { RoUninitialize(); }
};

struct Handle {
    HANDLE value;
    explicit Handle(HANDLE handle) : value(handle) {}
    ~Handle() { if (value && value != INVALID_HANDLE_VALUE) CloseHandle(value); }
};

bool io(HANDLE pipe, bool writing, void* data, DWORD length, DWORD& count, ULONGLONG deadline) {
    Handle event(CreateEventW(nullptr, TRUE, FALSE, nullptr));
    if (!event.value) return false;
    OVERLAPPED operation{};
    operation.hEvent = event.value;
    BOOL done = writing ? WriteFile(pipe, data, length, &count, &operation)
                        : ReadFile(pipe, data, length, &count, &operation);
    if (done) return true;
    if (GetLastError() != ERROR_IO_PENDING) return false;
    auto now = GetTickCount64();
    DWORD remaining = now < deadline ? static_cast<DWORD>(deadline - now) : 0;
    if (WaitForSingleObject(event.value, remaining) != WAIT_OBJECT_0) {
        CancelIoEx(pipe, &operation);
        // OVERLAPPED and its event must remain alive until cancellation finishes.
        GetOverlappedResult(pipe, &operation, &count, TRUE);
        return false;
    }
    return GetOverlappedResult(pipe, &operation, &count, FALSE) != FALSE;
}

bool same_user_session(HANDLE pipe) {
    ULONG pid{};
    if (!GetNamedPipeServerProcessId(pipe, &pid)) return false;
    DWORD theirs{}, ours{};
    if (!ProcessIdToSessionId(pid, &theirs) ||
        !ProcessIdToSessionId(GetCurrentProcessId(), &ours) || theirs != ours) return false;
    Handle process(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid));
    HANDLE serverToken{}, clientToken{};
    if (!process.value || !OpenProcessToken(process.value, TOKEN_QUERY, &serverToken)) return false;
    Handle server(serverToken);
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &clientToken)) return false;
    Handle client(clientToken);
    DWORD needed{};
    GetTokenInformation(server.value, TokenUser, nullptr, 0, &needed);
    std::vector<BYTE> a(needed);
    if (!needed || !GetTokenInformation(server.value, TokenUser, a.data(), needed, &needed)) return false;
    GetTokenInformation(client.value, TokenUser, nullptr, 0, &needed);
    std::vector<BYTE> b(needed);
    if (!needed || !GetTokenInformation(client.value, TokenUser, b.data(), needed, &needed)) return false;
    return EqualSid(reinterpret_cast<TOKEN_USER*>(a.data())->User.Sid,
                    reinterpret_cast<TOKEN_USER*>(b.data())->User.Sid) != FALSE;
}

bool request(JsonObject const& message, JsonObject& response, DWORD timeout) {
    DWORD session{};
    if (!ProcessIdToSessionId(GetCurrentProcessId(), &session)) return false;
#ifdef BEAMTO_NATIVE_TEST
    std::wstring name = L"\\\\.\\pipe\\Beamer.BeamTo.Test." + std::to_wstring(GetCurrentProcessId());
#else
    std::wstring name = L"\\\\.\\pipe\\Beamer.Receiver." + std::to_wstring(session);
#endif
    auto deadline = GetTickCount64() + timeout;
    Handle pipe(CreateFileW(name.c_str(), GENERIC_READ | GENERIC_WRITE, 0, nullptr, OPEN_EXISTING,
                            FILE_FLAG_OVERLAPPED | SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION, nullptr));
    if (pipe.value == INVALID_HANDLE_VALUE || !same_user_session(pipe.value)) return false;
    auto encoded = winrt::to_string(message.Stringify()) + "\n";
    if (encoded.size() > kMaxFrame) return false;
    size_t offset = 0;
    while (offset < encoded.size()) {
        DWORD count{};
        if (!io(pipe.value, true, encoded.data() + offset,
                static_cast<DWORD>(encoded.size() - offset), count, deadline) || !count) return false;
        offset += count;
    }
    std::string incoming;
    char buffer[4096];
    while (incoming.size() <= kMaxFrame) {
        DWORD count{};
        if (!io(pipe.value, false, buffer, sizeof(buffer), count, deadline) || !count) return false;
        incoming.append(buffer, count);
        auto newline = incoming.find('\n');
        if (newline != std::string::npos) {
            if (newline + 1 != incoming.size() || incoming.size() > kMaxFrame) return false;
            // WinRT's UTF-8 conversion rejects invalid input and JSON parsing is exception guarded.
            return JsonObject::TryParse(winrt::to_hstring(incoming), response);
        }
    }
    return false;
}

JsonObject operation(wchar_t const* op) {
    JsonObject result;
    result.Insert(L"version", JsonValue::CreateNumberValue(1));
    result.Insert(L"op", JsonValue::CreateStringValue(op));
    return result;
}

std::wstring app_path() {
    std::vector<wchar_t> path(32768);
    DWORD size = GetModuleFileNameW(module, path.data(), static_cast<DWORD>(path.size()));
    if (!size || size >= path.size()) return {};
    std::wstring result(path.data(), size);
    auto slash = result.find_last_of(L"\\/");
    return slash == std::wstring::npos ? std::wstring{} : result.substr(0, slash + 1) + L"Beamer.exe";
}

struct Peer { std::wstring id, name; bool available; };

std::wstring menu_name(std::wstring text) {
    if (text.size() > 128) text.resize(128);
    for (auto& c : text) if (c < L' ' || c == 0x7f) c = L' ';
    // Ampersands in machine names must not create menu accelerators.
    for (size_t i = 0; (i = text.find(L'&', i)) != std::wstring::npos; i += 2) text.insert(i, 1, L'&');
    return text;
}

bool peer_id(std::wstring const& id) {
    return id.size() == 32 && std::all_of(id.begin(), id.end(), [](wchar_t c) {
        return (c >= L'0' && c <= L'9') || (c >= L'a' && c <= L'f');
    });
}

class Menu final : public IShellExtInit, public IContextMenu {
    std::atomic<ULONG> refs{1};
    std::vector<std::wstring> paths;
    std::vector<Peer> peers;
    bool open = false;
public:
    Menu() { ++objects; }
    ~Menu() { --objects; }
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID iid, void** out) override {
        if (!out) return E_POINTER;
        *out = nullptr;
        if (iid == IID_IUnknown || iid == IID_IShellExtInit) *out = static_cast<IShellExtInit*>(this);
        else if (iid == IID_IContextMenu) *out = static_cast<IContextMenu*>(this);
        if (!*out) return E_NOINTERFACE;
        AddRef();
        return S_OK;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return ++refs; }
    ULONG STDMETHODCALLTYPE Release() override { auto n = --refs; if (!n) delete this; return n; }
    HRESULT STDMETHODCALLTYPE Initialize(PCIDLIST_ABSOLUTE, IDataObject* data, HKEY) override {
        paths.clear();
        if (!data) return E_INVALIDARG;
        FORMATETC format{CF_HDROP, nullptr, DVASPECT_CONTENT, -1, TYMED_HGLOBAL};
        STGMEDIUM medium{};
        if (FAILED(data->GetData(&format, &medium))) return E_INVALIDARG;
        HRESULT result = S_OK;
        try {
            auto drop = reinterpret_cast<HDROP>(medium.hGlobal);
            UINT count = DragQueryFileW(drop, 0xffffffff, nullptr, 0);
            if (!count || count > kMaxPaths) result = E_INVALIDARG;
            for (UINT i = 0; result == S_OK && i < count; ++i) {
                UINT size = DragQueryFileW(drop, i, nullptr, 0);
                if (!size || size > 32767) { result = E_INVALIDARG; break; }
                std::vector<wchar_t> path(size + 1);
                if (DragQueryFileW(drop, i, path.data(), size + 1) != size) { result = E_INVALIDARG; break; }
                paths.emplace_back(path.data(), size);
            }
        } catch (...) { result = E_OUTOFMEMORY; }
        ReleaseStgMedium(&medium);
        if (FAILED(result)) paths.clear();
        return result;
    }
    HRESULT STDMETHODCALLTYPE QueryContextMenu(HMENU menu, UINT index, UINT first, UINT last, UINT flags) override {
        try {
        if ((flags & CMF_DEFAULTONLY) || paths.empty() || first > last) return MAKE_HRESULT(SEVERITY_SUCCESS, 0, 0);
        peers.clear();
        open = true;
        try {
            Runtime runtime;
            JsonObject response;
            if (request(operation(L"peers"), response, 250) && response.GetNamedBoolean(L"ok", false)) {
                auto entries = response.GetNamedArray(L"peers");
                if (entries.Size() > kMaxPeers) return E_FAIL;
                for (auto const& entry : entries) {
                    auto item = entry.GetObject();
                    std::wstring id(item.GetNamedString(L"id"));
                    if (!peer_id(id)) return E_FAIL;
                    peers.push_back({id, menu_name(std::wstring(item.GetNamedString(L"name"))),
                                     item.GetNamedBoolean(L"available")});
                }
                open = false;
            }
        } catch (...) { peers.clear(); open = true; }
        if (peers.size() > last - first + 1) return E_FAIL;
        HMENU submenu = CreatePopupMenu();
        if (!submenu) return E_OUTOFMEMORY;
        const auto copy = beamto::shell_copy();
        if (open) AppendMenuW(submenu, MF_STRING, first, copy.open);
        else if (peers.empty()) AppendMenuW(submenu, MF_STRING | MF_GRAYED, first, copy.pair);
        else for (size_t i = 0; i < peers.size(); ++i) {
            auto label = peers[i].name + (peers[i].available ? L"" : L" (offline)");
            AppendMenuW(submenu, MF_STRING | (peers[i].available ? 0 : MF_GRAYED),
                        first + static_cast<UINT>(i), label.c_str());
        }
        if (!InsertMenuW(menu, index, MF_BYPOSITION | MF_POPUP, reinterpret_cast<UINT_PTR>(submenu), menu_title(copy).c_str())) {
            DestroyMenu(submenu);
            return HRESULT_FROM_WIN32(GetLastError());
        }
        return MAKE_HRESULT(SEVERITY_SUCCESS, 0, static_cast<USHORT>(std::max(size_t{1}, peers.size())));
        } catch (...) { return winrt::to_hresult(); }
    }
    HRESULT STDMETHODCALLTYPE InvokeCommand(CMINVOKECOMMANDINFO* info) override {
        try {
        if (!info || HIWORD(info->lpVerb)) return E_INVALIDARG;
        UINT index = LOWORD(info->lpVerb);
        if (open && index == 0) {
            auto app = app_path();
            if (app.empty()) return E_FAIL;
            // This explicit click is the only path that can prompt for app elevation.
            auto outcome = reinterpret_cast<INT_PTR>(ShellExecuteW(info->hwnd, L"open", app.c_str(), nullptr, nullptr, SW_SHOWNORMAL));
            return outcome > 32 ? S_OK : HRESULT_FROM_WIN32(static_cast<DWORD>(outcome));
        }
        if (index >= peers.size() || !peers[index].available) return E_INVALIDARG;
        try {
            Runtime runtime;
            auto message = operation(L"send");
            message.Insert(L"peer", JsonValue::CreateStringValue(peers[index].id));
            JsonArray selected;
            for (auto const& path : paths) selected.Append(JsonValue::CreateStringValue(path));
            message.Insert(L"paths", selected);
            JsonObject response;
            if (request(message, response, 5000) && response.GetNamedBoolean(L"ok", false)) return S_OK;
            const auto copy = beamto::shell_copy();
            auto error = response.GetNamedString(L"error", copy.open);
            MessageBoxW(info->hwnd, error.c_str(), copy.error, MB_OK | MB_ICONINFORMATION);
        } catch (...) {
            const auto copy = beamto::shell_copy();
            MessageBoxW(info->hwnd, copy.open, copy.error, MB_OK | MB_ICONINFORMATION);
        }
        return E_FAIL;
        } catch (...) { return winrt::to_hresult(); }
    }
    HRESULT STDMETHODCALLTYPE GetCommandString(UINT_PTR, UINT, UINT*, LPSTR, UINT) override { return E_NOTIMPL; }
};

class Factory final : public IClassFactory {
    std::atomic<ULONG> refs{1};
public:
    Factory() { ++objects; }
    ~Factory() { --objects; }
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID iid, void** out) override {
        if (!out) return E_POINTER;
        *out = nullptr;
        if (iid != IID_IUnknown && iid != IID_IClassFactory) return E_NOINTERFACE;
        *out = static_cast<IClassFactory*>(this);
        AddRef();
        return S_OK;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return ++refs; }
    ULONG STDMETHODCALLTYPE Release() override { auto n = --refs; if (!n) delete this; return n; }
    HRESULT STDMETHODCALLTYPE CreateInstance(IUnknown* outer, REFIID iid, void** out) override {
        if (outer) return CLASS_E_NOAGGREGATION;
        auto instance = new (std::nothrow) Menu;
        if (!instance) return E_OUTOFMEMORY;
        auto result = instance->QueryInterface(iid, out);
        instance->Release();
        return result;
    }
    HRESULT STDMETHODCALLTYPE LockServer(BOOL lock) override { if (lock) ++objects; else --objects; return S_OK; }
};
}

BOOL WINAPI DllMain(HINSTANCE instance, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) { module = instance; DisableThreadLibraryCalls(instance); }
    return TRUE;
}
STDAPI DllCanUnloadNow(void) { return objects == 0 ? S_OK : S_FALSE; }
STDAPI DllGetClassObject(REFCLSID clsid, REFIID iid, void** out) {
    if (clsid != kClass) return CLASS_E_CLASSNOTAVAILABLE;
    auto factory = new (std::nothrow) Factory;
    if (!factory) return E_OUTOFMEMORY;
    auto result = factory->QueryInterface(iid, out);
    factory->Release();
    return result;
}
