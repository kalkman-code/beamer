#include "h264.hpp"
extern "C" {
#if defined(_WIN32)
__declspec(dllexport)
#endif
int BVH264Valid(const uint8_t* data, size_t count, uint32_t width, uint32_t height, int keyframe) try {
    return (keyframe == 0 || keyframe == 1)
        && beamer::video::validate_access_unit(data, count, width, height, keyframe == 1) ? 1 : 0;
} catch (...) { return 0; }
}
