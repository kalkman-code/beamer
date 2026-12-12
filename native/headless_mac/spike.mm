#import "display_provider.h"
#import "spike_config.h"
#import <ScreenCaptureKit/ScreenCaptureKit.h>
#include <atomic>

static std::atomic_uint reconfigurationCount{0};
static std::atomic_uint lastReconfiguredID{0};
static std::atomic_uint lastReconfigurationFlags{0};
static std::atomic_bool globalQueueServiced{false};
static BOOL mainQueueServiced, runLoopServiced;
static void reconfigured(CGDirectDisplayID displayID, CGDisplayChangeSummaryFlags flags, void *context) {
    (void)context;
    reconfigurationCount++;
    lastReconfiguredID = displayID;
    lastReconfigurationFlags = flags;
}

static NSDictionary *waitDiagnostics(void) {
    return @{@"main_dispatch_serviced": @(mainQueueServiced), @"main_run_loop_serviced": @(runLoopServiced),
        @"global_dispatch_serviced": @(globalQueueServiced.load()),
        @"reconfiguration_count": @(reconfigurationCount.load()),
        @"last_reconfigured_id": @(lastReconfiguredID.load()),
        @"last_reconfiguration_flags": @(lastReconfigurationFlags.load())};
}

static void emit(NSString *event, NSDictionary *details) {
    NSMutableDictionary *record = [details mutableCopy];
    record[@"event"] = event;
    NSData *data = [NSJSONSerialization dataWithJSONObject:record options:NSJSONWritingSortedKeys error:nil];
    fwrite(data.bytes, 1, data.length, stdout);
    fputc('\n', stdout);
    fflush(stdout);
}
static void waitUntil(BOOL (^done)(void), double seconds) {
    NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:seconds];
    while (!done() && deadline.timeIntervalSinceNow > 0)
        [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.02]];
}
static NSDictionary *displays(void) {
    CGDirectDisplayID ids[32]; uint32_t count = 0;
    if (CGGetOnlineDisplayList(32, ids, &count) != kCGErrorSuccess) return nil;
    NSMutableDictionary *result = [NSMutableDictionary dictionary];
    for (uint32_t i = 0; i < count; i++) {
        CGDisplayModeRef mode = CGDisplayCopyDisplayMode(ids[i]);
        CGRect bounds = CGDisplayBounds(ids[i]);
        result[[@(ids[i]) stringValue]] = @{@"x": @(bounds.origin.x), @"y": @(bounds.origin.y),
            @"w": @(bounds.size.width), @"h": @(bounds.size.height),
            @"mode_available": @(mode != nil),
            @"mode_pixel_w": mode ? @(CGDisplayModeGetPixelWidth(mode)) : NSNull.null,
            @"mode_pixel_h": mode ? @(CGDisplayModeGetPixelHeight(mode)) : NSNull.null,
            @"pixels_w": @(CGDisplayPixelsWide(ids[i])), @"pixels_h": @(CGDisplayPixelsHigh(ids[i])),
            @"active": @(CGDisplayIsActive(ids[i])), @"asleep": @(CGDisplayIsAsleep(ids[i])),
            @"main": @(CGDisplayIsMain(ids[i])), @"mirror": @(CGDisplayIsInMirrorSet(ids[i]))};
        if (mode) CGDisplayModeRelease(mode);
    }
    return result;
}
static NSDictionary *windowBounds(void) {
    NSArray *windows = CFBridgingRelease(CGWindowListCopyWindowInfo(
        kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements, kCGNullWindowID));
    NSMutableDictionary *result = [NSMutableDictionary dictionary];
    for (NSDictionary *window in windows)
        if ([window[(id)kCGWindowLayer] intValue] == 0)
            result[[window[(id)kCGWindowNumber] stringValue]] = window[(id)kCGWindowBounds];
    return result;
}
static BOOL originalsUnchanged(NSDictionary *before) {
    NSDictionary *after = displays();
    if (!before || !after) return NO;
    for (NSString *key in before)
        if (![before[key] isEqual:after[key]]) return NO;
    return YES;
}
static NSUInteger changedWindows(NSDictionary *before) {
    NSDictionary *after = windowBounds();
    NSUInteger changed = 0;
    for (NSString *key in before)
        if (after[key] && ![before[key] isEqual:after[key]]) changed++;
    return changed;
}
static NSDictionary *windowChanges(NSDictionary *before) {
    NSDictionary *after = windowBounds();
    NSMutableDictionary *changes = [NSMutableDictionary dictionary];
    for (NSString *key in before)
        if (after[key] && ![before[key] isEqual:after[key]])
            changes[key] = @{@"before": before[key], @"after": after[key]};
    return changes;
}
static NSDictionary *capture(CGDirectDisplayID displayID, BHMode mode) {
    if (!CGPreflightScreenCaptureAccess()) return @{@"status": @"permission_absent_no_prompt"};
    __block BOOL done = NO;
    __block SCShareableContent *content;
    __block NSError *failure;
    [SCShareableContent getShareableContentExcludingDesktopWindows:YES onScreenWindowsOnly:YES
        completionHandler:^(SCShareableContent *value, NSError *error) {
            dispatch_async(dispatch_get_main_queue(), ^{ content = value; failure = error; done = YES; });
        }];
    waitUntil(^BOOL { return done; }, 5);
    if (!done || failure) return @{@"status": @"shareable_content_failed", @"code": @(failure.code)};
    SCDisplay *selected;
    for (SCDisplay *display in content.displays) if (display.displayID == displayID) selected = display;
    if (!selected) return @{@"status": @"virtual_display_absent"};
    SCContentFilter *filter = [[SCContentFilter alloc] initWithDisplay:selected excludingWindows:@[]];
    SCStreamConfiguration *config = [SCStreamConfiguration new];
    config.width = mode.width;
    config.height = mode.height;
    config.showsCursor = NO;
    config.capturesAudio = NO;
    done = NO;
    __block size_t width = 0, height = 0;
    [SCScreenshotManager captureImageWithFilter:filter configuration:config
        completionHandler:^(CGImageRef image, NSError *error) {
            size_t imageWidth = image ? CGImageGetWidth(image) : 0;
            size_t imageHeight = image ? CGImageGetHeight(image) : 0;
            dispatch_async(dispatch_get_main_queue(), ^{
                width = imageWidth; height = imageHeight; failure = error; done = YES;
            });
        }];
    waitUntil(^BOOL { return done; }, 5);
    return @{@"status": done && !failure && width ? @"captured_virtual_only" : @"capture_failed",
        @"display_id": @(displayID), @"sc_display_width": @(selected.width), @"sc_display_height": @(selected.height),
        @"filter_point_width": @(filter.contentRect.size.width), @"filter_point_height": @(filter.contentRect.size.height),
        @"filter_point_pixel_scale": @(filter.pointPixelScale),
        @"capture_width": @(width), @"capture_height": @(height), @"code": @(failure.code)};
}
int main(int argc, const char *argv[]) {
    @autoreleasepool {
        BHDisplayProvider *provider = [BHDisplayProvider new];
        emit(@"availability", @{@"available": @(provider.available),
            @"screen_recording_preflight": @(CGPreflightScreenCaptureAccess())});
        if (argc == 1) return 0;
        BHMode requested;
        if (!BHParseProbeMode(argc, argv, &requested)) return 2;
        NSDictionary *originals = displays();
        NSDictionary *windows = windowBounds();
        emit(@"baseline", @{@"displays": originals ?: @{}, @"window_count": @(windows.count)});
        if (!provider.available || !originals.count) return 2;
        CGError callbackError = CGDisplayRegisterReconfigurationCallback(reconfigured, nullptr);
        emit(@"observation_setup", @{@"reconfiguration_registration_error": @(callbackError)});
        BHMode modes[] = {requested};
        BOOL passed = YES, capturePassed = YES;
        for (BHMode mode : modes) {
            NSError *error = nil;
            dispatch_async(dispatch_get_main_queue(), ^{ mainQueueServiced = YES; });
            dispatch_async(dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_HIGH, 0), ^{ globalQueueServiced = true; });
            CFRunLoopPerformBlock(CFRunLoopGetMain(), kCFRunLoopDefaultMode, ^{ runLoopServiced = YES; });
            if (![provider prepareMode:mode error:&error]) {
                emit(@"create_failed", @{@"code": @(error.code), @"reason": error.localizedDescription,
                    @"observed": error.userInfo[@"observed"] ?: @{}, @"wait": waitDiagnostics()});
                passed = NO;
                break;
            }
            CGDirectDisplayID ownedID = provider.displayID;
            if (originals[[@(ownedID) stringValue]]) { passed = NO; break; }
            NSDictionary *first = provider.measure;
            waitUntil(^BOOL { return NO; }, 0.5);
            BOOL stable = [first isEqual:provider.measure];
            BOOL reused = [provider prepareMode:mode error:&error] && ownedID == provider.displayID
                && [first isEqual:provider.measure];
            BOOL unchanged = originalsUnchanged(originals);
            NSUInteger moved = changedWindows(windows);
            NSMutableDictionary *record = [first mutableCopy];
            record[@"stable_retained"] = @(stable);
            record[@"same_mode_reuses_display"] = @(reused);
            record[@"original_displays_unchanged"] = @(unchanged);
            record[@"preexisting_windows_moved"] = @(moved);
            record[@"window_changes"] = windowChanges(windows);
            record[@"provider_diagnostics"] = provider.diagnostics;
            record[@"wait"] = waitDiagnostics();
            emit(@"framebuffer", record);
            NSDictionary *shot = capture(ownedID, mode);
            emit(@"capture", shot);
            BOOL captureOK = ([shot[@"status"] isEqual:@"captured_virtual_only"]
                && [shot[@"capture_width"] unsignedIntValue] == mode.width
                && [shot[@"capture_height"] unsignedIntValue] == mode.height
                && [shot[@"filter_point_pixel_scale"] doubleValue] == mode.scale);
            BOOL removed = [provider destroy:&error];
            emit(@"teardown", @{@"removed_id": @(ownedID), @"removed": @(removed),
                @"online_after_release": @(CGDisplayIsOnline(ownedID)),
                @"original_displays_unchanged": @(originalsUnchanged(originals)),
                @"preexisting_windows_moved": @(changedWindows(windows)),
                @"window_changes": windowChanges(windows)});
            capturePassed = capturePassed && captureOK;
            if (!stable || !reused || !unchanged || moved || !removed) { passed = NO; break; }
        }
        NSError *error = nil;
        BOOL empty = [provider destroy:&error];
        BOOL restored = [originals isEqual:displays()];
        NSDictionary *finalChanges = windowChanges(windows);
        BOOL safe = BHProbeSafetyPassed(passed, empty, restored, finalChanges.count);
        if (callbackError == kCGErrorSuccess) CGDisplayRemoveReconfigurationCallback(reconfigured, nullptr);
        emit(@"result", @{@"framebuffer_gate": @(safe),
            @"capture_gate": @(safe && capturePassed),
            @"baseline_display_set_restored": @(restored), @"owned_display_id": @(provider.displayID),
            @"preexisting_windows_moved": @(finalChanges.count),
            @"window_changes": finalChanges,
            @"original_displays_unchanged": @(originalsUnchanged(originals)), @"wait": waitDiagnostics()});
        return safe && capturePassed ? 0 : 1;
    }
}
