#define BEAMTO_NATIVE_TEST
#include "beamto.cpp"
#include <cstring>
#include <iostream>
#include <stdexcept>
#include <thread>

namespace {
void check(bool condition, char const* message) {
    if (!condition) throw std::runtime_error(message);
}

class Selection final : public IDataObject {
    UINT count;
public:
    explicit Selection(UINT items = 2) : count(items) {}
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID iid, void** out) override {
        if (!out) return E_POINTER;
        *out = nullptr;
        if (iid != IID_IUnknown && iid != IID_IDataObject) return E_NOINTERFACE;
        *out = static_cast<IDataObject*>(this);
        return S_OK;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return 1; }
    ULONG STDMETHODCALLTYPE Release() override { return 1; }
    HRESULT STDMETHODCALLTYPE GetData(FORMATETC* format, STGMEDIUM* medium) override {
        if (!format || !medium || format->cfFormat != CF_HDROP) return DV_E_FORMATETC;
        std::wstring paths;
        for (UINT i = 0; i < count; ++i) {
            paths += L"C:\\Synthetic Beam to\\" + std::to_wstring(i) + L".txt";
            paths += L'\0';
        }
        paths += L'\0';
        auto size = sizeof(DROPFILES) + paths.size() * sizeof(wchar_t);
        auto global = GlobalAlloc(GHND, size);
        if (!global) return E_OUTOFMEMORY;
        auto data = GlobalLock(global);
        if (!data) { GlobalFree(global); return E_OUTOFMEMORY; }
        auto drop = static_cast<DROPFILES*>(data);
        drop->pFiles = sizeof(DROPFILES);
        drop->fWide = TRUE;
        std::memcpy(static_cast<BYTE*>(data) + sizeof(DROPFILES), paths.data(), paths.size() * sizeof(wchar_t));
        GlobalUnlock(global);
        *medium = {};
        medium->tymed = TYMED_HGLOBAL;
        medium->hGlobal = global;
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE GetDataHere(FORMATETC*, STGMEDIUM*) override { return E_NOTIMPL; }
    HRESULT STDMETHODCALLTYPE QueryGetData(FORMATETC*) override { return E_NOTIMPL; }
    HRESULT STDMETHODCALLTYPE GetCanonicalFormatEtc(FORMATETC*, FORMATETC*) override { return E_NOTIMPL; }
    HRESULT STDMETHODCALLTYPE SetData(FORMATETC*, STGMEDIUM*, BOOL) override { return E_NOTIMPL; }
    HRESULT STDMETHODCALLTYPE EnumFormatEtc(DWORD, IEnumFORMATETC**) override { return E_NOTIMPL; }
    HRESULT STDMETHODCALLTYPE DAdvise(FORMATETC*, DWORD, IAdviseSink*, DWORD*) override { return OLE_E_ADVISENOTSUPPORTED; }
    HRESULT STDMETHODCALLTYPE DUnadvise(DWORD) override { return OLE_E_ADVISENOTSUPPORTED; }
    HRESULT STDMETHODCALLTYPE EnumDAdvise(IEnumSTATDATA**) override { return OLE_E_ADVISENOTSUPPORTED; }
};

class Server {
    Handle pipe;
    std::thread worker;
public:
    std::string incoming;
    explicit Server(std::string reply) : pipe(INVALID_HANDLE_VALUE) {
        auto name = L"\\\\.\\pipe\\Beamer.BeamTo.Test." + std::to_wstring(GetCurrentProcessId());
        pipe.value = CreateNamedPipeW(name.c_str(), PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE,
            PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
            1, 65536, 65536, 0, nullptr);
        if (pipe.value == INVALID_HANDLE_VALUE) {
            auto error = GetLastError();
            throw std::runtime_error("Create synthetic pipe failed (Win32 " + std::to_string(error) + ")");
        }
        worker = std::thread([this, reply] {
            if (!ConnectNamedPipe(pipe.value, nullptr) && GetLastError() != ERROR_PIPE_CONNECTED) return;
            char buffer[4096];
            DWORD count{};
            while (incoming.find('\n') == std::string::npos && incoming.size() <= kMaxFrame) {
                if (!ReadFile(pipe.value, buffer, sizeof(buffer), &count, nullptr) || !count) return;
                incoming.append(buffer, count);
            }
            if (!WriteFile(pipe.value, reply.data(), static_cast<DWORD>(reply.size()), &count, nullptr)) return;
            FlushFileBuffers(pipe.value);
            DisconnectNamedPipe(pipe.value);
        });
    }
    void finish() {
        if (worker.joinable()) {
            CancelSynchronousIo(worker.native_handle());
            worker.join();
        }
        if (pipe.value != INVALID_HANDLE_VALUE) {
            CloseHandle(pipe.value);
            pipe.value = INVALID_HANDLE_VALUE;
        }
    }
    ~Server() { finish(); }
};

struct Popup {
    HMENU value = CreatePopupMenu();
    ~Popup() { DestroyMenu(value); }
};

std::wstring text(HMENU menu, UINT index) {
    wchar_t buffer[1024]{};
    GetMenuStringW(menu, index, buffer, 1024, MF_BYPOSITION);
    return buffer;
}

void selected(Menu& menu) {
    Selection data;
    check(menu.Initialize(nullptr, &data, nullptr) == S_OK, "Initialise multiselection");
}

void actual_dll_exports() {
    std::vector<wchar_t> executable(32768);
    auto size = GetModuleFileNameW(nullptr, executable.data(), static_cast<DWORD>(executable.size()));
    check(size != 0 && size < executable.size(), "Locate native test executable");
    std::wstring filename(executable.data(), size);
    filename = filename.substr(0, filename.find_last_of(L"\\/") + 1) + L"BeamerShell.dll";
    HMODULE library = LoadLibraryExW(filename.c_str(), nullptr,
        LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);
    check(library != nullptr, "Load production shell DLL");
    try {
        auto getClass = reinterpret_cast<LPFNGETCLASSOBJECT>(GetProcAddress(library, "DllGetClassObject"));
        auto canUnload = reinterpret_cast<LPFNCANUNLOADNOW>(GetProcAddress(library, "DllCanUnloadNow"));
        check(getClass && canUnload, "Exact undecorated COM exports");
        check(canUnload() == S_OK, "Fresh DLL can unload");
        IClassFactory* factory{};
        check(getClass(kClass, IID_IClassFactory, reinterpret_cast<void**>(&factory)) == S_OK,
              "Production class factory");
        IContextMenu* menu{};
        auto created = factory->CreateInstance(nullptr, IID_IContextMenu, reinterpret_cast<void**>(&menu));
        factory->Release();
        check(created == S_OK, "Production menu interface");
        auto busy = canUnload();
        menu->Release();
        check(busy == S_FALSE && canUnload() == S_OK, "Production COM object lifetime");
    } catch (...) {
        FreeLibrary(library);
        throw;
    }
    FreeLibrary(library);
}
}

int main() {
    try {
        Runtime runtime;
        actual_dll_exports();
        const auto copy = beamto::shell_copy();
        const auto german = beamto::shell_copy(MAKELANGID(LANG_GERMAN, SUBLANG_DEFAULT));
        check(std::wstring(german.menu) == L"Mit Beamer senden", "German shell menu label");
        {
            Menu menu;
            selected(menu);
            Popup popup;
            check(SUCCEEDED(menu.QueryContextMenu(popup.value, 0, 10, 100, CMF_NORMAL)), "Missing app menu");
            auto submenu = GetSubMenu(popup.value, 0);
            check(text(popup.value, 0) == menu_title(copy) && text(submenu, 0) == copy.open, "Missing app recovery item");
        }
        {
            Menu menu;
            selected(menu);
            Popup popup;
            Server server("{\"ok\":true,\"peers\":[]}\n");
            check(SUCCEEDED(menu.QueryContextMenu(popup.value, 0, 10, 100, CMF_NORMAL)), "Empty pairs menu");
            server.finish();
            auto submenu = GetSubMenu(popup.value, 0);
            check(text(submenu, 0) == copy.pair, "Empty pairs label");
            check((GetMenuState(submenu, 0, MF_BYPOSITION) & MF_GRAYED) != 0, "Empty pairs disabled");
        }
        {
            Menu menu;
            selected(menu);
            Popup popup;
            Server server("{\"ok\":true,\"peers\":["
                          "{\"id\":\"70707070707070707070707070707070\",\"name\":\"Desk & PC\",\"available\":true},"
                          "{\"id\":\"71717171717171717171717171717171\",\"name\":\"Portable\",\"available\":false}]}\n");
            auto result = menu.QueryContextMenu(popup.value, 0, 10, 100, CMF_NORMAL);
            check(SUCCEEDED(result) && HRESULT_CODE(result) == 2, "Reserve both peer command IDs");
            server.finish();
            auto submenu = GetSubMenu(popup.value, 0);
            check(text(submenu, 0) == L"Desk && PC", "Machine ampersand escaped");
            check(text(submenu, 1) == L"Portable (offline)", "Offline label");
            check((GetMenuState(submenu, 1, MF_BYPOSITION) & MF_GRAYED) != 0, "Offline disabled");
            Server send("{\"ok\":true,\"transfer\":\"synthetic\"}\n");
            CMINVOKECOMMANDINFO invocation{};
            invocation.cbSize = sizeof(invocation);
            invocation.lpVerb = MAKEINTRESOURCEA(0);
            check(menu.InvokeCommand(&invocation) == S_OK, "Send selected files");
            send.finish();
            auto sent = JsonObject::Parse(winrt::to_hstring(send.incoming));
            check(sent.GetNamedString(L"op") == L"send" && sent.GetNamedArray(L"paths").Size() == 2,
                  "Send contains exactly the selected files");
            check(sent.GetNamedString(L"peer") == L"70707070707070707070707070707070", "Send selected peer ID");
        }
        {
            Menu menu;
            selected(menu);
            Popup popup;
            Server server("not JSON\n");
            check(SUCCEEDED(menu.QueryContextMenu(popup.value, 0, 10, 100, CMF_NORMAL)), "Malformed app recovery");
            server.finish();
            check(text(GetSubMenu(popup.value, 0), 0) == copy.open, "Malformed response recovery item");
        }
        {
            Selection tooMany(257);
            Menu menu;
            check(menu.Initialize(nullptr, &tooMany, nullptr) == E_INVALIDARG, "Selection limit");
        }
        std::cout << "PASS: production DLL exports and COM lifetime; native Beam to fallback, empty pairs, live menu, offline state, multiselection IPC, malformed response, selection limit\n";
        return 0;
    } catch (std::exception const& error) {
        std::cerr << "FAIL: " << error.what() << "\n";
    } catch (winrt::hresult_error const& error) {
        std::cerr << "FAIL: " << winrt::to_string(error.message()) << "\n";
    }
    return 1;
}
