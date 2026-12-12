#pragma once

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <mfidl.h>
#include <wrl/client.h>
#include <cstdint>
#include <memory>
#include <string>
#include <vector>

namespace beamer::video::mf {

struct Config {
    uint32_t width = 640;
    uint32_t height = 360;
    uint32_t fps = 10;
    uint32_t bitrate = 1200000;
    bool allow_software = false;
};

struct AccessUnit {
    std::vector<uint8_t> annex_b;
    int64_t presentation_100ns = 0;
    bool idr = false;
};

enum class Result { ready, again, failed };

// Construct, call and destroy on the same dedicated MTA owner thread. No GUI,
// capture, screen settings, network, or persistent media storage is involved.
// A failed operation invalidates the instance; recreate it for a new epoch.
class Encoder {
public:
    static std::unique_ptr<Encoder> create(const Config&, std::string& error);
    ~Encoder();
    Result submit(IMFSample* tightly_packed_nv12, int64_t presentation_100ns,
                  bool force_idr = false);
    Result receive(AccessUnit&);
    bool flush();
    bool hardware() const;
    const std::string& error() const;
private:
    struct Impl;
    explicit Encoder(std::unique_ptr<Impl>);
    std::unique_ptr<Impl> impl_;
};

bool valid_config(const Config&);

} // namespace beamer::video::mf
#endif
