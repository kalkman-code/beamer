#pragma once

#include "frame_cadence.h"

#include <cstddef>
#include <cstdint>
#include <functional>
#include <utility>

namespace beamer::video_win {

enum class EncoderScheduleCode { accepted, again, failed };
enum class EncoderInputAction { invalid, idle, skip, submit };

class AcceptedInputCadence {
public:
    FrameCadenceDecision decide(int64_t capture_100ns, uint32_t fps) const noexcept {
        return frame_cadence(capture_100ns, previous_accepted_100ns_, fps);
    }

    void record(int64_t capture_100ns, EncoderScheduleCode result) noexcept {
        if (result == EncoderScheduleCode::accepted) previous_accepted_100ns_ = capture_100ns;
    }

    int64_t previous_accepted_100ns() const noexcept { return previous_accepted_100ns_; }

private:
    int64_t previous_accepted_100ns_{-1};
};

template <typename Unit, typename Submit, typename Receive, typename Send>
bool encoder_schedule_tick(EncoderInputAction action, Submit&& submit,
                           Receive&& receive, Send&& send) noexcept {
    if (action == EncoderInputAction::invalid) return false;
    if (action == EncoderInputAction::submit
        && std::invoke(submit) == EncoderScheduleCode::failed) return false;
    for (size_t count = 0; count < 16; ++count) {
        Unit unit{};
        const auto result = std::invoke(receive, unit);
        if (result == EncoderScheduleCode::again) return true;
        if (result == EncoderScheduleCode::failed
            || !std::invoke(send, std::move(unit))) return false;
    }
    return true;
}

} // namespace beamer::video_win
