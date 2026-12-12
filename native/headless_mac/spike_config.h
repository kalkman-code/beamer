#import "display_provider.h"
#include <errno.h>
#include <stdlib.h>
#include <string.h>

static inline BOOL BHParseProbeMode(int argc, const char *const argv[], BHMode *mode) {
    if (argc != 5 || strcmp(argv[1], "--create-virtual-only") != 0 || !mode) return NO;
    uint32_t values[3];
    for (unsigned i = 0; i < 3; i++) {
        char *end = nullptr;
        errno = 0;
        unsigned long value = strtoul(argv[i + 2], &end, 10);
        if (errno || !value || value > 8192 || !end || *end || argv[i + 2][0] < '0' || argv[i + 2][0] > '9') return NO;
        values[i] = (uint32_t)value;
    }
    BHMode parsed = {values[0], values[1], values[2], 60};
    if (!BHModeIsValid(parsed)) return NO;
    *mode = parsed;
    return YES;
}

static inline BOOL BHProbeSafetyPassed(BOOL modesPassed, BOOL empty, BOOL restored, NSUInteger finalMoved) {
    return modesPassed && empty && restored && finalMoved == 0;
}
