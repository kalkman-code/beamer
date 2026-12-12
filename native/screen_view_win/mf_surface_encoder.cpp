#include "mf_surface_encoder.h"

#ifdef _WIN32
#include "nv12_convert.h"
#include "attended_pixel_matcher.h"
#include <mfapi.h>
#include <mferror.h>
#include <wrl/client.h>
#include <algorithm>
#include <limits>
#include <thread>

namespace beamer::video_win {
using Microsoft::WRL::ComPtr;
using beamer::video::mf::AccessUnit;
using beamer::video::mf::Config;
using beamer::video::mf::Encoder;
using beamer::video::mf::Result;

namespace {
constexpr uint32_t max_width = 1920;
constexpr uint32_t max_height = 1920;
constexpr uint64_t max_pixels = uint64_t(max_width) * max_height;

ComPtr<IMFSample> nv12_sample(std::vector<uint8_t> const& bytes, int64_t pts, uint32_t fps) {
    if (bytes.empty() || bytes.size() > max_pixels * 3 / 2
        || bytes.size() > std::numeric_limits<DWORD>::max()) return {};
    ComPtr<IMFSample> sample;
    ComPtr<IMFMediaBuffer> buffer;
    HRESULT hr = MFCreateSample(&sample);
    if (SUCCEEDED(hr)) hr = MFCreateMemoryBuffer(static_cast<DWORD>(bytes.size()), &buffer);
    BYTE* destination = nullptr;
    if (SUCCEEDED(hr)) hr = buffer->Lock(&destination, nullptr, nullptr);
    if (SUCCEEDED(hr)) {
        std::copy(bytes.begin(), bytes.end(), destination);
        buffer->Unlock();
        hr = buffer->SetCurrentLength(static_cast<DWORD>(bytes.size()));
    }
    if (SUCCEEDED(hr)) hr = sample->AddBuffer(buffer.Get());
    if (SUCCEEDED(hr)) hr = sample->SetSampleTime(pts);
    if (SUCCEEDED(hr)) hr = sample->SetSampleDuration(10000000 / fps);
    if (FAILED(hr)) sample.Reset();
    return sample;
}
}

struct MfSurfaceEncoder::Impl {
    ComPtr<ID3D11Device> device;
    ComPtr<ID3D11DeviceContext> context;
    ComPtr<ID3D11Texture2D> staging;
    std::unique_ptr<Encoder> encoder;
    Config config;
    std::thread::id owner = std::this_thread::get_id();
    uint32_t width = 0, height = 0;
    DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
    std::atomic_uint64_t keyframe_requests{1};
    uint64_t admitted_keyframe_requests = 0;
    int64_t last_pts = -1;
    std::string error;

    bool check_thread() {
        if (owner == std::this_thread::get_id()) return true;
        error = "Media Foundation surface encoder used from another worker";
        return false;
    }

    bool prepare(ID3D11Texture2D* texture) {
        if (!texture || !check_thread()) return false;
        if (!detail::texture_belongs_to_device(texture, device.Get())) {
            error = "capture surface belongs to another D3D11 device";
            encoder.reset();
            return false;
        }
        D3D11_TEXTURE2D_DESC desc{};
        texture->GetDesc(&desc);
        if (desc.Format != DXGI_FORMAT_B8G8R8A8_UNORM
            || desc.Width != config.width || desc.Height != config.height || (desc.Width & 1)
            || (desc.Height & 1) || desc.ArraySize != 1 || desc.MipLevels != 1
            || desc.SampleDesc.Count != 1 || desc.Width > max_width || desc.Height > max_height
            || uint64_t(desc.Width) * desc.Height > max_pixels) {
            error = "capture surface does not match the bounded SDR BGRA codec profile";
            encoder.reset();
            return false;
        }
        if (!staging) {
            auto staging_desc = desc;
            staging_desc.Usage = D3D11_USAGE_STAGING;
            staging_desc.BindFlags = 0;
            staging_desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
            staging_desc.MiscFlags = 0;
            HRESULT hr = device->CreateTexture2D(&staging_desc, nullptr, &staging);
            if (FAILED(hr)) {
                error = "bounded D3D11 staging texture creation failed";
                encoder.reset();
                return false;
            }
            width = desc.Width;
            height = desc.Height;
            format = desc.Format;
        } else if (desc.Width != width || desc.Height != height || desc.Format != format) {
            error = "capture surface identity changed during the encoder epoch";
            encoder.reset();
            return false;
        }
        context->CopyResource(staging.Get(), texture);
        return true;
    }
};

MfSurfaceEncoder::MfSurfaceEncoder(std::unique_ptr<Impl> impl) : impl_(std::move(impl)) {}
MfSurfaceEncoder::~MfSurfaceEncoder() = default;

std::unique_ptr<MfSurfaceEncoder> MfSurfaceEncoder::create(ID3D11Device* device,
    Config const& config, std::string& error) {
    if (!device || !beamer::video::mf::valid_config(config) || config.width > max_width
        || config.height > max_height || uint64_t(config.width) * config.height > max_pixels) {
        error = "invalid bounded native encoder setup";
        return {};
    }
    auto impl = std::make_unique<Impl>();
    impl->device = device;
    impl->device->GetImmediateContext(&impl->context);
    impl->config = config;
    impl->encoder = Encoder::create(config, error);
    if (!impl->encoder || !impl->encoder->hardware()) return {};
    error.clear();
    return std::unique_ptr<MfSurfaceEncoder>(new MfSurfaceEncoder(std::move(impl)));
}

Result MfSurfaceEncoder::submit(ID3D11Texture2D* texture, int64_t pts) {
    return submit_impl(texture, pts, nullptr, nullptr);
}

Result MfSurfaceEncoder::submit_attended(ID3D11Texture2D* texture, int64_t pts,
    AttendedPlanSnapshot const& plan, AttendedSourceObservationV1& observation) {
    return submit_impl(texture, pts, &plan, &observation);
}

Result MfSurfaceEncoder::submit_impl(ID3D11Texture2D* texture, int64_t pts,
    AttendedPlanSnapshot const* plan, AttendedSourceObservationV1* observation) {
    auto& p = *impl_;
    if (!p.check_thread() || !p.encoder) return Result::failed;
    if ((plan == nullptr) != (observation == nullptr)
        || (plan && (!plan->native_plan_id || pts < 0
            || uint64_t(pts) > std::numeric_limits<uint64_t>::max() / 100
            || uint64_t(pts) < plan->plan.phase_boundary_100ns
            || plan->plan.generation == 0
            || plan->plan.output_width != p.config.width
            || plan->plan.output_height != p.config.height))) {
        p.error = "attended encoder input does not match the immutable source plan";
        p.encoder.reset();
        return Result::failed;
    }
    if (pts < 0 || pts <= p.last_pts) {
        p.error = "captured-frame timestamp is not strictly increasing";
        p.encoder.reset();
        return Result::failed;
    }
    if (!p.prepare(texture)) return Result::failed;
    D3D11_MAPPED_SUBRESOURCE mapped{};
    HRESULT hr = p.context->Map(p.staging.Get(), 0, D3D11_MAP_READ, 0, &mapped);
    if (FAILED(hr)) {
        p.error = "D3D11 staging surface could not be read on the native media worker";
        if (observation) {
            *observation = {};
            observation->size = sizeof(*observation);
            observation->version = attended_observation_version;
            observation->native_plan_id = plan->native_plan_id;
            observation->captured_100ns = static_cast<uint64_t>(pts);
            observation->generation = plan->plan.generation;
            observation->source_width = plan->plan.source_width;
            observation->source_height = plan->plan.source_height;
            observation->output_width = p.width;
            observation->output_height = p.height;
            observation->unmeasured = 1;
            observation->failure = 1;
        }
        p.encoder.reset();
        return Result::failed;
    }
    if (plan && observation) {
        const uint64_t mapped_size = uint64_t(mapped.RowPitch) * p.height;
        AttendedFrameRecord record{};
        record.request = 1;
        record.run_nonce = plan->plan.nonce;
        record.source_generation = plan->plan.generation;
        record.display_identity = plan->plan.display_identity;
        record.captured_ns = uint64_t(pts) * 100;
        record.phase_boundary_ns = plan->plan.phase_boundary_100ns * 100;
        record.marker_sequence = plan->plan.marker_sequence;
        record.phase_ordinal = plan->plan.phase;
        record.source_width = plan->plan.source_width;
        record.source_height = plan->plan.source_height;
        record.output_width = p.width;
        record.output_height = p.height;
        record.display_left = plan->plan.display.left;
        record.display_top = plan->plan.display.top;
        record.display_right = plan->plan.display.right;
        record.display_bottom = plan->plan.display.bottom;
        record.roi_left = plan->plan.candidate.left;
        record.roi_top = plan->plan.candidate.top;
        record.roi_right = plan->plan.candidate.right;
        record.roi_bottom = plan->plan.candidate.bottom;
        record.reference_left = plan->plan.reference.left;
        record.reference_top = plan->plan.reference.top;
        record.reference_right = plan->plan.reference.right;
        record.reference_bottom = plan->plan.reference.bottom;
        const auto observed = mapped_size <= size_t(1920) * 1080 * 4
            ? inspect_attended_bgra({static_cast<uint8_t const*>(mapped.pData),
                static_cast<size_t>(mapped_size), p.width, p.height, mapped.RowPitch}, record)
            : AttendedFrameObservation{};
        *observation = {};
        observation->size = sizeof(*observation);
        observation->version = attended_observation_version;
        observation->native_plan_id = plan->native_plan_id;
        observation->captured_100ns = static_cast<uint64_t>(pts);
        observation->generation = plan->plan.generation;
        observation->source_width = plan->plan.source_width;
        observation->source_height = plan->plan.source_height;
        observation->output_width = p.width;
        observation->output_height = p.height;
        observation->bgra_reference_marker = observed.reference_marker;
        observation->bgra_candidate_present = observed.candidate_marker;
        observation->bgra_black_region = plan->plan.phase == 1 || plan->plan.phase == 3
            ? !observed.candidate_marker : 0;
        observation->valid = observed.bounds_valid && observed.identity_valid;
        const bool candidate_expected = plan->plan.phase == 0 || plan->plan.phase == 2
            || plan->plan.phase == 4;
        if (!observation->valid || !observed.reference_marker
            || observed.candidate_marker != candidate_expected
            || observation->bgra_black_region != uint32_t(!observed.candidate_marker)) {
            observation->unmeasured = 1;
            observation->failure = 1;
            p.context->Unmap(p.staging.Get(), 0);
            mapped.pData = nullptr;
            p.error = "bounded BGRA source observation could not be measured";
            p.encoder.reset();
            return Result::failed;
        }
    }
    std::vector<uint8_t> nv12;
    const auto converted = bgra_to_nv12(static_cast<const uint8_t*>(mapped.pData), mapped.RowPitch,
        p.width, p.height, nv12);
    p.context->Unmap(p.staging.Get(), 0);
    mapped.pData = nullptr;
    if (!converted) {
        p.error = "bounded BT.709 NV12 conversion rejected the captured surface";
        p.encoder.reset();
        return Result::failed;
    }
    auto sample = nv12_sample(nv12, pts, p.config.fps);
    if (!sample) {
        p.error = "bounded Media Foundation input sample allocation failed";
        p.encoder.reset();
        return Result::failed;
    }
    const auto keyframe_request = p.keyframe_requests.load(std::memory_order_acquire);
    const auto submitted = p.encoder->submit(sample.Get(), pts,
        keyframe_request != p.admitted_keyframe_requests);
    if (submitted == Result::failed) {
        p.error = p.encoder->error();
        p.encoder.reset();
        return submitted;
    }
    if (submitted == Result::ready) {
        p.last_pts = pts;
        p.admitted_keyframe_requests = keyframe_request;
    }
    return submitted;
}

Result MfSurfaceEncoder::receive(AccessUnit& output) {
    output = {};
    auto& p = *impl_;
    if (!p.check_thread() || !p.encoder) return Result::failed;
    const auto result = p.encoder->receive(output);
    if (result == Result::failed) {
        p.error = p.encoder->error();
        p.encoder.reset();
    }
    return result;
}

bool MfSurfaceEncoder::flush() {
    auto& p = *impl_;
    if (!p.check_thread() || !p.encoder) return false;
    if (!p.encoder->flush()) {
        p.error = p.encoder->error();
        p.encoder.reset();
        return false;
    }
    p.keyframe_requests.fetch_add(1, std::memory_order_release);
    p.last_pts = -1;
    return true;
}
void MfSurfaceEncoder::request_keyframe() noexcept {
    if (impl_) impl_->keyframe_requests.fetch_add(1, std::memory_order_release);
}
bool MfSurfaceEncoder::hardware() const { return impl_ && impl_->encoder && impl_->encoder->hardware(); }
std::string const& MfSurfaceEncoder::error() const { return impl_->error; }

}
#endif
