#import <ScreenCaptureKit/ScreenCaptureKit.h>
#import <ApplicationServices/ApplicationServices.h>
#import <Foundation/Foundation.h>
#include <unistd.h>
#include <atomic>
#include <memory>
#include "physical_source.h"
#include "../video_codec/vt_codec.h"
#include "../video_codec/h264.hpp"

static bool safeSession() {
    if (!CGPreflightScreenCaptureAccess()) return false;
    NSDictionary* state = CFBridgingRelease(CGSessionCopyCurrentDictionary());
    return state && [state[@"kCGSessionOnConsoleKey"] boolValue]
        && [state[@"kCGSessionLoginDoneKey"] boolValue]
        && [state[@"kCGSessionUserIDKey"] unsignedIntValue] == getuid()
        && ![state[@"CGSSessionScreenIsLocked"] boolValue];
}

static NSString* displayUUID(CGDirectDisplayID display) {
    CFUUIDRef uuid = CGDisplayCreateUUIDFromDisplayID(display);
    if (!uuid) return nil;
    NSString* value = CFBridgingRelease(CFUUIDCreateString(nullptr, uuid));
    CFRelease(uuid);
    return value;
}

@interface BVPhysicalSource : NSObject <SCStreamOutput, SCStreamDelegate> {
@public
    std::unique_ptr<beamer::video::VTCodec> codec;
    std::atomic_bool stopped;
    BVFrame callback;
    void* context;
    uint64_t sequence;
}
@property(nonatomic, strong) SCStream* stream;
@property(nonatomic, strong) NSString* uuid;
@property(nonatomic) CGDirectDisplayID display;
@property(nonatomic) uint32_t width;
@property(nonatomic) uint32_t height;
@property(nonatomic, strong) dispatch_queue_t outputQueue;
@end

static bool isIDR(const std::vector<uint8_t>& encoded) {
    for (size_t offset = 0; offset < encoded.size(); ++offset) {
        const auto prefix = beamer::video::start_code(encoded.data(), encoded.size(), offset);
        if (prefix && offset + prefix < encoded.size() && (encoded[offset + prefix] & 31) == 5) return true;
    }
    return false;
}

@implementation BVPhysicalSource
- (void)stream:(SCStream*)stream didStopWithError:(NSError*)error {
    (void)stream; (void)error;
    stopped.store(true);
}
- (void)stream:(SCStream*)stream didOutputSampleBuffer:(CMSampleBufferRef)sample
        ofType:(SCStreamOutputType)type {
    (void)stream;
    if (stopped.load() || type != SCStreamOutputTypeScreen || !CMSampleBufferIsValid(sample)
            || !CMSampleBufferDataIsReady(sample)) return;
    @autoreleasepool {
        if (!safeSession() || !CGDisplayIsActive(self.display)
                || ![displayUUID(self.display) isEqualToString:self.uuid]) {
            stopped.store(true);
            return;
        }
        CFArrayRef attachments = CMSampleBufferGetSampleAttachmentsArray(sample, false);
        if (!attachments || CFArrayGetCount(attachments) != 1) return;
        NSDictionary* frame = (__bridge NSDictionary*)CFArrayGetValueAtIndex(attachments, 0);
        NSNumber* status = frame[SCStreamFrameInfoStatus];
        if (!status || status.integerValue != SCFrameStatusComplete) return;
        CVPixelBufferRef pixels = CMSampleBufferGetImageBuffer(sample);
        if (!pixels || CVPixelBufferGetWidth(pixels) != self.width
                || CVPixelBufferGetHeight(pixels) != self.height
                || CVPixelBufferGetPixelFormatType(pixels) != kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange)
            return;
        CVPixelBufferRetain(pixels);
        beamer::video::PixelBuffer retained(pixels, [](CVPixelBufferRef p) { CVPixelBufferRelease(p); });
        try {
            const auto frameNumber = sequence++;
            auto encoded = codec->encode(retained, frameNumber, frameNumber % 30 == 0);
            if (stopped.load() || !safeSession()) return;
            const bool keyframe = isIDR(encoded);
            CMTime time = CMSampleBufferGetPresentationTimeStamp(sample);
            if (!CMTIME_IS_NUMERIC(time) || time.value < 0 || time.timescale <= 0) return;
            uint64_t ns = CMTimeConvertScale(time, 1000000000, kCMTimeRoundingMethod_RoundTowardZero).value;
            if (callback) callback(context, encoded.data(), encoded.size(), ns, keyframe ? 1 : 0);
        } catch (...) {
            stopped.store(true);
        }
    }
}
@end

extern "C" int BVPhysicalAvailable() {
    if (@available(macOS 13.0, *)) return safeSession() ? 1 : 0;
    return 0;
}

extern "C" int BVPhysicalSafe(void* raw) {
    if (!raw || !safeSession()) return 0;
    BVPhysicalSource* source = (__bridge BVPhysicalSource*)raw;
    return !source->stopped.load() && CGDisplayIsActive(source.display)
        && [displayUUID(source.display) isEqualToString:source.uuid] ? 1 : 0;
}

extern "C" void* BVPhysicalPrepare(const char* wanted, uint32_t width, uint32_t height,
                                     uint32_t fps, uint32_t bitrate) {
    if (!wanted || !safeSession() || !width || !height || width % 2 || height % 2
            || std::max(width, height) > 1920 || std::min(width, height) > 1080
            || !fps || fps > 30 || !bitrate || bitrate > 8000000) return nullptr;
    @autoreleasepool {
        NSString* uuid = [NSString stringWithUTF8String:wanted];
        if (!uuid || uuid.length > 128) return nullptr;
        dispatch_semaphore_t ready = dispatch_semaphore_create(0);
        __block SCShareableContent* content = nil;
        [SCShareableContent getShareableContentExcludingDesktopWindows:YES onScreenWindowsOnly:YES
            completionHandler:^(SCShareableContent* value, NSError* error) {
                if (!error) content = value;
                dispatch_semaphore_signal(ready);
            }];
        if (dispatch_semaphore_wait(ready, dispatch_time(DISPATCH_TIME_NOW, 2*NSEC_PER_SEC))) return nullptr;
        SCDisplay* target = nil;
        for (SCDisplay* candidate in content.displays)
            if ([displayUUID(candidate.displayID) caseInsensitiveCompare:uuid] == NSOrderedSame) target = candidate;
        if (!target || !CGDisplayIsActive(target.displayID) || !safeSession()) return nullptr;
        if (target.width < target.height && width > height) std::swap(width, height);
        const double ratio = std::min(1., std::min(double(width)/target.width, double(height)/target.height));
        width = uint32_t(target.width * ratio) & ~1u;
        height = uint32_t(target.height * ratio) & ~1u;
        if (!width || !height) return nullptr;
        BVPhysicalSource* source = [[BVPhysicalSource alloc] init];
        source->stopped.store(false);
        source.uuid = displayUUID(target.displayID); source.display = target.displayID;
        source.width = width; source.height = height;
        try { source->codec = std::make_unique<beamer::video::VTCodec>(width, height, fps, bitrate); }
        catch (...) { return nullptr; }
        SCStreamConfiguration* config = [[SCStreamConfiguration alloc] init];
        config.width = width; config.height = height;
        config.minimumFrameInterval = CMTimeMake(1, fps);
        config.queueDepth = 2; config.showsCursor = NO;
        config.pixelFormat = kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange;
        config.colorSpaceName = kCGColorSpaceITUR_709;
        config.colorMatrix = kCGDisplayStreamYCbCrMatrix_ITU_R_709_2;
        config.capturesAudio = NO;
        SCContentFilter* filter = [[SCContentFilter alloc] initWithDisplay:target excludingWindows:@[]];
        source.stream = [[SCStream alloc] initWithFilter:filter configuration:config delegate:source];
        NSError* error = nil;
        source.outputQueue = dispatch_queue_create("Beamer-video-physical", DISPATCH_QUEUE_SERIAL);
        if (![source.stream addStreamOutput:source type:SCStreamOutputTypeScreen
                    sampleHandlerQueue:source.outputQueue
                    error:&error]) return nullptr;
        return (__bridge_retained void*)source;
    }
}

extern "C" int BVPhysicalStart(void* raw, BVFrame callback, void* context) {
    if (!raw || !callback || !safeSession()) return 0;
    BVPhysicalSource* source = (__bridge BVPhysicalSource*)raw;
    if (source->stopped.load()) return 0;
    source->callback = callback; source->context = context;
    dispatch_semaphore_t ready = dispatch_semaphore_create(0);
    __block BOOL success = NO;
    [source.stream startCaptureWithCompletionHandler:^(NSError* error) {
        success = error == nil;
        if (!success) source->stopped.store(true);
        dispatch_semaphore_signal(ready);
    }];
    if (dispatch_semaphore_wait(ready, dispatch_time(DISPATCH_TIME_NOW, 2*NSEC_PER_SEC))) {
        source->stopped.store(true);
        return 0;
    }
    return success && safeSession() ? 1 : 0;
}

extern "C" void BVPhysicalStop(void* raw) {
    if (!raw) return;
    BVPhysicalSource* source = CFBridgingRelease(raw);
    source->stopped.store(true);
    dispatch_semaphore_t ready = dispatch_semaphore_create(0);
    [source.stream stopCaptureWithCompletionHandler:^(NSError*) { dispatch_semaphore_signal(ready); }];
    // The completion retains source until ScreenCaptureKit has released outputs.
    dispatch_semaphore_wait(ready, dispatch_time(DISPATCH_TIME_NOW, 2*NSEC_PER_SEC));
    [source.stream removeStreamOutput:source type:SCStreamOutputTypeScreen error:nil];
    dispatch_sync(source.outputQueue, ^{});
    source.stream = nil;
}
