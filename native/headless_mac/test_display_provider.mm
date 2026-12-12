#import "display_provider.h"
#import <Foundation/Foundation.h>
#import "mode_measurement.h"
#include <unistd.h>

static int failures;
static void check(BOOL condition, NSString *name) {
    if (!condition) { fprintf(stderr, "FAIL: %s\n", name.UTF8String); failures++; }
}

@interface BHDisplayProvider (NativeQueries)
- (BOOL)isDisplayOnline:(CGDirectDisplayID)displayID;
- (BOOL)waitForRemovalOfDisplay:(CGDirectDisplayID)displayID;
- (NSDictionary *)localMeasurement;
@end

@interface BHDisplayProvider (TerminationContract)
@property(nonatomic, copy) void (^terminationCallback)(uint64_t generation);
@property(nonatomic, readonly) BOOL terminated;
@end

@interface CachedModeProvider : BHDisplayProvider
@property(nonatomic, strong) NSDictionary *creatorMeasurement;
@end
@implementation CachedModeProvider
- (NSDictionary *)localMeasurement { return self.creatorMeasurement; }
- (BOOL)isDisplayOnline:(CGDirectDisplayID)displayID { (void)displayID; return YES; }
- (BOOL)waitForRemovalOfDisplay:(CGDirectDisplayID)displayID { (void)displayID; return YES; }
@end

static NSUInteger createdDisplays;
static BOOL rejectDisplay, rejectMode, rejectSettings, throwSettings;
static BOOL deferReadiness, mainQueueServiced, runLoopServiced, zeroIdentity;
static __weak id lastDescriptor;
static NSUInteger settingsCalls;
static BOOL listContainsOwned, listQueryFails;

// Removed display IDs were observed returning -1 from this cached boolean API.
extern "C" boolean_t CGDisplayIsOnline(CGDirectDisplayID displayID) {
    (void)displayID;
    return -1;
}
extern "C" CGError CGGetOnlineDisplayList(uint32_t capacity, CGDirectDisplayID *ids, uint32_t *count) {
    if (listQueryFails) return kCGErrorFailure;
    *count = listContainsOwned && capacity ? 1 : 0;
    if (*count) ids[0] = 0xf0000001;
    return kCGErrorSuccess;
}

@interface FakeDescriptor : NSObject
@property(nonatomic) unsigned int vendorID, productID, serialNum, serialNumber;
@property(nonatomic, strong) NSString *name;
@property(nonatomic) CGSize sizeInMillimeters;
@property(nonatomic) unsigned int maxPixelsWide, maxPixelsHigh;
@property(nonatomic) CGPoint redPrimary, greenPrimary, bluePrimary, whitePoint;
@property(nonatomic, strong) id queue;
@property(nonatomic, copy) void (^terminationHandler)(void);
- (void)signalTermination;
@end
@implementation FakeDescriptor
- (void)signalTermination { if (self.terminationHandler) self.terminationHandler(); }
@end
@interface FakeSettings : NSObject
@property(nonatomic, strong) NSArray *modes;
@property(nonatomic) unsigned int hiDPI, rotation;
@end
@implementation FakeSettings
@end
@interface FakeMode : NSObject
- (id)initWithWidth:(unsigned int)width height:(unsigned int)height refreshRate:(double)refresh;
@end
@implementation FakeMode
- (id)initWithWidth:(unsigned int)width height:(unsigned int)height refreshRate:(double)refresh {
    (void)width; (void)height; (void)refresh;
    return rejectMode ? nil : [super init];
}
@end
@interface FakeDisplay : NSObject
@property(nonatomic, readonly) unsigned int displayID;
- (id)initWithDescriptor:(id)descriptor;
- (BOOL)applySettings:(id)settings;
@end
@implementation FakeDisplay
- (id)initWithDescriptor:(id)descriptor {
    lastDescriptor = descriptor;
    if (rejectDisplay) return nil;
    if ((self = [super init])) createdDisplays++;
    return self;
}
- (unsigned int)displayID { return zeroIdentity ? 0 : 0xf0000001; }
- (BOOL)applySettings:(id)settings {
    (void)settings;
    settingsCalls++;
    if (deferReadiness) {
        dispatch_async(dispatch_get_main_queue(), ^{ mainQueueServiced = YES; });
        CFRunLoopPerformBlock(CFRunLoopGetMain(), kCFRunLoopDefaultMode, ^{ runLoopServiced = YES; });
    }
    if (throwSettings) @throw [NSException exceptionWithName:@"FakeSettingsFailure" reason:nil userInfo:nil];
    return !rejectSettings;
}
@end

@interface FakeProvider : BHDisplayProvider
@property(nonatomic) BOOL online;
@property(nonatomic, strong) NSDictionary *measurement;
@property(nonatomic) NSUInteger settlingReads;
@end
@implementation FakeProvider
- (NSDictionary *)measure {
    if (deferReadiness && (!mainQueueServiced || !runLoopServiced)) return nil;
    if (self.settlingReads) {
        self.settlingReads--;
        NSMutableDictionary *transient = [self.measurement mutableCopy];
        transient[@"pixel_width"] = @1280;
        return transient;
    }
    return self.measurement;
}
- (BOOL)isDisplayOnline:(CGDirectDisplayID)displayID { (void)displayID; return self.online; }
- (BOOL)waitForRemovalOfDisplay:(CGDirectDisplayID)displayID { return ![self isDisplayOnline:displayID]; }
@end

static NSMutableDictionary *measurement(void) {
    return [@{@"pixel_width": @1920, @"pixel_height": @1080, @"point_width": @1920,
        @"point_height": @1080, @"refresh_hz": @60, @"mirrored": @NO} mutableCopy];
}
static FakeProvider *provider(void) {
    createdDisplays = 0; rejectDisplay = NO; rejectMode = NO; rejectSettings = NO; throwSettings = NO;
    deferReadiness = NO; mainQueueServiced = NO; runLoopServiced = NO; zeroIdentity = NO;
    settingsCalls = 0;
    FakeProvider *result = [[FakeProvider alloc] initWithClassLookup:^Class(NSString *name) {
        return @{@"CGVirtualDisplay": FakeDisplay.class, @"CGVirtualDisplayDescriptor": FakeDescriptor.class,
            @"CGVirtualDisplayMode": FakeMode.class, @"CGVirtualDisplaySettings": FakeSettings.class}[name];
    }];
    result.measurement = measurement();
    return result;
}
static void readinessRegression(void) {
    BHMode mode = {1920, 1080, 1, 60};
    NSError *error = nil;
    FakeProvider *subject = provider();
    subject.settlingReads = 2;
    check([subject prepareMode:mode error:&error], @"wait through transient mismatching measurements");
    check(settingsCalls == 1, @"applySettings called once before readiness");
    check(lastDescriptor != nil, @"descriptor retained throughout prepared lifetime");
    check([subject destroy:&error], @"settled display removed");
    check(lastDescriptor == nil, @"descriptor released on destruction");

    subject = provider();
    deferReadiness = YES;
    check([subject prepareMode:mode error:&error], @"wait services main dispatch and run-loop blocks");
    check(mainQueueServiced && runLoopServiced, @"both asynchronous readiness sources serviced");
    check([subject destroy:&error], @"asynchronous fake display removed");

    subject = provider();
    zeroIdentity = YES;
    check(![subject prepareMode:mode error:&error] && error.code == BHDisplayCreationFailed,
        @"zero display identity rejected before readiness");
    check(settingsCalls == 0 && subject.generation == 0, @"zero identity cannot apply settings or publish generation");
    check([subject destroy:&error], @"zero identity cleanup is idempotent");

    subject = provider();
    rejectDisplay = YES;
    check(![subject prepareMode:mode error:&error] && error.code == BHDisplayCreationFailed,
        @"rejected display creation fails closed");
    check(lastDescriptor == nil && subject.displayID == 0 && settingsCalls == 0,
        @"rejected creation releases retained descriptor without settings");
}
static void removalRegression(void) {
    FakeProvider *subject = provider();
    NSError *error = nil;
    BHMode mode = {1920, 1080, 1, 60};
    check([subject prepareMode:mode error:&error], @"fake exact display prepares");
    CGDirectDisplayID owned = subject.displayID;
    subject.online = YES;
    check(![subject destroy:&error] && error.code == BHDisplayRemovalFailed, @"removal timeout fails closed");
    check(subject.displayID == owned, @"pending removal identity retained");
    error = nil;
    check(![subject destroy:&error] && error.code == BHDisplayRemovalFailed, @"repeated destroy cannot report false success");
    check(![subject prepareMode:mode error:&error], @"pending removal blocks equal-mode recreation");
    check(error.code == BHDisplayRemovalFailed && createdDisplays == 1, @"no new display while old display is online");
    subject.online = NO;
    check([subject destroy:&error] && subject.displayID == 0, @"identity clears only after removal observed");
    check([subject prepareMode:mode error:&error] && createdDisplays == 2, @"recreation permitted after old display gone");
    check([subject destroy:&error], @"fake recreated display removed");
}
static void cleanupRegression(void) {
    BHMode mode = {1920, 1080, 1, 60};
    for (NSUInteger scenario = 0; scenario < 4; scenario++) {
        FakeProvider *subject = provider();
        subject.online = YES;
        rejectMode = scenario == 0;
        rejectSettings = scenario == 1;
        if (scenario == 2) { NSMutableDictionary *actual = measurement(); actual[@"pixel_width"] = @1280; subject.measurement = actual; }
        throwSettings = scenario == 3;
        NSError *error = nil;
        check(![subject prepareMode:mode error:&error], @"rejected preparation fails");
        check(error.code == BHDisplayRemovalFailed, @"preparation propagates cleanup failure");
        check(subject.displayID != 0, @"preparation failure retains pending removal identity");
        check(![subject prepareMode:mode error:&error] && createdDisplays == 1, @"failed cleanup prohibits new creation");
        subject.online = NO;
        check([subject destroy:&error], @"failed preparation releases after removal observed");
    }
}
static void cadenceRegression(void) {
    BHMode mode = {1920, 1080, 1, 60};
    for (id value in @[@30, @59.94, @0, @(NAN), NSNull.null]) {
        FakeProvider *subject = provider();
        NSMutableDictionary *actual = measurement();
        if (value == NSNull.null) [actual removeObjectForKey:@"refresh_hz"];
        else actual[@"refresh_hz"] = value;
        subject.measurement = actual;
        NSError *error = nil;
        check(![subject prepareMode:mode error:&error], @"substituted or unverifiable cadence rejected");
        check(error.code == BHDisplayModeMismatch && subject.generation == 0, @"bad cadence cannot publish ready generation");
        check(subject.displayID == 0, @"cadence failure cleans up fake display");
    }
    FakeProvider *subject = provider();
    NSError *error = nil;
    check([subject prepareMode:mode error:&error], @"matching actual cadence accepted");
    NSMutableDictionary *changed = measurement(); changed[@"refresh_hz"] = @30;
    subject.measurement = changed;
    check(![subject prepareMode:mode error:&error], @"equal request revalidates current cadence");
    check([subject destroy:&error], @"cadence changed fake display removed");
}

static void terminationRegression(void) {
    FakeProvider *subject = provider();
    __block NSUInteger callbacks = 0;
    subject.terminationCallback = ^(uint64_t generation) { if (generation == 1) callbacks++; };
    NSError *error = nil;
    check([subject prepareMode:(BHMode){1920, 1080, 1, 60} error:&error],
        @"fake display prepares before testing external termination");
    [(FakeDescriptor *)lastDescriptor signalTermination];
    NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:0.5];
    while (callbacks == 0 && deadline.timeIntervalSinceNow > 0)
        [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
    check(subject.terminated && callbacks == 1,
        @"external display termination is fenced and delivered to the source exactly once");
    check([subject destroy:&error], @"terminated display releases its retained provider state");
}

static void observerRegression(NSString *executable) {
    (void)provider();
    NSError *error = nil;
    NSDictionary *actual = BHMeasureDisplayInFreshProcess(executable, 0xf0000001, &error);
    check([actual[@"display_id"] unsignedIntValue] == 0xf0000001
        && [actual[@"pixel_width"] unsignedIntValue] == 1920
        && [actual[@"refresh_hz"] doubleValue] == 60, @"fresh observer returns measured mode and cadence");
    check(!BHMeasureDisplayInFreshProcess(executable, 0xf0000002, &error),
        @"observer cannot return another display identity");
    check(!BHMeasureDisplay(0), @"zero display identity never queries a mode");
    check(!BHMeasureDisplay(0xf0000002), @"unlisted identity cannot publish a mode");
    check(!BHMeasureDisplayInFreshProcess(nil, 1, &error), @"absent observer executable fails closed");
    check(!BHMeasureDisplayInFreshProcess(executable, 0, &error), @"zero observer identity fails closed");
    for (unsigned identity = 3; identity <= 7; ++identity) {
        error = nil;
        check(!BHMeasureDisplayInFreshProcess(executable, 0xf0000000 + identity, &error),
            @"malformed, non-object, untyped, failed and timed-out observer results fail closed");
        if (identity == 6) check(error.code == 2, @"observer exit failure retains its error category");
        if (identity == 7) check(error.code == 1, @"observer timeout retains its error category");
    }
    check(!BHMeasureDisplayInFreshProcess(@"/nonexistent/headless-mode-query", 1, &error),
        @"missing observer fails closed");
    CachedModeProvider *subject = [[CachedModeProvider alloc] initWithClassLookup:^Class(NSString *name) {
        return @{@"CGVirtualDisplay": FakeDisplay.class, @"CGVirtualDisplayDescriptor": FakeDescriptor.class,
            @"CGVirtualDisplayMode": FakeMode.class, @"CGVirtualDisplaySettings": FakeSettings.class}[name];
    } modeQueryExecutable:executable];
    check([subject prepareMode:(BHMode){1920, 1080, 1, 60} error:&error],
        @"nil creator mode can become ready from independent measured mode");
    check([subject.measure[@"mode_query_source"] isEqual:@"fresh_process"],
        @"observer source disclosed without requested-mode substitution");
    check([subject destroy:&error], @"observer-backed fake display removed");

    NSMutableDictionary *staleCreatorMode = measurement();
    staleCreatorMode[@"pixel_width"] = @1280;
    subject.creatorMeasurement = staleCreatorMode;
    error = nil;
    check([subject prepareMode:(BHMode){1920, 1080, 1, 60} error:&error],
        @"independent observation overrides a stale non-nil creator mode");
    check([subject.measure[@"pixel_width"] unsignedIntValue] == 1920
        && [subject.measure[@"mode_query_source"] isEqual:@"fresh_process"],
        @"published dimensions come from observer even when creator has dimensions");
    check([subject destroy:&error], @"stale-creator fake display removed");

    subject = [[CachedModeProvider alloc] initWithClassLookup:^Class(NSString *name) {
        return @{@"CGVirtualDisplay": FakeDisplay.class, @"CGVirtualDisplayDescriptor": FakeDescriptor.class,
            @"CGVirtualDisplayMode": FakeMode.class, @"CGVirtualDisplaySettings": FakeSettings.class}[name];
    } modeQueryExecutable:@"/nonexistent/headless-mode-query"];
    subject.creatorMeasurement = measurement();
    error = nil;
    check(![subject prepareMode:(BHMode){1920, 1080, 1, 60} error:&error]
        && error.code == BHDisplayModeMismatch && subject.generation == 0,
        @"creator dimensions cannot establish readiness when observer is unavailable");
    check(subject.displayID == 0, @"missing-observer preparation releases its fake display");
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc == 3 && strcmp(argv[1], "--measure-display") == 0) {
            const unsigned identity = (unsigned)strtoul(argv[2], nullptr, 10);
            if (identity == 0xf0000003) { fputs("invalid", stdout); return 0; }
            if (identity == 0xf0000004) { fputs("[]", stdout); return 0; }
            if (identity == 0xf0000005) { fputs("{\"display_id\":\"wrong-type\"}", stdout); return 0; }
            if (identity == 0xf0000006) { fputs("{}", stdout); return 9; }
            if (identity == 0xf0000007) { sleep(2); return 0; }
            NSMutableDictionary *actual = measurement();
            actual[@"display_id"] = @(0xf0000001);
            NSData *json = [NSJSONSerialization dataWithJSONObject:actual options:0 error:nil];
            fwrite(json.bytes, 1, json.length, stdout);
            return 0;
        }
        check(BHModeIsValid((BHMode){1920, 1080, 1, 60}), @"1x mode");
        check(BHModeIsValid((BHMode){3456, 2160, 2, 60}), @"2x mode");
        check(!BHModeIsValid((BHMode){3455, 2160, 2, 60}), @"no truncated 2x width");
        check(!BHModeIsValid((BHMode){1920, 1080, 3, 60}), @"no fractional or unsupported scale");
        check(!BHModeIsValid((BHMode){0, 1080, 1, 60}), @"no zero extent");
        check(!BHModeIsValid((BHMode){20000, 1080, 1, 60}), @"bounded allocation");
        check(!BHModeIsValid((BHMode){1920, 1080, 1, 0}), @"positive cadence");
        BHDisplayProvider *missing = [[BHDisplayProvider alloc] initWithClassLookup:^Class(NSString *name) { (void)name; return Nil; }];
        check(!missing.available, @"missing private API is unavailable");
        NSError *error = nil;
        check(![missing prepareMode:(BHMode){1920, 1080, 1, 60} error:&error], @"missing API fails closed");
        check(error.code == BHDisplayUnavailable, @"unavailable error");
        check(missing.displayID == 0 && missing.generation == 0, @"failure acquires no display");
        check([error.localizedDescription containsString:@"dummy"], @"limited dummy fallback label");
        BHDisplayProvider *incompatible = [[BHDisplayProvider alloc] initWithClassLookup:^Class(NSString *name) { (void)name; return NSObject.class; }];
        check(!incompatible.available, @"required selectors checked before dispatch");
        error = nil;
        check(![incompatible prepareMode:(BHMode){1, 1, 2, 60} error:&error], @"invalid mode rejected before dispatch");
        check(error.code == BHDisplayInvalidMode, @"invalid mode error");
        check([missing destroy:&error], @"empty destroy is idempotent");
        check(![missing isDisplayOnline:0xf0000001], @"removed identity is absent despite negative cached online flag");
        listContainsOwned = YES;
        check([missing isDisplayOnline:0xf0000001], @"listed identity is online");
        listContainsOwned = NO;
        listQueryFails = YES;
        check([missing isDisplayOnline:0xf0000001], @"enumeration failure cannot confirm removal");
        listQueryFails = NO;
        removalRegression();
        cleanupRegression();
        cadenceRegression();
        terminationRegression();
        readinessRegression();
        observerRegression([NSString stringWithUTF8String:argv[0]]);
        fprintf(stdout, "provider contract: %d failures\n", failures);
    }
    return failures ? 1 : 0;
}
