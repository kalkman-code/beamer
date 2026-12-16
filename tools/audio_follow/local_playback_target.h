#pragma once

struct LocalPlaybackTarget {
    float level;
    bool mute;
};

// Zero keeps the user's level and mutes instead, so restoring never depends on a rounded scalar.
static LocalPlaybackTarget local_playback_target(float originalLevel, bool originalMute, unsigned char percent) {
    return {percent ? originalLevel * percent / 100.0f : originalLevel, originalMute || percent == 0};
}
