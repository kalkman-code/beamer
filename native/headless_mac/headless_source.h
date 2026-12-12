#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef void (*BHHeadlessFrameCallback)(void *context, const uint8_t *annexb,
                                        size_t length, uint64_t captured_ns,
                                        int keyframe);
typedef void (*BHHeadlessTerminationCallback)(void *context, uint64_t generation);
typedef void (*BHHeadlessErrorCallback)(void *context, int32_t error_code);

void *BHHeadlessSourceCreate(const char *mode_query_executable);
int BHHeadlessSourcePrepare(void *source, uint32_t width, uint32_t height,
                            uint32_t scale, double cadence, uint32_t codec,
                            uint32_t allow_create,
                            char *receipt, size_t receipt_capacity);
int BHHeadlessSourceStart(void *source, BHHeadlessFrameCallback callback,
                          void *context, char *receipt,
                          size_t receipt_capacity);
void BHHeadlessSourceSetTerminationCallback(void *source,
    BHHeadlessTerminationCallback callback, void *context);
void BHHeadlessSourceSetErrorCallback(void *source,
    BHHeadlessErrorCallback callback, void *context);
int BHHeadlessSourceRequestKeyframe(void *source);
void BHHeadlessSourceStopCapture(void *source);
void BHHeadlessSourceInvalidateEncoder(void *source);
void BHHeadlessSourceClearBuffers(void *source);
int BHHeadlessSourceDestroyDisplay(void *source);
void BHHeadlessSourceDestroy(void *source);
int BHHeadlessSourceEncodeSynthetic(uint32_t width, uint32_t height, uint32_t codec,
                                    char *receipt, size_t receipt_capacity);

#ifdef __cplusplus
}
#endif
