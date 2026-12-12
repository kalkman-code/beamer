#pragma once

#include <mutex>
#include <utility>

namespace beamer::screen_view {

class CallbackFence {
    class CallbackScope {
    public:
        CallbackScope() { ++callbackDepth_; }
        ~CallbackScope() { --callbackDepth_; }
    };

public:
    bool activate() {
        std::lock_guard<std::recursive_mutex> guard(mutex_);
        if (stopping_ || unsafe_) return false;
        running_ = true;
        return true;
    }

    bool active() const {
        std::lock_guard<std::recursive_mutex> guard(mutex_);
        return running_ && !stopping_ && !unsafe_;
    }

    bool canStart() const {
        std::lock_guard<std::recursive_mutex> guard(mutex_);
        return !stopping_ && !unsafe_;
    }

    template <typename Callback>
    bool revokeUnsafe(Callback&& callback) {
        std::lock_guard<std::recursive_mutex> guard(mutex_);
        if (stopping_ || unsafe_) return false;
        running_ = false;
        unsafe_ = true;
        CallbackScope callbackScope;
        std::forward<Callback>(callback)();
        return true;
    }

    bool stop() {
        std::lock_guard<std::recursive_mutex> guard(mutex_);
        if (stopping_) return false;
        running_ = false;
        stopping_ = true;
        return true;
    }

    void deactivate() {
        std::lock_guard<std::recursive_mutex> guard(mutex_);
        running_ = false;
    }

    bool callbackOnCurrentThread() const { return callbackDepth_ != 0; }

    template <typename Callback>
    bool performIfActive(Callback&& callback) {
        std::lock_guard<std::recursive_mutex> guard(mutex_);
        if (!running_ || stopping_ || unsafe_) return false;
        CallbackScope callbackScope;
        std::forward<Callback>(callback)();
        return true;
    }

    template <typename Callback>
    bool deliver(Callback&& callback) {
        return performIfActive(std::forward<Callback>(callback));
    }

private:
    inline static thread_local unsigned callbackDepth_ = 0;
    mutable std::recursive_mutex mutex_;
    bool running_ = false;
    bool stopping_ = false;
    bool unsafe_ = false;
};

}
