#pragma once

#include <cstdint>
#include <functional>
#include <mutex>
#include <utility>

namespace beamer::video_win {

class SenderFence {
public:
    bool arm(uint64_t generation) noexcept {
        std::scoped_lock lock(mutex_);
        if (active_ || generation == 0) return false;
        generation_ = generation;
        active_ = true;
        return true;
    }

    void revoke() noexcept {
        std::scoped_lock lock(mutex_);
        active_ = false;
        generation_ = 0;
    }

    bool current(uint64_t generation) const noexcept {
        std::scoped_lock lock(mutex_);
        return active_ && generation == generation_;
    }

    bool active() const noexcept {
        std::scoped_lock lock(mutex_);
        return active_;
    }

    template <typename Observe, typename Deliver>
    bool admit(uint64_t generation, Observe&& observe, Deliver&& deliver) noexcept {
        std::scoped_lock lock(mutex_);
        if (!active_ || generation != generation_) return false;
        try {
            if (!std::invoke(std::forward<Observe>(observe))
                || !active_ || generation != generation_) return false;
            std::invoke(std::forward<Deliver>(deliver));
            return active_ && generation == generation_;
        } catch (...) {
            return false;
        }
    }

private:
    mutable std::recursive_mutex mutex_;
    uint64_t generation_{};
    bool active_{};
};

}
