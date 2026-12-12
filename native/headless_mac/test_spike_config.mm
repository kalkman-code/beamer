#import "spike_config.h"
#include <stdio.h>

int main(void) {
    const char *rig[] = {"probe", "--create-virtual-only", "3840", "2160", "2"};
    const char *fedora[] = {"probe", "--create-virtual-only", "3200", "1800", "2"};
    const char *odd[] = {"probe", "--create-virtual-only", "3839", "2160", "2"};
    const char *suffix[] = {"probe", "--create-virtual-only", "3840x", "2160", "2"};
    BHMode mode = {};
    unsigned failures = 0;
    if (!BHParseProbeMode(5, rig, &mode) || mode.width != 3840 || mode.height != 2160 || mode.scale != 2 || mode.refreshRate != 60) failures++;
    if (!BHParseProbeMode(5, fedora, &mode) || mode.width != 3200 || mode.height != 1800 || mode.scale != 2) failures++;
    if (BHParseProbeMode(5, odd, &mode)) failures++;
    if (BHParseProbeMode(5, suffix, &mode)) failures++;
    if (BHParseProbeMode(2, rig, &mode)) failures++;
    if (!BHProbeSafetyPassed(YES, YES, YES, 0)) failures++;
    if (BHProbeSafetyPassed(YES, YES, YES, 1)) failures++;
    if (BHProbeSafetyPassed(YES, NO, YES, 0)) failures++;
    if (BHProbeSafetyPassed(YES, YES, NO, 0)) failures++;
    if (BHProbeSafetyPassed(NO, YES, YES, 0)) failures++;
    printf("spike config: %u failures\n", failures);
    return failures ? 1 : 0;
}
