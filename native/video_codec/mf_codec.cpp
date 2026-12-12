#include "mf_codec.h"

// The unused decoder requires a different SPS metadata ABI; this helper only encodes.

#ifdef _WIN32
#include "h264.hpp"
#include <mfapi.h>
#include <mferror.h>
#include <mftransform.h>
#include <strmif.h>
#include <codecapi.h>
#include <algorithm>
#include <cstdio>
#include <deque>
#include <limits>
#include <utility>

namespace beamer::video::mf {
namespace {
using Microsoft::WRL::ComPtr;
constexpr DWORD au_limit = 256 * 1024;
constexpr size_t flight_limit = 2;

std::string failure(const char* operation, HRESULT hr) {
    char value[32];
    std::snprintf(value, sizeof(value), " (0x%08lx)", static_cast<unsigned long>(hr));
    return std::string(operation) + value;
}

struct Runtime {
    bool com = false;
    bool mf = false;
    HRESULT start() {
        HRESULT hr = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
        if (FAILED(hr)) return hr;
        com = true;
        hr = MFStartup(MF_VERSION, MFSTARTUP_LITE);
        mf = SUCCEEDED(hr);
        return hr;
    }
    ~Runtime() {
        if (mf) MFShutdown();
        if (com) CoUninitialize();
    }
};

struct ActivationList {
    IMFActivate** items = nullptr;
    UINT32 count = 0;
    ~ActivationList() {
        for (UINT32 i = 0; i < count; ++i) items[i]->Release();
        CoTaskMemFree(items);
    }
};

HRESULT set_codec(ICodecAPI* api, const GUID& key, ULONG value, bool boolean = false) {
    VARIANT data;
    VariantInit(&data);
    data.vt = static_cast<VARTYPE>(boolean ? VT_BOOL : VT_UI4);
    if (boolean) data.boolVal = value ? VARIANT_TRUE : VARIANT_FALSE;
    else data.ulVal = value;
    return api->SetValue(&key, &data);
}

HRESULT media_type(const Config& c, bool encoded, IMFMediaType** result) {
    ComPtr<IMFMediaType> type;
    HRESULT hr = MFCreateMediaType(&type);
    if (SUCCEEDED(hr)) hr = type->SetGUID(MF_MT_MAJOR_TYPE, MFMediaType_Video);
    if (SUCCEEDED(hr)) hr = type->SetGUID(MF_MT_SUBTYPE, encoded ? MFVideoFormat_H264 : MFVideoFormat_NV12);
    if (SUCCEEDED(hr)) hr = MFSetAttributeSize(type.Get(), MF_MT_FRAME_SIZE, c.width, c.height);
    if (SUCCEEDED(hr)) hr = MFSetAttributeRatio(type.Get(), MF_MT_FRAME_RATE, c.fps, 1);
    if (SUCCEEDED(hr)) hr = MFSetAttributeRatio(type.Get(), MF_MT_PIXEL_ASPECT_RATIO, 1, 1);
    if (SUCCEEDED(hr)) hr = type->SetUINT32(MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive);
    if (SUCCEEDED(hr)) hr = type->SetUINT32(MF_MT_VIDEO_PRIMARIES, MFVideoPrimaries_BT709);
    if (SUCCEEDED(hr)) hr = type->SetUINT32(MF_MT_TRANSFER_FUNCTION, MFVideoTransFunc_709);
    if (SUCCEEDED(hr)) hr = type->SetUINT32(MF_MT_YUV_MATRIX, MFVideoTransferMatrix_BT709);
    if (SUCCEEDED(hr)) hr = type->SetUINT32(MF_MT_VIDEO_NOMINAL_RANGE, MFNominalRange_16_235);
    if (encoded) {
        if (SUCCEEDED(hr)) hr = type->SetUINT32(MF_MT_AVG_BITRATE, c.bitrate);
        if (SUCCEEDED(hr)) hr = type->SetUINT32(MF_MT_MPEG2_PROFILE, eAVEncH264VProfile_ConstrainedBase);
        if (SUCCEEDED(hr)) hr = type->SetUINT32(MF_MT_MPEG2_LEVEL, 40);
    } else {
        if (SUCCEEDED(hr)) hr = type->SetUINT32(MF_MT_DEFAULT_STRIDE, c.width);
        if (SUCCEEDED(hr)) hr = type->SetUINT32(MF_MT_SAMPLE_SIZE, c.width * c.height * 3 / 2);
        if (SUCCEEDED(hr)) hr = type->SetUINT32(MF_MT_FIXED_SIZE_SAMPLES, TRUE);
        if (SUCCEEDED(hr)) hr = type->SetUINT32(MF_MT_ALL_SAMPLES_INDEPENDENT, TRUE);
    }
    if (SUCCEEDED(hr)) *result = type.Detach();
    return hr;
}

struct Nal {
    size_t start;
    size_t payload;
    size_t end;
    uint8_t type;
};

std::vector<Nal> nals(const uint8_t* bytes, size_t size) {
    std::vector<Nal> out;
    for (size_t pos = 0; pos + 3 < size;) {
        size_t prefix = 0;
        if (bytes[pos] == 0 && bytes[pos + 1] == 0) {
            if (bytes[pos + 2] == 1) prefix = 3;
            else if (bytes[pos + 2] == 0 && bytes[pos + 3] == 1) prefix = 4;
        }
        if (!prefix) { ++pos; continue; }
        if (pos + prefix >= size) break;
        if (!out.empty()) out.back().end = pos;
        out.push_back({pos, pos + prefix, size, static_cast<uint8_t>(bytes[pos + prefix] & 31)});
        if (out.size() > 512) return {};
        pos += prefix + 1;
    }
    return out;
}

bool contains(const std::vector<Nal>& units, uint8_t kind) {
    return std::any_of(units.begin(), units.end(), [kind](const Nal& n) { return n.type == kind; });
}

HRESULT memory_sample(DWORD size, DWORD alignment, IMFSample** result) {
    ComPtr<IMFSample> sample;
    ComPtr<IMFMediaBuffer> buffer;
    HRESULT hr = MFCreateSample(&sample);
    if (SUCCEEDED(hr)) hr = MFCreateAlignedMemoryBuffer(size, alignment, &buffer);
    if (SUCCEEDED(hr)) hr = sample->AddBuffer(buffer.Get());
    if (SUCCEEDED(hr)) *result = sample.Detach();
    return hr;
}

struct LockedBuffer {
    IMFMediaBuffer* buffer;
    BYTE* bytes = nullptr;
    DWORD capacity = 0;
    DWORD length = 0;
    explicit LockedBuffer(IMFMediaBuffer* b) : buffer(b) {}
    HRESULT lock() { return buffer->Lock(&bytes, &capacity, &length); }
    ~LockedBuffer() { if (bytes) buffer->Unlock(); }
};

struct Transform {
    Runtime runtime;
    Config config;
    DWORD owner = GetCurrentThreadId();
    ComPtr<IMFActivate> activation;
    ComPtr<IMFTransform> transform;
    ComPtr<IMFMediaEventGenerator> events;
    ComPtr<ICodecAPI> codec;
    bool hardware = false;
    bool asynchronous = false;
    bool failed = false;
    bool need_idr = true;
    DWORD input_id = 0;
    DWORD output_id = 0;
    unsigned input_credits = 0;
    unsigned output_credits = 0;
    struct Pending {
        ComPtr<IMFSample> sample;
        int64_t pts;
        bool require_idr;
    };
    std::deque<Pending> pending;
    int64_t last_input = -1;
    int64_t last_output = -1;
    std::string error;

    ~Transform() { shutdown(); }

    void shutdown() {
        if (transform) {
            transform->ProcessMessage(MFT_MESSAGE_COMMAND_FLUSH, 0);
            transform->ProcessMessage(MFT_MESSAGE_NOTIFY_END_STREAMING, 0);
            ComPtr<IMFShutdown> shut;
            if (SUCCEEDED(transform.As(&shut))) shut->Shutdown();
        }
        codec.Reset();
        events.Reset();
        transform.Reset();
        if (activation) activation->ShutdownObject();
        activation.Reset();
        pending.clear();
    }

    bool fail(const char* operation, HRESULT hr = E_FAIL) {
        error = failure(operation, hr);
        failed = true;
        shutdown();
        return false;
    }

    bool check_thread() {
        if (failed) return false;
        if (owner != GetCurrentThreadId()) return fail("codec owner thread mismatch", RPC_E_WRONG_THREAD);
        return true;
    }

    HRESULT stage(HRESULT hr, const char* name) {
        if (FAILED(hr)) error = failure(name, hr);
        return hr;
    }

    HRESULT initialise_candidate(IMFActivate* candidate) {
        activation = candidate;
        HRESULT hr = stage(candidate->ActivateObject(IID_PPV_ARGS(&transform)), "MFT activation");
        ComPtr<IMFAttributes> attributes;
        if (SUCCEEDED(hr)) hr = transform->GetAttributes(&attributes);
        UINT32 async = 0;
        if (SUCCEEDED(hr)) {
            attributes->GetUINT32(MF_TRANSFORM_ASYNC, &async);
            asynchronous = async != 0;
            if (asynchronous) {
                hr = attributes->SetUINT32(MF_TRANSFORM_ASYNC_UNLOCK, TRUE);
                if (SUCCEEDED(hr)) hr = transform.As(&events);
            }
        }
        if (SUCCEEDED(hr)) hr = transform.As(&codec);
        if (SUCCEEDED(hr)) hr = stage(set_codec(codec.Get(), CODECAPI_AVLowLatencyMode, TRUE, true), "MFT low latency");
        if (SUCCEEDED(hr)) {
            // Native drivers do not all expose these legacy CodecAPI controls.
            // Baseline negotiation and the mandatory SPS/PPS/slice guard enforce
            // their actual result before a single encoded byte can leave here.
            set_codec(codec.Get(), CODECAPI_AVEncMPVDefaultBPictureCount, 0);
            set_codec(codec.Get(), CODECAPI_AVEncVideoMaxNumRefFrame, 2);
            set_codec(codec.Get(), CODECAPI_AVEncH264CABACEnable, FALSE, true);
        }
        if (SUCCEEDED(hr)) hr = stage(set_codec(codec.Get(), CODECAPI_AVEncCommonRateControlMode, eAVEncCommonRateControlMode_CBR), "MFT CBR");
        if (SUCCEEDED(hr)) hr = stage(set_codec(codec.Get(), CODECAPI_AVEncCommonMeanBitRate, config.bitrate), "MFT bitrate");
        if (SUCCEEDED(hr)) hr = stage(set_codec(codec.Get(), CODECAPI_AVEncMPVGOPSize, config.fps * 2), "MFT GOP");
        DWORD inputs = 0, outputs = 0;
        if (SUCCEEDED(hr)) hr = transform->GetStreamCount(&inputs, &outputs);
        if (SUCCEEDED(hr) && (inputs != 1 || outputs != 1)) hr = MF_E_INVALIDSTREAMNUMBER;
        if (SUCCEEDED(hr)) {
            hr = transform->GetStreamIDs(1, &input_id, 1, &output_id);
            if (hr == E_NOTIMPL) { input_id = output_id = 0; hr = S_OK; }
        }
        ComPtr<IMFMediaType> raw, compressed;
        if (SUCCEEDED(hr)) hr = media_type(config, false, &raw);
        if (SUCCEEDED(hr)) hr = media_type(config, true, &compressed);
        if (SUCCEEDED(hr)) {
            hr = transform->SetOutputType(output_id, compressed.Get(), 0);
            // Several native MFTs expose profile 66 rather than the MF extension
            // value 256. The actual SPS still has to prove constrained baseline.
            if (FAILED(hr)) {
                compressed->SetUINT32(MF_MT_MPEG2_PROFILE, eAVEncH264VProfile_Base);
                hr = stage(transform->SetOutputType(output_id, compressed.Get(), 0), "MFT H.264 output type");
            }
            if (SUCCEEDED(hr)) hr = stage(transform->SetInputType(input_id, raw.Get(), 0), "MFT NV12 input type");
        }
        if (SUCCEEDED(hr)) hr = transform->ProcessMessage(MFT_MESSAGE_NOTIFY_BEGIN_STREAMING, 0);
        if (SUCCEEDED(hr)) hr = transform->ProcessMessage(MFT_MESSAGE_NOTIFY_START_OF_STREAM, 0);
        return hr;
    }

    bool start(const Config& c) {
        config = c;
        if (!valid_config(c)) return fail("invalid video codec configuration", E_INVALIDARG);
        HRESULT hr = runtime.start();
        if (FAILED(hr)) return fail("Media Foundation startup", hr);
        const GUID category = MFT_CATEGORY_VIDEO_ENCODER;
        MFT_REGISTER_TYPE_INFO input = {MFMediaType_Video, MFVideoFormat_NV12};
        MFT_REGISTER_TYPE_INFO output = {MFMediaType_Video, MFVideoFormat_H264};
        ActivationList list;
        // Admission measurements alone cannot enforce a live CPU ceiling.
        // Enumerate hardware exclusively until per-call software budgeting lands.
        const UINT32 flags = MFT_ENUM_FLAG_HARDWARE | MFT_ENUM_FLAG_SORTANDFILTER;
        hr = MFTEnumEx(category, flags, &input, &output, &list.items, &list.count);
        if (SUCCEEDED(hr)) {
            for (UINT32 i = 0; i < list.count; ++i) {
                hr = initialise_candidate(list.items[i]);
                if (SUCCEEDED(hr)) { hardware = true; error.clear(); return true; }
                shutdown();
                asynchronous = false;
            }
        }
        const std::string reason = error.empty() ? "no admissible native H.264 transform" : "no admissible native H.264 transform: " + error;
        return fail(reason.c_str(), FAILED(hr) ? hr : MF_E_TOPO_CODEC_NOT_FOUND);
    }

    bool pump_events() {
        if (!asynchronous) return true;
        for (unsigned i = 0; i < 32; ++i) {
            ComPtr<IMFMediaEvent> event;
            HRESULT hr = events->GetEvent(MF_EVENT_FLAG_NO_WAIT, &event);
            if (hr == MF_E_NO_EVENTS_AVAILABLE) return true;
            if (FAILED(hr)) return fail("native codec event", hr);
            HRESULT status = S_OK;
            hr = event->GetStatus(&status);
            if (FAILED(hr) || FAILED(status)) return fail("native codec event status", FAILED(hr) ? hr : status);
            MediaEventType type;
            hr = event->GetType(&type);
            if (FAILED(hr)) return fail("native codec event type", hr);
            if (type == METransformNeedInput) input_credits = std::min(input_credits + 1, 32u);
            else if (type == METransformHaveOutput) output_credits = std::min(output_credits + 1, 32u);
            else if (type == MEError) return fail("native codec error event", status);
        }
        return true;
    }

    Result input(IMFSample* sample, int64_t pts, bool require_idr = false) {
        if (!check_thread() || !pump_events()) return Result::failed;
        if (pts < 0 || pts <= last_input) { fail("non-monotonic input timestamp", E_INVALIDARG); return Result::failed; }
        if (pending.size() >= flight_limit || (asynchronous && !input_credits)) return Result::again;
        HRESULT hr = transform->ProcessInput(input_id, sample, 0);
        if (hr == MF_E_NOTACCEPTING) return Result::again;
        if (FAILED(hr)) { fail("native codec input", hr); return Result::failed; }
        if (asynchronous) --input_credits;
        pending.push_back({sample, pts, require_idr});
        last_input = pts;
        return Result::ready;
    }

    bool verify_output_type() {
        ComPtr<IMFMediaType> type;
        HRESULT hr = transform->GetOutputCurrentType(output_id, &type);
        UINT32 w = 0, h = 0, interlace = 0;
        GUID subtype = GUID_NULL;
        if (SUCCEEDED(hr)) hr = type->GetGUID(MF_MT_SUBTYPE, &subtype);
        if (SUCCEEDED(hr)) hr = MFGetAttributeSize(type.Get(), MF_MT_FRAME_SIZE, &w, &h);
        if (SUCCEEDED(hr)) hr = type->GetUINT32(MF_MT_INTERLACE_MODE, &interlace);
        if (FAILED(hr) || subtype != MFVideoFormat_H264 ||
            w != config.width || h != config.height || interlace != MFVideoInterlace_Progressive)
            return fail("native codec changed output format", FAILED(hr) ? hr : MF_E_INVALIDMEDIATYPE);
        return true;
    }

    Result output(ComPtr<IMFSample>& sample, bool* require_idr = nullptr) {
        sample.Reset();
        if (require_idr) *require_idr = false;
        if (!check_thread() || !pump_events()) return Result::failed;
        if (pending.empty() || (asynchronous && !output_credits)) return Result::again;
        if (!verify_output_type()) return Result::failed;
        MFT_OUTPUT_STREAM_INFO info = {};
        HRESULT hr = transform->GetOutputStreamInfo(output_id, &info);
        if (FAILED(hr)) { fail("native codec output stream", hr); return Result::failed; }
        const DWORD limit = au_limit;
        if (info.cbSize > limit) { fail("native codec output allocation exceeds bound"); return Result::failed; }
        ComPtr<IMFSample> supplied;
        if (!(info.dwFlags & MFT_OUTPUT_STREAM_PROVIDES_SAMPLES)) {
            hr = memory_sample(std::max(info.cbSize, limit), info.cbAlignment ? info.cbAlignment - 1 : 0, &supplied);
            if (FAILED(hr)) { fail("native codec output allocation", hr); return Result::failed; }
        }
        MFT_OUTPUT_DATA_BUFFER output = {};
        output.dwStreamID = output_id;
        output.pSample = supplied.Get();
        DWORD status = 0;
        hr = transform->ProcessOutput(0, 1, &output, &status);
        if (output.pEvents) output.pEvents->Release();
        if (output.pSample && output.pSample != supplied.Get()) sample.Attach(output.pSample);
        else sample = supplied;
        if (asynchronous && output_credits) --output_credits;
        if (hr == MF_E_TRANSFORM_NEED_MORE_INPUT) { sample.Reset(); return Result::again; }
        if (FAILED(hr) || !sample || (output.dwStatus & MFT_OUTPUT_DATA_BUFFER_FORMAT_CHANGE)) {
            sample.Reset();
            fail("native codec output or format change", FAILED(hr) ? hr : MF_E_INVALIDMEDIATYPE);
            return Result::failed;
        }
        int64_t pts = 0;
        hr = sample->GetSampleTime(&pts);
        if (FAILED(hr) || pts != pending.front().pts || pts <= last_output) {
            sample.Reset(); fail("native codec reordered output", FAILED(hr) ? hr : E_FAIL); return Result::failed;
        }
        if (require_idr) *require_idr = pending.front().require_idr;
        pending.pop_front();
        last_output = pts;
        return Result::ready;
    }

    bool flush() {
        if (!check_thread()) return false;
        HRESULT hr = transform->ProcessMessage(MFT_MESSAGE_COMMAND_FLUSH, 0);
        if (FAILED(hr)) return fail("native codec flush", hr);
        pending.clear();
        need_idr = true;
        last_input = last_output = -1;
        input_credits = output_credits = 0;
        if (!pump_events()) return false;
        input_credits = output_credits = 0;
        hr = transform->ProcessMessage(MFT_MESSAGE_NOTIFY_START_OF_STREAM, 0);
        return SUCCEEDED(hr) || fail("native codec restart", hr);
    }

    bool validate(const uint8_t* bytes, size_t size, bool idr) {
        if (!bytes || !size || size > au_limit) return false;
        return validate_access_unit(bytes, size, config.width, config.height, idr || need_idr);
    }
};
} // namespace

bool valid_config(const Config& c) {
    const bool envelope = (c.width <= 1920 && c.height <= 1080) || (c.width <= 1080 && c.height <= 1920);
    if (!envelope || c.width < 2 || c.height < 2 || c.width % 2 || c.height % 2 ||
        !c.fps || c.fps > 30 || !c.bitrate || c.bitrate > 8000000) return false;
    const uint32_t long_side = std::max(c.width, c.height);
    const uint32_t short_side = std::min(c.width, c.height);
    return (long_side <= 640 && short_side <= 360 && c.fps <= 10 && c.bitrate <= 1200000) ||
        (long_side <= 1280 && short_side <= 720 && c.fps <= 30 && c.bitrate <= 4000000) ||
        (c.fps <= 30 && c.bitrate <= 8000000);
}

struct Encoder::Impl : Transform {};
Encoder::Encoder(std::unique_ptr<Impl> p) : impl_(std::move(p)) {}
Encoder::~Encoder() = default;

std::unique_ptr<Encoder> Encoder::create(const Config& c, std::string& error) {
    auto p = std::make_unique<Impl>();
    if (!p->start(c)) { error = p->error; return {}; }
    error.clear();
    return std::unique_ptr<Encoder>(new Encoder(std::move(p)));
}

Result Encoder::submit(IMFSample* source, int64_t pts, bool force_idr) {
    auto& p = *impl_;
    if (!p.check_thread()) return Result::failed;
    if (!source) { p.fail("null native NV12 input", E_INVALIDARG); return Result::failed; }
    DWORD count = 0;
    ComPtr<IMFMediaBuffer> buffer;
    HRESULT hr = source->GetBufferCount(&count);
    if (SUCCEEDED(hr) && count == 1) hr = source->GetBufferByIndex(0, &buffer);
    else hr = E_INVALIDARG;
    DWORD size = 0;
    if (SUCCEEDED(hr)) hr = buffer->GetCurrentLength(&size);
    if (FAILED(hr) || size != p.config.width * p.config.height * 3 / 2) {
        p.fail("input must be tightly packed NV12 native buffer", FAILED(hr) ? hr : E_INVALIDARG);
        return Result::failed;
    }
    ComPtr<IMFSample> sample;
    hr = MFCreateSample(&sample);
    if (SUCCEEDED(hr)) hr = sample->AddBuffer(buffer.Get());
    if (SUCCEEDED(hr)) hr = sample->SetSampleTime(pts);
    if (SUCCEEDED(hr)) hr = sample->SetSampleDuration(10000000 / p.config.fps);
    if (SUCCEEDED(hr) && (force_idr || p.need_idr)) hr = set_codec(p.codec.Get(), CODECAPI_AVEncVideoForceKeyFrame, TRUE);
    if (FAILED(hr)) { p.fail("native encoder sample or IDR request", hr); return Result::failed; }
    return p.input(sample.Get(), pts, force_idr || p.need_idr);
}

Result Encoder::receive(AccessUnit& result) {
    result = {};
    auto& p = *impl_;
    ComPtr<IMFSample> sample;
    bool require_idr = false;
    auto state = p.output(sample, &require_idr);
    if (state != Result::ready) return state;
    ComPtr<IMFMediaBuffer> buffer;
    DWORD total_length = 0;
    HRESULT hr = sample->GetTotalLength(&total_length);
    if (FAILED(hr) || !total_length || total_length > au_limit) {
        p.fail("native encoded allocation exceeds bound", FAILED(hr) ? hr : E_INVALIDARG);
        return Result::failed;
    }
    hr = sample->ConvertToContiguousBuffer(&buffer);
    if (FAILED(hr)) { p.fail("native encoded output buffer", hr); return Result::failed; }
    LockedBuffer lock(buffer.Get());
    hr = lock.lock();
    if (FAILED(hr) || !lock.length || lock.length > au_limit) {
        p.fail("native encoded output length", FAILED(hr) ? hr : E_INVALIDARG); return Result::failed;
    }
    std::vector<uint8_t> bytes(lock.bytes, lock.bytes + lock.length);
    auto units = nals(bytes.data(), bytes.size());
    const bool idr = contains(units, 5);
    if (idr && (!contains(units, 7) || !contains(units, 8))) {
        ComPtr<IMFMediaType> type;
        UINT32 size = 0;
        hr = p.transform->GetOutputCurrentType(p.output_id, &type);
        if (SUCCEEDED(hr)) hr = type->GetBlobSize(MF_MT_MPEG_SEQUENCE_HEADER, &size);
        if (FAILED(hr) || !size || size > 4096 || size + bytes.size() > au_limit) {
            p.fail("IDR lacks bounded SPS/PPS", FAILED(hr) ? hr : E_INVALIDARG); return Result::failed;
        }
        std::vector<uint8_t> joined(size);
        hr = type->GetBlob(MF_MT_MPEG_SEQUENCE_HEADER, joined.data(), size, &size);
        if (FAILED(hr)) { p.fail("native encoder sequence header", hr); return Result::failed; }
        joined.insert(joined.end(), bytes.begin(), bytes.end());
        bytes = std::move(joined);
        units = nals(bytes.data(), bytes.size());
    }
    if (!p.validate(bytes.data(), bytes.size(), idr || require_idr)) {
        p.fail("native encoder output violates H.264 contract"); return Result::failed;
    }
    if (idr) p.need_idr = false;
    sample->GetSampleTime(&result.presentation_100ns);
    result.idr = idr;
    result.annex_b = std::move(bytes);
    return Result::ready;
}

bool Encoder::flush() { return impl_->flush(); }
bool Encoder::hardware() const { return impl_->hardware; }
const std::string& Encoder::error() const { return impl_->error; }

} // namespace beamer::video::mf
#endif
