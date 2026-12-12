#import <AppKit/AppKit.h>
#import <VideoToolbox/VideoToolbox.h>
#include <atomic>

static void emit(NSString *event, NSDictionary *details) {
    NSMutableDictionary *record = [details mutableCopy];
    record[@"event"] = event;
    NSData *data = [NSJSONSerialization dataWithJSONObject:record options:NSJSONWritingSortedKeys error:nil];
    fwrite(data.bytes, 1, data.length, stdout); fputc('\n', stdout); fflush(stdout);
}
struct Encoded {
    std::atomic<int> status{0}, width{0}, height{0};
    std::atomic<size_t> bytes{0};
    std::atomic<bool> delivered{false};
};
static void output(void *context, void *source, OSStatus status, VTEncodeInfoFlags flags, CMSampleBufferRef sample) {
    (void)source; (void)flags;
    Encoded *result = static_cast<Encoded *>(context);
    result->status = status;
    if (sample && CMSampleBufferDataIsReady(sample)) {
        CMVideoDimensions size = CMVideoFormatDescriptionGetDimensions(CMSampleBufferGetFormatDescription(sample));
        result->width = size.width; result->height = size.height;
        result->bytes = CMSampleBufferGetTotalSampleSize(sample);
        result->delivered = true;
    }
}
static void encoder(int width, int height, CMVideoCodecType codec) {
    VTCompressionSessionRef session = nullptr;
    Encoded result;
    NSMutableDictionary *spec = [@{(id)kVTVideoEncoderSpecification_RequireHardwareAcceleratedVideoEncoder: @YES} mutableCopy];
    if (codec == kCMVideoCodecType_H264) spec[(id)kVTVideoEncoderSpecification_EnableLowLatencyRateControl] = @YES;
    NSDictionary *attrs = @{(id)kCVPixelBufferPixelFormatTypeKey: @(kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange),
        (id)kCVPixelBufferIOSurfacePropertiesKey: @{}};
    OSStatus created = VTCompressionSessionCreate(kCFAllocatorDefault, width, height, codec,
        (__bridge CFDictionaryRef)spec, (__bridge CFDictionaryRef)attrs, nullptr, output, &result, &session);
    NSMutableDictionary *record = [@{@"codec": codec == kCMVideoCodecType_H264 ? @"h264" : @"hevc",
        @"width": @(width), @"height": @(height), @"create_status": @(created),
        @"hardware_required": @YES, @"h264_low_latency_requested": @(codec == kCMVideoCodecType_H264)} mutableCopy];
    if (created || !session) { emit(@"encoder", record); return; }
    record[@"real_time_status"] = @(VTSessionSetProperty(session, kVTCompressionPropertyKey_RealTime, kCFBooleanTrue));
    record[@"no_reordering_status"] = @(VTSessionSetProperty(session, kVTCompressionPropertyKey_AllowFrameReordering, kCFBooleanFalse));
    int fps = 60;
    CFNumberRef rate = CFNumberCreate(nullptr, kCFNumberIntType, &fps);
    record[@"expected_60fps_status"] = @(VTSessionSetProperty(session, kVTCompressionPropertyKey_ExpectedFrameRate, rate));
    CFRelease(rate);
    record[@"profile_status"] = @(VTSessionSetProperty(session, kVTCompressionPropertyKey_ProfileLevel,
        codec == kCMVideoCodecType_H264 ? kVTProfileLevel_H264_High_AutoLevel : kVTProfileLevel_HEVC_Main_AutoLevel));
    record[@"prepare_status"] = @(VTCompressionSessionPrepareToEncodeFrames(session));
    CFTypeRef hardware = nullptr;
    record[@"hardware_query_status"] = @(VTSessionCopyProperty(session,
        kVTCompressionPropertyKey_UsingHardwareAcceleratedVideoEncoder, nullptr, &hardware));
    record[@"using_hardware"] = hardware && CFGetTypeID(hardware) == CFBooleanGetTypeID()
        ? @(CFBooleanGetValue((CFBooleanRef)hardware)) : (id)NSNull.null;
    if (hardware) CFRelease(hardware);
    CVPixelBufferRef buffer = nullptr;
    CVReturn allocated = CVPixelBufferCreate(nullptr, width, height, kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
        (__bridge CFDictionaryRef)attrs, &buffer);
    record[@"surface_status"] = @(allocated);
    if (!allocated && buffer) {
        CVPixelBufferLockBaseAddress(buffer, 0);
        memset(CVPixelBufferGetBaseAddressOfPlane(buffer, 0), 16,
            CVPixelBufferGetBytesPerRowOfPlane(buffer, 0) * CVPixelBufferGetHeightOfPlane(buffer, 0));
        memset(CVPixelBufferGetBaseAddressOfPlane(buffer, 1), 128,
            CVPixelBufferGetBytesPerRowOfPlane(buffer, 1) * CVPixelBufferGetHeightOfPlane(buffer, 1));
        CVPixelBufferUnlockBaseAddress(buffer, 0);
        record[@"encode_submit_status"] = @(VTCompressionSessionEncodeFrame(session, buffer,
            CMTimeMake(0, 60), CMTimeMake(1, 60), nullptr, nullptr, nullptr));
        record[@"complete_status"] = @(VTCompressionSessionCompleteFrames(session, kCMTimeInvalid));
        CVPixelBufferRelease(buffer);
    }
    VTCompressionSessionInvalidate(session);
    CFRelease(session);
    record[@"callback_status"] = @(result.status.load());
    record[@"sample_delivered"] = @(result.delivered.load());
    record[@"encoded_width"] = @(result.width.load()); record[@"encoded_height"] = @(result.height.load());
    record[@"encoded_bytes"] = @(result.bytes.load());
    emit(@"encoder", record);
}
int main(void) {
    @autoreleasepool {
        for (NSScreen *screen in NSScreen.screens) {
            CGDirectDisplayID displayID = [screen.deviceDescription[@"NSScreenNumber"] unsignedIntValue];
            NSRect frame = screen.frame;
            NSEdgeInsets safe = screen.safeAreaInsets;
            NSRect viewport = NSMakeRect(frame.origin.x + safe.left, frame.origin.y + safe.bottom,
                frame.size.width - safe.left - safe.right, frame.size.height - safe.top - safe.bottom);
            NSRect backing = [screen convertRectToBacking:frame];
            NSRect safeBacking = [screen convertRectToBacking:viewport];
            emit(@"viewport", @{@"display_id": @(displayID), @"logical_width": @(frame.size.width),
                @"logical_height": @(frame.size.height), @"backing_width": @(backing.size.width),
                @"backing_height": @(backing.size.height), @"backing_scale": @(screen.backingScaleFactor),
                @"safe_top_points": @(safe.top), @"safe_left_points": @(safe.left),
                @"safe_right_points": @(safe.right), @"safe_bottom_points": @(safe.bottom),
                @"viewport_pixels_width": @(safeBacking.size.width), @"viewport_pixels_height": @(safeBacking.size.height),
                @"active": @(CGDisplayIsActive(displayID)), @"asleep": @(CGDisplayIsAsleep(displayID))});
        }
        encoder(1920, 1080, kCMVideoCodecType_H264);
        encoder(1920, 1080, kCMVideoCodecType_HEVC);
        encoder(3456, 2160, kCMVideoCodecType_H264);
        encoder(3456, 2160, kCMVideoCodecType_HEVC);
        encoder(3456, 2170, kCMVideoCodecType_H264);
        encoder(3456, 2170, kCMVideoCodecType_HEVC);
    }
    return 0;
}
