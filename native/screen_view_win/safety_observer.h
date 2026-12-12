#pragma once

#include <atomic>
#include <cstdint>
#include <memory>
#include <mutex>
#include <utility>

namespace beamer::video_win {

template <typename Capture, typename Fence, typename Validate>
bool observe_safety(std::mutex& state_mutex, uint64_t& state_generation,
                    std::atomic_bool& stop_requested,
                    std::shared_ptr<Capture>& state_capture, Fence& output_fence,
                    uint64_t generation, Validate&& validate) noexcept {
    std::shared_ptr<Capture> capture;
    {
        std::scoped_lock lock(state_mutex);
        if (state_generation != generation || stop_requested.load(std::memory_order_acquire)) return false;
        capture = state_capture;
    }
    if (!capture || !output_fence.current(generation)) return false;
    try {
        if (!std::forward<Validate>(validate)(*capture)) return false;
    } catch (...) {
        return false;
    }
    {
        std::scoped_lock lock(state_mutex);
        if (state_generation != generation || stop_requested.load(std::memory_order_acquire)
            || state_capture != capture) return false;
    }
    return output_fence.current(generation);
}

}
