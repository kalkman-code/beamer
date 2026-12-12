#pragma once
#include <cstddef>
#include <cstdint>
#include <algorithm>
#include <vector>

namespace beamer::video {
constexpr size_t max_access_unit = 256 * 1024;

class BitReader {
    std::vector<uint8_t> rbsp_;
    size_t bit_ = 0;
    bool ok_ = true;
public:
    BitReader(const uint8_t* p, size_t n) {
        unsigned zeros = 0;
        for (size_t i = 0; i < n; ++i) {
            if (zeros == 2 && p[i] == 3) {
                if (i + 1 == n || p[i + 1] > 3) ok_ = false;
                zeros = 0;
                continue;
            }
            rbsp_.push_back(p[i]);
            zeros = p[i] == 0 ? zeros + 1 : 0;
        }
    }
    uint32_t bits(unsigned n) {
        if (n > 32 || bit_ + n > rbsp_.size() * 8) { ok_ = false; return 0; }
        uint32_t v = 0;
        while (n--) { v = (v << 1) | ((rbsp_[bit_ / 8] >> (7 - bit_ % 8)) & 1); ++bit_; }
        return v;
    }
    uint32_t ue() {
        unsigned n = 0;
        while (ok_ && !bits(1)) if (++n > 24) { ok_ = false; return 0; }
        return ((1u << n) - 1) + bits(n);
    }
    int32_t se() {
        const auto v = ue();
        return (v & 1) ? int32_t((v + 1) / 2) : -int32_t(v / 2);
    }
    bool ok() const { return ok_; }
    bool trailing() {
        if (!bits(1)) return false;
        while (ok_ && bit_ < rbsp_.size() * 8) if (bits(1)) return false;
        return ok_;
    }
};

inline bool skip_hrd(BitReader& b) {
    auto count = b.ue();
    if (count > 31) return false;
    b.bits(8);
    for (unsigned i = 0; i <= count; ++i) { b.ue(); b.ue(); b.bits(1); }
    b.bits(20);
    return b.ok();
}

inline bool bt709_vui(BitReader& b) {
    if (b.bits(1)) { if (b.bits(8) == 255) { if (!b.bits(16) || !b.bits(16)) return false; } }
    if (b.bits(1)) b.bits(1);
    if (!b.bits(1)) return false;
    b.bits(3);
    if (b.bits(1) || !b.bits(1) || b.bits(8) != 1 || b.bits(8) != 1 || b.bits(8) != 1) return false;
    if (b.bits(1)) { if (b.ue() > 5 || b.ue() > 5) return false; }
    if (b.bits(1)) {
        const uint64_t tick = b.bits(32), scale = b.bits(32);
        if (!tick || !scale || scale > tick * 60) return false;
        b.bits(1);
    }
    const bool nal_hrd = b.bits(1);
    if (nal_hrd && !skip_hrd(b)) return false;
    const bool vcl_hrd = b.bits(1);
    if (vcl_hrd && !skip_hrd(b)) return false;
    if (nal_hrd || vcl_hrd) b.bits(1);
    if (b.bits(1)) return false;
    if (b.bits(1)) {
        b.bits(1);
        for (int i = 0; i < 4; ++i) if (b.ue() > 16) return false;
        if (b.ue() != 0 || b.ue() > 4) return false;
    }
    return b.ok();
}

inline bool valid_sps(const uint8_t* p, size_t n, int w, int h) {
    if (n < 5 || n > 256) return false;
    BitReader b(p, n);
    if (b.bits(8) != 66) return false;
    const auto constraints = b.bits(8);
    const auto level = b.bits(8);
    if (!(constraints & 0x40) || (constraints & 3) || level == 0 || level > 40 || b.ue() != 0) return false;
    if (b.ue() > 12) return false;
    auto poc = b.ue();
    if (poc == 0) { if (b.ue() > 12) return false; }
    else if (poc != 2) return false;
    if (b.ue() > 4 || b.bits(1)) return false;
    const uint64_t mw = uint64_t(b.ue()) + 1, mh = uint64_t(b.ue()) + 1;
    if (mw > 120 || mh > 120 || !b.bits(1)) return false;
    b.bits(1);
    uint64_t left = 0, right = 0, top = 0, bottom = 0;
    if (b.bits(1)) { left = b.ue(); right = b.ue(); top = b.ue(); bottom = b.ue(); }
    const uint64_t cw = (left + right) * 2, ch = (top + bottom) * 2;
    return b.bits(1) && bt709_vui(b) && b.trailing() && cw < mw * 16 && ch < mh * 16
        && mw * 16 - cw == unsigned(w) && mh * 16 - ch == unsigned(h);
}

inline size_t start_code(const uint8_t* p, size_t n, size_t i) {
    if (i + 3 <= n && p[i] == 0 && p[i + 1] == 0 && p[i + 2] == 1) return 3;
    if (i + 4 <= n && p[i] == 0 && p[i + 1] == 0 && p[i + 2] == 0 && p[i + 3] == 1) return 4;
    return 0;
}

// This bounds the negotiated subset before a native parser sees it. It does not
// replace the platform decoder's complete H.264 syntax/error handling.
inline bool validate_access_unit(const uint8_t* p, size_t n, int w, int h, bool require_idr = false) {
    if (!p || n < 6 || n > max_access_unit || w < 2 || h < 2 || w % 2 || h % 2
        || std::max(w, h) > 1920 || std::min(w, h) > 1080 || !start_code(p, n, 0)) return false;
    bool sps = false, pps = false, idr = false, picture = false;
    unsigned count = 0;
    size_t pos = 0;
    while (pos < n) {
        const auto prefix = start_code(p, n, pos);
        if (!prefix || ++count > 64) return false;
        const size_t begin = pos + prefix;
        size_t end = begin;
        while (end < n && !start_code(p, n, end)) ++end;
        if (begin == end || (p[begin] & 0x80)) return false;
        const unsigned type = p[begin] & 31;
        const uint8_t* body = p + begin + 1;
        size_t len = end - begin - 1;
        if (type == 7) {
            if (sps || picture || !valid_sps(body, len, w, h)) return false;
            sps = true;
        } else if (type == 8) {
            if (pps || picture || !len || len > 256) return false;
            BitReader b(body, len);
            if (b.ue() != 0 || b.ue() != 0 || b.bits(1) || b.bits(1) || b.ue() != 0 || !b.ok()) return false;
            if (b.ue() > 3 || b.ue() > 3 || b.bits(1) || b.bits(2)) return false;
            for (int i = 0; i < 3; ++i) { auto qp = b.se(); if (qp < -26 || qp > 25) return false; }
            b.bits(1); b.bits(1);
            if (b.bits(1) || !b.trailing()) return false;
            pps = true;
        } else if (type == 1 || type == 5) {
            BitReader b(body, len);
            if (b.ue() >= unsigned((w + 15) / 16 * ((h + 15) / 16))) return false;
            const auto slice = b.ue();
            if ((slice != 0 && slice != 2 && slice != 5 && slice != 7) || b.ue() != 0 || !b.ok()) return false;
            if (type == 5 && slice != 2 && slice != 7) return false;
            if (picture && idr != (type == 5)) return false;
            picture = true; idr = type == 5;
        } else if (type != 6 && type != 9 && type != 12) return false;
        pos = end;
    }
    return picture && (!require_idr || idr) && (!idr || (sps && pps)) && (sps == pps);
}
}
