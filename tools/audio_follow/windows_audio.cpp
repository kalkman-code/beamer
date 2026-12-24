#define NOMINMAX
#include <windows.h>
#include <audioclient.h>
#include <audiopolicy.h>
#include "local_playback_target.h"
#include "speaker_mute.h"
#include <map>
#include <memory>
#include <set>
#include <avrt.h>
#include <audioclientactivationparams.h>
#include <endpointvolume.h>
#include <mmdeviceapi.h>
#include <mmsystem.h>
#include <ksmedia.h>
#include <functiondiscoverykeys_devpkey.h>
#include <wrl.h>
#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <fcntl.h>
#include <io.h>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

using Microsoft::WRL::ComPtr;
using Microsoft::WRL::RuntimeClass;
using Microsoft::WRL::RuntimeClassFlags;
using Microsoft::WRL::ClassicCom;
using Microsoft::WRL::FtmBase;

struct TimerPeriod {
    TimerPeriod() {
        if (timeBeginPeriod(1) != TIMERR_NOERROR) throw std::runtime_error("1 ms timer request");
    }
    ~TimerPeriod() { timeEndPeriod(1); }
};

struct AudioTask {
    HANDLE handle;
    AudioTask() {
        DWORD index = 0;
        handle = AvSetMmThreadCharacteristicsW(L"Pro Audio", &index);
        if (!handle) throw std::runtime_error("audio scheduling request");
    }
    ~AudioTask() { if (handle) AvRevertMmThreadCharacteristics(handle); }
    void close() {
        HANDLE owned = handle;
        handle = nullptr;
        if (!AvRevertMmThreadCharacteristics(owned)) throw std::runtime_error("audio scheduling release");
    }
};

static void check(HRESULT hr, const char* stage) {
    if (FAILED(hr)) {
        std::fprintf(stderr, "{\"stage\":\"%s\",\"hresult\":\"0x%08lX\"}\n", stage, (unsigned long)hr);
        throw std::runtime_error(stage);
    }
}

class Activation final : public RuntimeClass<RuntimeClassFlags<ClassicCom>, FtmBase,
                                             IActivateAudioInterfaceCompletionHandler> {
public:
    HANDLE done = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    HRESULT result = E_PENDING;
    ComPtr<IAudioClient> client;
    ~Activation() { if (done) CloseHandle(done); }
    STDMETHOD(ActivateCompleted)(IActivateAudioInterfaceAsyncOperation* operation) override {
        ComPtr<IUnknown> object;
        HRESULT activated = E_FAIL;
        result = operation->GetActivateResult(&activated, &object);
        if (SUCCEEDED(result)) result = activated;
        if (SUCCEEDED(result)) result = object.As(&client);
        SetEvent(done);
        return S_OK;
    }
};

static WAVEFORMATEX format(DWORD rate) {
    WAVEFORMATEX f{};
    f.wFormatTag = WAVE_FORMAT_PCM;
    f.nChannels = 2;
    f.nSamplesPerSec = rate;
    f.wBitsPerSample = 16;
    f.nBlockAlign = 4;
    f.nAvgBytesPerSec = rate * 4;
    return f;
}

static WAVEFORMATEXTENSIBLE capture_format(DWORD rate) {
    WAVEFORMATEXTENSIBLE f{};
    f.Format.wFormatTag = WAVE_FORMAT_EXTENSIBLE;
    f.Format.nChannels = 8;
    f.Format.nSamplesPerSec = rate;
    f.Format.wBitsPerSample = 16;
    f.Format.nBlockAlign = 16;
    f.Format.nAvgBytesPerSec = rate * 16;
    f.Format.cbSize = 22;
    f.Samples.wValidBitsPerSample = 16;
    f.dwChannelMask = 0x63f; // FL, FR, centre, LFE, back L/R, side L/R.
    f.SubFormat = KSDATAFORMAT_SUBTYPE_PCM;
    return f;
}

static void downmix_capture(const short* input, short* stereo, UINT32 frames) {
    constexpr double surround = 0.7071067811865476;
    for (UINT32 i = 0; i < frames; ++i) {
        const short* sample = input + i * 8;
        // The stereo capture format attenuated a known stereo source on a 7.1 endpoint.
        // Keep the front pair at unity, fold speech/surrounds at -3 dB, and omit LFE.
        const double left = sample[0] + surround * (sample[2] + sample[4] + sample[6]);
        const double right = sample[1] + surround * (sample[2] + sample[5] + sample[7]);
        stereo[i * 2] = static_cast<short>(std::clamp(std::lround(left), -32768L, 32767L));
        stereo[i * 2 + 1] = static_cast<short>(std::clamp(std::lround(right), -32768L, 32767L));
    }
}

static void output(const void* data, size_t bytes) {
    if (std::fwrite(data, 1, bytes, stdout) != bytes) throw std::runtime_error("pipe write");
}

struct ProcessWatch {
    HANDLE handle;
    explicit ProcessWatch(DWORD pid) : handle(pid ? OpenProcess(SYNCHRONIZE, FALSE, pid) : nullptr) {
        if (pid && !handle) throw std::runtime_error("capture process watch");
    }
    ~ProcessWatch() { if (handle) CloseHandle(handle); }
    bool alive() const { return !handle || WaitForSingleObject(handle, 0) == WAIT_TIMEOUT; }
};

static AUDIOCLIENT_ACTIVATION_PARAMS capture_request(DWORD pid, DWORD owner, bool excludeTree) {
    if (excludeTree && (!owner || pid != owner))
        throw std::runtime_error("all-app capture must exclude its owner");
    AUDIOCLIENT_ACTIVATION_PARAMS params{};
    params.ActivationType = AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK;
    params.ProcessLoopbackParams.TargetProcessId = pid;
    params.ProcessLoopbackParams.ProcessLoopbackMode = excludeTree
        ? PROCESS_LOOPBACK_MODE_EXCLUDE_TARGET_PROCESS_TREE
        : PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE;
    return params;
}

static ComPtr<IMMDeviceEnumerator> endpoints();
static std::string utf8(const wchar_t* text);
static std::string json_string(const std::string& text);
static void write_endpoint_json(std::string result);

static std::string endpoint_id(IMMDevice* endpoint) {
    if (!endpoint) return {};
    LPWSTR raw_id = nullptr;
    check(endpoint->GetId(&raw_id), "endpoint id");
    std::string id = utf8(raw_id);
    CoTaskMemFree(raw_id);
    return id;
}

static HRESULT default_endpoint(IMMDeviceEnumerator* enumerator, EDataFlow flow, IMMDevice** device) {
    if (flow == eCapture) {
        // Match capture-mic-live: fall back only if Windows has no communications endpoint.
        if (SUCCEEDED(enumerator->GetDefaultAudioEndpoint(eCapture, eCommunications, device)))
            return S_OK;
    }
    return enumerator->GetDefaultAudioEndpoint(flow, eConsole, device);
}

// Process loopback is upstream of the programme's render session. Pin the
// session itself, never the default endpoint or a similarly named application.
struct RenderSessionVolume {
    ComPtr<ISimpleAudioVolume> volume;
    bool get(float& level, bool& mute) {
        BOOL muted = FALSE;
        if (!volume || FAILED(volume->GetMute(&muted)) || FAILED(volume->GetMasterVolume(&level))) return false;
        mute = muted != FALSE;
        return true;
    }
    bool set_level(float level) { return SUCCEEDED(volume->SetMasterVolume(level, nullptr)); }
    bool set_mute(bool mute) { return SUCCEEDED(volume->SetMute(mute ? TRUE : FALSE, nullptr)); }
};

struct SessionMute {
    SessionLevel<RenderSessionVolume> level;
    explicit SessionMute(RenderSessionVolume volume) : level(volume) {}
    static std::unique_ptr<SessionMute> try_create(IAudioSessionControl* session, unsigned char percent) {
        RenderSessionVolume volume;
        if (FAILED(session->QueryInterface(IID_PPV_ARGS(&volume.volume))) || !volume.volume) return nullptr;
        auto held = std::make_unique<SessionMute>(volume);
        // The destructor puts back whatever a partial change managed to set.
        return held->level.apply(percent) ? std::move(held) : nullptr;
    }
    ~SessionMute() { level.restore(); }
};

// EOF or capture exit restores the sessions even if the sender disappears.
// Re-enumerate on device changes, holding each original session only once.
static void local_playback(DWORD capturePid, DWORD sourcePid, unsigned char percent) {
    ProcessWatch capture(capturePid), source(sourcePid);
    const HANDLE pipe = GetStdHandle(STD_INPUT_HANDLE);
    if (GetFileType(pipe) != FILE_TYPE_PIPE) throw std::runtime_error("local playback control pipe");
    auto enumerator = endpoints();
    std::map<std::wstring, std::unique_ptr<SessionMute>> owned;
    while (capture.alive() && source.alive()) {
        DWORD available = 0;
        if (!PeekNamedPipe(pipe, nullptr, 0, nullptr, &available, nullptr)) return;
        if (available) {
            // One byte per change. Only the newest level matters.
            unsigned char levels[64];
            DWORD read = 0;
            if (!ReadFile(pipe, levels, std::min<DWORD>(available, sizeof(levels)), &read, nullptr) || !read) return;
            if (levels[read - 1] < 100 && levels[read - 1] != percent) {
                percent = levels[read - 1];
                for (auto& session : owned) session.second->level.apply(percent);
            }
        }
        ComPtr<IMMDeviceCollection> devices;
        if (FAILED(enumerator->EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE, &devices)) || !devices) {
            if (WaitForSingleObject(capture.handle, 200) != WAIT_TIMEOUT) return;
            continue;
        }
        UINT count = 0;
        if (FAILED(devices->GetCount(&count))) {
            if (WaitForSingleObject(capture.handle, 200) != WAIT_TIMEOUT) return;
            continue;
        }
        std::set<std::wstring> current;
        for (UINT i = 0; i < count; ++i) {
            ComPtr<IMMDevice> device;
            ComPtr<IAudioSessionManager2> manager;
            ComPtr<IAudioSessionEnumerator> sessions;
            int n = 0;
            if (FAILED(devices->Item(i, &device)) ||
                FAILED(device->Activate(__uuidof(IAudioSessionManager2), CLSCTX_ALL, nullptr,
                                        reinterpret_cast<void**>(manager.GetAddressOf()))) ||
                FAILED(manager->GetSessionEnumerator(&sessions)) || FAILED(sessions->GetCount(&n))) continue;
            for (int j = 0; j < n; ++j) {
                ComPtr<IAudioSessionControl> session;
                ComPtr<IAudioSessionControl2> detail;
                DWORD pid = 0;
                LPWSTR raw = nullptr;
                // AUDCLNT_S_NO_SINGLE_PROCESS means shared ownership. Skip it.
                if (FAILED(sessions->GetSession(j, &session)) || FAILED(session.As(&detail)) ||
                    detail->GetProcessId(&pid) != S_OK || pid != sourcePid ||
                    FAILED(detail->GetSessionInstanceIdentifier(&raw)) || !raw) continue;
                std::wstring key(raw);
                CoTaskMemFree(raw);
                current.insert(key);
                if (owned.count(key) || !source.alive() || !capture.alive()) continue;
                if (auto mute = SessionMute::try_create(session.Get(), percent)) {
                    owned.emplace(key, std::move(mute));
                }
            }
        }
        for (auto it = owned.begin(); it != owned.end();) {
            if (!current.count(it->first)) it = owned.erase(it);
            else ++it;
        }
        if (WaitForSingleObject(capture.handle, 200) != WAIT_TIMEOUT) return;
    }
}

static std::wstring endpoint_name(const char* endpoint_id) {
    int size = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, endpoint_id, -1, nullptr, 0);
    if (size <= 1 || size > 513) throw std::runtime_error("invalid output id");
    std::wstring id(size, L'\0');
    if (!MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, endpoint_id, -1, id.data(), size))
        throw std::runtime_error("output id conversion");
    id.resize(size - 1);
    return id;
}

static const GUID BEAMER_MUTE = {0x6f0d6a52, 0x3c1b, 0x4c5e, {0x9a, 0x57, 0x21, 0x8e, 0x4b, 0x70, 0xd3, 0x16}};

class MuteNotice : public RuntimeClass<RuntimeClassFlags<ClassicCom>, IAudioEndpointVolumeCallback> {
public:
    std::atomic<bool> released{false};
    STDMETHODIMP OnNotify(PAUDIO_VOLUME_NOTIFICATION_DATA change) override {
        if (change && !change->bMuted && !IsEqualGUID(change->guidEventContext, BEAMER_MUTE)) released = true;
        return S_OK;
    }
};

class SpeakerEndpoint {
    std::wstring id;
    ComPtr<IMMDevice> device;
    ComPtr<IAudioEndpointVolume> volume;
    ComPtr<MuteNotice> notice;
    void close() {
        if (volume && notice) volume->UnregisterControlChangeNotify(notice.Get());
        volume.Reset();
        notice.Reset();
    }
public:
    explicit SpeakerEndpoint(std::wstring endpoint) : id(std::move(endpoint)) {}
    ~SpeakerEndpoint() { close(); }
    bool active() {
        DWORD state = 0;
        ComPtr<IMMDevice> found;
        if (!device && SUCCEEDED(endpoints()->GetDevice(id.c_str(), &found))) device = found;
        return device && SUCCEEDED(device->GetState(&state)) && state == DEVICE_STATE_ACTIVE;
    }
    bool open() {
        close();
        device.Reset();
        ComPtr<IMMEndpoint> description;
        EDataFlow flow;
        if (!active() || FAILED(device.As(&description)) || FAILED(description->GetDataFlow(&flow)) || flow != eRender)
            return false;
        ComPtr<IAudioEndpointVolume> opened;
        if (FAILED(device->Activate(__uuidof(IAudioEndpointVolume), CLSCTX_ALL, nullptr,
                                    reinterpret_cast<void**>(opened.GetAddressOf())))) return false;
        auto watch = Microsoft::WRL::Make<MuteNotice>();
        if (!watch || FAILED(opened->RegisterControlChangeNotify(watch.Get()))) return false;
        volume = opened;
        notice = watch;
        return true;
    }
    bool get(float& level, bool& muted) {
        BOOL value = FALSE;
        if (!volume || FAILED(volume->GetMute(&value)) || FAILED(volume->GetMasterVolumeLevelScalar(&level))) return false;
        muted = value != FALSE;
        return true;
    }
    bool set_mute(bool muted) { return volume && SUCCEEDED(volume->SetMute(muted ? TRUE : FALSE, &BEAMER_MUTE)); }
    bool released() const { return notice && notice->released; }
};

static void write_mute_result(bool undone) {
    write_endpoint_json(undone ? "{\"undone\":true}" : "{\"undone\":false}");
}

static std::wstring mute_mark() {
    std::vector<wchar_t> path(32768);
    const DWORD length = GetEnvironmentVariableW(L"BEAMER_MUTE_MARK", path.data(), static_cast<DWORD>(path.size()));
    return length < path.size() ? std::wstring(path.data(), length) : std::wstring();
}

static bool finish_speaker_mute(SpeakerMute<SpeakerEndpoint>& mute, const std::wstring& mark) {
    const bool undone = mute.finish();
    if (undone && !mark.empty()) DeleteFileW(mark.c_str());
    return undone;
}

static void hold_speaker_mute() {
    const std::wstring mark = mute_mark();
    const HANDLE pipe = GetStdHandle(STD_INPUT_HANDLE);
    if (GetFileType(pipe) != FILE_TYPE_PIPE) throw std::runtime_error("speaker mute control pipe");
    ComPtr<IMMDevice> current;
    check(endpoints()->GetDefaultAudioEndpoint(eRender, eConsole, &current), "mute endpoint");
    const std::string id = endpoint_id(current.Get());
    SpeakerEndpoint endpoint(endpoint_name(id.c_str()));
    SpeakerMute<SpeakerEndpoint> mute(endpoint);
    if (!mute.begin()) {
        write_endpoint_json("{\"muted\":false}");
        return;
    }
    char level[32];
    std::snprintf(level, sizeof(level), "%.6f", mute.level());
    try {
        write_endpoint_json("{\"muted\":true,\"id\":" + json_string(id) + ",\"level\":" + level + "}");
    } catch (...) {
        finish_speaker_mute(mute, mark);
        throw;
    }
    DWORD available = 0;
    while (PeekNamedPipe(pipe, nullptr, 0, nullptr, &available, nullptr) && !available && mute.poll()) Sleep(50);
    write_mute_result(finish_speaker_mute(mute, mark));
}

static void undo_saved_mute(const char* endpoint_id, const char* saved_level) {
    char* end = nullptr;
    const float level = std::strtof(saved_level, &end);
    if (end == saved_level || *end || !(level >= 0 && level <= 1)) throw std::runtime_error("invalid saved level");
    SpeakerEndpoint endpoint(endpoint_name(endpoint_id));
    write_mute_result(undo_speaker_mute(endpoint, level));
}

static void capture(DWORD pid, DWORD rate, DWORD seconds, DWORD owner = 0, bool excludeTree = false) {
    auto params = capture_request(pid, owner, excludeTree);
    ProcessWatch source(owner ? pid : 0), parent(owner);
    if (!source.alive() || !parent.alive()) throw std::runtime_error("capture process exited");
    auto callback = Microsoft::WRL::Make<Activation>();
    if (!callback || !callback->done) throw std::runtime_error("activation event");
    PROPVARIANT variant{};
    variant.vt = VT_BLOB;
    variant.blob.cbSize = sizeof(params);
    variant.blob.pBlobData = reinterpret_cast<BYTE*>(&params);
    ComPtr<IActivateAudioInterfaceAsyncOperation> operation;
    check(ActivateAudioInterfaceAsync(VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK, __uuidof(IAudioClient),
                                     &variant, callback.Get(), &operation), "ActivateAudioInterfaceAsync");
    if (WaitForSingleObject(callback->done, 5000) != WAIT_OBJECT_0)
        throw std::runtime_error("activation timeout");
    check(callback->result, "GetActivateResult");
    auto client = callback->client;
    auto f = capture_format(rate);
    check(client->Initialize(AUDCLNT_SHAREMODE_SHARED,
          AUDCLNT_STREAMFLAGS_LOOPBACK | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM |
          AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY, 200000, 0, &f.Format, nullptr), "capture Initialize");
    ComPtr<IAudioCaptureClient> reader;
    check(client->GetService(IID_PPV_ARGS(&reader)), "capture GetService");
    check(client->Start(), "capture Start");
    std::fprintf(stderr, "{\"activation\":\"process-loopback\",\"mode\":\"%s\",\"pid\":%lu,\"rate\":%lu,\"capture_channels\":8,\"output_channels\":2}\n", excludeTree ? "exclude-tree" : "include-tree", pid, rate);
    const ULONGLONG end = GetTickCount64() + seconds * 1000;
    while (owner ? source.alive() && parent.alive() : GetTickCount64() < end) {
        UINT32 count = 0;
        check(reader->GetNextPacketSize(&count), "GetNextPacketSize");
        if (!count) { Sleep(1); continue; }
        BYTE* data = nullptr;
        DWORD flags = 0;
        UINT64 position = 0, qpc = 0;
        check(reader->GetBuffer(&data, &count, &flags, &position, &qpc), "GetBuffer");
        // WASAPI reports QPC timestamps in 100 ns units, not raw counter ticks.
        UINT64 ns = qpc * 100;
        output(&ns, sizeof(ns));
        output(&count, sizeof(count));
        output(&flags, sizeof(flags));
        std::vector<short> stereo(count * 2);
        if (!(flags & AUDCLNT_BUFFERFLAGS_SILENT))
            downmix_capture(reinterpret_cast<const short*>(data), stereo.data(), count);
        output(stereo.data(), stereo.size() * sizeof(short));
        check(reader->ReleaseBuffer(count), "ReleaseBuffer");
        std::fflush(stdout);
    }
    check(client->Stop(), "capture Stop");
}

static void capture_mic(DWORD rate, DWORD owner, const char* expected, bool selected) {
    ProcessWatch parent(owner);
    if (!parent.alive()) throw std::runtime_error("capture process exited");
    auto enumerator = endpoints();
    ComPtr<IMMDevice> endpoint;
    if (selected) {
        ComPtr<IMMDeviceCollection> inputs;
        check(enumerator->EnumAudioEndpoints(eCapture, DEVICE_STATE_ACTIVE, &inputs), "mic endpoints");
        UINT count = 0;
        check(inputs->GetCount(&count), "mic endpoint count");
        for (UINT index = 0; index < count; ++index) {
            ComPtr<IMMDevice> candidate;
            check(inputs->Item(index, &candidate), "mic endpoint");
            if (endpoint_id(candidate.Get()) == expected) {
                endpoint = candidate;
                break;
            }
        }
        if (!endpoint) throw std::runtime_error("selected microphone unavailable");
    } else {
        check(default_endpoint(enumerator.Get(), eCapture, &endpoint), "mic capture endpoint");
        if (expected && endpoint_id(endpoint.Get()) != expected)
            throw std::runtime_error("default microphone changed");
    }
    ComPtr<IAudioClient> client;
    check(endpoint->Activate(__uuidof(IAudioClient), CLSCTX_ALL, nullptr, &client), "mic capture Activate");
    auto f = format(rate);
    check(client->Initialize(AUDCLNT_SHAREMODE_SHARED,
          AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY,
          200000, 0, &f, nullptr), "mic capture Initialize");
    ComPtr<IAudioCaptureClient> reader;
    check(client->GetService(IID_PPV_ARGS(&reader)), "mic capture GetService");
    check(client->Start(), "mic capture Start");
    std::fprintf(stderr, "{\"activation\":\"mic-capture\",\"rate\":%lu,\"output_channels\":2}\n", rate);
    std::fflush(stderr);
    while (parent.alive()) {
        UINT32 count = 0;
        check(reader->GetNextPacketSize(&count), "mic GetNextPacketSize");
        if (!count) { Sleep(1); continue; }
        BYTE* data = nullptr;
        DWORD flags = 0;
        UINT64 position = 0, qpc = 0;
        check(reader->GetBuffer(&data, &count, &flags, &position, &qpc), "mic GetBuffer");
        UINT64 ns = qpc * 100;
        output(&ns, sizeof(ns));
        output(&count, sizeof(count));
        output(&flags, sizeof(flags));
        std::vector<short> stereo(count * 2);
        if (!(flags & AUDCLNT_BUFFERFLAGS_SILENT) && data) {
            std::memcpy(stereo.data(), data, stereo.size() * sizeof(short));
        }
        output(stereo.data(), stereo.size() * sizeof(short));
        check(reader->ReleaseBuffer(count), "mic ReleaseBuffer");
        std::fflush(stdout);
    }
    check(client->Stop(), "mic capture Stop");
}

static void tone(DWORD hz, DWORD rate, DWORD seconds) {
    ComPtr<IMMDeviceEnumerator> enumerator;
    check(CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL,
                           IID_PPV_ARGS(&enumerator)), "render enumerator");
    ComPtr<IMMDevice> endpoint;
    check(enumerator->GetDefaultAudioEndpoint(eRender, eConsole, &endpoint), "render endpoint");
    ComPtr<IAudioClient> client;
    check(endpoint->Activate(__uuidof(IAudioClient), CLSCTX_ALL, nullptr, &client), "render Activate");
    auto f = format(rate);
    check(client->Initialize(AUDCLNT_SHAREMODE_SHARED,
          AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY,
          200000, 0, &f, nullptr), "render Initialize");
    ComPtr<IAudioRenderClient> writer;
    check(client->GetService(IID_PPV_ARGS(&writer)), "render GetService");
    UINT32 capacity = 0;
    check(client->GetBufferSize(&capacity), "render GetBufferSize");
    std::puts("ready");
    std::fflush(stdout);
    // Each synthetic child is armed separately; the target stays silent for the isolation gate.
    if (std::getchar() != 's') return;
    check(client->Start(), "render Start");
    UINT64 sample = 0;
    ULONGLONG end = GetTickCount64() + seconds * 1000;
    while (GetTickCount64() < end) {
        UINT32 padding = 0;
        check(client->GetCurrentPadding(&padding), "render GetCurrentPadding");
        UINT32 available = capacity - padding;
        if (!available) { Sleep(1); continue; }
        BYTE* buffer = nullptr;
        check(writer->GetBuffer(available, &buffer), "render GetBuffer");
        auto values = reinterpret_cast<short*>(buffer);
        for (UINT32 i = 0; i < available; ++i, ++sample) {
            short value = static_cast<short>(4000 * std::sin(6.283185307179586 * hz * sample / rate));
            values[i * 2] = values[i * 2 + 1] = value;
        }
        check(writer->ReleaseBuffer(available, 0), "render ReleaseBuffer");
    }
    check(client->Stop(), "render Stop");
}

static std::string utf8(const wchar_t* text) {
    int size = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, text, -1, nullptr, 0, nullptr, nullptr);
    if (!size) throw std::runtime_error("invalid endpoint name");
    std::string result(size, '\0');
    if (!WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, text, -1, result.data(), size, nullptr, nullptr))
        throw std::runtime_error("endpoint name conversion");
    result.pop_back();
    return result;
}

static std::string json_string(const std::string& text) {
    std::string result = "\"";
    for (unsigned char value : text) {
        if (value == '"' || value == '\\') { result += '\\'; result += value; }
        else if (value < 32) {
            char escaped[7];
            std::snprintf(escaped, sizeof(escaped), "\\u%04x", value);
            result += escaped;
        } else result += value;
    }
    return result + "\"";
}

static ComPtr<IMMDeviceEnumerator> endpoints() {
    ComPtr<IMMDeviceEnumerator> enumerator;
    check(CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL,
                           IID_PPV_ARGS(&enumerator)), "output enumerator");
    return enumerator;
}

static std::string endpoint_rows(EDataFlow flow) {
    auto enumerator = endpoints();
    ComPtr<IMMDevice> system_default;
    std::string default_id;
    if (SUCCEEDED(default_endpoint(enumerator.Get(), flow, &system_default)))
        default_id = endpoint_id(system_default.Get());
    ComPtr<IMMDeviceCollection> devices;
    check(enumerator->EnumAudioEndpoints(flow, DEVICE_STATE_ACTIVE, &devices), "endpoint enumeration");
    UINT count = 0;
    check(devices->GetCount(&count), "endpoint count");
    if (count > 256) throw std::runtime_error("too many endpoints");
    std::string result = "[";
    for (UINT index = 0; index < count; ++index) {
        ComPtr<IMMDevice> device;
        check(devices->Item(index, &device), "endpoint item");
        std::string id = endpoint_id(device.Get());
        ComPtr<IPropertyStore> properties;
        check(device->OpenPropertyStore(STGM_READ, &properties), "endpoint properties");
        PROPVARIANT value{};
        check(properties->GetValue(PKEY_Device_FriendlyName, &value), "endpoint name");
        std::string name = value.vt == VT_LPWSTR && value.pwszVal ? utf8(value.pwszVal) : id;
        PropVariantClear(&value);
        std::string interface_name;
        if (SUCCEEDED(properties->GetValue(PKEY_DeviceInterface_FriendlyName, &value)) &&
            value.vt == VT_LPWSTR && value.pwszVal)
            interface_name = utf8(value.pwszVal);
        PropVariantClear(&value);
        wchar_t container_id[39]{};
        if (SUCCEEDED(properties->GetValue(PKEY_Device_ContainerId, &value)) &&
            value.vt == VT_CLSID && value.puuid)
            StringFromGUID2(*value.puuid, container_id, 39);
        PropVariantClear(&value);
        if (index) result += ',';
        result += "{\"id\":" + json_string(id) + ",\"name\":" + json_string(name)
            + ",\"interface_name\":" + json_string(interface_name)
            + ",\"container_id\":" + json_string(utf8(container_id))
            + ",\"available\":true,\"default\":" + (id == default_id ? "true}" : "false}");
    }
    return result + ']';
}

static void write_endpoint_json(std::string result) {
    result += '\n';
    output(result.data(), result.size());
    std::fflush(stdout);
}

static void write_device_snapshot() {
    write_endpoint_json("{\"outputs\":" + endpoint_rows(eRender) + ",\"inputs\":" + endpoint_rows(eCapture) + '}');
}

static UINT64 monotonic_ns() {
    LARGE_INTEGER counter{}, frequency{};
    if (!QueryPerformanceCounter(&counter) || !QueryPerformanceFrequency(&frequency))
        throw std::runtime_error("playback clock");
    // The pipe carries QPC deadlines. Avoid overflowing uptime * 1e9.
    return (counter.QuadPart / frequency.QuadPart) * 1000000000ULL
        + (counter.QuadPart % frequency.QuadPart) * 1000000000ULL / frequency.QuadPart;
}

struct RunningOutput {
    IAudioClient* client;
    explicit RunningOutput(IAudioClient* value) : client(value) { check(client->Start(), "playback Start"); }
    ~RunningOutput() { client->Stop(); }
};

struct ComApartment {
    ComApartment() { check(CoInitializeEx(nullptr, COINIT_MULTITHREADED), "CoInitializeEx"); }
    ~ComApartment() { CoUninitialize(); }
};

class EndpointWatch {
    std::atomic<HRESULT> result{S_OK};
    std::atomic<bool> active{true};
    HANDLE stopped = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    std::thread worker;
    void watch(IMMDevice* endpoint) {
        const HRESULT apartment = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
        while (WaitForSingleObject(stopped, 50) == WAIT_TIMEOUT) {
            DWORD state = 0;
            const HRESULT queried = endpoint->GetState(&state);
            result = queried;
            active = SUCCEEDED(queried) && state == DEVICE_STATE_ACTIVE;
            if (!active) break;
        }
        if (SUCCEEDED(apartment)) CoUninitialize();
    }
public:
    explicit EndpointWatch(IMMDevice* endpoint) {
        if (!stopped) throw std::runtime_error("output state event");
        worker = std::thread(&EndpointWatch::watch, this, endpoint);
    }
    ~EndpointWatch() {
        SetEvent(stopped);
        worker.join();
        CloseHandle(stopped);
    }
    void require_active() const {
        if (active) return;
        check(result, "playback endpoint state");
        throw std::runtime_error("output device was lost");
    }
};

static void playback(const char* endpoint_id) {
    AudioTask scheduling;
    const std::wstring id = endpoint_name(endpoint_id);
    auto enumerator = endpoints();
    ComPtr<IMMDevice> endpoint;
    // Pin the chosen ID. Never re-resolve the default after a device disappears.
    check(enumerator->GetDevice(id.c_str(), &endpoint), "playback endpoint");
    ComPtr<IMMEndpoint> description;
    check(endpoint.As(&description), "playback endpoint type");
    EDataFlow flow;
    check(description->GetDataFlow(&flow), "playback data flow");
    if (flow != eRender) throw std::runtime_error("selected endpoint is not an output");
    DWORD state = 0;
    check(endpoint->GetState(&state), "playback endpoint state");
    if (state != DEVICE_STATE_ACTIVE) throw std::runtime_error("selected output is unavailable");
    ComPtr<IAudioClient> client;
    check(endpoint->Activate(__uuidof(IAudioClient), CLSCTX_ALL, nullptr, &client), "playback Activate");
    auto f = format(48000);
    check(client->Initialize(AUDCLNT_SHAREMODE_SHARED,
          AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY,
          500000, 0, &f, nullptr), "playback Initialize");
    ComPtr<IAudioRenderClient> writer;
    check(client->GetService(IID_PPV_ARGS(&writer)), "playback GetService");
    UINT32 capacity = 0;
    check(client->GetBufferSize(&capacity), "playback GetBufferSize");
    if (capacity < 480) throw std::runtime_error("output buffer is too small");
    EndpointWatch endpoint_state(endpoint.Get());
    RunningOutput running(client.Get());
    std::puts("ready");
    std::fflush(stdout);
    HANDLE pipe = GetStdHandle(STD_INPUT_HANDLE);
    HANDLE reports = GetStdHandle(STD_OUTPUT_HANDLE);
    DWORD report_mode = PIPE_READMODE_BYTE | PIPE_NOWAIT;
    const bool reporting = SetNamedPipeHandleState(reports, &report_mode, nullptr, nullptr);
    BYTE record[1928]{};
    DWORD filled = 0;
    UINT64 target = 0;
    UINT64 submitted = 0, expired = 0, silence_frames = 0, underruns = 0;
    const bool tracing = std::getenv("BEAMER_NATIVE_TRACE") != nullptr;
    struct Stamp { UINT64 received, target, finished; UINT32 padding; bool expired; UINT64 padding_at; };
    std::deque<Stamp> history;
    std::deque<std::deque<Stamp>> failures;
    UINT64 received_at = 0, received_records = 0;
    UINT64 padding_at = 0;
    auto trace_record = [&](UINT64 now, UINT32 queued, bool stale, bool trigger) {
        if (!tracing) return;
        history.push_back({received_at, target, now, queued, stale, padding_at});
        if (history.size() > 32) history.pop_front();
        if (!trigger) return;
        failures.push_back(history);
        if (failures.size() > 96) failures.pop_front();
    };
    UINT64 last_loop = 0, last_report = 0, max_hold = 0, max_loop = 0;
    UINT64 reported_expired = 0, reported_underruns = 0, reported_hold = 0, reported_loop = 0;
    auto report_status = [&](UINT64 now, UINT32 queued) {
        if (!reporting) return;
        const UINT64 hold = max_hold / 1000000, loop = max_loop / 1000000;
        const bool changed = expired != reported_expired || underruns != reported_underruns
            || hold >= reported_hold + 5 || loop >= reported_loop + 5;
        if (last_report && now - last_report < (changed ? 100000000ULL : 1000000000ULL)) return;
        char line[160];
        const int length = std::snprintf(line, sizeof(line), "status %u %u %llu %llu %llu %llu\n",
                                         capacity, queued, expired, underruns, hold, loop);
        DWORD written = 0;
        if (length > 0) WriteFile(reports, line, static_cast<DWORD>(length), &written, nullptr);
        last_report = now;
        reported_expired = expired; reported_underruns = underruns;
        reported_hold = hold; reported_loop = loop;
    };
    ULONGLONG last_input = GetTickCount64();
    while (true) {
        UINT32 padding = 0;
        const UINT64 loop_at = monotonic_ns();
        if (last_loop) max_loop = (std::max)(max_loop, loop_at - last_loop);
        last_loop = loop_at;
        if (tracing) padding_at = monotonic_ns();
        check(client->GetCurrentPadding(&padding), "playback GetCurrentPadding");
        endpoint_state.require_active();
        report_status(loop_at, padding);
        if (filled < sizeof(record)) {
            DWORD available = 0;
            if (!PeekNamedPipe(pipe, nullptr, 0, nullptr, &available, nullptr)) {
                if (GetLastError() == ERROR_BROKEN_PIPE && !filled) break;
                throw std::runtime_error("playback input ended within a record");
            }
            if (available) {
                DWORD read = 0;
                DWORD wanted = (std::min)(available, static_cast<DWORD>(sizeof(record)) - filled);
                if (!ReadFile(pipe, record + filled, wanted, &read, nullptr) || !read)
                    throw std::runtime_error("playback pipe read");
                filled += read;
                last_input = GetTickCount64();
                if (filled == sizeof(record)) {
                    std::memcpy(&target, record, sizeof(target));
                    UINT64 now = monotonic_ns();
                    received_at = now;
                    ++received_records;
                    if (!target || (target > now && target - now > 60000000ULL))
                        throw std::runtime_error("invalid playback deadline");
                }
            } else if (GetTickCount64() - last_input > 7000) {
                throw std::runtime_error("playback input timed out");
            }
        }
        if (filled == sizeof(record)) {
            UINT64 now = monotonic_ns();
            if (target <= now) { trace_record(now, padding, true, true); filled = 0; ++expired; continue; }
            if (padding > capacity) throw std::runtime_error("invalid output padding");
            // Fill the lead with silence instead of depending on a one-millisecond wake-up window.
            // The endpoint capacity still bounds this queue; expired records never reach output.
            UINT32 lead = static_cast<UINT32>((target - now) * 48000 / 1000000000ULL);
            UINT32 silence = lead > padding ? lead - padding : 0;
            UINT32 needed = silence + 480;
            if (capacity - padding >= needed) {
                // Count depletion only when more media resumes, excluding initial
                // startup and the intentional drain after the final input record.
                if (!padding && submitted) ++underruns;
                max_hold = (std::max)(max_hold, now - received_at);
                BYTE* buffer = nullptr;
                check(writer->GetBuffer(needed, &buffer), "playback GetBuffer");
                std::memset(buffer, 0, silence * 4);
                std::memcpy(buffer + silence * 4, record + 8, 1920);
                check(writer->ReleaseBuffer(needed, 0), "playback ReleaseBuffer");
                trace_record(monotonic_ns(), padding, false, !padding && submitted);
                submitted += 480;
                silence_frames += silence;
                filled = 0;
                continue;
            }
        }
        Sleep(1);
    }
    scheduling.close();
    for (const auto& window : failures) {
        std::fprintf(stderr, "{\"native_trace\":\"%s\",\"events\":[", window.back().expired ? "expired" : "underrun");
        bool first = true;
        for (const auto& event : window) {
            std::fprintf(stderr, "%s[%llu,%llu,%llu,%u,%s,%llu]", first ? "" : ",",
                event.received, event.target, event.finished, event.padding, event.expired ? "true" : "false", event.padding_at);
            first = false;
        }
        std::fprintf(stderr, "]}\n");
    }
    std::fprintf(stderr, "{\"submitted_frames\":%llu,\"expired_records\":%llu,\"silence_frames\":%llu,\"underruns\":%llu,\"received_records\":%llu,\"capacity\":%u,\"mmcss\":true,\"mmcss_released\":true}\n",
                 submitted, expired, silence_frames, underruns, received_records, capacity);
}

class OutputNotifications final : public RuntimeClass<RuntimeClassFlags<ClassicCom>, FtmBase,
                                                       IMMNotificationClient> {
public:
    HANDLE changed = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    ~OutputNotifications() { if (changed) CloseHandle(changed); }
    STDMETHOD(OnDeviceStateChanged)(LPCWSTR, DWORD) override { return notify(); }
    STDMETHOD(OnDeviceAdded)(LPCWSTR) override { return notify(); }
    STDMETHOD(OnDeviceRemoved)(LPCWSTR) override { return notify(); }
    STDMETHOD(OnDefaultDeviceChanged)(EDataFlow, ERole, LPCWSTR) override { return notify(); }
    STDMETHOD(OnPropertyValueChanged)(LPCWSTR, const PROPERTYKEY) override { return notify(); }
private:
    HRESULT notify() { SetEvent(changed); return S_OK; }
};

struct OutputRegistration {
    ComPtr<IMMDeviceEnumerator> enumerator = endpoints();
    ComPtr<OutputNotifications> callback = Microsoft::WRL::Make<OutputNotifications>();
    OutputRegistration() {
        if (!callback || !callback->changed) throw std::runtime_error("output notification event");
        check(enumerator->RegisterEndpointNotificationCallback(callback.Get()), "output notifications");
    }
    ~OutputRegistration() { enumerator->UnregisterEndpointNotificationCallback(callback.Get()); }
};

static void watch_outputs() {
    HANDLE stopped = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    if (!stopped) throw std::runtime_error("output stop event");
    // The owner thread may block in enumeration/pipe writes; MMDevice callbacks only signal.
    std::thread watcher;
    try {
        watcher = std::thread([stopped] {
            try {
                ComApartment apartment;
                OutputRegistration registration;
                write_device_snapshot();
                HANDLE events[] = {stopped, registration.callback->changed};
                while (true) {
                    DWORD result = WaitForMultipleObjects(2, events, FALSE, INFINITE);
                    if (result == WAIT_OBJECT_0) break;
                    if (result != WAIT_OBJECT_0 + 1) throw std::runtime_error("output notification wait");
                    write_device_snapshot();
                }
            } catch (const std::exception& error) {
                std::fprintf(stderr, "{\"error\":\"%s\"}\n", error.what());
                std::exit(2);
            }
        });
    } catch (...) {
        CloseHandle(stopped);
        throw;
    }
    while (std::getchar() != EOF) {}
    SetEvent(stopped);
    watcher.join();
    CloseHandle(stopped);
}

int main(int argc, char** argv) {
    _setmode(_fileno(stdout), _O_BINARY);
    try {
        ComApartment apartment;
        if (argc == 2 && std::strcmp(argv[1], "outputs") == 0) {
            write_endpoint_json(endpoint_rows(eRender));
            return 0;
        }
        if (argc == 2 && std::strcmp(argv[1], "inputs") == 0) {
            write_endpoint_json(endpoint_rows(eCapture));
            return 0;
        }
        if (argc == 2 && std::strcmp(argv[1], "outputs-watch") == 0) {
            watch_outputs();
            return 0;
        }
        if (argc == 2 && std::strcmp(argv[1], "mute-hold") == 0) {
            hold_speaker_mute();
            return 0;
        }
        if (argc == 4 && std::strcmp(argv[1], "mute-undo") == 0) {
            undo_saved_mute(argv[2], argv[3]);
            return 0;
        }
        if ((argc == 4 || argc == 5) && std::strcmp(argv[1], "local-playback") == 0) {
            DWORD capturePid = std::strtoul(argv[2], nullptr, 10);
            DWORD sourcePid = std::strtoul(argv[3], nullptr, 10);
            if (!capturePid || !sourcePid || capturePid == sourcePid)
                throw std::runtime_error("invalid programme playback arguments");
            char* end = nullptr;
            const unsigned long percent = argc == 5 ? std::strtoul(argv[4], &end, 10) : 0;
            if (argc == 5 && (end == argv[4] || *end || percent > 99)) throw std::runtime_error("invalid local level");
            local_playback(capturePid, sourcePid, static_cast<unsigned char>(percent));
            return 0;
        }
        const bool selectedMic = argc == 6 && std::strcmp(argv[5], "--selected") == 0;
        if ((argc == 4 || argc == 5 || selectedMic) && std::strcmp(argv[1], "capture-mic-live") == 0) {
            DWORD rate = std::strtoul(argv[2], nullptr, 10);
            DWORD owner = std::strtoul(argv[3], nullptr, 10);
            if ((rate != 44100 && rate != 48000) || !owner)
                throw std::runtime_error("invalid mic capture arguments");
            TimerPeriod timing;
            capture_mic(rate, owner, argc >= 5 ? argv[4] : nullptr, selectedMic);
            return 0;
        }
        if (argc == 4 && std::strcmp(argv[1], "playback") == 0 && std::strcmp(argv[3], "--consent") == 0) {
            TimerPeriod timing;
            playback(argv[2]);
            return 0;
        }
        if (argc != 5) throw std::runtime_error("usage: windows_audio tone|capture hz|pid rate seconds; capture-live|capture-all-live pid rate owner-pid; capture-mic-live rate owner-pid; outputs; inputs; mute-hold; mute-undo output-id level; playback output-id --consent");
        const bool allApps = std::strcmp(argv[1], "capture-all-live") == 0;
        const bool live = allApps || std::strcmp(argv[1], "capture-live") == 0;
        DWORD value = std::strtoul(argv[2], nullptr, 10);
        DWORD rate = std::strtoul(argv[3], nullptr, 10);
        DWORD seconds = std::strtoul(argv[4], nullptr, 10);
        if (!value || (rate != 44100 && rate != 48000) || !seconds || (!live && seconds > 45))
            throw std::runtime_error("invalid synthetic probe arguments");
        TimerPeriod timing;
        if (live) capture(value, rate, 0, seconds, allApps);
        else if (std::strcmp(argv[1], "tone") == 0) tone(value, rate, seconds);
        else if (std::strcmp(argv[1], "capture") == 0) capture(value, rate, seconds);
        else throw std::runtime_error("invalid mode");
        return 0;
    } catch (const std::exception& error) {
        std::fprintf(stderr, "{\"error\":\"%s\"}\n", error.what());
        return 2;
    }
}
