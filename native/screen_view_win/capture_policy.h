#pragma once

#include <cstdint>
#include <limits>
#include <string>

namespace beamer::video_win {

struct DesktopObservation {
    bool queries_ok = false;
    bool interactive = false;
    bool active = false;
    bool unlocked = false;
    bool input_default = false;
    bool thread_default = false;
    bool same_session = false;
    bool same_user = false;
    bool display_present = false;
};

inline bool normal_desktop(const DesktopObservation& state) noexcept {
    return state.queries_ok && state.interactive && state.active && state.unlocked
        && state.input_default && state.thread_default && state.same_session
        && state.same_user && state.display_present;
}

// The native owner serialises this fence with surface disposal and output access.
// Observations are fresh native samples, never remote messages or consent evidence.
class CaptureFence {
public:
    bool observe(const DesktopObservation& state) noexcept {
        if (!normal_desktop(state)) {
            revoke();
            return false;
        }
        observed_safe_ = true;
        return true;
    }

    bool approve(const std::string& display_id, const std::string& native_id) {
        if (active_ || !observed_safe_ || generation_ == max_generation
            || !valid_id(display_id) || !valid_id(native_id)) return false;
        display_ = display_id;
        native_ = native_id;
        ++generation_;
        active_ = true;
        return true;
    }

    void revoke() noexcept {
        active_ = false;
        observed_safe_ = false;
        display_.clear();
        native_.clear();
        if (generation_ != max_generation) ++generation_;
    }

    bool permit(std::uint64_t generation, const std::string& display_id,
                const std::string& native_id) const noexcept {
        return active_ && observed_safe_ && generation == generation_
            && display_id == display_ && native_id == native_;
    }

    bool active() const noexcept { return active_; }
    std::uint64_t generation() const noexcept { return generation_; }

private:
    static constexpr auto max_generation = std::numeric_limits<std::uint64_t>::max();

    static bool valid_id(const std::string& value) noexcept {
        if (value.empty() || value.size() > 128) return false;
        for (unsigned char character : value) {
            if (character < 32 || character == 127) return false;
        }
        return true;
    }

    bool observed_safe_ = false;
    bool active_ = false;
    std::uint64_t generation_ = 0;
    std::string display_;
    std::string native_;
};

}
