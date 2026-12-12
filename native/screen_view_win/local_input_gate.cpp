#include "local_input_gate.h"
#include "attended_binding_policy.h"

#include <atomic>
#include <chrono>

namespace beamer::video_win {
namespace {
thread_local LocalInputGate* hook_owner{};
std::atomic<uint64_t> next_token{1};
constexpr ULONGLONG decision_lifetime_ms = 30000;
constexpr DWORD injected_keyboard = 0x10;
constexpr DWORD lower_integrity_keyboard = 0x02;
constexpr DWORD injected_mouse = 0x01;
constexpr DWORD lower_integrity_mouse = 0x02;
constexpr ULONGLONG activation_lifetime_ms = 2000;
constexpr ULONGLONG confirmation_lifetime_ms = 500;
constexpr int attended_allow_control_id = 106;
}

LocalInputGate::~LocalInputGate() { shutdown(); }

uint64_t LocalInputGate::begin(uint64_t generation) noexcept {
    if (!generation) return 0;
    try {
        std::scoped_lock lifecycle_lock(lifecycle_mutex_);
        std::thread finished_thread;
        {
            std::scoped_lock lock(mutex_);
            if (hook_thread_.joinable() && hook_lifecycle_.finished()) {
                finished_thread = std::move(hook_thread_);
                hook_lifecycle_.starting();
            }
        }
        if (finished_thread.joinable()) finished_thread.join();
        if (!hook_thread_.joinable()) {
            std::scoped_lock lock(mutex_);
            if (stopping_) return 0;
            hook_lifecycle_.starting();
            keyboard_hook_ = nullptr;
            mouse_hook_ = nullptr;
            hook_thread_id_ = 0;
            try {
                hook_thread_ = std::thread(&LocalInputGate::run, this);
            } catch (...) {
                hook_lifecycle_.finish();
                return 0;
            }
        }
        {
            std::unique_lock lock(mutex_);
            if (!ready_condition_.wait_for(lock, std::chrono::seconds(2), [this] {
                    return hook_lifecycle_.ready() || hook_lifecycle_.finished() || stopping_;
                }) || !hook_lifecycle_.ready() || !keyboard_hook_ || !mouse_hook_ || stopping_)
                return 0;
        }

        auto token = (GetTickCount64() << 16) ^ next_token.fetch_add(1, std::memory_order_relaxed);
        if (!token) token = next_token.fetch_add(1, std::memory_order_relaxed);
        std::scoped_lock lock(mutex_);
        prompt_ = nullptr;
        affirmative_ = nullptr;
        token_ = token;
        generation_ = generation;
        expires_at_ = GetTickCount64() + decision_lifetime_ms;
        bound_ = false;
        activation_armed_ = false;
        activation_key_ = 0;
        activation_target_ = nullptr;
        activation_at_ = 0;
        physical_confirmation_ = false;
        immutable_binding_ = false;
        return token;
    } catch (...) {
        return 0;
    }
}

bool LocalInputGate::bind(uint64_t token, uint64_t generation, HWND prompt,
                          HWND affirmative) noexcept {
    return bind_impl(token, generation, prompt, affirmative, false);
}

bool LocalInputGate::bind_once(uint64_t token, uint64_t generation, HWND prompt,
                               HWND affirmative) noexcept {
    return bind_impl(token, generation, prompt, affirmative, true);
}

bool LocalInputGate::bind_impl(uint64_t token, uint64_t generation, HWND prompt,
                               HWND affirmative, bool once) noexcept {
    if (!token || !prompt || !affirmative || !IsWindow(prompt) || !IsWindow(affirmative)) return false;
    DWORD prompt_process = 0;
    DWORD affirmative_process = 0;
    GetWindowThreadProcessId(prompt, &prompt_process);
    GetWindowThreadProcessId(affirmative, &affirmative_process);
    if (prompt_process != GetCurrentProcessId() || affirmative_process != prompt_process
        || GetAncestor(affirmative, GA_ROOT) != prompt || !IsWindowVisible(prompt)
        || !prompt_is_foreground(prompt)) return false;

    std::scoped_lock lock(mutex_);
    if (token_ != token || generation_ != generation
        || !attended_rebind_allowed(immutable_binding_, once, bound_,
            reinterpret_cast<std::uintptr_t>(prompt_),
            reinterpret_cast<std::uintptr_t>(affirmative_),
            reinterpret_cast<std::uintptr_t>(prompt),
            reinterpret_cast<std::uintptr_t>(affirmative))
        || GetTickCount64() >= expires_at_ || stopping_) return false;
    prompt_ = prompt;
    affirmative_ = affirmative;
    bound_ = true;
    physical_confirmation_ = false;
    immutable_binding_ = immutable_binding_ || once;
    activation_armed_ = false;
    activation_key_ = 0;
    activation_target_ = nullptr;
    activation_at_ = 0;
    return true;
}

bool LocalInputGate::consume(uint64_t token, uint64_t generation) noexcept {
    std::scoped_lock lock(mutex_);
    const bool accepted = token && token_ == token && generation_ == generation
        && bound_ && physical_confirmation_
        && GetTickCount64() < expires_at_ && prompt_is_foreground(prompt_)
        && IsWindow(prompt_) && IsWindow(affirmative_);
    if (token_ == token) {
        token_ = 0;
        generation_ = 0;
        prompt_ = nullptr;
        affirmative_ = nullptr;
        expires_at_ = 0;
        bound_ = false;
        activation_armed_ = false;
        activation_key_ = 0;
        activation_target_ = nullptr;
        activation_at_ = 0;
        physical_confirmation_ = false;
        immutable_binding_ = false;
    }
    return accepted;
}

bool LocalInputGate::consume_bound(uint64_t token, uint64_t generation,
                                   HWND expected_prompt, HWND expected_affirmative) noexcept {
    std::scoped_lock lock(mutex_);
    const bool matches = attended_binding_matches(
        reinterpret_cast<std::uintptr_t>(prompt_),
        reinterpret_cast<std::uintptr_t>(affirmative_),
        reinterpret_cast<std::uintptr_t>(expected_prompt),
        reinterpret_cast<std::uintptr_t>(expected_affirmative));
    const bool accepted = matches && token && token_ == token && generation_ == generation
        && bound_ && physical_confirmation_ && GetTickCount64() < expires_at_
        && prompt_is_foreground(expected_prompt) && IsWindow(expected_prompt)
        && IsWindowVisible(expected_prompt) && IsWindowEnabled(expected_prompt)
        && IsWindow(expected_affirmative) && IsWindowVisible(expected_affirmative)
        && IsWindowEnabled(expected_affirmative)
        && GetAncestor(expected_affirmative, GA_ROOT) == expected_prompt
        && GetDlgItem(expected_prompt, attended_allow_control_id) == expected_affirmative;
    if (token_ == token) {
        token_ = 0;
        generation_ = 0;
        prompt_ = nullptr;
        affirmative_ = nullptr;
        expires_at_ = 0;
        bound_ = false;
        activation_armed_ = false;
        activation_key_ = 0;
        activation_target_ = nullptr;
        activation_at_ = 0;
        physical_confirmation_ = false;
        immutable_binding_ = false;
    }
    return accepted;
}

void LocalInputGate::cancel(uint64_t token, uint64_t generation) noexcept {
    std::scoped_lock lock(mutex_);
    if (token_ != token || generation_ != generation) return;
    token_ = 0;
    generation_ = 0;
    prompt_ = nullptr;
    affirmative_ = nullptr;
    expires_at_ = 0;
    bound_ = false;
    activation_armed_ = false;
    activation_key_ = 0;
    activation_target_ = nullptr;
    activation_at_ = 0;
    physical_confirmation_ = false;
    immutable_binding_ = false;
}

void LocalInputGate::revoke() noexcept {
    std::scoped_lock lock(mutex_);
    token_ = 0;
    generation_ = 0;
    prompt_ = nullptr;
    affirmative_ = nullptr;
    expires_at_ = 0;
    bound_ = false;
    activation_armed_ = false;
    activation_key_ = 0;
    activation_target_ = nullptr;
    activation_at_ = 0;
    physical_confirmation_ = false;
    immutable_binding_ = false;
}

void LocalInputGate::shutdown() noexcept {
    revoke();
    DWORD thread_id = 0;
    {
        std::scoped_lock lock(mutex_);
        stopping_ = true;
        thread_id = hook_thread_id_;
    }
    if (thread_id) PostThreadMessageW(thread_id, WM_QUIT, 0, 0);
    if (hook_thread_.joinable() && hook_thread_.get_id() != std::this_thread::get_id())
        hook_thread_.join();
}

void LocalInputGate::run() noexcept {
    hook_owner = this;
    MSG message{};
    PeekMessageW(&message, nullptr, WM_USER, WM_USER, PM_NOREMOVE);
    const DWORD thread_id = GetCurrentThreadId();
    HMODULE module = GetModuleHandleW(L"screen_view_native.dll");
    HHOOK keyboard = module ? SetWindowsHookExW(WH_KEYBOARD_LL, keyboard_proc, module, 0) : nullptr;
    HHOOK mouse = module ? SetWindowsHookExW(WH_MOUSE_LL, mouse_proc, module, 0) : nullptr;
    {
        std::scoped_lock lock(mutex_);
        hook_thread_id_ = thread_id;
        keyboard_hook_ = keyboard;
        mouse_hook_ = mouse;
        hook_lifecycle_.publish(keyboard && mouse);
    }
    ready_condition_.notify_all();
    if (keyboard && mouse) {
        bool running = true;
        while (running) {
            MsgWaitForMultipleObjectsEx(0, nullptr, 100, QS_ALLINPUT, MWMO_INPUTAVAILABLE);
            while (PeekMessageW(&message, nullptr, 0, 0, PM_REMOVE)) {
                if (message.message == WM_QUIT) {
                    running = false;
                    break;
                }
                TranslateMessage(&message);
                DispatchMessageW(&message);
            }
            HWND prompt = nullptr;
            ULONGLONG expiry = 0;
            uint64_t token = 0;
            uint64_t generation = 0;
            bool bound = false;
            bool token_active = false;
            {
                std::scoped_lock lock(mutex_);
                prompt = prompt_;
                expiry = expires_at_;
                token = token_;
                generation = generation_;
                bound = bound_;
                token_active = token != 0;
                if (activation_armed_ && GetTickCount64() - activation_at_ > activation_lifetime_ms) {
                    activation_armed_ = false;
                    activation_key_ = 0;
                    activation_target_ = nullptr;
                }
            }
            if (token_active && (GetTickCount64() >= expiry
                || (bound && (!IsWindow(prompt) || !IsWindowVisible(prompt)
                              || !prompt_is_foreground(prompt)))))
                cancel(token, generation);
        }
    }
    if (keyboard) UnhookWindowsHookEx(keyboard);
    if (mouse) UnhookWindowsHookEx(mouse);
    hook_owner = nullptr;
    {
        std::scoped_lock lock(mutex_);
        keyboard_hook_ = nullptr;
        mouse_hook_ = nullptr;
        hook_thread_id_ = 0;
        hook_lifecycle_.finish();
    }
    ready_condition_.notify_all();
}

bool LocalInputGate::prompt_is_foreground(HWND prompt) const noexcept {
    const HWND foreground = GetForegroundWindow();
    return foreground && prompt && (foreground == prompt || GetAncestor(foreground, GA_ROOT) == prompt);
}

bool LocalInputGate::arm_activation(HWND target, UINT key) noexcept {
    std::scoped_lock lock(mutex_);
    if (!token_ || !bound_ || physical_confirmation_ || GetTickCount64() >= expires_at_
        || !prompt_is_foreground(prompt_) || !IsWindow(prompt_) || !IsWindow(affirmative_)
        || (target != affirmative_ && !IsChild(affirmative_, target))) {
        activation_armed_ = false;
        activation_key_ = 0;
        activation_target_ = nullptr;
        return false;
    }
    activation_armed_ = true;
    activation_key_ = key;
    activation_target_ = target;
    activation_at_ = GetTickCount64();
    return true;
}

bool LocalInputGate::complete_activation(HWND target, UINT key) noexcept {
    std::scoped_lock lock(mutex_);
    const auto now = GetTickCount64();
    const bool matches = token_ && bound_ && activation_armed_ && !physical_confirmation_
        && now - activation_at_ <= activation_lifetime_ms && key == activation_key_
        && target == activation_target_
        && prompt_is_foreground(prompt_) && IsWindow(prompt_) && IsWindow(affirmative_)
        && (target == affirmative_ || IsChild(affirmative_, target));
    activation_armed_ = false;
    activation_key_ = 0;
    activation_target_ = nullptr;
    if (matches) {
        physical_confirmation_ = true;
        expires_at_ = now + confirmation_lifetime_ms;
    }
    return matches;
}

void LocalInputGate::disarm_activation() noexcept {
    std::scoped_lock lock(mutex_);
    activation_armed_ = false;
    activation_key_ = 0;
    activation_target_ = nullptr;
}

LRESULT CALLBACK LocalInputGate::keyboard_proc(int code, WPARAM message, LPARAM data) noexcept {
    if (code == HC_ACTION && (message == WM_KEYDOWN || message == WM_SYSKEYDOWN
                              || message == WM_KEYUP || message == WM_SYSKEYUP)) {
        const auto* event = reinterpret_cast<KBDLLHOOKSTRUCT const*>(data);
        auto* gate = hook_owner;
        if (gate && event && (event->flags & (injected_keyboard | lower_integrity_keyboard))) {
            gate->disarm_activation();
        } else if (gate && event) {
            GUITHREADINFO info{};
            info.cbSize = sizeof(info);
            const DWORD foreground_thread = GetWindowThreadProcessId(GetForegroundWindow(), nullptr);
            const HWND focus = foreground_thread && GetGUIThreadInfo(foreground_thread, &info)
                ? info.hwndFocus : nullptr;
            const UINT key = (event->vkCode == VK_RETURN || event->vkCode == VK_SPACE)
                ? event->vkCode : 0;
            if (message == WM_KEYDOWN || message == WM_SYSKEYDOWN) {
                if (key) gate->arm_activation(focus, key);
                else gate->disarm_activation();
            } else if (key) {
                gate->complete_activation(focus, key);
            } else {
                gate->disarm_activation();
            }
        }
    }
    return CallNextHookEx(nullptr, code, message, data);
}

LRESULT CALLBACK LocalInputGate::mouse_proc(int code, WPARAM message, LPARAM data) noexcept {
    if (code == HC_ACTION && (message == WM_LBUTTONDOWN || message == WM_LBUTTONUP
                              || message == WM_RBUTTONDOWN || message == WM_RBUTTONUP
                              || message == WM_MBUTTONDOWN || message == WM_MBUTTONUP)) {
        const auto* event = reinterpret_cast<MSLLHOOKSTRUCT const*>(data);
        auto* gate = hook_owner;
        if (gate && event && (event->flags & (injected_mouse | lower_integrity_mouse))) {
            gate->disarm_activation();
        } else if (gate && event) {
            const HWND target = WindowFromPoint(event->pt);
            if (message == WM_LBUTTONDOWN) gate->arm_activation(target, 0);
            else if (message == WM_LBUTTONUP) gate->complete_activation(target, 0);
            else gate->disarm_activation();
        }
    }
    return CallNextHookEx(nullptr, code, message, data);
}

} // namespace beamer::video_win
