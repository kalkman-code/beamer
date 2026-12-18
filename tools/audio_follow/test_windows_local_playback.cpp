#include "local_playback_target.h"
#include <initializer_list>
#include <cassert>
#include <cmath>
#include <cstdio>

static bool near_level(float left, float right) { return std::fabs(left - right) < .00001f; }

// Check the playback target on a synthetic sample without opening a device.
int main() {
    const float sample = .8f;
    const auto half = local_playback_target(.6f, false, 50);
    assert(near_level(half.level, .3f) && !half.mute);
    assert(near_level(sample * half.level, .24f));
    const auto quiet = local_playback_target(.6f, false, 1);
    assert(near_level(quiet.level, .006f) && !quiet.mute);
    // Zero mutes and leaves the level alone, so the user's setting returns unchanged on restore.
    const auto silent = local_playback_target(.6f, false, 0);
    assert(near_level(silent.level, .6f) && silent.mute);
    // A mute the user set stays set at every level.
    for (const unsigned char percent : {0, 1, 50, 99}) assert(local_playback_target(.6f, true, percent).mute);
    // The scaled level never rises above the original.
    for (unsigned percent = 1; percent < 100; ++percent)
        assert(local_playback_target(.9f, false, static_cast<unsigned char>(percent)).level < .9f);
    std::puts("Windows local playback targets passed");
    return 0;
}
