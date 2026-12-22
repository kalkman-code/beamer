#include "local_playback_target.h"
#include <initializer_list>
#include <cassert>
#include <cmath>
#include <cstdio>

static bool near_level(float left, float right) { return std::fabs(left - right) < .00001f; }

// One render session, as Windows and the user see it.
struct FakeSession {
    float level = .6f;
    bool mute = false, working = true;
    float loudest = 0;
    void hear() { if (!mute && level > loudest) loudest = level; }
};

struct FakeVolume {
    FakeSession* session;
    bool get(float& level, bool& mute) {
        level = session->level;
        mute = session->mute;
        return session->working;
    }
    bool set_level(float level) { session->level = level; session->hear(); return session->working; }
    bool set_mute(bool mute) { session->mute = mute; session->hear(); return session->working; }
};

static void check_session_level() {
    FakeSession app;
    SessionLevel<FakeVolume> held(FakeVolume{&app});
    assert(held.apply(0) && app.mute && near_level(app.level, .6f));
    assert(held.apply(50) && !app.mute && near_level(app.level, .3f));
    assert(held.apply(25) && near_level(app.level, .15f));  // A share of the original, not of 50%.
    assert(held.apply(0) && app.mute);
    // No step on the way is ever louder than the levels asked for.
    assert(app.loudest <= .3001f);
    held.restore();
    assert(!app.mute && near_level(app.level, .6f));
    app.level = .9f;
    held.restore();  // Already released: never write twice.
    assert(near_level(app.level, .9f));

    // The user moves this app in the Windows mixer while Beamer holds it. Leave their choice alone.
    FakeSession moved;
    SessionLevel<FakeVolume> second(FakeVolume{&moved});
    assert(second.apply(50));
    moved.level = .8f;
    second.restore();
    assert(near_level(moved.level, .8f));

    // An app the user had already muted stays muted afterwards.
    FakeSession quiet;
    quiet.mute = true;
    SessionLevel<FakeVolume> third(FakeVolume{&quiet});
    assert(third.apply(50) && quiet.mute && quiet.loudest == 0);
    third.restore();
    assert(quiet.mute && near_level(quiet.level, .6f));

    FakeSession gone;
    gone.working = false;
    SessionLevel<FakeVolume> fourth(FakeVolume{&gone});
    assert(!fourth.apply(50));
}

// Check the playback target on a synthetic sample without opening a device.
int main() {
    check_session_level();
    const float sample = .8f;
    const auto half = local_playback_target(.6f, false, 50);
    assert(near_level(half.level, .3f) && !half.mute);
    assert(near_level(sample * half.level, .24f));
    const auto quiet = local_playback_target(.6f, false, 1);
    assert(near_level(quiet.level, .006f) && !quiet.mute);
    // Zero mutes and leaves the level alone, so the user's setting returns unchanged on restore.
    const auto silent = local_playback_target(.6f, false, 0);
    assert(near_level(silent.level, .6f) && silent.mute);
    // A mute the user set stays set at every level.
    for (const unsigned char percent : {0, 1, 50, 99}) assert(local_playback_target(.6f, true, percent).mute);
    // The scaled level never rises above the original.
    for (unsigned percent = 1; percent < 100; ++percent)
        assert(local_playback_target(.9f, false, static_cast<unsigned char>(percent)).level < .9f);
    std::puts("Windows local playback targets passed");
    return 0;
}
