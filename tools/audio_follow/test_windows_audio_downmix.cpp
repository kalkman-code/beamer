#define main beamer_audio_main
#include "windows_audio.cpp"
#undef main
#include <cassert>

int main() {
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
    std::puts("capture format, stereo unity, centre/surround routing, LFE exclusion, clipping and silence pass");
}
