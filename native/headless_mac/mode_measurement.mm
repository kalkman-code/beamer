#import "mode_measurement.h"
#include <signal.h>

NSDictionary *BHMeasureDisplay(CGDirectDisplayID displayID) {
    if (!displayID) return nil;
    CGDirectDisplayID ids[64]; uint32_t count = 0;
    if (CGGetOnlineDisplayList(64, ids, &count) != kCGErrorSuccess) return nil;
    BOOL listed = NO;
    for (uint32_t i = 0; i < count; i++) if (ids[i] == displayID) listed = YES;
    if (!listed) return nil;
    CGDisplayModeRef mode = CGDisplayCopyDisplayMode(displayID);
    if (!mode) return nil;
    CGRect bounds = CGDisplayBounds(displayID);
    NSDictionary *result = @{@"display_id": @(displayID),
        @"mode_width": @(CGDisplayModeGetWidth(mode)), @"mode_height": @(CGDisplayModeGetHeight(mode)),
        @"pixel_width": @(CGDisplayModeGetPixelWidth(mode)), @"pixel_height": @(CGDisplayModeGetPixelHeight(mode)),
        @"point_width": @(bounds.size.width), @"point_height": @(bounds.size.height),
        @"refresh_hz": @(CGDisplayModeGetRefreshRate(mode)), @"online": @YES,
        @"mirrored": @(CGDisplayIsInMirrorSet(displayID))};
    CGDisplayModeRelease(mode);
    return result;
}

NSDictionary *BHMeasureDisplayInFreshProcess(NSString *executable, CGDirectDisplayID displayID, NSError **error) {
    if (!executable.length || !displayID) return nil;
    NSTask *task = [NSTask new];
    task.executableURL = [NSURL fileURLWithPath:executable];
    task.arguments = @[@"--measure-display", [@(displayID) stringValue]];
    NSPipe *pipe = [NSPipe pipe];
    task.standardOutput = pipe;
    task.standardError = [NSFileHandle fileHandleWithNullDevice];
    if (![task launchAndReturnError:error]) return nil;
    NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:0.75];
    while (task.running && deadline.timeIntervalSinceNow > 0)
        [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
    if (task.running) {
        [task terminate];
        deadline = [NSDate dateWithTimeIntervalSinceNow:0.25];
        while (task.running && deadline.timeIntervalSinceNow > 0)
            [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
        if (task.running) kill(task.processIdentifier, SIGKILL);
        [task waitUntilExit];
        if (error) *error = [NSError errorWithDomain:@"BeamerModeObserver" code:1
            userInfo:@{NSLocalizedDescriptionKey: @"Independent mode observer timed out"}];
        return nil;
    }
    NSData *data = [pipe.fileHandleForReading readDataToEndOfFile];
    id result = [NSJSONSerialization JSONObjectWithData:data options:0 error:error];
    if (task.terminationStatus != 0) {
        if (error) *error = [NSError errorWithDomain:@"BeamerModeObserver" code:2
            userInfo:@{NSLocalizedDescriptionKey: @"Independent mode observer could not measure the current mode",
                @"exit_status": @(task.terminationStatus),
                @"observed": [result isKindOfClass:NSDictionary.class] ? result : @{}}];
        return nil;
    }
    if (![result isKindOfClass:NSDictionary.class]
            || ![result[@"display_id"] isKindOfClass:NSNumber.class]
            || [result[@"display_id"] unsignedIntValue] != displayID) return nil;
    return result;
}
