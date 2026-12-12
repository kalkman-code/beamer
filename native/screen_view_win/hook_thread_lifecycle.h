#pragma once

namespace beamer::video_win {

class HookThreadLifecycle {
public:
    void starting() noexcept {
        ready_ = false;
        finished_ = false;
    }

    void publish(bool hooks_installed) noexcept { ready_ = hooks_installed; }

    void finish() noexcept {
        ready_ = false;
        finished_ = true;
    }

    bool ready() const noexcept { return ready_; }
    bool finished() const noexcept { return finished_; }

private:
    bool ready_{};
    bool finished_{};
};

} // namespace beamer::video_win
