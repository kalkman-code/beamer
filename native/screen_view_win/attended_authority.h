#pragma once

#include <cstdint>
#include <optional>
#include <string>
#include <utility>

namespace beamer::video_win {

struct AttendedScope {
    std::uintptr_t source_owner{};
    std::uintptr_t prompt{};
    std::uintptr_t affirmative{};
    std::uintptr_t indicator{};
    std::wstring recipient;
    std::wstring display_id;
    std::uint32_t profile{};
    std::uint64_t generation{};
    std::uint32_t colour{};
};

class AttendedAuthority {
public:
    bool arm(AttendedScope scope, std::uint64_t token);
    bool confirm(std::uint64_t token, std::uint64_t generation, bool consumed,
                 bool desktop_safe, bool indicator_reachable) noexcept;
    std::optional<AttendedScope> pending_scope() const;
    std::optional<AttendedScope> active_scope(std::uint64_t generation) const;
    bool available() const noexcept;
    bool pending() const noexcept;
    void revoke() noexcept;

private:
    std::optional<AttendedScope> pending_;
    std::optional<AttendedScope> active_;
    std::uint64_t token_{};
};

inline bool AttendedAuthority::arm(AttendedScope scope, std::uint64_t token) {
    if (pending_ || active_ || !token || !scope.source_owner || !scope.prompt
        || !scope.affirmative || !scope.indicator || !scope.generation
        || scope.recipient.empty() || scope.recipient.size() > 128
        || scope.display_id.empty() || scope.display_id.size() > 128
        || scope.profile > 3 || scope.colour < 1 || scope.colour > 2) return false;
    pending_ = std::move(scope);
    token_ = token;
    return true;
}

inline bool AttendedAuthority::confirm(std::uint64_t token, std::uint64_t generation,
                                       bool consumed, bool desktop_safe,
                                       bool indicator_reachable) noexcept {
    const bool accepted = pending_ && !active_ && consumed && desktop_safe
        && indicator_reachable && token && token == token_ && generation
        && generation == pending_->generation;
    token_ = 0;
    if (accepted) active_ = std::move(pending_);
    pending_.reset();
    return accepted;
}

inline std::optional<AttendedScope> AttendedAuthority::active_scope(
    std::uint64_t generation) const {
    if (!active_ || !generation || generation != active_->generation) return std::nullopt;
    return active_;
}

inline std::optional<AttendedScope> AttendedAuthority::pending_scope() const {
    return pending_;
}

inline bool AttendedAuthority::pending() const noexcept { return pending_.has_value(); }

inline bool AttendedAuthority::available() const noexcept {
    return !pending_ && !active_;
}

inline void AttendedAuthority::revoke() noexcept {
    pending_.reset();
    active_.reset();
    token_ = 0;
}

} // namespace beamer::video_win
