#include "../../native/video_win/capture_policy.h"

#include <iostream>
#include <stdexcept>
#include <string>

using namespace beamer::video_win;

static void check(bool result, const char* reason) {
    if (!result) throw std::runtime_error(reason);
}

int main() {
    try {
        DesktopObservation safe{true, true, true, true, true, true, true, true, true};
        check(normal_desktop(safe), "positive normal desktop rejected");
        check(!normal_desktop({}), "unknown desktop admitted");
        bool DesktopObservation::* facts[] = {
            &DesktopObservation::queries_ok, &DesktopObservation::interactive,
            &DesktopObservation::active, &DesktopObservation::unlocked,
            &DesktopObservation::input_default, &DesktopObservation::thread_default,
            &DesktopObservation::same_session, &DesktopObservation::same_user,
            &DesktopObservation::display_present,
        };
        for (auto fact : facts) {
            auto unsafe = safe;
            unsafe.*fact = false;
            check(!normal_desktop(unsafe), "a missing safety fact admitted capture");
            CaptureFence fence;
            check(!fence.approve("display", "capture"), "approval without observation");
            check(fence.observe(safe), "safe observation rejected");
            check(fence.approve("display", "capture"), "safe approval rejected");
            const auto before = fence.generation();
            check(fence.permit(before, "display", "capture"), "current frame rejected");
            check(!fence.permit(before, "other", "capture"), "display substitution admitted");
            check(!fence.permit(before, "display", "other"), "native session substitution admitted");
            check(!fence.observe(unsafe), "unsafe observation accepted");
            check(!fence.active(), "unsafe source retained authority");
            check(fence.generation() > before, "unsafe generation unchanged");
            check(!fence.permit(before, "display", "capture"), "late callback admitted");
            check(fence.observe(safe), "unlock observation rejected");
            check(!fence.active(), "unlock resurrected grant");
            check(!fence.permit(before, "display", "capture"), "unlock resurrected old frame");
            check(fence.approve("display", "capture2"), "fresh approval rejected");
            check(!fence.permit(before, "display", "capture"), "fresh grant admitted old frame");
        }
        CaptureFence fence;
        fence.observe(safe);
        check(!fence.approve("", "capture"), "empty display accepted");
        check(!fence.approve("display", ""), "empty native session accepted");
        check(!fence.approve(std::string(129, 'x'), "capture"), "oversized display accepted");
        check(!fence.approve("display\n", "capture"), "control character identity accepted");
        check(fence.approve("display", "capture"), "initial grant rejected");
        auto before = fence.generation();
        check(!fence.approve("other", "other"), "active selection changed without revocation");
        check(fence.permit(before, "display", "capture"), "rejected replacement damaged grant");
        fence.revoke();
        check(!fence.permit(before, "display", "capture"), "Stop admitted old frame");
        check(!fence.approve("display", "capture"), "Stop reused old safety observation");
        fence.observe(safe);
        check(fence.approve("display", "capture"), "fresh observation failed");
        check(fence.generation() > before, "new grant reused generation");
        before = fence.generation();
        check(!fence.permit(before + 1, "display", "capture"), "future generation accepted");
        std::cout << "PASS capture policy: 9 unsafe facts, source binding, stale callbacks, Stop, fresh approval\n";
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "FAIL: " << error.what() << '\n';
        return 1;
    }
}
