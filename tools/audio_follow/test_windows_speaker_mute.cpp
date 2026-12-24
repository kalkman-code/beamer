#undef NDEBUG
#include "speaker_mute.h"
#include <cassert>
#include <cstdio>

struct Endpoint {
    float level = .42f;
    bool muted = false, plugged = true, touched = false;
    int writes = 0;
    void person_mutes(bool mute) {
        muted = mute;
        if (!mute) touched = true;
    }
};

struct FakeDevice {
    Endpoint& endpoint;
    bool opened = false;
    bool active() { return endpoint.plugged; }
    bool open() {
        endpoint.touched = false;
        return opened = endpoint.plugged;
    }
    bool get(float& level, bool& muted) {
        level = endpoint.level;
        muted = endpoint.muted;
        return opened && endpoint.plugged;
    }
    bool set_mute(bool muted) {
        if (!opened || !endpoint.plugged) return false;
        endpoint.muted = muted;
        ++endpoint.writes;
        return true;
    }
    bool released() { return endpoint.touched; }
};

static void check_plain_mute() {
    Endpoint speakers;
    FakeDevice device{speakers};
    SpeakerMute<FakeDevice> mute(device);
    assert(mute.begin() && speakers.muted && mute.poll());
    assert(mute.finish() && !speakers.muted && speakers.writes == 2);
}

static void check_persons_mute_is_left_alone() {
    Endpoint speakers;
    speakers.muted = true;
    FakeDevice device{speakers};
    SpeakerMute<FakeDevice> mute(device);
    assert(!mute.begin() && speakers.muted && speakers.writes == 0);

    Endpoint toggled;
    FakeDevice second{toggled};
    SpeakerMute<FakeDevice> held(second);
    assert(held.begin());
    toggled.person_mutes(false);
    toggled.person_mutes(true);
    assert(!held.poll());
    assert(held.finish() && toggled.muted && toggled.writes == 1);

    Endpoint late;
    FakeDevice third{late};
    SpeakerMute<FakeDevice> last(third);
    assert(last.begin());
    late.person_mutes(false);
    late.person_mutes(true);
    assert(last.finish() && late.muted && late.writes == 1);
}

static void check_device_goes_away() {
    Endpoint headphones;
    FakeDevice device{headphones};
    SpeakerMute<FakeDevice> mute(device);
    assert(mute.begin());
    headphones.plugged = false;
    assert(mute.poll());
    assert(!mute.finish() && headphones.muted);
    headphones.plugged = true;
    FakeDevice again{headphones};
    assert(undo_speaker_mute(again, mute.level()) && !headphones.muted);

    Endpoint sudden;
    FakeDevice second{sudden};
    SpeakerMute<FakeDevice> held(second);
    assert(held.begin());
    sudden.plugged = false;
    assert(!held.finish() && sudden.muted);
}

static void check_device_returns_while_held() {
    Endpoint headphones;
    FakeDevice device{headphones};
    SpeakerMute<FakeDevice> mute(device);
    assert(mute.begin());
    headphones.plugged = false;
    assert(mute.poll());
    headphones.plugged = true;
    assert(mute.poll() && headphones.muted);
    assert(mute.finish() && !headphones.muted);

    Endpoint opened;
    FakeDevice second{opened};
    SpeakerMute<FakeDevice> held(second);
    assert(held.begin());
    opened.plugged = false;
    assert(held.poll());
    opened.muted = false;
    opened.plugged = true;
    assert(!held.poll());
    opened.muted = true;
    assert(held.finish() && opened.muted);
}

static void check_undo() {
    Endpoint absent;
    absent.muted = true;
    absent.plugged = false;
    FakeDevice first{absent};
    assert(!undo_speaker_mute(first, .42f) && absent.muted);

    Endpoint moved;
    moved.muted = true;
    moved.level = .6f;
    FakeDevice second{moved};
    assert(undo_speaker_mute(second, .42f) && moved.muted && moved.writes == 0);

    Endpoint open;
    FakeDevice third{open};
    assert(undo_speaker_mute(third, .42f) && open.writes == 0);
}

int main() {
    check_plain_mute();
    check_persons_mute_is_left_alone();
    check_device_goes_away();
    check_device_returns_while_held();
    check_undo();
    std::puts("Windows speaker mute passed");
    return 0;
}
