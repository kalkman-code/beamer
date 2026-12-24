#pragma once
#include <cmath>

inline bool same_speaker_level(float left, float right) { return std::fabs(left - right) < .005f; }

// Device supplies active(), open(), get(level, muted), set_mute(muted) and released(). open() fails while the
// endpoint is absent. released() is true once anyone else has unmuted the endpoint since open().
template <typename Device>
bool undo_speaker_mute(Device& device, float level) {
    float current = 0;
    bool muted = false;
    if (!device.open() || !device.get(current, muted)) return false;
    if (!muted || !same_speaker_level(current, level)) return true;
    return device.set_mute(false);
}

template <typename Device>
class SpeakerMute {
public:
    explicit SpeakerMute(Device& endpoint) : device(endpoint) {}

    bool begin() {
        bool muted = false;
        if (!device.open() || !device.get(held_level, muted) || muted || !device.set_mute(true)) return false;
        float applied = 0;
        if (device.get(applied, muted)) held_level = applied;
        present = true;
        return true;
    }

    // Returns false once the mute is no longer Beamer's.
    bool poll() {
        if (given_up) return false;
        if (present) {
            if (device.released()) given_up = true;
            else if (!device.active()) present = false;
        } else if (device.active() && device.open()) {
            float current = 0;
            bool muted = false;
            if (!device.get(current, muted)) return true;
            given_up = !muted || !same_speaker_level(current, held_level);
            present = !given_up;
        }
        return !given_up;
    }

    // Returns true when nothing of Beamer's mute is left to undo.
    bool finish() {
        if (!poll()) return true;
        float current = 0;
        bool muted = false;
        if (!present || !device.get(current, muted)) return undo_speaker_mute(device, held_level);
        return !muted || device.set_mute(false);
    }

    float level() const { return held_level; }

private:
    Device& device;
    float held_level = 0;
    bool present = false, given_up = false;
};
