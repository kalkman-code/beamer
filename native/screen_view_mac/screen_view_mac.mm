#import <AppKit/AppKit.h>
#import <CoreGraphics/CoreGraphics.h>
#import <CoreMedia/CoreMedia.h>
#import <CoreVideo/CoreVideo.h>
#import <Foundation/Foundation.h>
#import <ScreenCaptureKit/ScreenCaptureKit.h>
#import <VideoToolbox/VideoToolbox.h>

#include "../video_codec/vt_codec.h"
#include "../video_codec/h264.hpp"
#include "callback_fence.h"
#include "frame_status.h"
#include "screen_view_capture_private.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <memory>
#include <mutex>
#include <utility>
#include <unistd.h>
#include <vector>

namespace {
using FrameCallback = BHScreenViewFrameCallback;
using UnsafeCallback = BHScreenViewUnsafeCallback;

constexpr int32_t kUnsafeSession = 1;
constexpr int32_t kUnsafeDisplay = 2;
constexpr int32_t kUnsafePermission = 3;
constexpr int32_t kUnsafeCapture = 4;
constexpr bool kMacSourceProductionQualified = false;
char kScreenViewOutputQueueKey;

bool sessionIsSafe() {
    CFDictionaryRef session = CGSessionCopyCurrentDictionary();
    if (!session) return false;
    auto value = [session](CFStringRef key) -> CFTypeRef {
        return CFDictionaryGetValue(session, key);
    };
    CFTypeRef onConsole = value(kCGSessionOnConsoleKey);
    CFTypeRef loginDone = value(kCGSessionLoginDoneKey);
    CFTypeRef userID = value(kCGSessionUserIDKey);
    CFTypeRef locked = value(CFSTR("CGSSessionScreenIsLocked"));
    int uid = -1;
    bool safe = onConsole == kCFBooleanTrue && loginDone == kCFBooleanTrue
        && locked == kCFBooleanFalse && userID && CFGetTypeID(userID) == CFNumberGetTypeID()
        && CFNumberGetValue(static_cast<CFNumberRef>(userID), kCFNumberIntType, &uid)
        && uid == static_cast<int>(getuid());
    CFRelease(session);
    return safe;
}

bool displayIsSafe(uint32_t displayID) {
    return displayID != 0 && CGDisplayIsActive(displayID) && CGDisplayIsOnline(displayID)
        && !CGDisplayIsAsleep(displayID);
}

bool hasBT709Attachments(CVPixelBufferRef image) {
    if (@available(macOS 12.0, *)) {
        const std::pair<CFStringRef, CFStringRef> expected[] = {
            {kCVImageBufferColorPrimariesKey, kCVImageBufferColorPrimaries_ITU_R_709_2},
            {kCVImageBufferTransferFunctionKey, kCVImageBufferTransferFunction_ITU_R_709_2},
            {kCVImageBufferYCbCrMatrixKey, kCVImageBufferYCbCrMatrix_ITU_R_709_2},
        };
        for (const auto& [key, wanted] : expected) {
            CFTypeRef value = CVBufferCopyAttachment(image, key, nullptr);
            bool matches = value && CFEqual(value, wanted);
            if (value) CFRelease(value);
            if (!matches) return false;
        }
        return true;
    }
    return false;
}

uint64_t monotonicNanoseconds() {
    auto elapsed = std::chrono::steady_clock::now().time_since_epoch();
    return static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(elapsed).count());
}

bool hasIDR(const std::vector<uint8_t>& accessUnit) {
    for (size_t i = 0; i + 4 < accessUnit.size();) {
        size_t start = 0;
        if (accessUnit[i] == 0 && accessUnit[i + 1] == 0 && accessUnit[i + 2] == 1) start = 3;
        else if (i + 4 < accessUnit.size() && accessUnit[i] == 0 && accessUnit[i + 1] == 0
                 && accessUnit[i + 2] == 0 && accessUnit[i + 3] == 1) start = 4;
        if (start) {
            if ((accessUnit[i + start] & 31) == 5) return true;
            i += start + 1;
        } else {
            ++i;
        }
    }
    return false;
}

bool copyNV12(CVPixelBufferRef source, CVPixelBufferRef destination, size_t width, size_t height) {
    if (!source || !destination || CVPixelBufferGetPlaneCount(source) != 2
            || CVPixelBufferGetPlaneCount(destination) != 2
            || CVPixelBufferGetPixelFormatType(source) != kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
            || CVPixelBufferGetPixelFormatType(destination) != kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
            || CVPixelBufferGetWidth(source) != width || CVPixelBufferGetHeight(source) != height
            || CVPixelBufferGetWidth(destination) != width || CVPixelBufferGetHeight(destination) != height)
        return false;
    if (CVPixelBufferLockBaseAddress(source, kCVPixelBufferLock_ReadOnly) != kCVReturnSuccess) return false;
    if (CVPixelBufferLockBaseAddress(destination, 0) != kCVReturnSuccess) {
        CVPixelBufferUnlockBaseAddress(source, kCVPixelBufferLock_ReadOnly);
        return false;
    }
    bool copied = true;
    for (size_t plane = 0; plane < 2; ++plane) {
        const size_t rows = plane == 0 ? height : height / 2;
        const size_t bytes = width;
        auto* src = static_cast<const uint8_t*>(CVPixelBufferGetBaseAddressOfPlane(source, plane));
        auto* dst = static_cast<uint8_t*>(CVPixelBufferGetBaseAddressOfPlane(destination, plane));
        const size_t srcStride = CVPixelBufferGetBytesPerRowOfPlane(source, plane);
        const size_t dstStride = CVPixelBufferGetBytesPerRowOfPlane(destination, plane);
        if (!src || !dst || srcStride < bytes || dstStride < bytes) {
            copied = false;
            break;
        }
        for (size_t row = 0; row < rows; ++row)
            std::memcpy(dst + row * dstStride, src + row * srcStride, bytes);
    }
    CVPixelBufferUnlockBaseAddress(destination, 0);
    CVPixelBufferUnlockBaseAddress(source, kCVPixelBufferLock_ReadOnly);
    return copied;
}

}

@implementation BHScreenViewCapture
- (instancetype)initWithDisplay:(uint32_t)displayID maxWidth:(uint32_t)maxWidth
                       maxHeight:(uint32_t)maxHeight fps:(uint32_t)fps bitrate:(uint32_t)bitrate
                  frameCallback:(FrameCallback)frameCallback
                 unsafeCallback:(UnsafeCallback)unsafeCallback
                rawFrameCallback:(BHScreenViewRawFrameCallback)rawFrameCallback context:(void *)context {
    self = [super init];
    if (self) {
        _displayID = displayID;
        _maxWidth = maxWidth;
        _maxHeight = maxHeight;
        _fps = fps;
        _bitrate = bitrate;
        _frameCallback = frameCallback;
        _unsafeCallback = unsafeCallback;
        _rawFrameCallback = rawFrameCallback;
        _callbackContext = context;
        _outputQueue = dispatch_queue_create("uk.co.kalkmancode.beamer.screen-view", DISPATCH_QUEUE_SERIAL);
        dispatch_queue_set_specific(_outputQueue, &kScreenViewOutputQueueKey,
                                    (__bridge void *)self, nullptr);
        _keyframeRequested.store(true);
        _frameNumber.store(0);
    }
    return self;
}

- (int32_t)currentSafetyFailure {
    if (!sessionIsSafe()) return kUnsafeSession;
    if (!CGPreflightScreenCaptureAccess()) return kUnsafePermission;
    if (!displayIsSafe(_displayID)) return kUnsafeDisplay;
    return 0;
}

- (void)reportUnsafe:(int32_t)reason {
    if (reason) {
        _callbackFence.revokeUnsafe([&] {
            if (_unsafeCallback) _unsafeCallback(_callbackContext, reason);
        });
    }
}

- (BOOL)emitFrame:(const uint8_t *)bytes length:(size_t)length keyframe:(int)keyframe
    capturedAt:(uint64_t)capturedAt safeObservation:(int)safeObservation {
    return _callbackFence.deliver([&] {
        if (self.frameCallback)
            self.frameCallback(self.callbackContext, bytes, length, keyframe,
                               capturedAt, safeObservation);
    }) ? YES : NO;
}

- (BOOL)startCapture {
    std::lock_guard<std::mutex> guard(_lifecycle);
    if (!_callbackFence.canStart() || _stream || [self currentSafetyFailure] != 0) return NO;
    if (@available(macOS 12.3, *)) {
        __block SCShareableContent *content = nil;
        __block NSError *contentError = nil;
        dispatch_semaphore_t contentReady = dispatch_semaphore_create(0);
        [SCShareableContent getShareableContentExcludingDesktopWindows:NO onScreenWindowsOnly:NO
            completionHandler:^(SCShareableContent *shareableContent, NSError *error) {
                content = shareableContent;
                contentError = error;
                dispatch_semaphore_signal(contentReady);
            }];
        if (dispatch_semaphore_wait(contentReady, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC))
                || contentError || !content) return NO;

        SCDisplay *selected = nil;
        for (SCDisplay *display in content.displays)
            if (display.displayID == _displayID) { selected = display; break; }
        if (!selected || [self currentSafetyFailure] != 0) return NO;

        size_t sourceWidth = CGDisplayPixelsWide(_displayID);
        size_t sourceHeight = CGDisplayPixelsHigh(_displayID);
        if (!sourceWidth || !sourceHeight || !_maxWidth || !_maxHeight || !_fps || !_bitrate) return NO;
        double scale = std::min({1.0, static_cast<double>(_maxWidth) / sourceWidth,
                                 static_cast<double>(_maxHeight) / sourceHeight});
        _width = static_cast<uint32_t>(std::max(2.0, std::floor(sourceWidth * scale / 2.0) * 2.0));
        _height = static_cast<uint32_t>(std::max(2.0, std::floor(sourceHeight * scale / 2.0) * 2.0));
        _codec.reset(new beamer::video::VTCodec(static_cast<int>(_width), static_cast<int>(_height),
                                                static_cast<int>(_fps), static_cast<int>(_bitrate)));

        NSString *bundleID = NSBundle.mainBundle.bundleIdentifier;
        SCRunningApplication *captureApplication = nil;
        for (SCRunningApplication *application in content.applications)
            if (bundleID.length && [application.bundleIdentifier isEqualToString:bundleID]) {
                captureApplication = application;
                break;
            }
        if (!captureApplication) {
            _codec.reset();
            return NO;
        }
        SCContentFilter *filter = [[SCContentFilter alloc] initWithDisplay:selected
            excludingApplications:@[captureApplication] exceptingWindows:@[]];
        SCStreamConfiguration *configuration = [[SCStreamConfiguration alloc] init];
        configuration.width = _width;
        configuration.height = _height;
        configuration.minimumFrameInterval = CMTimeMake(1, static_cast<int32_t>(_fps));
        configuration.pixelFormat = kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange;
        configuration.queueDepth = 3;
        configuration.showsCursor = YES;
        configuration.colorSpaceName = kCGColorSpaceITUR_709;
        if (@available(macOS 13.0, *)) configuration.capturesAudio = NO;

        _stream = [[SCStream alloc] initWithFilter:filter configuration:configuration delegate:self];
        NSError *addError = nil;
        if (![_stream addStreamOutput:self type:SCStreamOutputTypeScreen
                   sampleHandlerQueue:_outputQueue error:&addError]) {
            _stream = nil;
            _codec.reset();
            return NO;
        }
        __block NSError *startError = nil;
        dispatch_semaphore_t started = dispatch_semaphore_create(0);
        [_stream startCaptureWithCompletionHandler:^(NSError *error) {
            startError = error;
            dispatch_semaphore_signal(started);
        }];
        if (dispatch_semaphore_wait(started, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC))
                || startError || [self currentSafetyFailure] != 0) {
            [self stopCaptureLocked];
            return NO;
        }
        if (!_callbackFence.activate()) {
            [self stopCaptureLocked];
            return NO;
        }
        return YES;
    }
    return NO;
}

- (void)stopCaptureLocked {
    _callbackFence.deactivate();
    SCStream *stream = _stream;
    if (stream) {
        dispatch_semaphore_t stopped = dispatch_semaphore_create(0);
        [stream stopCaptureWithCompletionHandler:^(NSError *error) {
            (void)error;
            dispatch_semaphore_signal(stopped);
        }];
        dispatch_semaphore_wait(stopped, DISPATCH_TIME_FOREVER);
        [stream removeStreamOutput:self type:SCStreamOutputTypeScreen error:nil];
        dispatch_sync(_outputQueue, ^{});
        _stream = nil;
    }
    if (_codec) {
        _codec->reset();
        _codec.reset();
    }
}

- (void)stopCapture {
    if (!_callbackFence.stop()) return;
    if (dispatch_get_specific(&kScreenViewOutputQueueKey) == (__bridge void *)self
            || _callbackFence.callbackOnCurrentThread()) {
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
            std::lock_guard<std::mutex> guard(self->_lifecycle);
            [self stopCaptureLocked];
        });
        return;
    }
    std::lock_guard<std::mutex> guard(_lifecycle);
    [self stopCaptureLocked];
}

- (int)requestKeyframe {
    if (!kMacSourceProductionQualified || !_callbackFence.active()) return -1;
    _keyframeRequested.store(true);
    return 0;
}

- (BOOL)observeSafety {
    if (!kMacSourceProductionQualified || !_callbackFence.active()) return NO;
    int32_t failure = [self currentSafetyFailure];
    if (failure) [self reportUnsafe:failure];
    return failure == 0 && _callbackFence.active();
}

- (void)stream:(SCStream *)stream didOutputSampleBuffer:(CMSampleBufferRef)sampleBuffer
        ofType:(SCStreamOutputType)type {
    if (!_callbackFence.active() || stream != _stream || type != SCStreamOutputTypeScreen) return;
    int32_t safety = [self currentSafetyFailure];
    if (safety) {
        [self reportUnsafe:safety];
        return;
    }
    if (!CMSampleBufferIsValid(sampleBuffer) || !CMSampleBufferDataIsReady(sampleBuffer)) return;
    bool safeObservation = false;
    if (@available(macOS 12.3, *)) {
        NSInteger rawStatus = 0;
        if (!beamer::screen_view::readFrameStatus(sampleBuffer, &rawStatus)) {
            [self reportUnsafe:kUnsafeCapture];
            return;
        }
        const auto disposition = beamer::screen_view::dispositionForFrameStatus(rawStatus);
        safeObservation = rawStatus == SCFrameStatusComplete;
        if (disposition == beamer::screen_view::FrameDisposition::idle) {
            if ([self currentSafetyFailure] != 0 || !_callbackFence.active()) {
                [self reportUnsafe:[self currentSafetyFailure] ?: kUnsafeCapture];
                return;
            }
            [self emitFrame:nullptr length:0 keyframe:0 capturedAt:monotonicNanoseconds()
                safeObservation:1];
            return;
        }
        if (disposition != beamer::screen_view::FrameDisposition::frame) {
            [self reportUnsafe:kUnsafeCapture];
            return;
        }
    } else {
        [self reportUnsafe:kUnsafeCapture];
        return;
    }
    CVPixelBufferRef source = CMSampleBufferGetImageBuffer(sampleBuffer);
    if (!source || !hasBT709Attachments(source)
            || CVPixelBufferGetPixelFormatType(source) != kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
            || CVPixelBufferGetWidth(source) != _width || CVPixelBufferGetHeight(source) != _height) {
        [self reportUnsafe:kUnsafeCapture];
        return;
    }
    try {
        beamer::video::PixelBuffer destination = _codec->allocate();
        if (!copyNV12(source, destination.get(), _width, _height)) {
            [self reportUnsafe:kUnsafeCapture];
            return;
        }
        if ([self currentSafetyFailure] != 0 || !_callbackFence.active()) {
            [self reportUnsafe:[self currentSafetyFailure] ?: kUnsafeCapture];
            return;
        }
        if (self.rawFrameCallback && !_callbackFence.performIfActive([&] {
                self.rawFrameCallback(self.callbackContext,
                    static_cast<CVPixelBufferRef>(destination.get()), _width, _height,
                    monotonicNanoseconds());
            })) return;
        std::vector<uint8_t> bytes;
        if (!_callbackFence.performIfActive([&] {
                bytes = _codec->encode(destination, static_cast<int64_t>(_frameNumber.fetch_add(1)),
                                       _keyframeRequested.exchange(false));
            })) return;
        if ([self currentSafetyFailure] != 0 || !_callbackFence.active()) {
            [self reportUnsafe:[self currentSafetyFailure] ?: kUnsafeCapture];
            return;
        }
        if (bytes.empty() || bytes.size() > beamer::video::max_access_unit || !self.frameCallback) {
            [self reportUnsafe:kUnsafeCapture];
            return;
        }
        [self emitFrame:bytes.data() length:bytes.size() keyframe:hasIDR(bytes) ? 1 : 0
            capturedAt:monotonicNanoseconds() safeObservation:safeObservation ? 1 : 0];
    } catch (...) {
        [self reportUnsafe:kUnsafeCapture];
    }
}

- (void)stream:(SCStream *)stream didStopWithError:(NSError *)error {
    (void)stream;
    if (!_callbackFence.canStart() || !error) return;
    [self reportUnsafe:[self currentSafetyFailure] ?: kUnsafeCapture];
}
@end

namespace {
struct API_AVAILABLE(macos(12.3)) BHScreenViewHandle {
    __strong BHScreenViewCapture *capture;
};
}

extern "C" int BHScreenViewAvailable(void) {
    if (!kMacSourceProductionQualified) return 0;
    if (!CGPreflightScreenCaptureAccess()) return 0;
    if (@available(macOS 12.3, *)) {
        try {
            beamer::video::VTCodec probe(640, 360, 5, 600000);
            return 1;
        } catch (...) {
            return 0;
        }
    }
    return 0;
}

extern "C" void *BHScreenViewCreate(uint32_t displayID, uint32_t width, uint32_t height,
                                     uint32_t fps, uint32_t bitrate, FrameCallback frame,
                                     UnsafeCallback unsafe, void *context) {
    if (!kMacSourceProductionQualified || !frame || !unsafe || !displayID || !width || !height || !fps || !bitrate)
        return nullptr;
    try {
        @autoreleasepool {
            if (@available(macOS 12.3, *)) {
                auto *handle = new BHScreenViewHandle;
                handle->capture = [[BHScreenViewCapture alloc] initWithDisplay:displayID maxWidth:width
                    maxHeight:height fps:fps bitrate:bitrate frameCallback:frame unsafeCallback:unsafe
                    rawFrameCallback:nullptr context:context];
                return handle;
            }
        }
    } catch (...) {
        return nullptr;
    }
    return nullptr;
}

extern "C" int BHScreenViewStart(void *opaque) {
    if (!kMacSourceProductionQualified || !opaque) return -1;
    try {
        @autoreleasepool {
            if (@available(macOS 12.3, *)) {
                BHScreenViewHandle *handle = static_cast<BHScreenViewHandle *>(opaque);
                return [handle->capture startCapture] ? 0 : -1;
            }
        }
    } catch (...) {
        return -1;
    }
    return -1;
}

extern "C" void BHScreenViewStop(void *opaque) {
    if (!opaque) return;
    try {
        @autoreleasepool {
            if (@available(macOS 12.3, *)) {
                BHScreenViewHandle *handle = static_cast<BHScreenViewHandle *>(opaque);
                [handle->capture stopCapture];
            }
        }
    } catch (...) {}
}

extern "C" int BHScreenViewRequestKeyframe(void *opaque) {
    if (!kMacSourceProductionQualified || !opaque) return -1;
    try {
        if (@available(macOS 12.3, *)) {
            BHScreenViewHandle *handle = static_cast<BHScreenViewHandle *>(opaque);
            return [handle->capture requestKeyframe];
        }
    } catch (...) {}
    return -1;
}

extern "C" int BHScreenViewObserveSafety(void *opaque) {
    if (!kMacSourceProductionQualified || !opaque) return 0;
    try {
        if (@available(macOS 12.3, *)) {
            BHScreenViewHandle *handle = static_cast<BHScreenViewHandle *>(opaque);
            return [handle->capture observeSafety] ? 1 : 0;
        }
    } catch (...) {}
    return 0;
}

extern "C" void BHScreenViewDestroy(void *opaque) {
    if (!opaque) return;
    @autoreleasepool {
        if (@available(macOS 12.3, *)) {
            BHScreenViewHandle *handle = static_cast<BHScreenViewHandle *>(opaque);
            try { [handle->capture stopCapture]; } catch (...) {}
            delete handle;
        }
    }
}
