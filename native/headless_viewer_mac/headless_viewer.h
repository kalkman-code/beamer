#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

void *BHViewerCreate(const char *output_id, uint32_t width, uint32_t height, uint32_t scale,
                     uint32_t output_width, uint32_t output_height,
                     uint32_t visible_x, uint32_t visible_y, uint32_t visible_width,
                     uint32_t visible_height, uint32_t cadence, const char *codec,
                     const char *departure_edge);
bool BHViewerPrepare(void *viewer);
bool BHViewerSubmitAccessUnit(void *viewer, const void *bytes, size_t length,
                             bool keyframe, double timestamp);
bool BHViewerOpen(void *viewer);
bool BHViewerTransitionComplete(void *viewer);
void BHViewerClose(void *viewer, bool immediate);
void BHViewerDestroy(void *viewer);

#ifdef __cplusplus
}
#endif
