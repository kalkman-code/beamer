#pragma once

#include <cstdint>
#include <functional>
#include <mutex>
#include <utility>

namespace beamer::video_win {

class CaptureAdmission {
public:
    template <typename Validate>
    bool arm(uint64_t generation, Validate&& validate) noexcept {
        std::scoped_lock lock(mutex_);
        if (!generation || active_) return false;
        try {
            if (!std::invoke(std::forward<Validate>(validate))) return false;
        } catch (...) {
            return false;
        }
        generation_ = generation;
        active_ = true;
        return true;
    }

    template <typename Invalidate>
    bool revoke(Invalidate&& invalidate) noexcept {
        std::scoped_lock lock(mutex_);
        const bool was_active = active_;
        active_ = false;
        generation_ = 0;
        try { std::invoke(std::forward<Invalidate>(invalidate)); } catch (...) {}
        return was_active;
    }

    template <typename Invalidate>
    bool revoke(uint64_t generation, Invalidate&& invalidate) noexcept {
        std::scoped_lock lock(mutex_);
        if (!active_ || !generation || generation != generation_) return false;
        active_ = false;
        generation_ = 0;
        try { std::invoke(std::forward<Invalidate>(invalidate)); } catch (...) {}
        return true;
    }

    void revoke() noexcept {
        (void)revoke([] {});
    }

    template <typename Validate, typename Start>
    bool start(uint64_t generation, Validate&& validate, Start&& start_capture) noexcept {
        std::scoped_lock lock(mutex_);
        if (!active_ || !generation || generation != generation_) return false;
        try {
            if (!std::invoke(std::forward<Validate>(validate))) return false;
            return std::invoke(std::forward<Start>(start_capture));
        } catch (...) {
            return false;
        }
    }

    bool current(uint64_t generation) const noexcept {
        std::scoped_lock lock(mutex_);
        return active_ && generation && generation == generation_;
    }

private:
    mutable std::mutex mutex_;
    uint64_t generation_{};
    bool active_{};
};

} // namespace beamer::video_win
