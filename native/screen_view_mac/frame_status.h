#pragma once

#import <CoreMedia/CoreMedia.h>
#import <ScreenCaptureKit/ScreenCaptureKit.h>

namespace beamer::screen_view {

enum class FrameDisposition {
    frame,
    idle,
    terminal,
    invalid,
};

inline bool readFrameStatus(CMSampleBufferRef sampleBuffer, NSInteger *status)
    API_AVAILABLE(macos(12.3)) {
    if (!sampleBuffer || !status || !CMSampleBufferIsValid(sampleBuffer)) return false;
    CFArrayRef attachments = CMSampleBufferGetSampleAttachmentsArray(sampleBuffer, false);
    if (!attachments || CFArrayGetCount(attachments) < 1) return false;
    CFTypeRef first = CFArrayGetValueAtIndex(attachments, 0);
    if (!first || CFGetTypeID(first) != CFDictionaryGetTypeID()) return false;
    CFTypeRef value = CFDictionaryGetValue(static_cast<CFDictionaryRef>(first),
                                           (__bridge CFStringRef)SCStreamFrameInfoStatus);
    if (!value || CFGetTypeID(value) != CFNumberGetTypeID()) return false;
    NSInteger raw = 0;
    if (!CFNumberGetValue(static_cast<CFNumberRef>(value), kCFNumberNSIntegerType, &raw)) return false;
    if (raw < SCFrameStatusComplete || raw > SCFrameStatusStopped) return false;
    *status = raw;
    return true;
}

inline FrameDisposition dispositionForFrameStatus(NSInteger rawStatus)
    API_AVAILABLE(macos(12.3)) {
    switch (static_cast<SCFrameStatus>(rawStatus)) {
        case SCFrameStatusComplete:
        case SCFrameStatusStarted:
            return FrameDisposition::frame;
        case SCFrameStatusIdle:
            return FrameDisposition::idle;
        case SCFrameStatusBlank:
        case SCFrameStatusSuspended:
        case SCFrameStatusStopped:
            return FrameDisposition::terminal;
    }
    return FrameDisposition::invalid;
}

}
