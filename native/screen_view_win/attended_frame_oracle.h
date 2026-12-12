#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <mutex>
#include <optional>
#include "attended_observation.h"

namespace beamer::video_win {

enum class AttendedPhase : uint32_t {
    baseline,
    monitor_protected,
    monitor_post,
    excluded_protected,
    excluded_post,
    count
};

struct AttendedFrameRecord {
    uint64_t request{};
    uint64_t run_nonce{};
    uint64_t source_generation{};
    uint64_t display_identity{};
    uint64_t captured_ns{};
    uint64_t phase_boundary_ns{};
    uint64_t marker_sequence{};
    uint32_t phase_ordinal{};
    uint32_t source_width{};
    uint32_t source_height{};
    uint32_t output_width{};
    uint32_t output_height{};
    int32_t display_left{};
    int32_t display_top{};
    int32_t display_right{};
    int32_t display_bottom{};
    int32_t roi_left{};
    int32_t roi_top{};
    int32_t roi_right{};
    int32_t roi_bottom{};
    int32_t reference_left{};
    int32_t reference_top{};
    int32_t reference_right{};
    int32_t reference_bottom{};
    AttendedSourceObservationV1 source_observation{};
};

struct AttendedFrameObservation {
    bool reference_marker{};
    bool candidate_marker{};
    bool bounds_valid{};
    bool identity_valid{};
};

class AttendedFrameOracle {
public:
    struct ResultTicket {
        AttendedFrameRecord record;
        uint64_t nonce{};
    };

    bool begin_run(uint64_t nonce, uint64_t generation, uint64_t display_identity) noexcept {
        std::scoped_lock lock(mutex_);
        if (!nonce || !generation || !display_identity || run_active_) return false;
        run_nonce_ = nonce;
        generation_ = generation;
        display_identity_ = display_identity;
        phase_ = AttendedPhase::count;
        boundary_ns_ = 0;
        next_result_nonce_ = 1;
        clear_pending();
        issued_results_.fill(0);
        evidence_.fill(false);
        terminal_failure_ = false;
        evidence_admission_open_ = false;
        transition_paused_ = false;
        run_active_ = true;
        return true;
    }

    bool begin_phase(AttendedPhase phase, uint64_t boundary_ns,
                     AttendedFrameRecord metadata) noexcept {
        std::scoped_lock lock(mutex_);
        if (!run_active_ || terminal_failure_ || phase >= AttendedPhase::count
            || !boundary_ns) return false;
        const uint32_t next = phase_ == AttendedPhase::count
            ? 0 : static_cast<uint32_t>(phase_) + 1;
        if (static_cast<uint32_t>(phase) != next
            || (phase_ != AttendedPhase::count
                && (evidence_admission_open_ || !evidence_[static_cast<size_t>(phase_)]))) return false;
        if (metadata.run_nonce != run_nonce_ || metadata.source_generation != generation_
            || metadata.display_identity != display_identity_
            || metadata.phase_ordinal != static_cast<uint32_t>(phase)
            || metadata.source_width == 0 || metadata.source_height == 0
            || metadata.output_width == 0 || metadata.output_height == 0
            || metadata.display_right <= metadata.display_left
            || metadata.display_bottom <= metadata.display_top
            || metadata.roi_right <= metadata.roi_left
            || metadata.roi_bottom <= metadata.roi_top
            || metadata.reference_right <= metadata.reference_left
            || metadata.reference_bottom <= metadata.reference_top) return false;
        clear_pending();
        issued_results_.fill(0);
        phase_ = phase;
        boundary_ns_ = boundary_ns;
        metadata.phase_boundary_ns = boundary_ns;
        phase_metadata_ = metadata;
        evidence_admission_open_ = true;
        transition_paused_ = false;
        return true;
    }

    void pause() noexcept {
        std::scoped_lock lock(mutex_);
        evidence_admission_open_ = false;
        transition_paused_ = true;
        clear_pending();
    }

    bool submit(AttendedFrameRecord record) noexcept {
        std::scoped_lock lock(mutex_);
        if (!run_active_ || terminal_failure_ || !evidence_admission_open_
            || record.captured_ns < boundary_ns_) return false;
        if (!current_locked(record) || !record.request || find_pending(record.request)) {
            terminal_failure_ = true;
            return false;
        }
        for (auto& pending : pending_) {
            if (!pending) {
                pending = record;
                return true;
            }
        }
        terminal_failure_ = true;
        return false;
    }

    std::optional<AttendedFrameRecord> admit(uint64_t request,
                                              uint64_t captured_ns) noexcept {
        std::scoped_lock lock(mutex_);
        if (!run_active_ || terminal_failure_ || phase_ == AttendedPhase::count || !request)
            return std::nullopt;
        if (!evidence_admission_open_) {
            if (!transition_paused_ && captured_ns >= boundary_ns_) terminal_failure_ = true;
            return std::nullopt;
        }
        if (captured_ns < boundary_ns_) return std::nullopt;
        AttendedFrameRecord record = phase_metadata_;
        record.request = request;
        record.captured_ns = captured_ns;
        if (find_pending(request)) {
            terminal_failure_ = true;
            return std::nullopt;
        }
        for (auto& pending : pending_) {
            if (!pending) {
                pending = record;
                return record;
            }
        }
        terminal_failure_ = true;
        return std::nullopt;
    }

    std::optional<AttendedFrameRecord> begin_decode(uint64_t request,
                                                     uint64_t generation) noexcept {
        std::scoped_lock lock(mutex_);
        const auto found = find_pending(request);
        if (!run_active_ || terminal_failure_ || !evidence_admission_open_
            || !found || generation != generation_
            || pending_[*found]->source_generation != generation_
            || pending_[*found]->phase_ordinal != static_cast<uint32_t>(phase_)) {
            return std::nullopt;
        }
        return *pending_[*found];
    }

    std::optional<ResultTicket> take_result(uint64_t request, uint64_t generation) noexcept {
        std::scoped_lock lock(mutex_);
        const auto found = find_pending(request);
        if (!run_active_ || terminal_failure_ || !evidence_admission_open_
            || !found || generation != generation_
            || pending_[*found]->source_generation != generation_
            || pending_[*found]->phase_ordinal != static_cast<uint32_t>(phase_)
            || !free_result_slot()) {
            return std::nullopt;
        }
        ResultTicket ticket{*pending_[*found], next_result_nonce_++};
        for (auto& nonce : issued_results_) if (!nonce) { nonce = ticket.nonce; break; }
        pending_[*found].reset();
        return ticket;
    }

    void fail() noexcept {
        std::scoped_lock lock(mutex_);
        terminal_failure_ = true;
        clear_pending();
    }

    bool publish(ResultTicket const& ticket, AttendedFrameObservation observation) noexcept {
        std::scoped_lock lock(mutex_);
        if (!run_active_ || terminal_failure_ || !ticket.nonce
            || ticket.record.run_nonce != run_nonce_
            || ticket.record.source_generation != generation_
            || ticket.record.display_identity != display_identity_
            || ticket.record.phase_ordinal != static_cast<uint32_t>(phase_)
            || ticket.record.captured_ns < boundary_ns_
            || !consume_result_nonce(ticket.nonce)) return false;
        if (!observation.bounds_valid || !observation.identity_valid) {
            terminal_failure_ = true;
            return false;
        }
        const auto phase = phase_;
        const bool candidate_expected = phase == AttendedPhase::baseline
            || phase == AttendedPhase::monitor_post
            || phase == AttendedPhase::excluded_post;
        if (!observation.reference_marker
            || observation.candidate_marker != candidate_expected) {
            terminal_failure_ = true;
            return false;
        }
        evidence_[static_cast<size_t>(phase)] = true;
        return true;
    }

    void stop() noexcept {
        std::scoped_lock lock(mutex_);
        run_active_ = false;
        terminal_failure_ = true;
        clear_pending();
        issued_results_.fill(0);
    }

    bool terminal_failure() const noexcept {
        std::scoped_lock lock(mutex_);
        return terminal_failure_;
    }

    bool complete() const noexcept {
        std::scoped_lock lock(mutex_);
        if (!run_active_ || terminal_failure_ || pending_count() != 0
            || evidence_admission_open_
            || phase_ != AttendedPhase::excluded_post) return false;
        for (uint64_t nonce : issued_results_) if (nonce) return false;
        for (bool phase_passed : evidence_) if (!phase_passed) return false;
        return true;
    }

    bool close_phase_if_drained() noexcept {
        std::scoped_lock lock(mutex_);
        if (!run_active_ || terminal_failure_ || phase_ == AttendedPhase::count
            || !evidence_[static_cast<size_t>(phase_)] || pending_count() != 0)
            return false;
        for (uint64_t nonce : issued_results_) if (nonce) return false;
        evidence_admission_open_ = false;
        transition_paused_ = false;
        return true;
    }

    size_t outstanding() const noexcept {
        std::scoped_lock lock(mutex_);
        return pending_count();
    }

    AttendedPhase current_phase() const noexcept {
        std::scoped_lock lock(mutex_);
        return phase_;
    }

    std::optional<AttendedFrameRecord> snapshot_record(uint64_t request,
                                                       uint64_t captured_ns) const noexcept {
        std::scoped_lock lock(mutex_);
        if (!run_active_ || terminal_failure_ || !evidence_admission_open_
            || phase_ == AttendedPhase::count || !request || captured_ns < boundary_ns_)
            return std::nullopt;
        auto record = phase_metadata_;
        record.request = request;
        record.captured_ns = captured_ns;
        return record;
    }

private:
    std::optional<size_t> find_pending(uint64_t request) const noexcept {
        for (size_t index = 0; index < pending_.size(); ++index)
            if (pending_[index] && pending_[index]->request == request) return index;
        return std::nullopt;
    }

    size_t pending_count() const noexcept {
        size_t count = 0;
        for (auto const& pending : pending_) if (pending) ++count;
        return count;
    }

    void clear_pending() noexcept {
        for (auto& pending : pending_) pending.reset();
    }

    bool free_result_slot() const noexcept {
        for (uint64_t nonce : issued_results_) if (!nonce) return true;
        return false;
    }

    bool consume_result_nonce(uint64_t nonce) noexcept {
        if (!nonce) return false;
        for (auto& issued : issued_results_) {
            if (issued == nonce) {
                issued = 0;
                return true;
            }
        }
        return false;
    }

    bool current_locked(AttendedFrameRecord const& record) const noexcept {
        return run_active_ && !terminal_failure_ && evidence_admission_open_
            && phase_ != AttendedPhase::count
            && record.run_nonce == run_nonce_
            && record.source_generation == generation_
            && record.display_identity == display_identity_
            && record.phase_ordinal == static_cast<uint32_t>(phase_)
            && record.phase_boundary_ns == boundary_ns_
            && record.marker_sequence == phase_metadata_.marker_sequence
            && record.source_width == phase_metadata_.source_width
            && record.source_height == phase_metadata_.source_height
            && record.output_width == phase_metadata_.output_width
            && record.output_height == phase_metadata_.output_height
            && record.display_left == phase_metadata_.display_left
            && record.display_top == phase_metadata_.display_top
            && record.display_right == phase_metadata_.display_right
            && record.display_bottom == phase_metadata_.display_bottom
            && record.roi_left == phase_metadata_.roi_left
            && record.roi_top == phase_metadata_.roi_top
            && record.roi_right == phase_metadata_.roi_right
            && record.roi_bottom == phase_metadata_.roi_bottom
            && record.reference_left == phase_metadata_.reference_left
            && record.reference_top == phase_metadata_.reference_top
            && record.reference_right == phase_metadata_.reference_right
            && record.reference_bottom == phase_metadata_.reference_bottom
            && record.source_width && record.source_height
            && record.output_width && record.output_height
            && record.display_right > record.display_left
            && record.display_bottom > record.display_top
            && record.roi_right > record.roi_left && record.roi_bottom > record.roi_top
            && record.reference_right > record.reference_left
            && record.reference_bottom > record.reference_top;
    }

    mutable std::mutex mutex_;
    std::array<std::optional<AttendedFrameRecord>, 2> pending_{};
    std::array<uint64_t, 2> issued_results_{};
    std::array<bool, static_cast<size_t>(AttendedPhase::count)> evidence_{};
    uint64_t run_nonce_{};
    uint64_t generation_{};
    uint64_t display_identity_{};
    uint64_t boundary_ns_{};
    uint64_t next_result_nonce_{};
    AttendedPhase phase_{AttendedPhase::count};
    AttendedFrameRecord phase_metadata_{};
    bool run_active_{};
    bool evidence_admission_open_{};
    bool transition_paused_{};
    bool terminal_failure_{};
};

} // namespace beamer::video_win
