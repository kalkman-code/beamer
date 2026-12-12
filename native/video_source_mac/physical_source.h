#pragma once
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif
typedef void (*BVFrame)(void*, const uint8_t*, size_t, uint64_t, int);
int BVPhysicalAvailable(void);
int BVPhysicalSafe(void*);
void* BVPhysicalPrepare(const char* display_uuid, uint32_t width, uint32_t height,
                        uint32_t fps, uint32_t bitrate);
int BVPhysicalStart(void*, BVFrame, void*);
void BVPhysicalStop(void*);
int BVH264Valid(const uint8_t*, size_t, uint32_t width, uint32_t height, int keyframe);
#ifdef __cplusplus
}
#endif
