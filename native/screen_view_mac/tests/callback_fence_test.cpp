#include "../callback_fence.h"

#include <chrono>
#include <condition_variable>
#include <mutex>
#include <thread>

int main() {
    beamer::screen_view::CallbackFence fence;
    if (!fence.activate()) return 1;

    std::mutex held_mutex;
    std::condition_variable held_changed;
    bool entered = false;
    bool release = false;
    std::mutex revocation_mutex;
    std::condition_variable revocation_changed;
    bool revoker_started = false;
    bool revocation_returned = false;
    bool revoked = false;
    int delivered = 0;

    std::thread frame([&] {
        if (!fence.deliver([&] {
                std::unique_lock<std::mutex> lock(held_mutex);
                entered = true;
                held_changed.notify_all();
                held_changed.wait(lock, [&] { return release; });
                ++delivered;
            })) delivered = -1;
    });

    bool entered_on_time;
    {
        std::unique_lock<std::mutex> lock(held_mutex);
        entered_on_time = held_changed.wait_for(
            lock, std::chrono::seconds(2), [&] { return entered; });
        if (!entered_on_time) {
            release = true;
            held_changed.notify_all();
        }
    }
    if (!entered_on_time) {
        frame.join();
        return 2;
    }

    std::thread unsafe([&] {
        {
            std::lock_guard<std::mutex> lock(revocation_mutex);
            revoker_started = true;
            revocation_changed.notify_all();
        }
        const bool result = fence.revokeUnsafe([] {});
        {
            std::lock_guard<std::mutex> lock(revocation_mutex);
            revoked = result;
            revocation_returned = true;
            revocation_changed.notify_all();
        }
    });
    bool revoker_started_on_time;
    bool returned_before_release;
    {
        std::unique_lock<std::mutex> lock(revocation_mutex);
        revoker_started_on_time = revocation_changed.wait_for(
            lock, std::chrono::seconds(2), [&] { return revoker_started; });
        if (!revoker_started_on_time) {
            std::lock_guard<std::mutex> held_lock(held_mutex);
            release = true;
            held_changed.notify_all();
        }
        returned_before_release = revocation_changed.wait_for(
            lock, std::chrono::milliseconds(25), [&] { return revocation_returned; });
    }
    if (!revoker_started_on_time) {
        frame.join();
        unsafe.join();
        return 3;
    }
    {
        std::unique_lock<std::mutex> lock(held_mutex);
        release = true;
        held_changed.notify_all();
    }
    frame.join();
    unsafe.join();

    if (returned_before_release || !revoked || delivered != 1
            || fence.active() || fence.canStart() || fence.activate()) return 4;
    if (fence.deliver([&] { ++delivered; }) || delivered != 1) return 5;
    if (!fence.stop() || fence.stop() || fence.active()) return 6;

    beamer::screen_view::CallbackFence notificationFence;
    if (!notificationFence.activate()) return 7;
    std::mutex notification_mutex;
    std::condition_variable notification_changed;
    bool notification_entered = false;
    bool release_notification = false;
    bool notification_returned = false;
    bool notification_result = false;
    std::mutex stop_mutex;
    std::condition_variable stop_changed;
    bool stop_attempting = false;
    bool stop_returned = false;
    bool stop_result = false;

    std::thread notifier([&] {
        const bool result = notificationFence.revokeUnsafe([&] {
            std::unique_lock<std::mutex> lock(notification_mutex);
            notification_entered = true;
            notification_changed.notify_all();
            notification_changed.wait(lock, [&] { return release_notification; });
        });
        {
            std::lock_guard<std::mutex> lock(notification_mutex);
            notification_result = result;
            notification_returned = true;
            notification_changed.notify_all();
        }
    });
    bool notification_entered_on_time;
    {
        std::unique_lock<std::mutex> lock(notification_mutex);
        notification_entered_on_time = notification_changed.wait_for(
            lock, std::chrono::seconds(2), [&] { return notification_entered; });
        if (!notification_entered_on_time) {
            release_notification = true;
            notification_changed.notify_all();
        }
    }
    if (!notification_entered_on_time) {
        notifier.join();
        return 8;
    }

    std::thread stopper([&] {
        {
            std::lock_guard<std::mutex> lock(stop_mutex);
            stop_attempting = true;
            stop_changed.notify_all();
        }
        const bool result = notificationFence.stop();
        {
            std::lock_guard<std::mutex> lock(stop_mutex);
            stop_result = result;
            stop_returned = true;
            stop_changed.notify_all();
        }
    });
    bool stop_attempting_on_time;
    bool stop_returned_before_notification_release;
    {
        std::unique_lock<std::mutex> lock(stop_mutex);
        stop_attempting_on_time = stop_changed.wait_for(
            lock, std::chrono::seconds(2), [&] { return stop_attempting; });
        stop_returned_before_notification_release = stop_changed.wait_for(
            lock, std::chrono::milliseconds(25), [&] { return stop_returned; });
    }
    {
        std::lock_guard<std::mutex> lock(notification_mutex);
        release_notification = true;
        notification_changed.notify_all();
    }
    notifier.join();
    stopper.join();
    if (!stop_attempting_on_time || stop_returned_before_notification_release
            || !notification_returned || !notification_result || !stop_returned || !stop_result
            || notificationFence.active() || notificationFence.canStart()
            || notificationFence.activate()) return 9;
    if (notificationFence.deliver([&] { ++delivered; }) || delivered != 1) return 10;

    beamer::screen_view::CallbackFence reentrantFence;
    if (!reentrantFence.activate()) return 11;
    bool reentrant_stop_result = false;
    bool callback_scope_detected = false;
    const bool reentrant_notification_result = reentrantFence.revokeUnsafe([&] {
        callback_scope_detected = reentrantFence.callbackOnCurrentThread();
        reentrant_stop_result = reentrantFence.stop();
    });
    if (!reentrant_notification_result || !callback_scope_detected || !reentrant_stop_result
            || reentrantFence.callbackOnCurrentThread()
            || reentrantFence.active() || reentrantFence.canStart()
            || reentrantFence.activate()) return 12;
    return 0;
}
