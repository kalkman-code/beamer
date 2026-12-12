#pragma once

#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <mutex>

namespace beamer::video_win {

struct AttendedObservationRectV1 {
    int32_t left, top, right, bottom;
};

struct AttendedFixturePlanV1 {
    uint32_t size;
    uint32_t version;
    uint64_t nonce;
    uint64_t generation;
    uint64_t marker_sequence;
    uint64_t phase_boundary_100ns;
    uint64_t display_identity;
    uint64_t reference_hwnd;
    uint64_t candidate_hwnd;
    uint32_t phase;
    uint32_t source_width;
    uint32_t source_height;
    uint32_t output_width;
    uint32_t output_height;
    AttendedObservationRectV1 display;
    AttendedObservationRectV1 reference;
    AttendedObservationRectV1 candidate;
    uint32_t reserved[4];
};

struct AttendedPlanSnapshot {
    AttendedFixturePlanV1 plan{};
    uint64_t native_plan_id{};
};

struct AttendedSourceObservationV1 {
    uint32_t size;
    uint32_t version;
    uint64_t native_plan_id;
    uint64_t captured_100ns;
    uint64_t generation;
    uint32_t source_width;
    uint32_t source_height;
    uint32_t output_width;
    uint32_t output_height;
    uint32_t raw_reference_marker;
    uint32_t raw_candidate_present;
    uint32_t raw_black_region;
    uint32_t bgra_reference_marker;
    uint32_t bgra_candidate_present;
    uint32_t bgra_black_region;
    uint32_t valid;
    uint32_t unmeasured;
    uint32_t failure;
    uint32_t cadence_skipped;
    uint64_t raw_observation_count;
    uint64_t bgra_observation_count;
    uint64_t unmeasured_count;
    uint64_t failure_count;
    uint64_t surface_dropped_count;
};

static_assert(sizeof(AttendedObservationRectV1) == 16);
static_assert(sizeof(AttendedFixturePlanV1) == 152);
static_assert(sizeof(AttendedSourceObservationV1) == 128);

inline constexpr uint32_t attended_observation_version = 1;
inline constexpr size_t attended_observation_capacity = 16;
inline constexpr size_t attended_observation_phase_capacity = 5;

inline bool valid_attended_plan(AttendedFixturePlanV1 const& plan) noexcept {
    constexpr uint32_t max_source_width = 3840, max_source_height = 2160;
    constexpr uint32_t max_output_width = 1920, max_output_height = 1080;
    if (plan.size != sizeof(plan) || plan.version != attended_observation_version
        || !plan.nonce || !plan.generation || !plan.phase_boundary_100ns
        || plan.phase_boundary_100ns > UINT64_MAX / 100
        || !plan.display_identity || !plan.reference_hwnd || !plan.candidate_hwnd
        || !plan.marker_sequence
        || plan.reference_hwnd == plan.candidate_hwnd || plan.phase >= 5
        || !plan.source_width || !plan.source_height
        || plan.source_width > max_source_width || plan.source_height > max_source_height
        || uint64_t(plan.source_width) * plan.source_height
            > uint64_t(max_source_width) * max_source_height
        || !plan.output_width || !plan.output_height
        || plan.output_width > max_output_width || plan.output_height > max_output_height
        || uint64_t(plan.output_width) * plan.output_height
            > uint64_t(max_output_width) * max_output_height) return false;
    for (uint32_t value : plan.reserved) if (value) return false;
    const auto inside = [](AttendedObservationRectV1 const& roi,
                           AttendedObservationRectV1 const& bounds) {
        return roi.left < roi.right && roi.top < roi.bottom
            && roi.left >= bounds.left && roi.top >= bounds.top
            && roi.right <= bounds.right && roi.bottom <= bounds.bottom;
    };
    return plan.display.left < plan.display.right && plan.display.top < plan.display.bottom
        && int64_t(plan.display.right) - plan.display.left == int64_t(plan.source_width)
        && int64_t(plan.display.bottom) - plan.display.top == int64_t(plan.source_height)
        && inside(plan.reference, plan.display) && inside(plan.candidate, plan.display)
        && (plan.reference.right <= plan.candidate.left
            || plan.candidate.right <= plan.reference.left
            || plan.reference.bottom <= plan.candidate.top
            || plan.candidate.bottom <= plan.reference.top);
}

class AttendedObservationLedger {
public:
    bool install(AttendedFixturePlanV1 const& plan, uint64_t native_plan_id) noexcept {
        std::scoped_lock lock(mutex_);
        if (!valid_attended_plan(plan) || !native_plan_id || native_plan_id <= last_plan_id_
            || failed_) return false;
        if (active_ && (plan.nonce != plan_.nonce || plan.generation != plan_.generation
            || plan.display_identity != plan_.display_identity
            || plan.phase != plan_.phase + 1
            || plan.phase_boundary_100ns <= plan_.phase_boundary_100ns
            || plan.phase_boundary_100ns <= last_raw_timestamp_
            || plan.marker_sequence <= plan_.marker_sequence
            || plan.source_width != plan_.source_width || plan.source_height != plan_.source_height
            || plan.output_width != plan_.output_width || plan.output_height != plan_.output_height
            || plan.display.left != plan_.display.left || plan.display.top != plan_.display.top
            || plan.display.right != plan_.display.right || plan.display.bottom != plan_.display.bottom
            || plan.reference.left != plan_.reference.left || plan.reference.top != plan_.reference.top
            || plan.reference.right != plan_.reference.right || plan.reference.bottom != plan_.reference.bottom
            || plan.candidate.left != plan_.candidate.left || plan.candidate.top != plan_.candidate.top
            || plan.candidate.right != plan_.candidate.right || plan.candidate.bottom != plan_.candidate.bottom
            || plan.reference_hwnd != plan_.reference_hwnd
            || plan.candidate_hwnd != plan_.candidate_hwnd)) return false;
        if (!active_ && plan.phase != 0) return false;
        if (active_) clear_locked();
        plan_ = plan;
        last_plan_id_ = native_plan_id;
        active_plan_id_ = native_plan_id;
        history_[plan.phase] = {plan, native_plan_id};
        history_count_ = static_cast<size_t>(plan.phase) + 1;
        active_ = true;
        return true;
    }

    bool resolve_plan(uint64_t generation, uint64_t captured_100ns,
                      AttendedPlanSnapshot& result, bool& current) const noexcept {
        std::scoped_lock lock(mutex_);
        if (!active_ || failed_) return false;
        // WGC can return queued frames after a phase change; attribute them by QPC time.
        for (size_t index = history_count_; index > 0; --index) {
            const size_t candidate = index - 1;
            auto const& entry = history_[candidate];
            if (!entry.native_plan_id || entry.plan.generation != generation
                || captured_100ns < entry.plan.phase_boundary_100ns) continue;
            if (candidate + 1 < history_count_
                && captured_100ns >= history_[candidate + 1].plan.phase_boundary_100ns) continue;
            result = {entry.plan, entry.native_plan_id};
            current = candidate + 1 == history_count_;
            return true;
        }
        return false;
    }

    bool observe_raw(AttendedSourceObservationV1 observation) noexcept {
        std::scoped_lock lock(mutex_);
        auto const* entry = plan_for_observation_locked(observation);
        if (!entry || observation.size != sizeof(observation)
            || observation.version != attended_observation_version || observation.valid != 1
            || observation.unmeasured || observation.failure || !observation.raw_reference_marker
            || (!phase_expects_candidate(entry->plan.phase) && observation.raw_candidate_present)
            || (phase_expects_candidate(entry->plan.phase) && !observation.raw_candidate_present)
            || observation.raw_black_region != uint32_t(!observation.raw_candidate_present))
            return fail_locked();
        if (entry->native_plan_id != active_plan_id_) {
            increment(raw_observation_count_);
            last_raw_timestamp_ = std::max(last_raw_timestamp_, observation.captured_100ns);
            return true;
        }
        if (find_locked(observation.captured_100ns)
            || observation.captured_100ns <= last_raw_timestamp_) return fail_locked();
        for (auto& slot : slots_) if (!slot.used) {
            slot = {observation, true, false};
            last_raw_timestamp_ = observation.captured_100ns;
            increment(raw_observation_count_);
            return true;
        }
        return fail_locked();
    }

    bool mark_cadence_skipped(uint64_t generation, uint64_t captured_100ns) noexcept {
        std::scoped_lock lock(mutex_);
        auto* slot = find_locked(captured_100ns);
        if (!slot && historical_timestamp_locked(generation, captured_100ns)) return true;
        if (!active_ || failed_ || !slot || generation != plan_.generation
            || slot->observation.generation != generation || slot->paired) return fail_locked();
        slot->used = false;
        increment(cadence_skipped_);
        return true;
    }

    bool mark_surface_dropped(uint64_t generation, uint64_t captured_100ns) noexcept {
        std::scoped_lock lock(mutex_);
        auto* slot = find_locked(captured_100ns);
        if (!slot && historical_timestamp_locked(generation, captured_100ns)) return true;
        if (!active_ || failed_ || !slot || generation != plan_.generation
            || slot->observation.generation != generation || slot->paired) return fail_locked();
        slot->used = false;
        increment(surface_dropped_count_);
        return true;
    }

    bool observe_bgra(AttendedSourceObservationV1 const& observation) noexcept {
        std::scoped_lock lock(mutex_);
        auto* slot = find_locked(observation.captured_100ns);
        auto const* entry = plan_for_observation_locked(observation);
        if (!entry || observation.size != sizeof(observation)
            || observation.version != attended_observation_version
            || observation.valid != 1 || observation.unmeasured || observation.failure
            || !observation.bgra_reference_marker
            || (!phase_expects_candidate(entry->plan.phase) && observation.bgra_candidate_present)
            || (phase_expects_candidate(entry->plan.phase) && !observation.bgra_candidate_present)
            || observation.bgra_black_region != uint32_t(!observation.bgra_candidate_present))
            return fail_locked();
        if (entry->native_plan_id != active_plan_id_) {
            increment(bgra_observation_count_);
            return true;
        }
        if (!slot || slot->paired
            || observation.generation != slot->observation.generation
            || observation.native_plan_id != slot->observation.native_plan_id
            || observation.source_width != slot->observation.source_width
            || observation.source_height != slot->observation.source_height
            || observation.output_width != slot->observation.output_width
            || observation.output_height != slot->observation.output_height)
            return fail_locked();
        slot->observation.bgra_reference_marker = observation.bgra_reference_marker;
        slot->observation.bgra_candidate_present = observation.bgra_candidate_present;
        slot->observation.bgra_black_region = observation.bgra_black_region;
        slot->paired = true;
        increment(bgra_observation_count_);
        return true;
    }

    bool take(uint64_t generation, uint64_t captured_100ns,
              AttendedSourceObservationV1& result) noexcept {
        std::scoped_lock lock(mutex_);
        auto* slot = find_locked(captured_100ns);
        if (!active_ || failed_ || !slot || !slot->paired
            || generation != plan_.generation || slot->observation.generation != generation)
            return fail_locked();
        if (slot->taken) return fail_locked();
        result = slot->observation;
        result.cadence_skipped = cadence_skipped_ > UINT32_MAX
            ? UINT32_MAX : static_cast<uint32_t>(cadence_skipped_);
        result.raw_observation_count = raw_observation_count_;
        result.bgra_observation_count = bgra_observation_count_;
        result.unmeasured_count = unmeasured_count_;
        result.failure_count = failure_count_;
        result.surface_dropped_count = surface_dropped_count_;
        slot->taken = true;
        return true;
    }

    bool confirm_decoded(uint64_t native_plan_id, uint64_t generation,
                         uint64_t captured_100ns) noexcept {
        std::scoped_lock lock(mutex_);
        auto* slot = find_locked(captured_100ns);
        if (!active_ || failed_ || !slot || !slot->paired || !slot->taken
            || slot->observation.native_plan_id != native_plan_id
            || slot->observation.generation != generation) return fail_locked();
        slot->used = false;
        return true;
    }

    void invalidate() noexcept {
        std::scoped_lock lock(mutex_);
        active_ = false;
        failed_ = true;
        clear_locked();
    }

    bool failed() const noexcept {
        std::scoped_lock lock(mutex_);
        return failed_;
    }

    uint64_t cadence_skipped() const noexcept {
        std::scoped_lock lock(mutex_);
        return cadence_skipped_;
    }

    bool snapshot(AttendedPlanSnapshot& result) const noexcept {
        std::scoped_lock lock(mutex_);
        if (!active_ || failed_ || !active_plan_id_) return false;
        result = {plan_, active_plan_id_};
        return true;
    }

    void record_unmeasured() noexcept {
        std::scoped_lock lock(mutex_);
        increment(unmeasured_count_);
        fail_locked();
    }

private:
    struct Slot {
        AttendedSourceObservationV1 observation{};
        bool used{};
        bool paired{};
        bool taken{};
    };

    static bool phase_expects_candidate(uint32_t phase) noexcept {
        return phase == 0 || phase == 2 || phase == 4;
    }

    struct PlanEntry {
        AttendedFixturePlanV1 plan{};
        uint64_t native_plan_id{};
    };

    PlanEntry const* plan_for_observation_locked(
        AttendedSourceObservationV1 const& observation) const noexcept {
        if (!active_ || failed_) return nullptr;
        for (size_t index = 0; index < history_count_; ++index) {
            auto const& entry = history_[index];
            if (entry.native_plan_id != observation.native_plan_id
                || entry.plan.generation != observation.generation
                || observation.captured_100ns < entry.plan.phase_boundary_100ns
                || observation.source_width != entry.plan.source_width
                || observation.source_height != entry.plan.source_height
                || observation.output_width != entry.plan.output_width
                || observation.output_height != entry.plan.output_height) continue;
            if (index + 1 < history_count_
                && observation.captured_100ns >= history_[index + 1].plan.phase_boundary_100ns)
                continue;
            return &entry;
        }
        return nullptr;
    }

    bool historical_timestamp_locked(uint64_t generation,
                                     uint64_t captured_100ns) const noexcept {
        if (!active_ || failed_) return false;
        for (size_t index = 0; index + 1 < history_count_; ++index) {
            auto const& entry = history_[index];
            if (entry.plan.generation == generation
                && captured_100ns >= entry.plan.phase_boundary_100ns
                && captured_100ns < history_[index + 1].plan.phase_boundary_100ns) return true;
        }
        return false;
    }

    Slot* find_locked(uint64_t captured_100ns) noexcept {
        for (auto& slot : slots_)
            if (slot.used && slot.observation.captured_100ns == captured_100ns) return &slot;
        return nullptr;
    }

    bool fail_locked() noexcept {
        increment(failure_count_);
        failed_ = true;
        active_ = false;
        clear_locked();
        return false;
    }

    void clear_locked() noexcept {
        slots_.fill({});
    }

    static void increment(uint64_t& value) noexcept {
        if (value != UINT64_MAX) ++value;
    }

    mutable std::mutex mutex_;
    std::array<Slot, attended_observation_capacity> slots_{};
    std::array<PlanEntry, attended_observation_phase_capacity> history_{};
    size_t history_count_{};
    AttendedFixturePlanV1 plan_{};
    uint64_t last_plan_id_{};
    uint64_t active_plan_id_{};
    uint64_t cadence_skipped_{};
    uint64_t raw_observation_count_{};
    uint64_t bgra_observation_count_{};
    uint64_t unmeasured_count_{};
    uint64_t failure_count_{};
    uint64_t surface_dropped_count_{};
    uint64_t last_raw_timestamp_{};
    bool active_{};
    bool failed_{};
};

}
