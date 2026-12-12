#include <cstdlib>
#include <new>
#define BV_TEST_NO_MAIN
#include "test_h264.cpp"
#include "../guard.cpp"

static bool refuse_allocation = false;
void* operator new(size_t count) {
    if (refuse_allocation) throw std::bad_alloc();
    if (void* result = std::malloc(count)) return result;
    throw std::bad_alloc();
}
void operator delete(void* pointer) noexcept { std::free(pointer); }

int main() {
    auto accessUnit = frame();
    assert(BVH264Valid(accessUnit.data(), accessUnit.size(), 640, 360, 1) == 1);
    refuse_allocation = true;
    const int result = BVH264Valid(accessUnit.data(), accessUnit.size(), 640, 360, 1);
    refuse_allocation = false;
    assert(result == 0);
    assert(BVH264Valid(accessUnit.data(), accessUnit.size(), 640, 360, 1) == 1);
}
