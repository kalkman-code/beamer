#pragma once

#import <AppKit/AppKit.h>
#import <ScreenCaptureKit/ScreenCaptureKit.h>

#include "../video_codec/vt_codec.h"
#include "callback_fence.h"

#include <atomic>
#include <cstdint>
#include <mutex>
#include <memory>

using BHScreenViewFrameCallback = void (*)(void *, const uint8_t *, size_t, int, uint64_t, int);
using BHScreenViewUnsafeCallback = void (*)(void *, int32_t);
using BHScreenViewRawFrameCallback = void (*)(void *, CVPixelBufferRef, uint32_t, uint32_t, uint64_t);

API_AVAILABLE(macos(12.3))
@interface BHScreenViewCapture : NSObject <SCStreamOutput, SCStreamDelegate> {
    std::unique_ptr<beamer::video::VTCodec> _codec;
    std::mutex _lifecycle;
    beamer::screen_view::CallbackFence _callbackFence;
    std::atomic<bool> _keyframeRequested;
    std::atomic<uint64_t> _frameNumber;
}
@property(nonatomic, strong) SCStream *stream;
@property(nonatomic, strong) dispatch_queue_t outputQueue;
@property(nonatomic) uint32_t displayID;
@property(nonatomic) uint32_t maxWidth;
@property(nonatomic) uint32_t maxHeight;
@property(nonatomic) uint32_t fps;
@property(nonatomic) uint32_t bitrate;
@property(nonatomic) uint32_t width;
@property(nonatomic) uint32_t height;
@property(nonatomic) BHScreenViewFrameCallback frameCallback;
@property(nonatomic) BHScreenViewUnsafeCallback unsafeCallback;
@property(nonatomic) BHScreenViewRawFrameCallback rawFrameCallback;
@property(nonatomic) void *callbackContext;
- (instancetype)initWithDisplay:(uint32_t)displayID maxWidth:(uint32_t)maxWidth
                       maxHeight:(uint32_t)maxHeight fps:(uint32_t)fps bitrate:(uint32_t)bitrate
                  frameCallback:(BHScreenViewFrameCallback)frameCallback
                 unsafeCallback:(BHScreenViewUnsafeCallback)unsafeCallback
                rawFrameCallback:(BHScreenViewRawFrameCallback)rawFrameCallback context:(void *)context;
- (BOOL)startCapture;
- (int32_t)currentSafetyFailure;
- (BOOL)observeSafety;
- (void)stopCaptureLocked;
- (void)stopCapture;
- (BOOL)emitFrame:(const uint8_t *)bytes length:(size_t)length keyframe:(int)keyframe
    capturedAt:(uint64_t)capturedAt safeObservation:(int)safeObservation;
- (int)requestKeyframe;
@end
