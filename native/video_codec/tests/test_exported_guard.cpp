#define BV_TEST_NO_MAIN
#include "test_h264.cpp"

extern "C" int BVH264Valid(const uint8_t*, size_t, uint32_t, uint32_t, int);

int main() {
    const auto accessUnit = frame();
    assert(BVH264Valid(accessUnit.data(), accessUnit.size(), 640, 360, 0) == 1);
    assert(BVH264Valid(accessUnit.data(), accessUnit.size(), 640, 360, 1) == 1);
    assert(BVH264Valid(accessUnit.data(), accessUnit.size(), 640, 360, -1) == 0);
    assert(BVH264Valid(accessUnit.data(), accessUnit.size(), 640, 360, 2) == 0);
    assert(BVH264Valid(nullptr, 0, 640, 360, 1) == 0);
    assert(BVH264Valid(accessUnit.data(), accessUnit.size(), 1280, 720, 1) == 0);
}
