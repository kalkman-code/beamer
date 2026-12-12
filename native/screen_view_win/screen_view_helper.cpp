#include "screen_view_helper.h"

#include "capture_win.h"
#include "frame_cadence.h"
#include "encoder_schedule.h"
#include "mf_surface_encoder.h"
#include "local_input_gate.h"
#include "sender_fence.h"
#include "safety_observer.h"
#include "capture_admission.h"
#if defined(BSV_ACCEPTANCE_BUILD)
#include "attended_authority.h"
#include "attended_pixel_matcher.h"
#endif
#include "../video_codec/mf_codec.h"

#include <chrono>
#include <algorithm>
#include <atomic>
#include <limits>
#include <memory>
#include <mutex>
#include <new>
#include <optional>
#include <string>
#include <thread>
#include <utility>

namespace {
using beamer::video_win::CaptureAdapter;
using beamer::video_win::ColourMode;
using beamer::video_win::MfSurfaceEncoder;
using beamer::video_win::PrimaryDisplay;
using beamer::video_win::SenderFence;
using beamer::video::mf::AccessUnit;
using beamer::video::mf::Config;
using beamer::video::mf::Result;

constexpr int32_t safety_failure = 1;
constexpr size_t access_unit_limit = 256 * 1024;
#if defined(BSV_ACCEPTANCE_BUILD)
constexpr int attended_stop_control_id = 102;
constexpr int attended_allow_control_id = 106;
#endif

struct SelectionHandle {
    PrimaryDisplay display;
    std::wstring display_id;
    ColourMode colour{ColourMode::Unknown};
};

struct SourceHandle {
    uint32_t api_version{1};
    SenderFence output_fence;
    beamer::video_win::CaptureAdmission admission;
    std::atomic_bool stop_requested{true};
    std::mutex state_mutex;
    std::mutex worker_mutex;
    std::shared_ptr<CaptureAdapter> capture;
    std::shared_ptr<MfSurfaceEncoder> encoder;
    std::thread worker;
    BSVFrameCallback on_frame{};
    BSVUnsafeCallback on_unsafe{};
    void* callback_context{};
    uint64_t generation{};
    beamer::video_win::LocalInputGate local_input;
#if defined(BSV_ACCEPTANCE_BUILD)
    beamer::video_win::AttendedAuthority attended_authority;
    std::optional<SelectionHandle> pending_selection;
    std::optional<SelectionHandle> active_selection;
    std::mutex attended_observation_mutex;
    std::chrono::steady_clock::time_point attended_observation_at{};
    uint64_t attended_observation_generation{};
    bool attended_observation_safe{};
    std::shared_ptr<beamer::video_win::AttendedObservationLedger> attended_ledger;
    uint64_t next_attended_plan_id{1};
#endif
};

struct ProfileConfig {
    uint32_t width;
    uint32_t height;
    uint32_t fps;
    uint32_t bitrate;
};

ProfileConfig profile_config(uint32_t profile) {
    switch (profile) {
    case 0: return {640, 360, 10, 1200000};
    case 1: return {1280, 720, 30, 4000000};
    case 2: return {1920, 1080, 30, 8000000};
    case 3: return {640, 360, 5, 600000};
    default: return {};
    }
}

std::shared_ptr<CaptureAdapter> capture_for(SourceHandle* source) {
    std::scoped_lock lock(source->state_mutex);
    return source->capture;
}

#if defined(BSV_ACCEPTANCE_BUILD)
bool indicator_reachable(HWND indicator) noexcept {
    if (!indicator || !IsWindow(indicator) || !IsWindowVisible(indicator)
        || IsIconic(indicator) || !IsWindowEnabled(indicator)
        || GetAncestor(indicator, GA_ROOT) != indicator
        || !(GetWindowLongPtrW(indicator, GWL_EXSTYLE) & WS_EX_TOPMOST)) return false;
    DWORD indicator_process{};
    GetWindowThreadProcessId(indicator, &indicator_process);
    if (indicator_process != GetCurrentProcessId()) return false;
    HWND stop = GetDlgItem(indicator, attended_stop_control_id);
    if (!stop || !IsWindow(stop) || !IsWindowVisible(stop) || !IsWindowEnabled(stop)) return false;
    DWORD stop_process{};
    GetWindowThreadProcessId(stop, &stop_process);
    if (stop_process != indicator_process || GetAncestor(stop, GA_ROOT) != indicator) return false;
    RECT bounds{};
    if (!GetWindowRect(stop, &bounds) || bounds.right <= bounds.left || bounds.bottom <= bounds.top)
        return false;
    RECT client{};
    if (!GetClientRect(indicator, &client)) return false;
    POINT client_top_left{client.left, client.top};
    POINT client_bottom_right{client.right, client.bottom};
    if (!ClientToScreen(indicator, &client_top_left)
        || !ClientToScreen(indicator, &client_bottom_right)
        || bounds.left < client_top_left.x || bounds.top < client_top_left.y
        || bounds.right > client_bottom_right.x || bounds.bottom > client_bottom_right.y) return false;
    MONITORINFO monitor{};
    monitor.cbSize = sizeof(monitor);
    HMONITOR target = MonitorFromWindow(indicator, MONITOR_DEFAULTTONULL);
    if (!target || !GetMonitorInfoW(target, &monitor)
        || bounds.left < monitor.rcMonitor.left || bounds.top < monitor.rcMonitor.top
        || bounds.right > monitor.rcMonitor.right || bounds.bottom > monitor.rcMonitor.bottom) return false;
    POINT centre{bounds.left + (bounds.right - bounds.left) / 2,
                 bounds.top + (bounds.bottom - bounds.top) / 2};
    POINT corners[]{{bounds.left + 2, bounds.top + 2}, {bounds.right - 3, bounds.top + 2},
                    {bounds.left + 2, bounds.bottom - 3}, {bounds.right - 3, bounds.bottom - 3},
                    centre};
    for (const POINT point : corners) if (WindowFromPoint(point) != stop) return false;
    return true;
}

bool prompt_scope_current(HWND prompt, HWND affirmative) noexcept {
    if (!prompt || !affirmative || !IsWindow(prompt) || !IsWindow(affirmative)
        || GetAncestor(prompt, GA_ROOT) != prompt || GetAncestor(affirmative, GA_ROOT) != prompt
        || !IsWindowVisible(prompt) || !IsWindowEnabled(prompt)
        || !IsWindowVisible(affirmative) || !IsWindowEnabled(affirmative)
        || GetDlgItem(prompt, attended_allow_control_id) != affirmative) return false;
    DWORD prompt_process{}, affirmative_process{};
    GetWindowThreadProcessId(prompt, &prompt_process);
    GetWindowThreadProcessId(affirmative, &affirmative_process);
    const HWND foreground = GetForegroundWindow();
    return prompt_process == GetCurrentProcessId() && affirmative_process == prompt_process
        && foreground && (foreground == prompt || GetAncestor(foreground, GA_ROOT) == prompt);
}

bool attended_scope_live(SourceHandle* source, uint64_t generation) noexcept {
    try {
        std::optional<beamer::video_win::AttendedScope> scope;
        std::optional<SelectionHandle> selected;
        HWND indicator{};
        {
            std::scoped_lock lock(source->state_mutex);
            scope = source->attended_authority.active_scope(generation);
            selected = source->active_selection;
        }
        if (!scope || !selected
            || scope->source_owner != reinterpret_cast<std::uintptr_t>(source)) return false;
        indicator = reinterpret_cast<HWND>(scope->indicator);
        if (!indicator_reachable(indicator)) return false;
        std::scoped_lock observation_lock(source->attended_observation_mutex);
        const auto now = std::chrono::steady_clock::now();
        if (source->attended_observation_generation == generation
            && now - source->attended_observation_at < std::chrono::milliseconds(100))
            return source->attended_observation_safe;
        const bool desktop_safe = beamer::video_win::normal_desktop(
            beamer::video_win::observe_desktop());
        auto current = beamer::video_win::observe_primary_display();
        const bool safe = desktop_safe && current && current->stable_id() == selected->display_id
            && current->monitor == selected->display.monitor
            && beamer::video_win::observe_colour(*current) == selected->colour
            && selected->display_id == scope->display_id
            && static_cast<uint32_t>(selected->colour) == scope->colour;
        source->attended_observation_generation = generation;
        source->attended_observation_at = now;
        source->attended_observation_safe = safe;
        return safe;
    } catch (...) {
        return false;
    }
}

void revoke_attended(SourceHandle* source) noexcept {
    std::shared_ptr<beamer::video_win::AttendedObservationLedger> ledger;
    {
        std::scoped_lock lock(source->attended_observation_mutex);
        ledger = source->attended_ledger;
    }
    if (ledger) ledger->invalidate();
    {
        std::scoped_lock lock(source->state_mutex);
        source->attended_authority.revoke();
        source->pending_selection.reset();
        source->active_selection.reset();
        source->generation = 0;
    }
    {
        std::scoped_lock lock(source->attended_observation_mutex);
        source->attended_observation_generation = 0;
        source->attended_observation_at = {};
        source->attended_observation_safe = false;
        source->attended_ledger.reset();
    }
}

bool fixture_window_matches(uint64_t raw, beamer::video_win::AttendedObservationRectV1 rect,
                            RECT display) noexcept {
    HWND window = reinterpret_cast<HWND>(static_cast<uintptr_t>(raw));
    if (!window || !IsWindow(window) || !IsWindowVisible(window) || IsIconic(window)) return false;
    DWORD process{};
    GetWindowThreadProcessId(window, &process);
    RECT client{};
    if (process != GetCurrentProcessId() || !GetClientRect(window, &client)
        || client.right <= client.left || client.bottom <= client.top) return false;
    POINT top_left{client.left, client.top}, bottom_right{client.right, client.bottom};
    if (!ClientToScreen(window, &top_left) || !ClientToScreen(window, &bottom_right)) return false;
    return top_left.x == rect.left && top_left.y == rect.top
        && bottom_right.x == rect.right && bottom_right.y == rect.bottom
        && rect.left >= display.left && rect.top >= display.top
        && rect.right <= display.right && rect.bottom <= display.bottom;
}

bool validate_fixture_plan(SourceHandle* source,
                           beamer::video_win::AttendedFixturePlanV1 const& plan) noexcept {
    using namespace beamer::video_win;
    if (!valid_attended_plan(plan)) return false;
    std::optional<AttendedScope> scope;
    std::optional<SelectionHandle> selected;
    {
        std::scoped_lock lock(source->state_mutex);
        scope = source->attended_authority.pending_scope();
        if (!scope) scope = source->attended_authority.active_scope(plan.generation);
        selected = source->pending_selection ? source->pending_selection : source->active_selection;
    }
    if (!scope || !selected || scope->generation != plan.generation
        || scope->profile >= 4 || scope->source_owner != reinterpret_cast<uintptr_t>(source))
        return false;
    const auto identity_hash = [](std::wstring const& identity) {
        uint64_t value = 1469598103934665603ull;
        for (wchar_t ch : identity) {
            value ^= static_cast<uint16_t>(ch);
            value *= 1099511628211ull;
        }
        return value ? value : uint64_t{1};
    };
    auto current = observe_primary_display();
    if (!current || current->stable_id() != selected->display_id
        || current->monitor != selected->display.monitor || current->stable_id() != scope->display_id
        || observe_colour(*current) != selected->colour
        || plan.display_identity != identity_hash(selected->display_id)) return false;
    MONITORINFO monitor{};
    monitor.cbSize = sizeof(monitor);
    if (!GetMonitorInfoW(selected->display.monitor, &monitor)
        || !(monitor.dwFlags & MONITORINFOF_PRIMARY)
        || plan.display.left != monitor.rcMonitor.left || plan.display.top != monitor.rcMonitor.top
        || plan.display.right != monitor.rcMonitor.right || plan.display.bottom != monitor.rcMonitor.bottom
        || plan.source_width != static_cast<uint32_t>(monitor.rcMonitor.right - monitor.rcMonitor.left)
        || plan.source_height != static_cast<uint32_t>(monitor.rcMonitor.bottom - monitor.rcMonitor.top)
        || !fixture_window_matches(plan.reference_hwnd, plan.reference, monitor.rcMonitor)
        || !fixture_window_matches(plan.candidate_hwnd, plan.candidate, monitor.rcMonitor)) return false;
    const ProfileConfig config = profile_config(scope->profile);
    const double scale = std::min(1.0, std::min(double(config.width) / plan.source_width,
                                                  double(config.height) / plan.source_height));
    const uint32_t output_width = uint32_t(plan.source_width * scale) & ~1u;
    const uint32_t output_height = uint32_t(plan.source_height * scale) & ~1u;
    return plan.output_width == output_width && plan.output_height == output_height;
}
#else
bool attended_scope_live(SourceHandle*, uint64_t) noexcept { return true; }
void revoke_attended(SourceHandle*) noexcept {}
#endif

bool start_worker(SourceHandle* state, SelectionHandle const& selected, uint64_t generation,
                  uint32_t profile, BSVFrameCallback on_frame,
                  BSVUnsafeCallback on_unsafe, void* context) noexcept;

void report_unsafe(SourceHandle* source, uint64_t generation) noexcept {
    const bool notify = source->admission.revoke(generation, [&] {
        revoke_attended(source);
        source->output_fence.revoke();
        source->local_input.revoke();
        source->stop_requested.store(true, std::memory_order_release);
    });
    if (notify && source->on_unsafe)
        source->on_unsafe(source->callback_context, safety_failure);
}

void sender_worker(SourceHandle* source, PrimaryDisplay selected, uint64_t generation,
                   ProfileConfig profile, ColourMode colour) noexcept {
    bool apartment_initialized = false;
    try {
        winrt::init_apartment(winrt::apartment_type::multi_threaded);
        apartment_initialized = true;
        auto capture = capture_for(source);
        if (!capture || !source->output_fence.current(generation)
            || source->stop_requested.load(std::memory_order_acquire)) {
            if (!source->stop_requested.load(std::memory_order_acquire))
                report_unsafe(source, generation);
        } else if (!attended_scope_live(source, generation)) {
            report_unsafe(source, generation);
        } else {
        const bool started = source->admission.start(generation, [&] {
            return !source->stop_requested.load(std::memory_order_acquire)
                && source->output_fence.current(generation)
                && attended_scope_live(source, generation);
        }, [&] {
                capture->start(selected, "screen-view-" + std::to_string(generation), colour,
                               profile.width, profile.height);
                return true;
        });
        if (!started) throw winrt::hresult_access_denied();
        if (!attended_scope_live(source, generation)) throw winrt::hresult_access_denied();

        std::shared_ptr<MfSurfaceEncoder> encoder;
        uint64_t capture_generation{};
        beamer::video_win::AcceptedInputCadence cadence;
        while (!source->stop_requested.load(std::memory_order_acquire)
               && source->output_fence.current(generation)) {
            if (!attended_scope_live(source, generation)) {
                report_unsafe(source, generation);
                break;
            }
#if defined(BSV_ACCEPTANCE_BUILD)
            beamer::video_win::AttendedPlanSnapshot attended_plan{};
            std::shared_ptr<beamer::video_win::AttendedObservationLedger> attended_ledger;
            {
                std::scoped_lock lock(source->attended_observation_mutex);
                attended_ledger = source->attended_ledger;
            }
            if (!attended_ledger || !attended_ledger->snapshot(attended_plan)) {
                report_unsafe(source, generation);
                break;
            }
#endif
            auto ticket = capture->poll(
#if defined(BSV_ACCEPTANCE_BUILD)
                &attended_plan, attended_ledger.get()
#else
                nullptr, nullptr
#endif
            );
            if (!attended_scope_live(source, generation)) {
                report_unsafe(source, generation);
                break;
            }
            beamer::video_win::EncoderInputAction action =
                beamer::video_win::EncoderInputAction::idle;
            beamer::video_win::EncoderScheduleCode submitted =
                beamer::video_win::EncoderScheduleCode::again;
            if (!ticket.serial) {
                if (!capture->active()) {
                    report_unsafe(source, generation);
                    break;
                }
            } else {
                if (!capture_generation) capture_generation = ticket.generation;
                if (ticket.generation != capture_generation || !ticket.generation) {
                    report_unsafe(source, generation);
                    break;
                }
                const auto decision = cadence.decide(ticket.capture_100ns, profile.fps);
                if (decision == beamer::video_win::FrameCadenceDecision::invalid) {
                    report_unsafe(source, generation);
                    break;
                }
                if (decision == beamer::video_win::FrameCadenceDecision::skip) {
                    if (!capture->borrow(ticket, [](ID3D11Texture2D*) {})) {
                        report_unsafe(source, generation);
                        break;
                    }
#if defined(BSV_ACCEPTANCE_BUILD)
                    if (!attended_ledger->mark_cadence_skipped(generation, ticket.capture_100ns)) {
                        report_unsafe(source, generation);
                        break;
                    }
#endif
                    action = beamer::video_win::EncoderInputAction::skip;
                } else {
                    if (!encoder) {
                        Config config{};
                        config.width = ticket.width;
                        config.height = ticket.height;
                        config.fps = profile.fps;
                        config.bitrate = profile.bitrate;
                        config.allow_software = false;
                        std::string error;
                        auto device = capture->device();
                        auto created = MfSurfaceEncoder::create(device.get(), config, error);
                        if (!created || !created->hardware()) {
                            report_unsafe(source, generation);
                            break;
                        }
                        encoder = std::shared_ptr<MfSurfaceEncoder>(std::move(created));
                        {
                            std::scoped_lock lock(source->state_mutex);
                            source->encoder = encoder;
                        }
                    }
#if defined(BSV_ACCEPTANCE_BUILD)
                    beamer::video_win::AttendedSourceObservationV1 bgra_observation{};
#endif
                    Result submit_result = Result::failed;
                    if (!capture->borrow(ticket, [&](ID3D11Texture2D* texture) {
#if defined(BSV_ACCEPTANCE_BUILD)
                            submit_result = encoder->submit_attended(texture, ticket.capture_100ns,
                                                                      attended_plan, bgra_observation);
#else
                            submit_result = encoder->submit(texture, ticket.capture_100ns);
#endif
                        })) {
                        report_unsafe(source, generation);
                        break;
                    }
                    if (submit_result == Result::failed) {
                        report_unsafe(source, generation);
                        break;
                    }
                    submitted = submit_result == Result::ready
                        ? beamer::video_win::EncoderScheduleCode::accepted
                        : beamer::video_win::EncoderScheduleCode::again;
#if defined(BSV_ACCEPTANCE_BUILD)
                    if (submit_result == Result::ready) {
                        if (!attended_ledger->observe_bgra(bgra_observation)) {
                            report_unsafe(source, generation);
                            break;
                        }
                    } else if (!attended_ledger->mark_surface_dropped(generation,
                                   static_cast<uint64_t>(ticket.capture_100ns))) {
                        report_unsafe(source, generation);
                        break;
                    }
#endif
                    action = beamer::video_win::EncoderInputAction::submit;
                    cadence.record(ticket.capture_100ns, submitted);
                }
            }

            const bool pumped = beamer::video_win::encoder_schedule_tick<AccessUnit>(
                action, [&] { return submitted; }, [&](AccessUnit& unit) {
                    if (!encoder) return beamer::video_win::EncoderScheduleCode::again;
                    const auto received = encoder->receive(unit);
                    return received == Result::ready
                        ? beamer::video_win::EncoderScheduleCode::accepted
                        : received == Result::again
                            ? beamer::video_win::EncoderScheduleCode::again
                            : beamer::video_win::EncoderScheduleCode::failed;
                }, [&](AccessUnit unit) {
                if (!attended_scope_live(source, generation) || unit.annex_b.empty()
                    || unit.annex_b.size() > access_unit_limit
                    || unit.presentation_100ns < 0
                    || uint64_t(unit.presentation_100ns) > std::numeric_limits<uint64_t>::max() / 100)
                    return false;
                const uint64_t captured_ns = static_cast<uint64_t>(unit.presentation_100ns) * 100;
                const bool admitted = source->output_fence.admit(generation,
                    [&] { return attended_scope_live(source, generation)
                        && capture->validate_output(capture_generation); }, [&] {
                        if (source->on_frame) {
                            source->on_frame(source->callback_context, unit.annex_b.data(),
                                unit.annex_b.size(), unit.idr ? 1 : 0, captured_ns, generation);
                        }
                    });
                return admitted;
            });
            if (!pumped) {
                if (!source->stop_requested.load(std::memory_order_acquire)
                    && source->output_fence.current(generation))
                    report_unsafe(source, generation);
                break;
            }
            if (!ticket.serial) std::this_thread::sleep_for(std::chrono::milliseconds(8));
        }
        }
    } catch (...) {
        report_unsafe(source, generation);
    }
    if (auto capture = capture_for(source)) capture->stop();
    {
        std::scoped_lock lock(source->state_mutex);
        source->encoder.reset();
    }
    if (apartment_initialized) {
        try { winrt::uninit_apartment(); } catch (...) {}
    }
}

void stop_source(SourceHandle* source) noexcept {
    if (!source) return;
    source->admission.revoke([&] {
#if defined(BSV_ACCEPTANCE_BUILD)
        revoke_attended(source);
        source->output_fence.revoke();
        source->local_input.revoke();
#else
        source->output_fence.revoke();
#endif
        source->stop_requested.store(true, std::memory_order_release);
    });
    std::shared_ptr<CaptureAdapter> capture;
    {
        std::scoped_lock lock(source->state_mutex);
        capture = source->capture;
    }
    if (capture) capture->stop();
    std::thread worker;
    {
        std::scoped_lock lock(source->worker_mutex);
        if (source->worker.joinable() && source->worker.get_id() != std::this_thread::get_id())
            worker = std::move(source->worker);
    }
    if (worker.joinable()) worker.join();
    {
        std::scoped_lock lock(source->state_mutex);
        source->capture.reset();
        source->encoder.reset();
        source->on_frame = nullptr;
        source->on_unsafe = nullptr;
        source->callback_context = nullptr;
        source->generation = 0;
    }
}

bool start_worker(SourceHandle* state, SelectionHandle const& selected, uint64_t generation,
                  uint32_t profile, BSVFrameCallback on_frame,
                  BSVUnsafeCallback on_unsafe, void* context) noexcept {
    const auto config = profile_config(profile);
    if (!state || !generation || !on_frame || !on_unsafe
        || !config.width || !config.height || !config.fps || !config.bitrate) return false;
    std::thread previous;
    {
        std::scoped_lock lock(state->worker_mutex);
        if (state->worker.joinable()) {
            if (state->worker.get_id() == std::this_thread::get_id()
                || state->output_fence.active()) return false;
            previous = std::move(state->worker);
        }
    }
    if (previous.joinable()) previous.join();
    state->stop_requested.store(false, std::memory_order_release);
    try {
        auto capture = std::make_shared<CaptureAdapter>();
        const bool armed = state->admission.arm(generation, [&] {
#if defined(BSV_ACCEPTANCE_BUILD)
            bool active_scope = false;
            {
                std::scoped_lock lock(state->state_mutex);
                active_scope = state->attended_authority.active_scope(generation).has_value();
            }
            if (!active_scope || !attended_scope_live(state, generation)) return false;
#endif
            if (!state->output_fence.arm(generation)) return false;
            {
                std::scoped_lock lock(state->state_mutex);
                state->capture = capture;
                state->generation = generation;
                state->on_frame = on_frame;
                state->on_unsafe = on_unsafe;
                state->callback_context = context;
            }
            return true;
        });
        if (!armed) {
            state->stop_requested.store(true, std::memory_order_release);
            return false;
        }
        {
            std::scoped_lock lock(state->worker_mutex);
            state->worker = std::thread(sender_worker, state, selected.display, generation, config,
                                        selected.colour);
        }
        return true;
    } catch (...) {
        stop_source(state);
        return false;
    }
}
}

extern "C" BSV_API void* BSVCreate(uint32_t api_version) noexcept {
    if (api_version != 1) return nullptr;
    return new (std::nothrow) SourceHandle{};
}

extern "C" BSV_API int32_t BSVIsQualified(void* source) noexcept {
    (void)source;
    return 0;
}

extern "C" BSV_API int32_t BSVObserveSafety(void* source, uint64_t generation) noexcept {
    auto state = static_cast<SourceHandle*>(source);
    if (!state || !generation || BSVIsQualified(state) != 1) return 0;
    return beamer::video_win::observe_safety(state->state_mutex, state->generation,
        state->stop_requested, state->capture, state->output_fence,
        generation, [](CaptureAdapter& capture) { return capture.validate_active(); }) ? 1 : 0;
}

extern "C" BSV_API void* BSVSelectPrimaryDisplay(void* source) noexcept {
    if (!source || BSVIsQualified(source) != 1) return nullptr;
    auto display = beamer::video_win::observe_primary_display();
    if (!display) return nullptr;
    try {
        auto selection = std::make_unique<SelectionHandle>();
        selection->display = std::move(*display);
        selection->display_id = selection->display.stable_id();
        selection->colour = beamer::video_win::observe_colour(selection->display);
        if (selection->colour == ColourMode::Unknown) return nullptr;
        if (selection->display_id.empty()) return nullptr;
        return selection.release();
    } catch (...) { return nullptr; }
}

extern "C" BSV_API wchar_t const* BSVSelectionDisplayId(void* selection) noexcept {
    auto handle = static_cast<SelectionHandle*>(selection);
    return handle ? handle->display_id.c_str() : nullptr;
}

extern "C" BSV_API void BSVSelectionDestroy(void* selection) noexcept {
    delete static_cast<SelectionHandle*>(selection);
}

extern "C" BSV_API uint64_t BSVBeginLocalDecision(void* source, uint64_t generation) noexcept {
    auto state = static_cast<SourceHandle*>(source);
    return state ? state->local_input.begin(generation) : 0;
}

extern "C" BSV_API int32_t BSVBindLocalDecision(void* source, uint64_t token,
                                                uint64_t generation,
                                                void* prompt, void* affirmative) noexcept {
    auto state = static_cast<SourceHandle*>(source);
#if defined(BSV_ACCEPTANCE_BUILD)
    return state && state->local_input.bind_once(token, generation, static_cast<HWND>(prompt),
                                                 static_cast<HWND>(affirmative)) ? 1 : 0;
#else
    return state && state->local_input.bind(token, generation, static_cast<HWND>(prompt),
                                            static_cast<HWND>(affirmative)) ? 1 : 0;
#endif
}

extern "C" BSV_API int32_t BSVConsumeLocalDecision(void* source, uint64_t token,
                                                   uint64_t generation) noexcept {
    auto state = static_cast<SourceHandle*>(source);
    return state && state->local_input.consume(token, generation) ? 1 : 0;
}

extern "C" BSV_API void BSVCancelLocalDecision(void* source, uint64_t token,
                                               uint64_t generation) noexcept {
    auto state = static_cast<SourceHandle*>(source);
    if (state) state->local_input.cancel(token, generation);
}

extern "C" BSV_API int32_t BSVStart(void* source, void* selection, uint64_t generation,
                                    uint32_t profile, BSVFrameCallback on_frame,
                                    BSVUnsafeCallback on_unsafe, void* context) noexcept {
    auto state = static_cast<SourceHandle*>(source);
    auto selected = static_cast<SelectionHandle*>(selection);
    const auto config = profile_config(profile);
    if (!state || !selected || !generation || !on_frame || !on_unsafe
        || !config.width || !config.height || !config.fps || !config.bitrate) return 0;
    if (BSVIsQualified(state) != 1) return 0;
    return start_worker(state, *selected, generation, profile, on_frame, on_unsafe, context) ? 1 : 0;
}

#if defined(BSV_ACCEPTANCE_BUILD)
extern "C" BSV_API void* BSVAttendedSelectPrimaryDisplay(void* source) noexcept {
    if (!source) return nullptr;
    auto display = beamer::video_win::observe_primary_display();
    if (!display) return nullptr;
    try {
        auto selection = std::make_unique<SelectionHandle>();
        selection->display = std::move(*display);
        selection->display_id = selection->display.stable_id();
        selection->colour = beamer::video_win::observe_colour(selection->display);
        if (selection->colour == ColourMode::Unknown || selection->display_id.empty()) return nullptr;
        return selection.release();
    } catch (...) {
        return nullptr;
    }
}

extern "C" BSV_API uint32_t BSVAttendedSelectionColour(void* selection) noexcept {
    auto selected = static_cast<SelectionHandle*>(selection);
    return selected ? static_cast<uint32_t>(selected->colour) : 0;
}

extern "C" BSV_API int32_t BSVAttendedSelectionGeometry(
    void* selection, BSVAttendedDisplayGeometryV1* geometry) noexcept {
    auto selected = static_cast<SelectionHandle*>(selection);
    if (!selected || !geometry || geometry->size != sizeof(*geometry)
        || geometry->version != 1) return 0;
    auto current = beamer::video_win::observe_primary_display();
    if (!current || current->stable_id() != selected->display_id
        || current->monitor != selected->display.monitor
        || beamer::video_win::observe_colour(*current) != selected->colour) return 0;
    MONITORINFO monitor{};
    monitor.cbSize = sizeof(monitor);
    if (!GetMonitorInfoW(selected->display.monitor, &monitor)
        || (monitor.dwFlags & MONITORINFOF_PRIMARY) == 0) return 0;
    geometry->left = monitor.rcMonitor.left;
    geometry->top = monitor.rcMonitor.top;
    geometry->right = monitor.rcMonitor.right;
    geometry->bottom = monitor.rcMonitor.bottom;
    geometry->colour = static_cast<uint32_t>(selected->colour);
    geometry->reserved = 0;
    return 1;
}

extern "C" BSV_API uint64_t BSVAttendedArmPrompt(
    void* source, void* selection, uint64_t generation, uint32_t profile,
    wchar_t const* recipient, void* prompt_value, void* affirmative_value,
    void* indicator_value) noexcept {
    auto state = static_cast<SourceHandle*>(source);
    auto selected = static_cast<SelectionHandle*>(selection);
    auto prompt = static_cast<HWND>(prompt_value);
    auto affirmative = static_cast<HWND>(affirmative_value);
    auto indicator = static_cast<HWND>(indicator_value);
    const auto config = profile_config(profile);
    if (!state || !selected || !generation || !recipient || !*recipient
        || !config.width || !config.height || !config.fps || !config.bitrate
        || prompt != indicator || !prompt_scope_current(prompt, affirmative)
        || !indicator_reachable(indicator)
        || !beamer::video_win::normal_desktop(beamer::video_win::observe_desktop())) return 0;
    {
        std::scoped_lock lock(state->state_mutex);
        if (!state->attended_authority.available()) return 0;
    }
    if (state->output_fence.active()) return 0;
    uint64_t token{};
    try {
        auto current = beamer::video_win::observe_primary_display();
        if (!current || current->stable_id() != selected->display_id
            || current->monitor != selected->display.monitor
            || beamer::video_win::observe_colour(*current) != selected->colour) return 0;
        token = state->local_input.begin(generation);
        if (!token) return 0;
        beamer::video_win::AttendedScope scope{
            reinterpret_cast<std::uintptr_t>(state),
            reinterpret_cast<std::uintptr_t>(prompt),
            reinterpret_cast<std::uintptr_t>(affirmative),
            reinterpret_cast<std::uintptr_t>(indicator),
            recipient,
            selected->display_id,
            profile,
            generation,
            static_cast<uint32_t>(selected->colour)};
        bool armed = false;
        {
            std::scoped_lock lock(state->state_mutex);
            armed = state->attended_authority.arm(std::move(scope), token);
            if (armed) state->pending_selection = *selected;
        }
        if (!armed) {
            state->local_input.cancel(token, generation);
            return 0;
        }
        if (!state->local_input.bind_once(token, generation, prompt, affirmative)) {
            revoke_attended(state);
            state->local_input.cancel(token, generation);
            return 0;
        }
        return token;
    } catch (...) {
        if (token) state->local_input.cancel(token, generation);
        revoke_attended(state);
        return 0;
    }
}

extern "C" BSV_API int32_t BSVAttendedConfirmAndStart(
    void* source, uint64_t token, uint64_t generation, BSVFrameCallback on_frame,
    BSVUnsafeCallback on_unsafe, void* context) noexcept {
    auto state = static_cast<SourceHandle*>(source);
    if (!state || !token || !generation || !on_frame || !on_unsafe) return 0;
    try {
        std::optional<beamer::video_win::AttendedScope> scope;
        {
            std::scoped_lock lock(state->state_mutex);
            scope = state->attended_authority.pending_scope();
        }
        const bool consumed = scope && state->local_input.consume_bound(token, generation,
            reinterpret_cast<HWND>(scope->prompt),
            reinterpret_cast<HWND>(scope->affirmative));
        const bool desktop_safe = beamer::video_win::normal_desktop(
            beamer::video_win::observe_desktop());
        const bool reachable = scope
            && prompt_scope_current(reinterpret_cast<HWND>(scope->prompt),
                                   reinterpret_cast<HWND>(scope->affirmative))
            && indicator_reachable(reinterpret_cast<HWND>(scope->indicator));
        std::optional<SelectionHandle> selected;
        bool accepted = false;
        {
            std::scoped_lock lock(state->state_mutex);
            accepted = state->attended_authority.confirm(token, generation, consumed,
                                                         desktop_safe, reachable);
            if (accepted && state->pending_selection) {
                state->active_selection = std::move(state->pending_selection);
                selected = state->active_selection;
            } else {
                state->pending_selection.reset();
            }
        }
        if (!accepted || !scope || !selected
            || selected->display_id != scope->display_id
            || static_cast<uint32_t>(selected->colour) != scope->colour) {
            stop_source(state);
            return 0;
        }
        if (!start_worker(state, *selected, generation, scope->profile,
                          on_frame, on_unsafe, context)) {
            stop_source(state);
            return 0;
        }
        return 1;
    } catch (...) {
        stop_source(state);
        return 0;
    }
}

extern "C" BSV_API int32_t BSVAttendedSetFixturePlan(
    void* source, beamer::video_win::AttendedFixturePlanV1 const* plan,
    uint64_t* native_plan_id) noexcept {
    auto state = static_cast<SourceHandle*>(source);
    if (!state) return 0;
    if (!plan || !native_plan_id || !validate_fixture_plan(state, *plan)) {
        std::shared_ptr<beamer::video_win::AttendedObservationLedger> ledger;
        {
            std::scoped_lock lock(state->attended_observation_mutex);
            ledger = state->attended_ledger;
        }
        if (ledger) ledger->invalidate();
        return 0;
    }
    try {
        std::scoped_lock lock(state->attended_observation_mutex);
        {
            std::scoped_lock state_lock(state->state_mutex);
            const auto scope = state->attended_authority.pending_scope();
            const auto active = state->attended_authority.active_scope(plan->generation);
            if ((!scope && !active) || (scope && scope->generation != plan->generation)
                || (!scope && active->generation != plan->generation)) return 0;
        }
        if (!state->attended_ledger)
            state->attended_ledger = std::make_shared<beamer::video_win::AttendedObservationLedger>();
        if (!state->next_attended_plan_id
            || state->next_attended_plan_id == std::numeric_limits<uint64_t>::max()) return 0;
        const uint64_t id = state->next_attended_plan_id;
        if (!state->attended_ledger->install(*plan, id)) return 0;
        ++state->next_attended_plan_id;
        *native_plan_id = id;
        return 1;
    } catch (...) { return 0; }
}

extern "C" BSV_API int32_t BSVAttendedTakeSourceObservation(
    void* source, uint64_t generation, uint64_t captured_100ns,
    beamer::video_win::AttendedSourceObservationV1* observation) noexcept {
    auto state = static_cast<SourceHandle*>(source);
    if (!state) return 0;
    std::shared_ptr<beamer::video_win::AttendedObservationLedger> ledger;
    {
        std::scoped_lock lock(state->attended_observation_mutex);
        ledger = state->attended_ledger;
    }
    if (!ledger) return 0;
    if (!generation || !observation || observation->size != sizeof(*observation)
        || observation->version != beamer::video_win::attended_observation_version) {
        ledger->invalidate();
        return 0;
    }
    return ledger->take(generation, captured_100ns, *observation) ? 1 : 0;
}

extern "C" BSV_API int32_t BSVAttendedConfirmDecodedObservation(
    void* source, uint64_t native_plan_id, uint64_t generation,
    uint64_t captured_100ns) noexcept {
    auto state = static_cast<SourceHandle*>(source);
    if (!state) return 0;
    std::shared_ptr<beamer::video_win::AttendedObservationLedger> ledger;
    {
        std::scoped_lock lock(state->attended_observation_mutex);
        ledger = state->attended_ledger;
    }
    return ledger && ledger->confirm_decoded(native_plan_id, generation, captured_100ns) ? 1 : 0;
}

extern "C" BSV_API void BSVAttendedStop(void* source) noexcept {
    stop_source(static_cast<SourceHandle*>(source));
}
#endif

extern "C" BSV_API void BSVStop(void* source) noexcept {
    auto state = static_cast<SourceHandle*>(source);
#if !defined(BSV_ACCEPTANCE_BUILD)
    if (state) state->local_input.revoke();
#endif
    stop_source(state);
}

extern "C" BSV_API int32_t BSVRequestKeyframe(void* source) noexcept {
    auto state = static_cast<SourceHandle*>(source);
    if (!state) return 0;
    uint64_t generation{};
    std::shared_ptr<MfSurfaceEncoder> encoder;
    {
        std::scoped_lock lock(state->state_mutex);
        generation = state->generation;
        encoder = state->encoder;
    }
    if (!encoder || !state->output_fence.current(generation)) return 0;
    encoder->request_keyframe();
    return 1;
}

extern "C" BSV_API void BSVDestroy(void* source) noexcept {
    auto state = static_cast<SourceHandle*>(source);
#if !defined(BSV_ACCEPTANCE_BUILD)
    if (state) state->local_input.revoke();
#endif
    stop_source(state);
    delete state;
}
