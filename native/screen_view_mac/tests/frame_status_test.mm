#import <CoreMedia/CoreMedia.h>
#import <CoreVideo/CoreVideo.h>
#import <Foundation/Foundation.h>
#import <ScreenCaptureKit/ScreenCaptureKit.h>

#include "../frame_status.h"

#include <utility>

namespace {
CMSampleBufferRef makeSampleBuffer() {
    CVPixelBufferRef image = nullptr;
    if (CVPixelBufferCreate(kCFAllocatorDefault, 2, 2, kCVPixelFormatType_32BGRA, nullptr, &image)
            != kCVReturnSuccess) return nullptr;
    CMVideoFormatDescriptionRef format = nullptr;
    OSStatus result = CMVideoFormatDescriptionCreateForImageBuffer(
        kCFAllocatorDefault, image, &format);
    if (result) {
        CVPixelBufferRelease(image);
        return nullptr;
    }
    CMSampleTimingInfo timing{kCMTimeInvalid, kCMTimeZero, kCMTimeInvalid};
    CMSampleBufferRef sample = nullptr;
    result = CMSampleBufferCreateReadyWithImageBuffer(
        kCFAllocatorDefault, image, format, &timing, &sample);
    CFRelease(format);
    CVPixelBufferRelease(image);
    return result == noErr ? sample : nullptr;
}

bool setSampleStatus(CMSampleBufferRef sample, NSInteger status) {
    CFArrayRef attachments = CMSampleBufferGetSampleAttachmentsArray(sample, true);
    if (!attachments || CFArrayGetCount(attachments) != 1) return false;
    auto dictionary = static_cast<CFMutableDictionaryRef>(
        const_cast<void *>(CFArrayGetValueAtIndex(attachments, 0)));
    CFNumberRef value = CFNumberCreate(kCFAllocatorDefault, kCFNumberNSIntegerType, &status);
    if (!value) return false;
    CFDictionarySetValue(dictionary, (__bridge CFStringRef)SCStreamFrameInfoStatus, value);
    CFRelease(value);
    return true;
}

bool hasDisposition(CMSampleBufferRef sample, NSInteger expected,
                    beamer::screen_view::FrameDisposition disposition) {
    NSInteger actual = -1;
    return beamer::screen_view::readFrameStatus(sample, &actual)
        && actual == expected
        && beamer::screen_view::dispositionForFrameStatus(actual) == disposition;
}

bool sampleLevelStatusesAreReadFromFirstDictionary() {
    CMSampleBufferRef sample = makeSampleBuffer();
    if (!sample) return false;
    const bool noMetadataRejected = !hasDisposition(
        sample, SCFrameStatusComplete, beamer::screen_view::FrameDisposition::frame);
    const bool set = setSampleStatus(sample, SCFrameStatusComplete);
    bool statusesRead = hasDisposition(
        sample, SCFrameStatusComplete, beamer::screen_view::FrameDisposition::frame);
    const std::pair<NSInteger, beamer::screen_view::FrameDisposition> cases[] = {
        {SCFrameStatusStarted, beamer::screen_view::FrameDisposition::frame},
        {SCFrameStatusIdle, beamer::screen_view::FrameDisposition::idle},
        {SCFrameStatusBlank, beamer::screen_view::FrameDisposition::terminal},
        {SCFrameStatusSuspended, beamer::screen_view::FrameDisposition::terminal},
        {SCFrameStatusStopped, beamer::screen_view::FrameDisposition::terminal},
    };
    for (const auto& [raw, disposition] : cases) {
        statusesRead = setSampleStatus(sample, raw)
            && hasDisposition(sample, raw, disposition) && statusesRead;
    }
    CFRelease(sample);
    return noMetadataRejected && set && statusesRead;
}

bool bufferLevelStatusIsNotAccepted() {
    CMSampleBufferRef sample = makeSampleBuffer();
    if (!sample) return false;
    NSInteger status = SCFrameStatusComplete;
    CFNumberRef value = CFNumberCreate(kCFAllocatorDefault, kCFNumberNSIntegerType, &status);
    if (!value) {
        CFRelease(sample);
        return false;
    }
    CMSetAttachment(sample, (__bridge CFStringRef)SCStreamFrameInfoStatus, value,
                    kCMAttachmentMode_ShouldNotPropagate);
    CFRelease(value);
    NSInteger actual = -1;
    const bool rejected = !beamer::screen_view::readFrameStatus(sample, &actual);
    CFRelease(sample);
    return rejected;
}

bool statusDispositionMatchesContract() {
    const auto frame = beamer::screen_view::FrameDisposition::frame;
    const auto idle = beamer::screen_view::FrameDisposition::idle;
    const auto terminal = beamer::screen_view::FrameDisposition::terminal;
    return beamer::screen_view::dispositionForFrameStatus(SCFrameStatusComplete) == frame
        && beamer::screen_view::dispositionForFrameStatus(SCFrameStatusStarted) == frame
        && beamer::screen_view::dispositionForFrameStatus(SCFrameStatusIdle) == idle
        && beamer::screen_view::dispositionForFrameStatus(SCFrameStatusBlank) == terminal
        && beamer::screen_view::dispositionForFrameStatus(SCFrameStatusSuspended) == terminal
        && beamer::screen_view::dispositionForFrameStatus(SCFrameStatusStopped) == terminal;
}
}

int main() {
    if (@available(macOS 12.3, *)) {
        if (!sampleLevelStatusesAreReadFromFirstDictionary()
                || !bufferLevelStatusIsNotAccepted()
                || !statusDispositionMatchesContract()) return 1;
        return 0;
    }
    return 77;
}
