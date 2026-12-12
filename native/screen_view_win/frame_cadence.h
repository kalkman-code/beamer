#pragma once

#include <cstdint>

namespace beamer::video_win {

enum class FrameCadenceDecision { invalid, skip, submit };

inline constexpr FrameCadenceDecision frame_cadence(int64_t timestamp_100ns,
        int64_t previous_offer_100ns, uint32_t fps) noexcept {
    if (timestamp_100ns < 0 || fps == 0) return FrameCadenceDecision::invalid;
    if (previous_offer_100ns < 0) return FrameCadenceDecision::submit;
    if (timestamp_100ns <= previous_offer_100ns) return FrameCadenceDecision::invalid;
    constexpr int64_t units_per_second = 10'000'000;
    const auto interval = (units_per_second + static_cast<int64_t>(fps) - 1) / fps;
    return timestamp_100ns - previous_offer_100ns >= interval
        ? FrameCadenceDecision::submit : FrameCadenceDecision::skip;
}

}
