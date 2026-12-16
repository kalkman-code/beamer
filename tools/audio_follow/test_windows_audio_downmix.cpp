#define main beamer_audio_main
#include "windows_audio.cpp"
#undef main
#include <cassert>
#include <mfapi.h>
#include <mfidl.h>
#include <wmcodecdsp.h>
#pragma comment(lib, "mfplat.lib")
#pragma comment(lib, "mfuuid.lib")
#pragma comment(lib, "wmcodecdspuuid.lib")

// Exercise the Windows Media Foundation resampler offline. WASAPI supplies the
// same requested format to downmix_capture, independent of the endpoint.

static ComPtr<IMFMediaType> media_type(WAVEFORMATEXTENSIBLE fmt) {
    ComPtr<IMFMediaType> t;
    check(MFCreateMediaType(&t), "type");
    check(MFInitMediaTypeFromWaveFormatEx(t.Get(), &fmt.Format, sizeof(fmt)), "fmt");
    return t;
}

static ComPtr<IMFSample> media_sample(DWORD size) {
    ComPtr<IMFSample> s;
    ComPtr<IMFMediaBuffer> b;
    check(MFCreateSample(&s), "sample");
    check(MFCreateMemoryBuffer(size, &b), "buf");
    check(s->AddBuffer(b.Get()), "add");
    return s;
}

static double sine(int hz, int i, int rate) { return 0.4 * std::sin(6.283185307179586 * hz * i / rate); }
static void check_capture_sine(int rate, int channels, int bits) {
    ComPtr<IMFTransform> converter;
    check(CoCreateInstance(CLSID_CResamplerMediaObject, nullptr, CLSCTX_INPROC_SERVER,
                           IID_PPV_ARGS(&converter)),
          "resampler");
    auto fmt = capture_format(rate);
    auto& f = fmt.Format;
    f.nChannels = channels;
    fmt.dwChannelMask = channels == 2 ? 3 : 0x63f;
    f.wBitsPerSample = fmt.Samples.wValidBitsPerSample = bits;
    f.nBlockAlign = channels * bits / 8;
    f.nAvgBytesPerSec = f.nBlockAlign * rate;
    if (bits == 32)
        fmt.SubFormat = KSDATAFORMAT_SUBTYPE_IEEE_FLOAT;
    check(converter->SetInputType(0, media_type(fmt).Get(), 0), "input type");
    check(converter->SetOutputType(0, media_type(capture_format(48000)).Get(), 0), "output type");
    auto in = media_sample(f.nAvgBytesPerSec);
    ComPtr<IMFMediaBuffer> buf;
    check(in->GetBufferByIndex(0, &buf), "in");
    BYTE* p;
    check(buf->Lock(&p, nullptr, nullptr), "lock");
    memset(p, 0, f.nAvgBytesPerSec);
    for (int i = 0; i < rate; ++i)
        for (int c = 0; c < 2; ++c) {
            double v = sine(c ? 1600 : 1000, i, rate);
            if (bits == 32)
                reinterpret_cast<float*>(p)[i * channels + c] = float(v);
            else
                reinterpret_cast<short*>(p)[i * channels + c] = short(std::lround(v * 32768));
        }
    check(buf->Unlock(), "unlock");
    check(buf->SetCurrentLength(f.nAvgBytesPerSec), "length");
    check(in->SetSampleTime(0), "time");
    check(in->SetSampleDuration(10000000), "duration");
    check(converter->ProcessInput(0, in.Get(), 0), "input");
    auto out = media_sample(768000);
    MFT_OUTPUT_DATA_BUFFER data = {0, out.Get(), 0, nullptr};
    DWORD status, count;
    check(converter->ProcessOutput(0, 1, &data, &status), "output");
    check(out->GetBufferByIndex(0, buf.ReleaseAndGetAddressOf()), "out");
    check(buf->Lock(&p, nullptr, &count), "lock");
    std::vector<short> stereo(count / 8);
    downmix_capture(reinterpret_cast<short*>(p), stereo.data(), count / 16);
    check(buf->Unlock(), "unlock");
    printf("%d %d %d frames=%lu", rate, channels, bits, count / 16);
    // Ignore filter startup and tail. Use whole cycles of both frequencies.
    constexpr int n = 46080;
    assert(count / 16 >= n + 480);
    for (int c = 0; c < 2; ++c) {
        double a = 0, b = 0, power = 0;
        for (int i = 0; i < n; i++) {
            double v = stereo[(480 + i) * 2 + c];
            double angle = 6.283185307179586 * (c ? 1600 : 1000) * i / 48000;
            a += v * cos(angle);
            b += v * sin(angle);
            power += v * v;
        }
        double amp = 2 * hypot(a, b) / n;
        double snr = 10 * log10(amp * amp / (2 * power / n - amp * amp));
        assert(std::abs(amp - 0.4 * 32768) < 10 && snr > 84);
        printf(" amp=%.2f SNR=%.2f", amp, snr);
    }
    puts("");
}

int main() {
    check(CoInitializeEx(nullptr, COINIT_MULTITHREADED), "COM");
    check(MFStartup(MF_VERSION), "Media Foundation");
    for (int rate : {48000, 96000, 192000})
        for (int channels : {2, 8})
            for (int bits : {16, 32})
                check_capture_sine(rate, channels, bits);
    check(MFShutdown(), "Media Foundation shutdown");
    CoUninitialize();

    const auto all = capture_request(42, 42, true);
    assert(all.ActivationType == AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK);
    assert(all.ProcessLoopbackParams.TargetProcessId == 42);
    assert(all.ProcessLoopbackParams.ProcessLoopbackMode == PROCESS_LOOPBACK_MODE_EXCLUDE_TARGET_PROCESS_TREE);
    const auto single = capture_request(43, 42, false);
    assert(single.ProcessLoopbackParams.TargetProcessId == 43);
    assert(single.ProcessLoopbackParams.ProcessLoopbackMode == PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE);
    bool rejected = false;
    try { capture_request(43, 42, true); } catch (const std::runtime_error&) { rejected = true; }
    assert(rejected);
    const auto f = capture_format(48000);
    assert(f.Format.wFormatTag == WAVE_FORMAT_EXTENSIBLE);
    assert(f.Format.nChannels == 8 && f.dwChannelMask == 0x63f);
    assert(f.Format.nBlockAlign == 16 && f.Format.nAvgBytesPerSec == 768000);
    assert(f.Format.wBitsPerSample == 16 && f.Samples.wValidBitsPerSample == 16);
    assert(IsEqualGUID(f.SubFormat, KSDATAFORMAT_SUBTYPE_PCM));
    short input[16] = {12345, -23456, 0, 0, 0, 0, 0, 0,
                      -1000, 2000, 0, 0, 0, 0, 0, 0};
    short output[4] = {};
    downmix_capture(input, output, 2);
    assert(output[0] == 12345 && output[1] == -23456);
    assert(output[2] == -1000 && output[3] == 2000);
    for (unsigned channel = 2; channel < 8; ++channel) {
        short source[8] = {};
        source[channel] = 10000;
        downmix_capture(source, output, 1);
        assert(output[0] == ((channel == 2 || channel == 4 || channel == 6) ? 7071 : 0));
        assert(output[1] == ((channel == 2 || channel == 5 || channel == 7) ? 7071 : 0));
    }
    short loud[8] = {32767, -32768, 0, 32767, 32767, -32768, 32767, -32768};
    downmix_capture(loud, output, 1);
    assert(output[0] == 32767 && output[1] == -32768);
    short silent[8] = {};
    downmix_capture(silent, output, 1);
    assert(output[0] == 0 && output[1] == 0);
    // A 10 ms 7.1 source at 96 kHz, with distinct speech, surround and LFE signals.
    constexpr int frames = 96000 / 100;
    short source[frames * 8] = {}, mixed[frames * 2] = {};
    for (int i = 0; i < frames; ++i) {
        source[8 * i + 2] = 1000;
        source[8 * i + 3] = 30000;
        source[8 * i + 4] = static_cast<short>(i);
        source[8 * i + 7] = static_cast<short>(-i);
    }
    downmix_capture(source, mixed, frames);
    for (int i = 0; i < frames; ++i) {
        assert(mixed[2 * i] == std::lround((1000 + i) / std::sqrt(2.0)));
        assert(mixed[2 * i + 1] == std::lround((1000 - i) / std::sqrt(2.0)));
    }
    std::puts("capture format, stereo unity, centre/surround routing, LFE exclusion, clipping and silence pass");
}
