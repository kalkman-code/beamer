#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

int BHHeadlessSourceEncodeRecordedNV12(const char *recording_path, uint32_t codec,
                                       char *receipt, size_t receipt_capacity);

#ifdef __cplusplus
}
#endif
