#import "headless_source.h"
#import "display_provider.h"
#import "source_capture_config.h"
#if defined(BH_HEADLESS_TEST_SUPPORT)
#import "source_encode_test_support.h"
#endif
#import <ScreenCaptureKit/ScreenCaptureKit.h>
#import <VideoToolbox/VideoToolbox.h>
#import <CoreVideo/CoreVideo.h>
#import <mach/mach_time.h>
#include <atomic>
#include <condition_variable>
#include <cstring>
#include <mutex>
#include <vector>

static constexpr size_t kMaxAccessUnit = 4 * 1024 * 1024;
static constexpr NSTimeInterval kStartTimeout = 5.0;

static bool writeJSON(NSDictionary *object, char *output, size_t capacity) {
    if (!output || capacity == 0) return false;
    NSData *data = [NSJSONSerialization dataWithJSONObject:object
        options:NSJSONWritingSortedKeys error:nil];
    if (!data || data.length + 1 > capacity) return false;
    memcpy(output, data.bytes, data.length);
    output[data.length] = '\0';
    return true;
}

static uint64_t monotonicNS(void) {
    static mach_timebase_info_data_t timebase = [] {
        mach_timebase_info_data_t value{};
        mach_timebase_info(&value);
        return value;
    }();
    const uint64_t ticks = mach_continuous_time();
    return ticks * timebase.numer / timebase.denom;
}

struct FrameContext {
    uint64_t capturedNS;
};

struct SyntheticResult {
    bool received = false;
    bool keyframe = false;
    bool startCode = false;
    size_t bytes = 0;
};

#if defined(BH_HEADLESS_TEST_SUPPORT)
struct RecordedFrameResult {
    uint64_t capturedNS;
    bool keyframe;
    bool startCode;
    size_t bytes;
};

struct RecordedResult {
    std::mutex mutex;
    std::vector<RecordedFrameResult> frames;
};
#endif

static void syntheticFrame(void *context, const uint8_t *bytes, size_t length,
                           uint64_t capturedNS, int keyframe) {
    (void)capturedNS;
    SyntheticResult *result = static_cast<SyntheticResult *>(context);
    result->received = length > 0;
    result->keyframe = keyframe == 1;
    result->startCode = length >= 4 && bytes[0] == 0 && bytes[1] == 0
        && bytes[2] == 0 && bytes[3] == 1;
    result->bytes = length;
}

#if defined(BH_HEADLESS_TEST_SUPPORT)
static void recordedFrame(void *context, const uint8_t *bytes, size_t length,
                         uint64_t capturedNS, int keyframe) {
    RecordedResult *result = static_cast<RecordedResult *>(context);
    std::lock_guard<std::mutex> lock(result->mutex);
    result->frames.push_back({capturedNS, keyframe == 1,
        length >= 4 && bytes[0] == 0 && bytes[1] == 0 && bytes[2] == 0 && bytes[3] == 1,
        length});
}
#endif

@interface BHHeadlessSourceNative : NSObject <SCStreamOutput, SCStreamDelegate>
{
    std::atomic<bool> _keyframeRequested;
}
@property(nonatomic, strong) BHDisplayProvider *display;
@property(nonatomic, strong) SCStream *stream;
@property(nonatomic) VTCompressionSessionRef encoder;
@property(nonatomic) BHHeadlessFrameCallback frameCallback;
@property(nonatomic) void *frameContext;
@property(nonatomic) BHHeadlessTerminationCallback terminationCallback;
@property(nonatomic) void *terminationContext;
@property(nonatomic) BHHeadlessErrorCallback errorCallback;
@property(nonatomic) void *errorContext;
@property(nonatomic) BHMode mode;
@property(nonatomic) BOOL firstFrameArrived;
@property(nonatomic) BOOL firstFrameValid;
@property(nonatomic) NSUInteger frameWidth;
@property(nonatomic) NSUInteger frameHeight;
@property(nonatomic) NSInteger pointPixelScale;
@property(nonatomic, strong) NSError *startError;
@property(nonatomic) dispatch_queue_t outputQueue;
@property(nonatomic) BOOL captureRunning;
@property(nonatomic) BOOL captureErrorReported;
@property(nonatomic) BOOL hardwareEncoder;
@property(nonatomic) CMVideoCodecType codec;
@property(nonatomic, strong) NSMutableArray<NSData *> *pendingParameterSets;
@property(nonatomic) size_t nalHeaderLength;
- (void)requestKeyframe;
#if defined(BH_HEADLESS_TEST_SUPPORT)
- (NSDictionary *)encodeRecordingAtPath:(NSString *)path codec:(uint32_t)codec error:(NSError **)error;
#endif
@end

static void encodedOutput(void *refcon, void *sourceFrameRefcon, OSStatus status,
                          VTEncodeInfoFlags flags, CMSampleBufferRef sampleBuffer) {
    (void)refcon;
    (void)flags;
    BHHeadlessSourceNative *source = (__bridge BHHeadlessSourceNative *)refcon;
    FrameContext *frame = static_cast<FrameContext *>(sourceFrameRefcon);
    if (!frame) return;
    if (status || !sampleBuffer || !CMSampleBufferDataIsReady(sampleBuffer)) {
        delete frame;
        return;
    }

    CFArrayRef attachments = CMSampleBufferGetSampleAttachmentsArray(sampleBuffer, false);
    NSDictionary *attachment = attachments && CFArrayGetCount(attachments)
        ? (__bridge NSDictionary *)CFArrayGetValueAtIndex(attachments, 0) : nil;
    const BOOL keyframe = attachment[(id)kCMSampleAttachmentKey_NotSync] == nil
        || ![attachment[(id)kCMSampleAttachmentKey_NotSync] boolValue];
    CMFormatDescriptionRef description = CMSampleBufferGetFormatDescription(sampleBuffer);
    NSMutableArray<NSData *> *parameterSets = [NSMutableArray array];
    size_t count = 0;
    int rawHeaderLength = 0;
    OSStatus parameterStatus = noErr;
    if (CMFormatDescriptionGetMediaSubType(description) == kCMVideoCodecType_HEVC) {
        parameterStatus = CMVideoFormatDescriptionGetHEVCParameterSetAtIndex(
            description, 0, nullptr, nullptr, &count, &rawHeaderLength);
        for (size_t index = 0; !parameterStatus && index < count; index++) {
            const uint8_t *bytes = nullptr;
            size_t length = 0;
            parameterStatus = CMVideoFormatDescriptionGetHEVCParameterSetAtIndex(
                description, index, &bytes, &length, nullptr, nullptr);
            if (!parameterStatus && bytes && length) [parameterSets addObject:[NSData dataWithBytes:bytes length:length]];
        }
    } else if (CMFormatDescriptionGetMediaSubType(description) == kCMVideoCodecType_H264) {
        parameterStatus = CMVideoFormatDescriptionGetH264ParameterSetAtIndex(
            description, 0, nullptr, nullptr, &count, &rawHeaderLength);
        for (size_t index = 0; !parameterStatus && index < count; index++) {
            const uint8_t *bytes = nullptr;
            size_t length = 0;
            parameterStatus = CMVideoFormatDescriptionGetH264ParameterSetAtIndex(
                description, index, &bytes, &length, nullptr, nullptr);
            if (!parameterStatus && bytes && length) [parameterSets addObject:[NSData dataWithBytes:bytes length:length]];
        }
    }

    CMBlockBufferRef block = CMSampleBufferGetDataBuffer(sampleBuffer);
    size_t totalLength = 0, contiguousLength = 0;
    char *contiguous = nullptr;
    const size_t headerLength = rawHeaderLength > 0 ? static_cast<size_t>(rawHeaderLength) : 0;
    if (!block || parameterStatus || headerLength < 1 || headerLength > 4
            || CMBlockBufferGetDataPointer(block, 0, &contiguousLength, &totalLength, &contiguous)
                != kCMBlockBufferNoErr || !contiguous || contiguousLength != totalLength) {
        delete frame;
        return;
    }

    std::vector<uint8_t> accessUnit;
    auto appendNAL = [&accessUnit](const uint8_t *bytes, size_t length) {
        if (!bytes || !length || accessUnit.size() + 4 + length > kMaxAccessUnit) return false;
        static constexpr uint8_t startCode[] = {0, 0, 0, 1};
        accessUnit.insert(accessUnit.end(), startCode, startCode + sizeof(startCode));
        accessUnit.insert(accessUnit.end(), bytes, bytes + length);
        return true;
    };
    if (keyframe && parameterSets.count < (CMFormatDescriptionGetMediaSubType(description)
            == kCMVideoCodecType_HEVC ? 3 : 2)) {
        delete frame;
        return;
    }
    if (keyframe) for (NSData *set in parameterSets)
        if (!appendNAL(static_cast<const uint8_t *>(set.bytes), set.length)) {
            delete frame;
            return;
        }
    size_t offset = 0;
    while (offset + headerLength <= totalLength) {
        size_t nalLength = 0;
        for (size_t index = 0; index < headerLength; index++)
            nalLength = (nalLength << 8) | static_cast<uint8_t>(contiguous[offset + index]);
        offset += headerLength;
        if (!nalLength || nalLength > totalLength - offset
                || !appendNAL(reinterpret_cast<const uint8_t *>(contiguous + offset), nalLength)) {
            accessUnit.clear();
            break;
        }
        offset += nalLength;
    }
    if (offset != totalLength || accessUnit.empty()) {
        delete frame;
        return;
    }
    if (source.frameCallback)
        source.frameCallback(source.frameContext, accessUnit.data(), accessUnit.size(),
                             frame->capturedNS, keyframe ? 1 : 0);
    delete frame;
}

@implementation BHHeadlessSourceNative
- (instancetype)initWithModeQueryExecutable:(NSString *)executable {
    if ((self = [super init])) {
        _display = [[BHDisplayProvider alloc] initWithClassLookup:^Class(NSString *name) {
            return NSClassFromString(name);
        } modeQueryExecutable:executable];
        __weak BHHeadlessSourceNative *weakSource = self;
        _display.terminationCallback = ^(uint64_t generation) {
            BHHeadlessSourceNative *source = weakSource;
            if (source && source.terminationCallback)
                source.terminationCallback(source.terminationContext, generation);
        };
        _pendingParameterSets = [NSMutableArray array];
        _keyframeRequested.store(true);
        _outputQueue = dispatch_queue_create("co.uk.kalkmancode.beamer.headless-capture",
                                             DISPATCH_QUEUE_SERIAL);
    }
    return self;
}

- (NSDictionary *)prepareWidth:(uint32_t)width height:(uint32_t)height scale:(uint32_t)scale
                       cadence:(double)cadence codec:(uint32_t)codec error:(NSError **)error {
    if (_stream || _display.displayID) {
        if (error) *error = [NSError errorWithDomain:@"BeamerHeadlessSource" code:1
            userInfo:@{NSLocalizedDescriptionKey: @"headless source already owns a display"}];
        return nil;
    }
    _mode = (BHMode){width, height, scale, cadence};
    if (codec > 1) {
        if (error) *error = [NSError errorWithDomain:@"BeamerHeadlessSource" code:8
            userInfo:@{NSLocalizedDescriptionKey: @"unsupported hardware codec"}];
        return nil;
    }
    _codec = codec == 1 ? kCMVideoCodecType_HEVC : kCMVideoCodecType_H264;
    if (![_display prepareMode:_mode error:error]) return nil;
    NSDictionary *measured = _display.measure;
    if (!measured || [((NSNumber *)measured[@"pixel_width"]) unsignedIntValue] != width
            || [((NSNumber *)measured[@"pixel_height"]) unsignedIntValue] != height
            || [((NSNumber *)measured[@"point_width"]) doubleValue] != width / scale
            || [((NSNumber *)measured[@"point_height"]) doubleValue] != height / scale
            || [((NSNumber *)measured[@"refresh_hz"]) doubleValue] != cadence
            || [measured[@"mirrored"] boolValue]) {
        [_display destroy:nil];
        if (error) *error = [NSError errorWithDomain:@"BeamerHeadlessSource" code:2
            userInfo:@{NSLocalizedDescriptionKey: @"owned display did not measure the exact requested mode"}];
        return nil;
    }
    NSMutableDictionary *receipt = [measured mutableCopy];
    receipt[@"owned"] = @YES;
    receipt[@"point_pixel_scale"] = @(scale);
    receipt[@"generation"] = @(_display.generation);
    return receipt;
}

- (BOOL)makeEncoder:(NSError **)error {
    CFTypeRef hardware = nullptr;
    NSDictionary *specification = @{
        (id)kVTVideoEncoderSpecification_RequireHardwareAcceleratedVideoEncoder: @YES};
    NSDictionary *attributes = @{
        (id)kCVPixelBufferPixelFormatTypeKey: @(kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange),
        (id)kCVPixelBufferIOSurfacePropertiesKey: @{}
    };
    OSStatus status = VTCompressionSessionCreate(kCFAllocatorDefault, _mode.width, _mode.height,
        _codec, (__bridge CFDictionaryRef)specification, (__bridge CFDictionaryRef)attributes,
        nullptr, encodedOutput, (__bridge void *)self, &_encoder);
    if (status || !_encoder) goto fail;
    if (VTSessionSetProperty(_encoder, kVTCompressionPropertyKey_RealTime, kCFBooleanTrue)
            || VTSessionSetProperty(_encoder, kVTCompressionPropertyKey_AllowFrameReordering,
                                    kCFBooleanFalse)
            || VTSessionSetProperty(_encoder, kVTCompressionPropertyKey_ExpectedFrameRate,
                                    (__bridge CFTypeRef)@(_mode.refreshRate))
            || VTSessionSetProperty(_encoder, kVTCompressionPropertyKey_ProfileLevel,
                                    _codec == kCMVideoCodecType_HEVC
                                        ? kVTProfileLevel_HEVC_Main_AutoLevel
                                        : kVTProfileLevel_H264_High_AutoLevel)
            || VTCompressionSessionPrepareToEncodeFrames(_encoder)) goto fail;
    status = VTSessionCopyProperty(_encoder, kVTCompressionPropertyKey_UsingHardwareAcceleratedVideoEncoder,
                                   nullptr, &hardware);
    _hardwareEncoder = !status && hardware && CFGetTypeID(hardware) == CFBooleanGetTypeID()
        && CFBooleanGetValue(static_cast<CFBooleanRef>(hardware));
    if (hardware) CFRelease(hardware);
    if (!_hardwareEncoder) goto fail;
    return YES;
fail:
    if (error) *error = [NSError errorWithDomain:@"BeamerHeadlessSource" code:status ?: -1
        userInfo:@{NSLocalizedDescriptionKey: @"required hardware HEVC encoder unavailable"}];
    [self invalidateEncoder];
    return NO;
}

- (NSDictionary *)encodeSyntheticWidth:(uint32_t)width height:(uint32_t)height
                                 codec:(uint32_t)codec error:(NSError **)error {
    if (width < 64 || height < 64 || width > 8192 || height > 8192 || codec > 1) {
        if (error) *error = [NSError errorWithDomain:@"BeamerHeadlessSource" code:10
            userInfo:@{NSLocalizedDescriptionKey: @"invalid synthetic encoder fixture"}];
        return nil;
    }
    _mode = (BHMode){width, height, 1, 60};
    _codec = codec == 1 ? kCMVideoCodecType_HEVC : kCMVideoCodecType_H264;
    if (![self makeEncoder:error]) return nil;

    NSDictionary *attributes = @{
        (id)kCVPixelBufferPixelFormatTypeKey: @(kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange),
        (id)kCVPixelBufferIOSurfacePropertiesKey: @{}
    };
    CVPixelBufferRef buffer = nullptr;
    CVReturn created = CVPixelBufferCreate(kCFAllocatorDefault, width, height,
        kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange, (__bridge CFDictionaryRef)attributes, &buffer);
    if (created || !buffer) {
        [self invalidateEncoder];
        if (error) *error = [NSError errorWithDomain:@"BeamerHeadlessSource" code:created
            userInfo:@{NSLocalizedDescriptionKey: @"could not allocate synthetic NV12 fixture"}];
        return nil;
    }
    CVPixelBufferLockBaseAddress(buffer, 0);
    if (CVPixelBufferGetPlaneCount(buffer) != 2) {
        CVPixelBufferUnlockBaseAddress(buffer, 0);
        CVPixelBufferRelease(buffer);
        [self invalidateEncoder];
        if (error) *error = [NSError errorWithDomain:@"BeamerHeadlessSource" code:11
            userInfo:@{NSLocalizedDescriptionKey: @"synthetic encoder fixture is not NV12"}];
        return nil;
    }
    memset(CVPixelBufferGetBaseAddressOfPlane(buffer, 0), 96,
        CVPixelBufferGetBytesPerRowOfPlane(buffer, 0) * CVPixelBufferGetHeightOfPlane(buffer, 0));
    memset(CVPixelBufferGetBaseAddressOfPlane(buffer, 1), 128,
        CVPixelBufferGetBytesPerRowOfPlane(buffer, 1) * CVPixelBufferGetHeightOfPlane(buffer, 1));
    CVPixelBufferUnlockBaseAddress(buffer, 0);

    SyntheticResult result;
    _frameCallback = syntheticFrame;
    _frameContext = &result;
    FrameContext *frame = new FrameContext{monotonicNS()};
    NSDictionary *options = @{(id)kVTEncodeFrameOptionKey_ForceKeyFrame: @YES};
    OSStatus submitted = VTCompressionSessionEncodeFrame(_encoder, buffer, CMTimeMake(0, 60),
        CMTimeMake(1, 60), (__bridge CFDictionaryRef)options, frame, nullptr);
    OSStatus completed = submitted ? submitted
        : VTCompressionSessionCompleteFrames(_encoder, kCMTimeInvalid);
    const BOOL usedHardware = _hardwareEncoder;
    if (submitted) delete frame;
    CVPixelBufferRelease(buffer);
    [self invalidateEncoder];
    [self clearBuffers];
    if (completed || !result.received || !result.keyframe || !result.startCode) {
        if (error) *error = [NSError errorWithDomain:@"BeamerHeadlessSource" code:completed ?: 12
            userInfo:@{NSLocalizedDescriptionKey: @"synthetic hardware encode did not return a configured Annex-B keyframe"}];
        return nil;
    }
    return @{@"codec": codec == 1 ? @"hevc" : @"h264", @"width": @(width),
        @"height": @(height), @"using_hardware": @(usedHardware),
        @"keyframe": @(result.keyframe), @"annexb_start_code": @(result.startCode),
        @"access_unit_bytes": @(result.bytes)};
}

#if defined(BH_HEADLESS_TEST_SUPPORT)
- (NSDictionary *)encodeRecordingAtPath:(NSString *)path codec:(uint32_t)codec error:(NSError **)error {
    auto invalidRecording = [&]() -> NSDictionary * {
        if (error) *error = [NSError errorWithDomain:@"BeamerHeadlessSource" code:14
            userInfo:@{NSLocalizedDescriptionKey: @"invalid or truncated recorded NV12 fixture"}];
        return nil;
    };
    static constexpr NSUInteger maximumRecordingBytes = 32 * 1024 * 1024;
    NSFileHandle *file = [NSFileHandle fileHandleForReadingAtPath:path];
    if (!file) return invalidRecording();
    NSData *recording = nil;
    @try {
        recording = [file readDataOfLength:maximumRecordingBytes + 1];
    } @catch (NSException *exception) {
        (void)exception;
    }
    [file closeFile];
    if (!recording || recording.length < sizeof(uint32_t) * 4
            || recording.length > maximumRecordingBytes) return invalidRecording();
    const uint8_t *cursor = static_cast<const uint8_t *>(recording.bytes);
    size_t remaining = recording.length;
    uint32_t header[4] = {};
    if (remaining < sizeof(header)) return invalidRecording();
    memcpy(header, cursor, sizeof(header));
    cursor += sizeof(header);
    remaining -= sizeof(header);
    const uint32_t width = header[1], height = header[2], count = header[3];
    if (header[0] != 0x324e5642 || width < 64 || height < 64 || width > 8192
            || height > 8192 || (width & 1) || (height & 1) || !count || count > 120
            || codec > 1) return invalidRecording();
    const size_t frameBytes = static_cast<size_t>(width) * height * 3 / 2;
    if (frameBytes > 100 * 1024 * 1024) return invalidRecording();
    struct ReplayFrame { uint64_t capturedNS; const uint8_t *pixels; };
    std::vector<ReplayFrame> replayFrames;
    replayFrames.reserve(count);
    uint64_t previousCapturedNS = 0;
    for (uint32_t index = 0; index < count; index++) {
        uint64_t capturedNS = 0;
        uint32_t byteCount = 0;
        if (remaining < sizeof(capturedNS) + sizeof(byteCount) + frameBytes)
            return invalidRecording();
        memcpy(&capturedNS, cursor, sizeof(capturedNS));
        cursor += sizeof(capturedNS);
        memcpy(&byteCount, cursor, sizeof(byteCount));
        cursor += sizeof(byteCount);
        remaining -= sizeof(capturedNS) + sizeof(byteCount);
        if (byteCount != frameBytes || !capturedNS || capturedNS <= previousCapturedNS)
            return invalidRecording();
        previousCapturedNS = capturedNS;
        replayFrames.push_back({capturedNS, cursor});
        cursor += frameBytes;
        remaining -= frameBytes;
    }
    if (remaining) return invalidRecording();
    _mode = (BHMode){width, height, 1, 60};
    _codec = codec == 1 ? kCMVideoCodecType_HEVC : kCMVideoCodecType_H264;
    if (![self makeEncoder:error]) return nil;

    {
        NSDictionary *attributes = @{
            (id)kCVPixelBufferPixelFormatTypeKey: @(kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange),
            (id)kCVPixelBufferIOSurfacePropertiesKey: @{}
        };
        RecordedResult result;
        _frameCallback = recordedFrame;
        _frameContext = &result;
        OSStatus submitted = noErr;
        for (uint32_t index = 0; index < count && !submitted; index++) {
            const ReplayFrame &replay = replayFrames[index];
            CVPixelBufferRef buffer = nullptr;
            CVReturn created = CVPixelBufferCreate(kCFAllocatorDefault, width, height,
                kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
                (__bridge CFDictionaryRef)attributes, &buffer);
            if (created || !buffer || CVPixelBufferGetPlaneCount(buffer) != 2) {
                if (buffer) CVPixelBufferRelease(buffer);
                submitted = created ?: -3;
                break;
            }
            CVReturn locked = CVPixelBufferLockBaseAddress(buffer, 0);
            if (locked) {
                CVPixelBufferRelease(buffer);
                submitted = locked;
                break;
            }
            const uint8_t *ySource = replay.pixels;
            const uint8_t *uvSource = replay.pixels + static_cast<size_t>(width) * height;
            uint8_t *yTarget = static_cast<uint8_t *>(CVPixelBufferGetBaseAddressOfPlane(buffer, 0));
            uint8_t *uvTarget = static_cast<uint8_t *>(CVPixelBufferGetBaseAddressOfPlane(buffer, 1));
            const size_t yStride = CVPixelBufferGetBytesPerRowOfPlane(buffer, 0);
            const size_t uvStride = CVPixelBufferGetBytesPerRowOfPlane(buffer, 1);
            if (!yTarget || !uvTarget || yStride < width || uvStride < width) {
                CVPixelBufferUnlockBaseAddress(buffer, 0);
                CVPixelBufferRelease(buffer);
                submitted = -4;
                break;
            }
            for (uint32_t row = 0; row < height; row++)
                memcpy(yTarget + row * yStride, ySource + row * width, width);
            for (uint32_t row = 0; row < height / 2; row++)
                memcpy(uvTarget + row * uvStride, uvSource + row * width, width);
            CVReturn unlocked = CVPixelBufferUnlockBaseAddress(buffer, 0);
            if (unlocked) {
                CVPixelBufferRelease(buffer);
                submitted = unlocked;
                break;
            }
            FrameContext *frame = new FrameContext{replay.capturedNS};
            NSDictionary *options = index == 0
                ? @{(id)kVTEncodeFrameOptionKey_ForceKeyFrame: @YES} : @{};
            submitted = VTCompressionSessionEncodeFrame(_encoder, buffer,
                CMTimeMake(index, 60), CMTimeMake(1, 60), (__bridge CFDictionaryRef)options,
                frame, nullptr);
            if (submitted) delete frame;
            CVPixelBufferRelease(buffer);
        }
        OSStatus completed = VTCompressionSessionCompleteFrames(_encoder, kCMTimeInvalid);
        const BOOL usedHardware = _hardwareEncoder;
        std::vector<RecordedFrameResult> frames;
        {
            std::lock_guard<std::mutex> lock(result.mutex);
            frames = result.frames;
        }
        [self invalidateEncoder];
        [self clearBuffers];
        if (submitted || completed || frames.size() != count) {
            if (error) *error = [NSError errorWithDomain:@"BeamerHeadlessSource" code:completed ?: submitted ?: 13
                userInfo:@{NSLocalizedDescriptionKey: @"recorded NV12 replay did not flush every encoded frame"}];
            return nil;
        }
        NSMutableArray *frameReceipts = [NSMutableArray arrayWithCapacity:frames.size()];
        for (const RecordedFrameResult &frame : frames)
            [frameReceipts addObject:@{@"captured_ns": @(frame.capturedNS), @"keyframe": @(frame.keyframe),
                @"annexb_start_code": @(frame.startCode), @"access_unit_bytes": @(frame.bytes)}];
        return @{@"codec": codec == 1 ? @"hevc" : @"h264", @"width": @(width),
            @"height": @(height), @"using_hardware": @(usedHardware), @"frames": frameReceipts};
    }
}
#endif

- (NSDictionary *)startCapture:(NSError **)error {
    if (!_display.displayID || !_display.measure || _stream || ![self makeEncoder:error]) return nil;
    _keyframeRequested.store(true);
    __block NSArray<SCDisplay *> *displays = nil;
    __block NSError *contentError = nil;
    dispatch_semaphore_t contentDone = dispatch_semaphore_create(0);
    [SCShareableContent getShareableContentExcludingDesktopWindows:NO onScreenWindowsOnly:NO
        completionHandler:^(SCShareableContent *content, NSError *failure) {
            contentError = failure;
            displays = content.displays;
            dispatch_semaphore_signal(contentDone);
        }];
    if (dispatch_semaphore_wait(contentDone, dispatch_time(DISPATCH_TIME_NOW, 3 * NSEC_PER_SEC))) {
        if (error) *error = [NSError errorWithDomain:@"BeamerHeadlessSource" code:3
            userInfo:@{NSLocalizedDescriptionKey: @"timed out enumerating capture displays"}];
        [self invalidateEncoder];
        return nil;
    }
    if (contentError) {
        if (error) *error = contentError;
        [self invalidateEncoder];
        return nil;
    }
    SCDisplay *target = nil;
    for (SCDisplay *candidate in displays)
        if (candidate.displayID == _display.displayID) { target = candidate; break; }
    if (!target) {
        if (error) *error = [NSError errorWithDomain:@"BeamerHeadlessSource" code:4
            userInfo:@{NSLocalizedDescriptionKey: @"owned virtual display is absent from ScreenCaptureKit"}];
        [self invalidateEncoder];
        return nil;
    }

    SCContentFilter *filter = [[SCContentFilter alloc] initWithDisplay:target excludingWindows:@[]];
    SCStreamConfiguration *configuration = BHMakeSourceCaptureConfiguration(_mode);
    _firstFrameArrived = NO;
    _firstFrameValid = NO;
    _captureErrorReported = NO;
    _startError = nil;
    _stream = [[SCStream alloc] initWithFilter:filter configuration:configuration delegate:self];
    if (![_stream addStreamOutput:self type:SCStreamOutputTypeScreen sampleHandlerQueue:_outputQueue error:error]) {
        _stream = nil;
        [self invalidateEncoder];
        return nil;
    }
    dispatch_semaphore_t started = dispatch_semaphore_create(0);
    [_stream startCaptureWithCompletionHandler:^(NSError *failure) {
        if (failure) self.startError = failure;
        dispatch_semaphore_signal(started);
    }];
    if (dispatch_semaphore_wait(started, dispatch_time(DISPATCH_TIME_NOW, 3 * NSEC_PER_SEC))
            || _startError) {
        if (error) *error = _startError ?: [NSError errorWithDomain:@"BeamerHeadlessSource" code:5
            userInfo:@{NSLocalizedDescriptionKey: @"timed out starting ScreenCaptureKit"}];
        [self stopCapture];
        [self invalidateEncoder];
        return nil;
    }
    const NSTimeInterval deadline = NSDate.timeIntervalSinceReferenceDate + kStartTimeout;
    while (!_firstFrameArrived && NSDate.timeIntervalSinceReferenceDate < deadline)
        [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
    if (!_firstFrameValid) {
        if (error) *error = _startError ?: [NSError errorWithDomain:@"BeamerHeadlessSource" code:6
            userInfo:@{NSLocalizedDescriptionKey: @"capture pixels or ScreenCaptureKit scale do not match exact mode"}];
        [self stopCapture];
        [self invalidateEncoder];
        return nil;
    }
    _captureRunning = YES;
    return @{@"pixel_width": @(_frameWidth), @"pixel_height": @(_frameHeight),
             @"point_pixel_scale": @(_pointPixelScale)};
}

- (void)stream:(SCStream *)stream didOutputSampleBuffer:(CMSampleBufferRef)sampleBuffer
        ofType:(SCStreamOutputType)type {
    if (stream != _stream || type != SCStreamOutputTypeScreen
            || !CMSampleBufferIsValid(sampleBuffer) || !CMSampleBufferDataIsReady(sampleBuffer)) return;
    CFTypeRef statusValue = CMGetAttachment(sampleBuffer, (__bridge CFStringRef)SCStreamFrameInfoStatus, nullptr);
    CFTypeRef scaleValue = CMGetAttachment(sampleBuffer, (__bridge CFStringRef)SCStreamFrameInfoScaleFactor, nullptr);
    NSNumber *status = (__bridge NSNumber *)statusValue;
    if (status.integerValue != SCFrameStatusComplete) return;
    CVPixelBufferRef image = CMSampleBufferGetImageBuffer(sampleBuffer);
    if (!image) return;
    const size_t width = CVPixelBufferGetWidth(image), height = CVPixelBufferGetHeight(image);
    NSNumber *scale = (__bridge NSNumber *)scaleValue;
    const BOOL valid = width == _mode.width && height == _mode.height && scale
        && scale.integerValue == _mode.scale && scale.doubleValue == _mode.scale;
    if (!_firstFrameArrived) {
        _firstFrameArrived = YES;
        _firstFrameValid = valid;
        _frameWidth = width;
        _frameHeight = height;
        _pointPixelScale = scale.integerValue;
        if (!valid) _startError = [NSError errorWithDomain:@"BeamerHeadlessSource" code:7
            userInfo:@{NSLocalizedDescriptionKey: @"SCStream frame scale metadata does not match the requested framebuffer"}];
    }
    if (!valid || !_firstFrameValid || !_encoder) return;
    const uint64_t captured = monotonicNS();
    FrameContext *context = new FrameContext{captured};
    const BOOL forceKeyframe = _keyframeRequested.exchange(false);
    OSStatus result = VTCompressionSessionEncodeFrame(_encoder, image,
        CMSampleBufferGetPresentationTimeStamp(sampleBuffer), CMTimeMake(1, static_cast<int32_t>(_mode.refreshRate)),
        forceKeyframe ? (__bridge CFDictionaryRef)@{(id)kVTEncodeFrameOptionKey_ForceKeyFrame: @YES} : nullptr,
        context, nullptr);
    if (result) delete context;
}

- (void)stream:(SCStream *)stream didStopWithError:(NSError *)error {
    if (stream != _stream || !error) return;
    self.startError = error;
    if (_captureRunning && !_captureErrorReported && _errorCallback) {
        _captureErrorReported = YES;
        _captureRunning = NO;
        _errorCallback(_errorContext, static_cast<int32_t>(error.code));
    }
}

- (void)stopCapture {
    SCStream *stream = _stream;
    _stream = nil;
    _captureRunning = NO;
    if (stream) {
        dispatch_semaphore_t stopped = dispatch_semaphore_create(0);
        [stream stopCaptureWithCompletionHandler:^(NSError *failure) {
            (void)failure;
            dispatch_semaphore_signal(stopped);
        }];
        dispatch_semaphore_wait(stopped, DISPATCH_TIME_FOREVER);
        [stream removeStreamOutput:self type:SCStreamOutputTypeScreen error:nil];
        dispatch_sync(_outputQueue, ^{});
    }
}

- (void)invalidateEncoder {
    if (!_encoder) return;
    VTCompressionSessionCompleteFrames(_encoder, kCMTimeInvalid);
    VTCompressionSessionInvalidate(_encoder);
    CFRelease(_encoder);
    _encoder = nullptr;
    _hardwareEncoder = NO;
}

- (void)clearBuffers {
    [_pendingParameterSets removeAllObjects];
    _frameCallback = nullptr;
    _frameContext = nullptr;
}

- (void)requestKeyframe {
    _keyframeRequested.store(true);
}

- (NSDictionary *)destroyDisplay {
    NSError *error = nil;
    const BOOL removed = [_display destroy:&error];
    return @{ @"removed": @(removed), @"error": error.localizedDescription ?: @"" };
}
@end

extern "C" void *BHHeadlessSourceCreate(const char *mode_query_executable) {
    @autoreleasepool {
        NSString *path = mode_query_executable ? [NSString stringWithUTF8String:mode_query_executable] : nil;
        return (__bridge_retained void *)[[BHHeadlessSourceNative alloc] initWithModeQueryExecutable:path];
    }
}

extern "C" int BHHeadlessSourcePrepare(void *raw, uint32_t width, uint32_t height,
                                        uint32_t scale, double cadence, uint32_t codec,
                                        uint32_t allow_create, char *receipt,
                                        size_t capacity) {
    @autoreleasepool {
        if (allow_create != 1) return 9;
        BHHeadlessSourceNative *source = (__bridge BHHeadlessSourceNative *)raw;
        NSError *error = nil;
        NSDictionary *result = [source prepareWidth:width height:height scale:scale cadence:cadence
            codec:codec error:&error];
        return result && writeJSON(result, receipt, capacity) ? 0 : (int)(error.code ?: -1);
    }
}

extern "C" int BHHeadlessSourceStart(void *raw, BHHeadlessFrameCallback callback,
                                      void *context, char *receipt, size_t capacity) {
    @autoreleasepool {
        BHHeadlessSourceNative *source = (__bridge BHHeadlessSourceNative *)raw;
        source.frameCallback = callback;
        source.frameContext = context;
        NSError *error = nil;
        NSDictionary *result = [source startCapture:&error];
        return result && writeJSON(result, receipt, capacity) ? 0 : (int)(error.code ?: -1);
    }
}

extern "C" void BHHeadlessSourceStopCapture(void *raw) {
    @autoreleasepool { [(__bridge BHHeadlessSourceNative *)raw stopCapture]; }
}

extern "C" void BHHeadlessSourceSetTerminationCallback(void *raw,
    BHHeadlessTerminationCallback callback, void *context) {
    @autoreleasepool {
        BHHeadlessSourceNative *source = (__bridge BHHeadlessSourceNative *)raw;
        source.terminationCallback = callback;
        source.terminationContext = context;
    }
}

extern "C" void BHHeadlessSourceSetErrorCallback(void *raw,
    BHHeadlessErrorCallback callback, void *context) {
    @autoreleasepool {
        BHHeadlessSourceNative *source = (__bridge BHHeadlessSourceNative *)raw;
        source.errorCallback = callback;
        source.errorContext = context;
    }
}

extern "C" int BHHeadlessSourceRequestKeyframe(void *raw) {
    if (!raw) return -1;
    BHHeadlessSourceNative *source = (__bridge BHHeadlessSourceNative *)raw;
    [source requestKeyframe];
    return 0;
}

extern "C" void BHHeadlessSourceInvalidateEncoder(void *raw) {
    @autoreleasepool { [(__bridge BHHeadlessSourceNative *)raw invalidateEncoder]; }
}

extern "C" void BHHeadlessSourceClearBuffers(void *raw) {
    @autoreleasepool { [(__bridge BHHeadlessSourceNative *)raw clearBuffers]; }
}

extern "C" int BHHeadlessSourceDestroyDisplay(void *raw) {
    @autoreleasepool {
        BHHeadlessSourceNative *source = (__bridge BHHeadlessSourceNative *)raw;
        NSDictionary *result = [source destroyDisplay];
        if (![result[@"removed"] boolValue]) return -1;
        source.terminationCallback = nullptr;
        source.terminationContext = nullptr;
        source.errorCallback = nullptr;
        source.errorContext = nullptr;
        return 0;
    }
}

extern "C" void BHHeadlessSourceDestroy(void *raw) {
    if (!raw) return;
    @autoreleasepool { CFBridgingRelease(raw); }
}

extern "C" int BHHeadlessSourceEncodeSynthetic(uint32_t width, uint32_t height,
    uint32_t codec, char *receipt, size_t capacity) {
    @autoreleasepool {
        BHHeadlessSourceNative *source = [[BHHeadlessSourceNative alloc]
            initWithModeQueryExecutable:nil];
        NSError *error = nil;
        NSDictionary *result = [source encodeSyntheticWidth:width height:height codec:codec error:&error];
        return result && writeJSON(result, receipt, capacity) ? 0 : (int)(error.code ?: -1);
    }
}

#if defined(BH_HEADLESS_TEST_SUPPORT)
extern "C" int BHHeadlessSourceEncodeRecordedNV12(const char *recordingPath,
    uint32_t codec, char *receipt, size_t capacity) {
    if (!recordingPath) return -1;
    @autoreleasepool {
        BHHeadlessSourceNative *source = [[BHHeadlessSourceNative alloc]
            initWithModeQueryExecutable:nil];
        NSError *error = nil;
        NSDictionary *result = [source encodeRecordingAtPath:
            [NSString stringWithUTF8String:recordingPath] codec:codec error:&error];
        return result && writeJSON(result, receipt, capacity) ? 0 : (int)(error.code ?: -1);
    }
}
#endif
