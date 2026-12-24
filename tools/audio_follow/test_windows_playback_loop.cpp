#define NOMINMAX
#include <windows.h>
#include <audioclient.h>
#include <mmdeviceapi.h>
#include <atomic>

static HRESULT fake_create(REFCLSID, IUnknown*, DWORD, REFIID, void**);
#define CoCreateInstance fake_create
#define main beamer_audio_main
#include "windows_audio.cpp"
#undef main
#undef CoCreateInstance
#undef NDEBUG
#include <cassert>

static std::atomic<int> state_calls{0};
static std::atomic<bool> unplugged{false};
static std::atomic<UINT64> last_padding{0}, longest_gap{0};
static UINT64 played = 0;

static UINT64 fake_padding() {
    static UINT64 origin = monotonic_ns();
    const UINT64 drained = (monotonic_ns() - origin) * 48 / 1000000;
    if (drained > played) played = drained;
    return played - drained;
}

struct FakeWriter final : RuntimeClass<RuntimeClassFlags<ClassicCom>, IAudioRenderClient> {
    BYTE data[2400 * 4]{};
    STDMETHOD(GetBuffer)(UINT32 frames, BYTE** out) override { assert(frames <= 2400); *out = data; return S_OK; }
    STDMETHOD(ReleaseBuffer)(UINT32 frames, DWORD) override { fake_padding(); played += frames; return S_OK; }
};

struct FakeClient final : RuntimeClass<RuntimeClassFlags<ClassicCom>, IAudioClient> {
    STDMETHOD(Initialize)(AUDCLNT_SHAREMODE, DWORD, REFERENCE_TIME, REFERENCE_TIME, const WAVEFORMATEX*, LPCGUID) override { return S_OK; }
    STDMETHOD(GetBufferSize)(UINT32* frames) override { *frames = 2400; return S_OK; }
    STDMETHOD(GetStreamLatency)(REFERENCE_TIME*) override { return E_NOTIMPL; }
    STDMETHOD(GetCurrentPadding)(UINT32* frames) override {
        const UINT64 now = monotonic_ns(), before = last_padding.exchange(now);
        if (before && now - before > longest_gap) longest_gap = now - before;
        *frames = static_cast<UINT32>(fake_padding());
        return S_OK;
    }
    STDMETHOD(IsFormatSupported)(AUDCLNT_SHAREMODE, const WAVEFORMATEX*, WAVEFORMATEX**) override { return E_NOTIMPL; }
    STDMETHOD(GetMixFormat)(WAVEFORMATEX**) override { return E_NOTIMPL; }
    STDMETHOD(GetDevicePeriod)(REFERENCE_TIME*, REFERENCE_TIME*) override { return E_NOTIMPL; }
    STDMETHOD(Start)() override { return S_OK; }
    STDMETHOD(Stop)() override { return S_OK; }
    STDMETHOD(Reset)() override { return S_OK; }
    STDMETHOD(SetEventHandle)(HANDLE) override { return E_NOTIMPL; }
    STDMETHOD(GetService)(REFIID id, void** out) override { return Microsoft::WRL::Make<FakeWriter>().CopyTo(id, out); }
};

struct FakeDevice final : RuntimeClass<RuntimeClassFlags<ClassicCom>, IMMDevice, IMMEndpoint> {
    STDMETHOD(Activate)(REFIID id, DWORD, PROPVARIANT*, void** out) override { return Microsoft::WRL::Make<FakeClient>().CopyTo(id, out); }
    STDMETHOD(OpenPropertyStore)(DWORD, IPropertyStore**) override { return E_NOTIMPL; }
    STDMETHOD(GetId)(LPWSTR*) override { return E_NOTIMPL; }
    STDMETHOD(GetState)(DWORD* state) override {
        if (++state_calls == 4) Sleep(150);
        *state = unplugged ? DEVICE_STATE_UNPLUGGED : DEVICE_STATE_ACTIVE;
        return S_OK;
    }
    STDMETHOD(GetDataFlow)(EDataFlow* flow) override { *flow = eRender; return S_OK; }
};

struct FakeEnumerator final : RuntimeClass<RuntimeClassFlags<ClassicCom>, IMMDeviceEnumerator> {
    STDMETHOD(EnumAudioEndpoints)(EDataFlow, DWORD, IMMDeviceCollection**) override { return E_NOTIMPL; }
    STDMETHOD(GetDefaultAudioEndpoint)(EDataFlow, ERole, IMMDevice**) override { return E_NOTIMPL; }
    STDMETHOD(GetDevice)(LPCWSTR, IMMDevice** out) override { return Microsoft::WRL::Make<FakeDevice>().CopyTo(out); }
    STDMETHOD(RegisterEndpointNotificationCallback)(IMMNotificationClient*) override { return E_NOTIMPL; }
    STDMETHOD(UnregisterEndpointNotificationCallback)(IMMNotificationClient*) override { return E_NOTIMPL; }
};

static HRESULT fake_create(REFCLSID, IUnknown*, DWORD, REFIID id, void** out) {
    return Microsoft::WRL::Make<FakeEnumerator>().CopyTo(id, out);
}

static std::string run(bool unplug) {
    state_calls = 0; unplugged = false; last_padding = 0; longest_gap = 0;
    HANDLE input = nullptr, output = nullptr;
    assert(CreatePipe(&input, &output, nullptr, 0) && SetStdHandle(STD_INPUT_HANDLE, input));
    std::thread feeder([&] {
        const UINT64 start = monotonic_ns();
        for (int index = 0; index < 60; ++index) {
            const UINT64 due = start + index * 10000000ULL;
            while (monotonic_ns() < due) Sleep(1);
            BYTE record[1928]{};
            const UINT64 target = monotonic_ns() + 40000000ULL;
            std::memcpy(record, &target, sizeof(target));
            DWORD written = 0;
            if (!WriteFile(output, record, sizeof(record), &written, nullptr)) break;
            if (unplug && index == 40) unplugged = true;
        }
        CloseHandle(output);
    });
    std::string error;
    try { playback("fake"); } catch (const std::exception& failure) { error = failure.what(); }
    CloseHandle(input);
    feeder.join();
    return error;
}

int main() {
    TimerPeriod timer;
    ComApartment com;
    const std::string finished = run(false);
    const UINT64 gap = longest_gap / 1000000;
    std::printf("longest render gap %llu ms, state calls %d\n", gap, state_calls.load());
    if (!finished.empty() || state_calls < 4 || gap >= 100) { std::puts("FAILED: a slow device state call held up playback"); return 1; }
    const std::string lost = run(true);
    if (lost != "output device was lost") { std::printf("FAILED: unplugged output reported '%s'\n", lost.c_str()); return 1; }
    std::puts("Windows playback loop passed");
    return 0;
}
