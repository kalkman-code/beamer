#include "../h264.hpp"
#ifdef NDEBUG
#undef NDEBUG
#endif
#include <cstdio>
#define assert(value) do { if (!(value)) { std::fprintf(stderr, "check failed at line %d\n", __LINE__); return 1; } } while (false)
#include <cstdint>
#include <vector>

struct Bits {
    std::vector<uint8_t> bytes;
    unsigned used = 0;
    void bit(unsigned v) {
        if (used % 8 == 0) bytes.push_back(0);
        bytes.back() |= (v & 1) << (7 - used++ % 8);
    }
    void bits(unsigned v, unsigned n) { while (n) bit(v >> --n); }
    void ue(unsigned v) {
        unsigned n = 0, code = v + 1;
        for (unsigned x = code; x >>= 1;) ++n;
        for (unsigned i = 0; i < n; ++i) bit(0);
        bits(code, n + 1);
    }
    void end() { bit(1); while (used % 8) bit(0); }
};

std::vector<uint8_t> frame(unsigned profile = 66, unsigned width = 640,
                           unsigned height = 360, unsigned slice_type = 2,
                           unsigned constraints = 0xc0, bool idr = true, unsigned transfer = 1) {
    std::vector<uint8_t> out;
    auto nal = [&](unsigned type, Bits b) {
        b.end();
        out.insert(out.end(), {0, 0, 0, 1, uint8_t(type | 0x60)});
        unsigned zeros = 0;
        for (auto x : b.bytes) {
            if (zeros == 2 && x <= 3) { out.push_back(3); zeros = 0; }
            out.push_back(x); zeros = x == 0 ? zeros + 1 : 0;
        }
    };
    Bits s; s.bits(profile, 8); s.bits(constraints, 8); s.bits(40, 8);
    s.ue(0); s.ue(0); s.ue(2); s.ue(1); s.bit(0);
    s.ue((width + 15) / 16 - 1); s.ue((height + 15) / 16 - 1);
    s.bit(1); s.bit(1); s.bit(height % 16 != 0);
    if (height % 16) { s.ue(0); s.ue(0); s.ue(0); s.ue((16 - height % 16) / 2); }
    s.bit(1); s.bit(0); s.bit(0); s.bit(1); s.bits(5, 3); s.bit(0); s.bit(1);
    s.bits(1, 8); s.bits(transfer, 8); s.bits(1, 8);
    s.bit(0); s.bit(0); s.bit(0); s.bit(0); s.bit(0); s.bit(0); nal(7, s);
    Bits p; p.ue(0); p.ue(0); p.bit(0); p.bit(0); p.ue(0);
    p.ue(0); p.ue(0); p.bit(0); p.bits(0, 2); p.ue(0); p.ue(0); p.ue(0);
    p.bit(1); p.bit(0); p.bit(0); nal(8, p);
    Bits sl; sl.ue(0); sl.ue(slice_type); sl.ue(0); nal(idr ? 5 : 1, sl);
    return out;
}

#ifndef BV_TEST_NO_MAIN
int main() {
    using beamer::video::validate_access_unit;
    auto good = frame();
    assert(validate_access_unit(good.data(), good.size(), 640, 360, true));
    auto bad_profile = frame(100);
    assert(!validate_access_unit(bad_profile.data(), bad_profile.size(), 640, 360, true));
    auto bad_constraint = frame(66, 640, 360, 2, 0x80);
    assert(!validate_access_unit(bad_constraint.data(), bad_constraint.size(), 640, 360, true));
    auto bframe = frame(66, 640, 360, 1);
    assert(!validate_access_unit(bframe.data(), bframe.size(), 640, 360, true));
    assert(!validate_access_unit(good.data(), good.size(), 1280, 720, true));
    auto huge = frame(66, 8192, 8192);
    assert(!validate_access_unit(huge.data(), huge.size(), 8192, 8192, true));
    auto square = frame(66, 1440, 1440);
    assert(!validate_access_unit(square.data(), square.size(), 1440, 1440, true));
    auto non_idr = frame(66, 640, 360, 0, 0xc0, false);
    assert(!validate_access_unit(non_idr.data(), non_idr.size(), 640, 360, true));
    assert(validate_access_unit(non_idr.data(), non_idr.size(), 640, 360));
    assert(!validate_access_unit(nullptr, 0, 640, 360));
    std::vector<uint8_t> oversized(256 * 1024 + 1);
    assert(!validate_access_unit(oversized.data(), oversized.size(), 640, 360));
    auto hdr = frame(66, 640, 360, 2, 0xc0, true, 16);
    assert(!validate_access_unit(hdr.data(), hdr.size(), 640, 360, true));
    for (size_t n = 0; n < good.size(); ++n) {
        if (n < 6) assert(!validate_access_unit(good.data(), n, 640, 360, true));
    }
}
#endif
