#pragma once

#include <windows.h>
#include <condition_variable>
#include <cstdint>
#include <mutex>
#include <thread>
#include "hook_thread_lifecycle.h"

namespace beamer::video_win {

class LocalInputGate {
public:
    LocalInputGate() = default;
    LocalInputGate(LocalInputGate const&) = delete;
    LocalInputGate& operator=(LocalInputGate const&) = delete;
    ~LocalInputGate();

    uint64_t begin(uint64_t generation) noexcept;
    bool bind(uint64_t token, uint64_t generation, HWND prompt, HWND affirmative) noexcept;
    bool bind_once(uint64_t token, uint64_t generation, HWND prompt, HWND affirmative) noexcept;
    bool consume(uint64_t token, uint64_t generation) noexcept;
    bool consume_bound(uint64_t token, uint64_t generation, HWND expected_prompt,
                      HWND expected_affirmative) noexcept;
    void cancel(uint64_t token, uint64_t generation) noexcept;
    void revoke() noexcept;

private:
    static LRESULT CALLBACK keyboard_proc(int code, WPARAM message, LPARAM data) noexcept;
    static LRESULT CALLBACK mouse_proc(int code, WPARAM message, LPARAM data) noexcept;
    void run() noexcept;
    void shutdown() noexcept;
    bool arm_activation(HWND target, UINT key) noexcept;
    bool complete_activation(HWND target, UINT key) noexcept;
    void disarm_activation() noexcept;
    bool prompt_is_foreground(HWND prompt) const noexcept;
    bool bind_impl(uint64_t token, uint64_t generation, HWND prompt, HWND affirmative,
                   bool once) noexcept;

    mutable std::mutex mutex_;
    std::mutex lifecycle_mutex_;
    std::condition_variable ready_condition_;
    std::thread hook_thread_;
    DWORD hook_thread_id_{};
    HHOOK keyboard_hook_{};
    HHOOK mouse_hook_{};
    HWND prompt_{};
    HWND affirmative_{};
    uint64_t token_{};
    uint64_t generation_{};
    ULONGLONG expires_at_{};
    bool bound_{};
    bool activation_armed_{};
    UINT activation_key_{};
    HWND activation_target_{};
    ULONGLONG activation_at_{};
    bool physical_confirmation_{};
    bool immutable_binding_{};
    HookThreadLifecycle hook_lifecycle_;
    bool stopping_{};
};

} // namespace beamer::video_win
