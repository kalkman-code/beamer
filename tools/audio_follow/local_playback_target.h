#pragma once
#include <cmath>

struct LocalPlaybackTarget {
    float level;
    bool mute;
};

// Zero keeps the user's level and mutes instead, so restoring never depends on a rounded scalar.
static LocalPlaybackTarget local_playback_target(float originalLevel, bool originalMute, unsigned char percent) {
    return {percent ? originalLevel * percent / 100.0f : originalLevel, originalMute || percent == 0};
}

// Holds one render session at a share of its own level, then puts it back. Volume supplies
// get(level, muted), set_level and set_mute, each returning false on failure.
template <typename Volume>
class SessionLevel {
public:
    explicit SessionLevel(Volume session) : volume(session) {}

    bool apply(unsigned char percent) {
        float level = 0;
        bool mute = false;
        if (!volume.get(level, mute)) return false;
        // The user moved this app's own slider or mute in Windows. Their choice becomes the original.
        if (!held || !same(level, appliedLevel)) originalLevel = level;
        if (!held || mute != appliedMute) originalMute = mute;
        held = true;
        appliedLevel = level;
        appliedMute = mute;
        const auto target = local_playback_target(originalLevel, originalMute, percent);
        // Mute before a level rises and unmute only once it has dropped, so no step is louder than asked.
        if (target.mute && !set_mute(true)) return false;
        if (!same(target.level, appliedLevel)) {
            if (!volume.set_level(target.level)) return false;
            appliedLevel = target.level;
        }
        return target.mute || set_mute(false);
    }

    void restore() {
        float level = 0;
        bool mute = false;
        if (!held || !volume.get(level, mute)) return;
        held = false;
        if (same(level, appliedLevel) && !same(level, originalLevel)) volume.set_level(originalLevel);
        if (mute == appliedMute && mute != originalMute) volume.set_mute(originalMute);
    }

private:
    Volume volume;
    float originalLevel = 0, appliedLevel = 0;
    bool originalMute = false, appliedMute = false, held = false;

    static bool same(float left, float right) { return std::fabs(left - right) < .0001f; }

    bool set_mute(bool mute) {
        if (appliedMute != mute && !volume.set_mute(mute)) return false;
        appliedMute = mute;
        return true;
    }
};
