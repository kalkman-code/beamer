#pragma once

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <d3d11.h>
#include <wrl/client.h>
#include <atomic>
#include <memory>
#include <string>
#include "attended_observation.h"
#include "../video_codec/mf_codec.h"

namespace beamer::video_win {

namespace detail {
inline bool texture_belongs_to_device(ID3D11Texture2D* texture, ID3D11Device* device) noexcept {
    if (!texture || !device) return false;
    Microsoft::WRL::ComPtr<ID3D11Device> owner;
    texture->GetDevice(owner.GetAddressOf());
    return owner.Get() == device;
}
}

// Create, use and destroy on one dedicated MTA media worker. This bounded CPU copy
// keeps captured pixels in native memory; it does not provide a zero-copy path.
class MfSurfaceEncoder {
public:
    static std::unique_ptr<MfSurfaceEncoder> create(ID3D11Device* device,
        beamer::video::mf::Config const& config, std::string& error);
    ~MfSurfaceEncoder();
    // ready means this input was admitted; poll receive() separately for output.
    beamer::video::mf::Result submit(ID3D11Texture2D* texture, int64_t presentation_100ns);
    beamer::video::mf::Result submit_attended(ID3D11Texture2D* texture,
        int64_t presentation_100ns, AttendedPlanSnapshot const& plan,
        AttendedSourceObservationV1& observation);
    beamer::video::mf::Result receive(beamer::video::mf::AccessUnit& output);
    bool flush();
    void request_keyframe() noexcept;
    bool hardware() const;
    std::string const& error() const;

private:
    struct Impl;
    beamer::video::mf::Result submit_impl(ID3D11Texture2D* texture,
        int64_t presentation_100ns, AttendedPlanSnapshot const* plan,
        AttendedSourceObservationV1* observation);
    explicit MfSurfaceEncoder(std::unique_ptr<Impl> impl);
    std::unique_ptr<Impl> impl_;
};

}
#endif
