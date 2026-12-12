#pragma once

#include <cstdint>

namespace beamer::video_win {

constexpr bool attended_binding_matches(std::uintptr_t bound_prompt,
                                       std::uintptr_t bound_affirmative,
                                       std::uintptr_t expected_prompt,
                                       std::uintptr_t expected_affirmative) noexcept {
    return bound_prompt && bound_affirmative
        && bound_prompt == expected_prompt && bound_affirmative == expected_affirmative;
}

constexpr bool attended_rebind_allowed(bool immutable, bool once, bool already_bound,
                                       std::uintptr_t bound_prompt,
                                       std::uintptr_t bound_affirmative,
                                       std::uintptr_t next_prompt,
                                       std::uintptr_t next_affirmative) noexcept {
    return !(once && already_bound)
        && (!immutable || attended_binding_matches(bound_prompt, bound_affirmative,
                                                   next_prompt, next_affirmative));
}

} // namespace beamer::video_win
