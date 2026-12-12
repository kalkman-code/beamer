#import "display_provider.h"
#import "mode_measurement.h"

// Private ABI checked against Chromium's virtual_display_util_mac.mm, blob
// be79514b3803c3b6078fa8d96022aa185ab4f940. Never link private class symbols.
@protocol BHVirtualDescriptor
@property(nonatomic) unsigned int vendorID, productID, serialNum, serialNumber;
@property(nonatomic, strong) NSString *name;
@property(nonatomic) CGSize sizeInMillimeters;
@property(nonatomic) unsigned int maxPixelsWide, maxPixelsHigh;
@property(nonatomic) CGPoint redPrimary, greenPrimary, bluePrimary, whitePoint;
@property(nonatomic, strong) id queue;
@property(nonatomic, copy) id terminationHandler;
@end
@protocol BHVirtualDisplay
- (id)initWithDescriptor:(id)descriptor;
- (BOOL)applySettings:(id)settings;
@property(nonatomic, readonly) unsigned int displayID;
@end
@protocol BHVirtualMode
- (id)initWithWidth:(unsigned int)width height:(unsigned int)height refreshRate:(double)refresh;
@end
@protocol BHVirtualSettings
@property(nonatomic, strong) NSArray *modes;
@property(nonatomic) unsigned int hiDPI, rotation;
@end

BOOL BHModeIsValid(BHMode mode) {
    return mode.width > 0 && mode.height > 0 && mode.width <= 8192 && mode.height <= 8192
        && (mode.scale == 1 || mode.scale == 2) && mode.width % mode.scale == 0
        && mode.height % mode.scale == 0 && isfinite(mode.refreshRate)
        && mode.refreshRate >= 1 && mode.refreshRate <= 120;
}

static BOOL fail(NSError **error, BHDisplayError code, NSString *reason) {
    if (error) *error = [NSError errorWithDomain:@"BeamerHeadlessDisplay" code:code
        userInfo:@{NSLocalizedDescriptionKey: reason}];
    return NO;
}

static void pump(void) {
    [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.02]];
}

static BOOL matchesMode(NSDictionary *actual, BHMode mode) {
    double refresh = [actual[@"refresh_hz"] doubleValue];
    return actual && [actual[@"pixel_width"] unsignedIntValue] == mode.width
        && [actual[@"pixel_height"] unsignedIntValue] == mode.height
        && [actual[@"point_width"] doubleValue] == mode.width / mode.scale
        && [actual[@"point_height"] doubleValue] == mode.height / mode.scale
        && ![actual[@"mirrored"] boolValue] && isfinite(refresh) && refresh > 0
        && fabs(refresh - mode.refreshRate) <= 0.000001;
}

@implementation BHDisplayProvider {
    Class (^_lookup)(NSString *);
    id<BHVirtualDisplay> _display;
    id<BHVirtualDescriptor> _descriptor;
    NSString *_modeQueryExecutable;
    NSError *_lastObserverError;
    CGDirectDisplayID _displayID;
    uint64_t _generation;
    BOOL _terminated;
    void (^_terminationCallback)(uint64_t);
    BHMode _mode;
    BOOL _settingsApplied;
    NSUInteger _measurementAttempts;
}
- (instancetype)init {
    NSString *executable = [[[NSBundle mainBundle].executablePath stringByDeletingLastPathComponent]
        stringByAppendingPathComponent:@"headless-mode-query"];
    return [self initWithClassLookup:^Class(NSString *name) { return NSClassFromString(name); }
        modeQueryExecutable:executable];
}
- (instancetype)initWithClassLookup:(Class (^)(NSString *))lookup {
    return [self initWithClassLookup:lookup modeQueryExecutable:nil];
}
- (instancetype)initWithClassLookup:(Class (^)(NSString *))lookup modeQueryExecutable:(NSString *)executable {
    if ((self = [super init])) { _lookup = [lookup copy]; _modeQueryExecutable = [executable copy]; }
    return self;
}
- (BOOL)available {
    NSDictionary *requirements = @{
        @"CGVirtualDisplay": @[@"initWithDescriptor:", @"applySettings:", @"displayID"],
        @"CGVirtualDisplayMode": @[@"initWithWidth:height:refreshRate:"],
        @"CGVirtualDisplaySettings": @[@"init", @"setModes:", @"setHiDPI:", @"setRotation:"],
        @"CGVirtualDisplayDescriptor": @[@"init", @"setVendorID:", @"setProductID:",
            @"setSerialNum:", @"setSerialNumber:", @"setName:", @"setSizeInMillimeters:",
            @"setMaxPixelsWide:", @"setMaxPixelsHigh:", @"setRedPrimary:", @"setGreenPrimary:",
            @"setBluePrimary:", @"setWhitePoint:", @"setQueue:", @"setTerminationHandler:"]};
    for (NSString *name in requirements) {
        Class cls = _lookup(name);
        if (!cls) return NO;
        for (NSString *selector in requirements[name])
            if (![cls instancesRespondToSelector:NSSelectorFromString(selector)]) return NO;
    }
    return YES;
}
- (CGDirectDisplayID)displayID { return _displayID; }
- (uint64_t)generation { return _generation; }
- (BOOL)isTerminated { return _terminated; }
- (void (^)(uint64_t))terminationCallback { return _terminationCallback; }
- (void)setTerminationCallback:(void (^)(uint64_t))callback {
    _terminationCallback = [callback copy];
}
- (BOOL)isDisplayOnline:(CGDirectDisplayID)displayID {
    CGDirectDisplayID ids[64]; uint32_t count = 0;
    // Invalid/removed IDs can return -1 from CGDisplayIsOnline. Membership is
    // authoritative; enumeration failure must keep a pending removal blocked.
    if (CGGetOnlineDisplayList(64, ids, &count) != kCGErrorSuccess) return YES;
    for (uint32_t i = 0; i < count; i++) if (ids[i] == displayID) return YES;
    return NO;
}
- (BOOL)waitForRemovalOfDisplay:(CGDirectDisplayID)displayID {
    NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:3];
    while ([self isDisplayOnline:displayID] && deadline.timeIntervalSinceNow > 0) pump();
    return ![self isDisplayOnline:displayID];
}
- (NSDictionary *)measure {
    if (!_display || _terminated || ![self isDisplayOnline:_displayID]) return nil;
    // Creator-process mode queries may remain nil after WindowServer publishes
    // the display. Only an independent observation establishes the actual mode.
    NSError *error = nil;
    NSDictionary *actual = BHMeasureDisplayInFreshProcess(_modeQueryExecutable, _displayID, &error);
    _lastObserverError = error;
    if (!actual) return nil;
    NSMutableDictionary *result = [actual mutableCopy];
    result[@"generation"] = @(_generation);
    result[@"mode_query_source"] = @"fresh_process";
    return result;
}
- (NSDictionary *)diagnostics {
    CGDirectDisplayID ids[64]; uint32_t count = 0;
    CGError listError = CGGetOnlineDisplayList(64, ids, &count);
    NSMutableArray *online = [NSMutableArray array];
    if (listError == kCGErrorSuccess) for (uint32_t i = 0; i < count; i++) [online addObject:@(ids[i])];
    CGDisplayModeRef mode = _displayID ? CGDisplayCopyDisplayMode(_displayID) : nil;
    CFArrayRef modes = _displayID ? CGDisplayCopyAllDisplayModes(_displayID, nil) : nil;
    NSDictionary *result = @{@"display_id": @(_displayID), @"display_retained": @(_display != nil),
        @"descriptor_retained": @(_descriptor != nil), @"settings_applied": @(_settingsApplied),
        @"measurement_attempts": @(_measurementAttempts), @"terminated": @(_terminated),
        @"online_ids": online, @"online_list_error": @(listError), @"listed_online": @([online containsObject:@(_displayID)]),
        @"online": @(CGDisplayIsOnline(_displayID)), @"active": @(CGDisplayIsActive(_displayID)),
        @"asleep": @(CGDisplayIsAsleep(_displayID)), @"local_current_mode_available": @(mode != nil),
        @"local_mode_count": @(modes ? CFArrayGetCount(modes) : 0),
        @"pixels_wide": @(CGDisplayPixelsWide(_displayID)), @"pixels_high": @(CGDisplayPixelsHigh(_displayID)),
        @"vendor_id": @(_descriptor.vendorID), @"product_id": @(_descriptor.productID),
        @"serial_num": @(_descriptor.serialNum), @"serial_number": @(_descriptor.serialNumber),
        @"observer_error": _lastObserverError.userInfo ?: @{},
        @"callback_queue": @"global_high", @"termination_handler_installed": @NO};
    if (mode) CGDisplayModeRelease(mode);
    if (modes) CFRelease(modes);
    return result;
}
- (BOOL)prepareMode:(BHMode)mode error:(NSError **)error {
    if (![NSThread isMainThread]) return fail(error, BHDisplayBusy, @"Display lifecycle requires the main thread");
    if (!BHModeIsValid(mode)) return fail(error, BHDisplayInvalidMode, @"Exact Mac modes require bounded pixels and integral 1x or 2x scale");
    if (_displayID && !_display && ![self destroy:error]) return NO;
    if (_display) {
        if (!_terminated && _mode.width == mode.width && _mode.height == mode.height
                && _mode.scale == mode.scale && _mode.refreshRate == mode.refreshRate
                && matchesMode([self measure], mode)) return YES;
        return fail(error, BHDisplayBusy, @"Destroy the previous display before changing the exclusive mode");
    }
    if (![self available]) return fail(error, BHDisplayUnavailable,
        @"Private virtual-display API unavailable; a dummy plug supports only its enumerated modes");
    @try {
        id<BHVirtualDescriptor> descriptor = [[_lookup(@"CGVirtualDisplayDescriptor") alloc] init];
        _descriptor = descriptor;
        _settingsApplied = NO;
        _lastObserverError = nil;
        _measurementAttempts = 0;
        descriptor.queue = dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_HIGH, 0);
        descriptor.name = @"Beamer headless gate";
        descriptor.vendorID = 505;
        descriptor.productID = 0xB160;
        unsigned int serial = arc4random_uniform(UINT32_MAX - 1) + 1;
        descriptor.serialNum = serial;
        descriptor.serialNumber = serial;
        descriptor.maxPixelsWide = mode.width;
        descriptor.maxPixelsHigh = mode.height;
        descriptor.sizeInMillimeters = CGSizeMake(mode.width * 25.4 / (mode.scale * 110), mode.height * 25.4 / (mode.scale * 110));
        descriptor.redPrimary = CGPointMake(0.64, 0.33);
        descriptor.greenPrimary = CGPointMake(0.30, 0.60);
        descriptor.bluePrimary = CGPointMake(0.15, 0.06);
        descriptor.whitePoint = CGPointMake(0.3127, 0.3290);
        descriptor.terminationHandler = nil;
        _terminated = NO;
        __weak BHDisplayProvider *weakSelf = self;
        const uint64_t expectedGeneration = _generation + 1;
        descriptor.terminationHandler = ^{
            dispatch_async(dispatch_get_main_queue(), ^{
                BHDisplayProvider *strongSelf = weakSelf;
                if (!strongSelf || strongSelf->_generation != expectedGeneration
                        || !strongSelf->_display || strongSelf->_displayID == 0) return;
                strongSelf->_terminated = YES;
                if (strongSelf->_terminationCallback)
                    strongSelf->_terminationCallback(expectedGeneration);
            });
        };
        _display = [(id<BHVirtualDisplay>)[_lookup(@"CGVirtualDisplay") alloc] initWithDescriptor:descriptor];
        if (!_display) {
            if (![self destroy:error]) return NO;
            return fail(error, BHDisplayCreationFailed, @"WindowServer rejected virtual display creation");
        }
        _displayID = _display.displayID;
        if (!_displayID) {
            if (![self destroy:error]) return NO;
            return fail(error, BHDisplayCreationFailed, @"WindowServer returned no virtual display identity");
        }
        id<BHVirtualSettings> settings = [[_lookup(@"CGVirtualDisplaySettings") alloc] init];
        settings.hiDPI = mode.scale == 2;
        settings.rotation = 0;
        id<BHVirtualMode> nativeMode = [(id<BHVirtualMode>)[_lookup(@"CGVirtualDisplayMode") alloc]
            initWithWidth:mode.width / mode.scale height:mode.height / mode.scale refreshRate:mode.refreshRate];
        if (!nativeMode) {
            if (![self destroy:error]) return NO;
            return fail(error, BHDisplayCreationFailed, @"Virtual display mode creation failed");
        }
        settings.modes = @[nativeMode];
        _settingsApplied = [_display applySettings:settings];
        if (!_settingsApplied) {
            if (![self destroy:error]) return NO;
            return fail(error, BHDisplayCreationFailed, @"WindowServer rejected exact display settings");
        }
        NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:3];
        NSDictionary *actual;
        do { pump(); _measurementAttempts++; actual = [self measure]; }
        while (!matchesMode(actual, mode) && deadline.timeIntervalSinceNow > 0);
        if (!matchesMode(actual, mode)) {
            NSMutableDictionary *observed = [[self diagnostics] mutableCopy];
            observed[@"last_measurement"] = actual ?: NSNull.null;
            if (![self destroy:error]) return NO;
            if (error) *error = [NSError errorWithDomain:@"BeamerHeadlessDisplay" code:BHDisplayModeMismatch
                userInfo:@{NSLocalizedDescriptionKey: @"Actual framebuffer differs from requested exact pixels/points/cadence or is mirrored",
                    @"observed": observed}];
            return NO;
        }
        _mode = mode;
        _generation++;
        return YES;
    } @catch (NSException *exception) {
        (void)exception;
        if (![self destroy:error]) return NO;
        return fail(error, BHDisplayUnavailable, @"Private virtual-display API rejected this OS; dummy fallback is limited to enumerated modes");
    }
}
- (BOOL)destroy:(NSError **)error {
    if (![NSThread isMainThread]) return fail(error, BHDisplayBusy, @"Display lifecycle requires the main thread");
    CGDirectDisplayID removed = _displayID;
    _descriptor.terminationHandler = nil;
    _display = nil;
    _descriptor = nil;
    _terminated = YES;
    if (!removed) return YES;
    if (![self waitForRemovalOfDisplay:removed])
        return fail(error, BHDisplayRemovalFailed, @"Virtual display remained online after release; headless stays unavailable");
    _displayID = 0;
    return YES;
}
@end
