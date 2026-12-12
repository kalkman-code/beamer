#define NOMINMAX
#include <windows.h>
#include <algorithm>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <string>
#include <vector>

using CreateFn = void* (*)(const char*, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t,
                           uint32_t, uint32_t, uint32_t, const char*, const char*);
using PrepareFn = bool (*)(void*);
using SubmitFn = uint32_t (*)(void*, const void*, size_t, bool, uint64_t, uint64_t);
using PollFn = uint32_t (*)(void*);
using OpenFn = bool (*)(void*);
using CloseFn = void (*)(void*, bool);
using CompleteFn = bool (*)(void*);
using StatsFn = bool (*)(void*, uint32_t*, uint64_t*);
using DestroyFn = void (*)(void*);

struct Monitor {
    std::wstring name;
    RECT bounds{};
    bool primary{};
};

BOOL CALLBACK collect_monitor(HMONITOR handle, HDC, LPRECT bounds, LPARAM context) {
    auto* monitors = reinterpret_cast<std::vector<Monitor>*>(context);
    MONITORINFOEXW info{};
    info.cbSize = sizeof(info);
    if (GetMonitorInfoW(handle, &info))
        monitors->push_back({info.szDevice, *bounds, (info.dwFlags & MONITORINFOF_PRIMARY) != 0});
    return TRUE;
}

std::wstring quote(const std::wstring& value) {
    return L"\"" + value + L"\"";
}

bool encode_fixture(const std::wstring& ffmpeg, const std::filesystem::path& stream,
                    uint32_t width, uint32_t height) {
    std::wstring command = quote(ffmpeg) + L" -hide_banner -loglevel error -f lavfi -i "
        L"color=c=0x264050:s=" + std::to_wstring(width) + L"x" + std::to_wstring(height) +
        L":r=60 -frames:v 1 -pix_fmt yuv420p -c:v libx265 -preset ultrafast "
        L"-x265-params keyint=1:repeat-headers=1:log-level=error:pools=1:frame-threads=1 "
        L"-f hevc -y " + quote(stream.wstring());
    STARTUPINFOW startup{};
    startup.cb = sizeof(startup);
    PROCESS_INFORMATION process{};
    if (!CreateProcessW(nullptr, command.data(), nullptr, nullptr, FALSE, CREATE_NO_WINDOW,
                        nullptr, nullptr, &startup, &process)) return false;
    const DWORD waited = WaitForSingleObject(process.hProcess, 30000);
    DWORD code = 1;
    if (waited == WAIT_OBJECT_0) GetExitCodeProcess(process.hProcess, &code);
    else TerminateProcess(process.hProcess, 1);
    CloseHandle(process.hThread);
    CloseHandle(process.hProcess);
    return code == 0;
}

template<typename T>
T load_symbol(HMODULE library, const char* name) {
    return reinterpret_cast<T>(GetProcAddress(library, name));
}

bool wait_transition(CompleteFn complete, void* viewer, uint32_t timeout_ms) {
    const ULONGLONG until = GetTickCount64() + timeout_ms;
    while (GetTickCount64() < until) {
        MSG message{};
        while (PeekMessageW(&message, nullptr, 0, 0, PM_REMOVE)) {
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
        if (complete(viewer)) return true;
        Sleep(1);
    }
    return complete(viewer);
}

bool report_transition(const char* name, StatsFn stats, void* viewer, uint32_t refresh_hz) {
    uint32_t frames = 0;
    uint64_t elapsed_ns = 0;
    if (!stats(viewer, &frames, &elapsed_ns) || elapsed_ns == 0) return false;
    const double measured_hz = static_cast<double>(frames) * 1'000'000'000.0 /
                               static_cast<double>(elapsed_ns);
    std::cout << name << " dwmflush_frames=" << frames << " elapsed_ns=" << elapsed_ns
              << " measured_hz=" << measured_hz << " display_hz=" << refresh_hz << '\n';
    return frames >= 8 && measured_hz >= static_cast<double>(refresh_hz) * 0.65
        && measured_hz <= static_cast<double>(refresh_hz) * 1.4;
}

int wmain(int argc, wchar_t** argv) {
    std::cout << std::unitbuf;
    std::wcerr << std::unitbuf;
    if (argc != 4) {
        std::wcerr << L"usage: headless-viewer-smoke <dll> <gstreamer-bin> <ffmpeg>\n";
        return 2;
    }
    if (!SetDllDirectoryW(argv[2])) return 3;
    SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    HMODULE library = LoadLibraryW(argv[1]);
    if (!library) return 4;
    auto create = load_symbol<CreateFn>(library, "BHVCreate");
    auto prepare = load_symbol<PrepareFn>(library, "BHVPrepare");
    auto submit = load_symbol<SubmitFn>(library, "BHVSubmit");
    auto poll = load_symbol<PollFn>(library, "BHVPoll");
    auto open = load_symbol<OpenFn>(library, "BHVOpen");
    auto close = load_symbol<CloseFn>(library, "BHVClose");
    auto complete = load_symbol<CompleteFn>(library, "BHVTransitionComplete");
    auto stats = load_symbol<StatsFn>(library, "BHVTransitionStats");
    auto destroy = load_symbol<DestroyFn>(library, "BHVDestroy");
    if (!create || !prepare || !submit || !poll || !open || !close || !complete || !stats || !destroy)
        return 5;

    std::vector<Monitor> monitors;
    EnumDisplayMonitors(nullptr, nullptr, collect_monitor, reinterpret_cast<LPARAM>(&monitors));
    if (monitors.empty()) return 6;
    auto chosen = monitors.end();
    DEVMODEW mode{};
    for (auto monitor = monitors.begin(); monitor != monitors.end(); ++monitor) {
        DEVMODEW candidate{};
        candidate.dmSize = sizeof(candidate);
        if (!EnumDisplaySettingsW(monitor->name.c_str(), ENUM_CURRENT_SETTINGS, &candidate)
                || candidate.dmPelsWidth == 0 || candidate.dmPelsHeight == 0
                || candidate.dmDisplayFrequency < 30) continue;
        if (chosen == monitors.end() || candidate.dmDisplayFrequency > mode.dmDisplayFrequency
                || (candidate.dmDisplayFrequency == mode.dmDisplayFrequency
                    && monitor->primary && !chosen->primary)) {
            chosen = monitor;
            mode = candidate;
        }
    }
    if (chosen == monitors.end()) return 7;
    const uint32_t width = mode.dmPelsWidth;
    const uint32_t height = mode.dmPelsHeight;
    const uint32_t refresh = mode.dmDisplayFrequency;
    const RECT bounds = chosen->bounds;
    if (static_cast<uint32_t>(bounds.right - bounds.left) != width
            || static_cast<uint32_t>(bounds.bottom - bounds.top) != height) {
        std::wcerr << L"exact_output_bounds_mismatch bounds=" << bounds.right - bounds.left << L'x'
                   << bounds.bottom - bounds.top << L" mode=" << width << L'x' << height << L'\n';
        return 8;
    }

    wchar_t temp[MAX_PATH]{};
    if (!GetTempPathW(MAX_PATH, temp)) return 9;
    const auto stream = std::filesystem::path(temp) / L"beamer-headless-viewer-synthetic.hevc";
    constexpr uint32_t scale = 1;
    if (!encode_fixture(argv[3], stream, width, height)) return 10;
    std::ifstream input(stream, std::ios::binary);
    std::vector<uint8_t> access_unit((std::istreambuf_iterator<char>(input)), {});
    std::error_code ignored;
    std::filesystem::remove(stream, ignored);
    if (access_unit.empty() || access_unit.size() > 4 * 1024 * 1024) return 11;

    std::string output;
    output.reserve(chosen->name.size());
    for (const wchar_t character : chosen->name) {
        if (character < 0 || character > 0x7f) return 7;
        output.push_back(static_cast<char>(character));
    }
    std::cout << "fixture=synthetic_hevc_idr output=" << output << " pixels=" << width << 'x' << height
              << " stream=" << width / scale << 'x' << height / scale << " scale=" << scale
              << " refresh_hz=" << refresh << " bytes=" << access_unit.size() << '\n';
    void* viewer = create(output.c_str(), width, height, scale, 0, 0, width, height, 60, "hevc", "right");
    if (!viewer) return 12;
    bool success = prepare(viewer);
    if (success) {
        success = submit(viewer, access_unit.data(), access_unit.size(), true, 1'000'000'000, 1) == 1;
        const ULONGLONG deadline = GetTickCount64() + 8000;
        while (success && GetTickCount64() < deadline && poll(viewer) != 6) {
            MSG message{};
            while (PeekMessageW(&message, nullptr, 0, 0, PM_REMOVE)) {
                TranslateMessage(&message);
                DispatchMessageW(&message);
            }
            Sleep(1);
        }
        success = success && poll(viewer) == 6;
        if (success) std::cout << "decoded_idr=ready d3d11_present_gpu_fence=complete flags=" << poll(viewer) << '\n';
    }
    if (success) success = open(viewer) && wait_transition(complete, viewer, 2000);
    if (success) success = report_transition("open", stats, viewer, refresh);
    if (success) {
        close(viewer, false);
        const bool close_finished = wait_transition(complete, viewer, 2000);
        if (close_finished) success = report_transition("close", stats, viewer, refresh);
        else success = false;
    } else {
        close(viewer, true);
    }
    destroy(viewer);

    if (success) {
        void* emergency = create(output.c_str(), width, height, scale, 0, 0, width, height,
                                 60, "hevc", "right");
        success = emergency && prepare(emergency)
            && submit(emergency, access_unit.data(), access_unit.size(), true, 2'000'000'000, 1) == 1;
        const ULONGLONG deadline = GetTickCount64() + 8000;
        while (success && GetTickCount64() < deadline && poll(emergency) != 6) {
            MSG message{};
            while (PeekMessageW(&message, nullptr, 0, 0, PM_REMOVE)) {
                TranslateMessage(&message);
                DispatchMessageW(&message);
            }
            Sleep(1);
        }
        success = success && poll(emergency) == 6 && open(emergency);
        Sleep(8);
        const ULONGLONG close_started = GetTickCount64();
        if (emergency) close(emergency, true);
        const ULONGLONG close_ms = GetTickCount64() - close_started;
        success = success && complete(emergency) && close_ms <= 250;
        std::cout << "emergency_close_during_open=" << (success ? "complete" : "failed")
                  << " elapsed_ms=" << close_ms << '\n';
        if (emergency) destroy(emergency);
    }
    FreeLibrary(library);
    return success ? 0 : 13;
}
