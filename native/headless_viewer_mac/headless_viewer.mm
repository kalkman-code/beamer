#import <AppKit/AppKit.h>
#import <CoreMedia/CoreMedia.h>
#import <CoreVideo/CoreVideo.h>
#import <Metal/Metal.h>
#import <QuartzCore/QuartzCore.h>
#import <VideoToolbox/VideoToolbox.h>
#import <CoreVideo/CVDisplayLink.h>
#import <mach/mach_time.h>

#include "headless_viewer.h"
#include "annexb.hpp"
#include "safe_viewport.hpp"

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

static constexpr size_t kMaximumAccessUnit = 4 * 1024 * 1024;
static constexpr double kTransitionSeconds = 0.16;

using headless_viewer::NALUnit;
using headless_viewer::parseAnnexB;

static id<MTLDevice> makeDevice(void) {
    return MTLCreateSystemDefaultDevice();
}

@interface BHMetalView : NSView
@property(nonatomic, strong) CAMetalLayer *metalLayer;
@end

@implementation BHMetalView
- (instancetype)initWithFrame:(NSRect)frame device:(id<MTLDevice>)device {
    if ((self = [super initWithFrame:frame])) {
        self.wantsLayer = YES;
        _metalLayer = [CAMetalLayer layer];
        _metalLayer.device = device;
        _metalLayer.pixelFormat = MTLPixelFormatBGRA8Unorm;
        _metalLayer.framebufferOnly = YES;
        _metalLayer.presentsWithTransaction = NO;
        _metalLayer.contentsScale = 1.0;
        self.layer = _metalLayer;
    }
    return self;
}
- (BOOL)isFlipped { return YES; }
- (void)layout {
    [super layout];
    _metalLayer.frame = self.bounds;
    _metalLayer.drawableSize = CGSizeMake(self.bounds.size.width * self.window.backingScaleFactor,
                                           self.bounds.size.height * self.window.backingScaleFactor);
}
@end

struct DecodeWait {
    dispatch_semaphore_t semaphore;
    CVPixelBufferRef image;
    OSStatus status;
    std::atomic<unsigned> references;
    std::atomic<bool> callbackReference;
};

static void releaseDecodeWait(DecodeWait *wait) {
    if (wait->references.fetch_sub(1) == 1) {
        if (wait->image) CVPixelBufferRelease(wait->image);
        delete wait;
    }
}

@interface BHViewerHost : NSObject <NSWindowDelegate> {
@public
    std::mutex stateLock;
    CVDisplayLinkRef displayLink;
    CVMetalTextureCacheRef textureCache;
    VTDecompressionSessionRef decoder;
    CMVideoFormatDescriptionRef decoderFormat;
    id<MTLDevice> device;
    id<MTLCommandQueue> commandQueue;
    id<MTLRenderPipelineState> pipeline;
    NSWindow *window;
    BHMetalView *view;
    CGDirectDisplayID outputID;
    uint32_t width, height, scale, outputPixelWidth, outputPixelHeight;
    uint32_t visibleX, visibleY, visibleWidth, visibleHeight, cadence;
    std::string codec;
    std::string edge;
    std::atomic<bool> prepared;
    std::atomic<bool> firstFramePresented;
    std::atomic<bool> opened;
    std::atomic<bool> closing;
    std::atomic<bool> destroyed;
    std::atomic<unsigned> activeSubmissions;
    std::atomic<bool> resourcesReleased;
    std::atomic<uint64_t> transitionStart;
    std::atomic<bool> transitionIn;
    double hostClockFrequency;
}
- (instancetype)initWithOutput:(CGDirectDisplayID)output modeWidth:(uint32_t)modeWidth
                    modeHeight:(uint32_t)modeHeight scale:(uint32_t)modeScale
                outputPixelWidth:(uint32_t)pixelWidth outputPixelHeight:(uint32_t)pixelHeight
                      visibleX:(uint32_t)x visibleY:(uint32_t)y
                  visibleWidth:(uint32_t)visibleW visibleHeight:(uint32_t)visibleH
                       cadence:(uint32_t)fps codec:(NSString *)codecName edge:(NSString *)edgeName;
- (BOOL)prepare;
- (BOOL)submit:(const uint8_t *)bytes length:(size_t)length keyframe:(BOOL)keyframe timestamp:(double)timestamp;
- (BOOL)open;
- (BOOL)transitionComplete;
- (void)closeImmediately:(BOOL)immediate;
- (void)destroy;
- (void)finishSubmission;
- (void)releaseDecoderResources;
- (void)renderDecodedBuffer:(CVPixelBufferRef)pixelBuffer completion:(dispatch_semaphore_t)completion
                     result:(std::shared_ptr<std::atomic<bool>>)result;
@end

static CVReturn displayLinkTick(CVDisplayLinkRef, const CVTimeStamp *now, const CVTimeStamp *,
                                CVOptionFlags, CVOptionFlags *, void *context) {
    BHViewerHost *host = (__bridge BHViewerHost *)context;
    if (host->destroyed.load()) return kCVReturnSuccess;
    uint64_t start = host->transitionStart.load();
    if (!start) return kCVReturnSuccess;
    uint64_t current = now->hostTime;
    double elapsed = current >= start ? (current - start) / host->hostClockFrequency : 0;
    double progress = std::min(1.0, elapsed / kTransitionSeconds);
    double eased = 1.0 - std::pow(1.0 - progress, 4.0);
    double alpha = host->transitionIn.load() ? eased : 1.0 - eased;
    dispatch_async(dispatch_get_main_queue(), ^{
        if (host->destroyed.load() || !host->window) return;
        host->window.alphaValue = alpha;
        if (progress >= 1.0) {
            host->transitionStart.store(0);
            if (!host->transitionIn.load()) [host->window orderOut:nil];
            if (host->displayLink) CVDisplayLinkStop(host->displayLink);
        }
    });
    return kCVReturnSuccess;
}

static void decodedFrame(void *context, void *sourceFrame, OSStatus status, VTDecodeInfoFlags,
                         CVImageBufferRef imageBuffer, CMTime, CMTime) {
    (void)sourceFrame;
    (void)context;
    DecodeWait *wait = static_cast<DecodeWait *>(sourceFrame);
    if (!wait) return;
    wait->status = status;
    if (status == noErr && imageBuffer) wait->image = CVPixelBufferRetain(imageBuffer);
    dispatch_semaphore_signal(wait->semaphore);
    if (wait->callbackReference.exchange(false)) releaseDecodeWait(wait);
}

static bool makeParameterSetFormat(BHViewerHost *host, const std::vector<NALUnit> &nals,
                                   CMVideoFormatDescriptionRef *format) {
    std::vector<const uint8_t *> sets;
    std::vector<size_t> sizes;
    std::vector<int> wanted;
    if (host->codec == "hevc") wanted = {32, 33, 34};
    else wanted = {7, 8};
    for (int type : wanted) {
        auto found = std::find_if(nals.begin(), nals.end(), [host, type](const NALUnit &nal) {
            int actual = host->codec == "hevc" ? ((nal.bytes[0] >> 1) & 0x3f) : (nal.bytes[0] & 0x1f);
            return actual == type;
        });
        if (found == nals.end()) return false;
        sets.push_back(found->bytes);
        sizes.push_back(found->length);
    }
    OSStatus status;
    if (host->codec == "hevc") {
        status = CMVideoFormatDescriptionCreateFromHEVCParameterSets(
            kCFAllocatorDefault, sets.size(), sets.data(), sizes.data(), 4, nullptr, format);
    } else {
        status = CMVideoFormatDescriptionCreateFromH264ParameterSets(
            kCFAllocatorDefault, sets.size(), sets.data(), sizes.data(), 4, format);
    }
    return status == noErr && *format;
}

static bool makeAccessUnit(const std::vector<NALUnit> &nals, std::vector<uint8_t> *output) {
    size_t total = 0;
    for (const auto &nal : nals) {
        if (nal.length > UINT32_MAX || total > kMaximumAccessUnit - nal.length - 4) return false;
        total += nal.length + 4;
    }
    if (!total) return false;
    output->reserve(total);
    for (const auto &nal : nals) {
        uint32_t size = static_cast<uint32_t>(nal.length);
        output->push_back((size >> 24) & 0xff);
        output->push_back((size >> 16) & 0xff);
        output->push_back((size >> 8) & 0xff);
        output->push_back(size & 0xff);
        output->insert(output->end(), nal.bytes, nal.bytes + nal.length);
    }
    return true;
}

static bool containsIDR(BHViewerHost *host, const std::vector<NALUnit> &nals) {
    for (const auto &nal : nals) {
        int type = host->codec == "hevc" ? ((nal.bytes[0] >> 1) & 0x3f) : (nal.bytes[0] & 0x1f);
        if ((host->codec == "hevc" && (type == 19 || type == 20))
                || (host->codec == "h264" && type == 5)) return true;
    }
    return false;
}

static NSString *metalSource(void) {
    return @"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct V { float4 p [[position]]; float2 uv; };\n"
        "vertex V vmain(uint i [[vertex_id]], constant float4& crop [[buffer(0)]]) { const float2 p[3] = {float2(-1,-1),float2(3,-1),float2(-1,3)}; V o; o.p=float4(p[i],0,1); o.uv=crop.xy+float2((p[i].x+1)*0.5,(1-p[i].y)*0.5)*crop.zw; return o; }\n"
        "fragment float4 fmain(V in [[stage_in]], texture2d<float> y [[texture(0)]], texture2d<float> uv [[texture(1)]]) { constexpr sampler s(coord::normalized,address::clamp_to_edge,filter::linear); float Y=y.sample(s,in.uv).r-0.0625; float2 C=uv.sample(s,in.uv).rg-float2(0.5,0.5); float3 rgb=float3(1.164383*Y+1.792741*C.y,1.164383*Y-0.213249*C.x-0.532909*C.y,1.164383*Y+2.112402*C.x); return float4(rgb,1); }\n";
}

@implementation BHViewerHost
- (instancetype)initWithOutput:(CGDirectDisplayID)output modeWidth:(uint32_t)modeWidth
                    modeHeight:(uint32_t)modeHeight scale:(uint32_t)modeScale
                outputPixelWidth:(uint32_t)pixelWidth outputPixelHeight:(uint32_t)pixelHeight
                      visibleX:(uint32_t)x visibleY:(uint32_t)y
                  visibleWidth:(uint32_t)visibleW visibleHeight:(uint32_t)visibleH
                       cadence:(uint32_t)fps codec:(NSString *)codecName edge:(NSString *)edgeName {
    if ((self = [super init])) {
        outputID = output; width = modeWidth; height = modeHeight; scale = modeScale;
        outputPixelWidth = pixelWidth; outputPixelHeight = pixelHeight;
        visibleX = x; visibleY = y; visibleWidth = visibleW; visibleHeight = visibleH; cadence = fps;
        codec = codecName.UTF8String ?: ""; edge = edgeName.UTF8String ?: "";
        prepared = false; firstFramePresented = false; opened = false; closing = false; destroyed = false;
        activeSubmissions = 0; resourcesReleased = false;
        transitionStart = 0; transitionIn = true;
        mach_timebase_info_data_t timebase;
        mach_timebase_info(&timebase);
        hostClockFrequency = 1e9 * static_cast<double>(timebase.denom) / timebase.numer;
        device = makeDevice();
        commandQueue = [device newCommandQueue];
        CVMetalTextureCacheCreate(kCFAllocatorDefault, nullptr, device, nullptr, &textureCache);
        CVDisplayLinkCreateWithCGDisplay(outputID, &displayLink);
        if (displayLink) CVDisplayLinkSetOutputCallback(displayLink, displayLinkTick, (__bridge void *)self);
        NSError *error = nil;
        id<MTLLibrary> library = device ? [device newLibraryWithSource:metalSource() options:nil error:&error] : nil;
        id<MTLFunction> vertex = [library newFunctionWithName:@"vmain"];
        id<MTLFunction> fragment = [library newFunctionWithName:@"fmain"];
        if (vertex && fragment) {
            MTLRenderPipelineDescriptor *descriptor = [MTLRenderPipelineDescriptor new];
            descriptor.vertexFunction = vertex; descriptor.fragmentFunction = fragment;
            descriptor.colorAttachments[0].pixelFormat = MTLPixelFormatBGRA8Unorm;
            pipeline = [device newRenderPipelineStateWithDescriptor:descriptor error:&error];
        }
    }
    return self;
}

- (NSScreen *)targetScreen {
    for (NSScreen *screen in NSScreen.screens) {
        if ([screen.deviceDescription[@"NSScreenNumber"] unsignedIntValue] == outputID) return screen;
    }
    return nil;
}

- (BOOL)prepare {
    if (prepared.load() || !outputID || !device || !commandQueue || !pipeline || !textureCache
            || !displayLink || (codec != "hevc" && codec != "h264")
            || (cadence == 60 && codec != "hevc")) return NO;
    NSScreen *screen = [self targetScreen];
    if (!screen) return NO;
    NSRect frame = screen.frame;
    NSRect backing = [screen convertRectToBacking:frame];
    NSEdgeInsets insets = NSEdgeInsetsMake(0, 0, 0, 0);
    if (@available(macOS 12.0, *)) insets = screen.safeAreaInsets;
    headless_viewer::SafeViewport safeViewport{};
    if (backing.size.width != outputPixelWidth || backing.size.height != outputPixelHeight
            || !headless_viewer::computeSafeViewport(outputPixelWidth, outputPixelHeight,
                screen.backingScaleFactor, insets.left, insets.top, insets.right, insets.bottom,
                visibleWidth, visibleHeight, &safeViewport)
            || visibleWidth == 0 || visibleHeight == 0 || visibleX + visibleWidth > width
            || visibleY + visibleHeight > height) return NO;
    NSRect safeFrame = NSMakeRect(frame.origin.x + insets.left, frame.origin.y + insets.bottom,
                                  frame.size.width - insets.left - insets.right,
                                  frame.size.height - insets.top - insets.bottom);
    NSRect safeBacking = [screen convertRectToBacking:safeFrame];
    if (safeBacking.size.width != visibleWidth || safeBacking.size.height != visibleHeight) return NO;
    window = [[NSWindow alloc] initWithContentRect:safeFrame styleMask:NSWindowStyleMaskBorderless
        backing:NSBackingStoreBuffered defer:NO screen:screen];
    if (!window) return NO;
    window.opaque = NO;
    window.backgroundColor = NSColor.clearColor;
    window.hasShadow = NO;
    window.ignoresMouseEvents = YES;
    window.level = NSStatusWindowLevel + 1;
    window.collectionBehavior = NSWindowCollectionBehaviorCanJoinAllSpaces
        | NSWindowCollectionBehaviorFullScreenAuxiliary | NSWindowCollectionBehaviorStationary
        | NSWindowCollectionBehaviorIgnoresCycle;
    view = [[BHMetalView alloc] initWithFrame:NSMakeRect(0, 0, safeFrame.size.width, safeFrame.size.height) device:device];
    view.metalLayer.contentsScale = screen.backingScaleFactor;
    window.contentView = view;
    window.delegate = self;
    window.alphaValue = 0;
    [window orderFrontRegardless];
    prepared = true;
    return YES;
}

- (BOOL)rebuildDecoderFor:(CMVideoFormatDescriptionRef)format {
    if (decoder) { VTDecompressionSessionInvalidate(decoder); CFRelease(decoder); decoder = nullptr; }
    if (decoderFormat) { CFRelease(decoderFormat); decoderFormat = nullptr; }
    decoderFormat = (CMVideoFormatDescriptionRef)CFRetain(format);
    NSDictionary *specification = @{
        (id)kVTVideoDecoderSpecification_RequireHardwareAcceleratedVideoDecoder: @YES,
    };
    NSDictionary *attributes = @{
        (id)kCVPixelBufferPixelFormatTypeKey: @(kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange),
        (id)kCVPixelBufferIOSurfacePropertiesKey: @{},
        (id)kCVPixelBufferMetalCompatibilityKey: @YES,
    };
    VTDecompressionOutputCallbackRecord callback = {decodedFrame, nullptr};
    return VTDecompressionSessionCreate(kCFAllocatorDefault, decoderFormat,
        (__bridge CFDictionaryRef)specification, (__bridge CFDictionaryRef)attributes,
        &callback, &decoder) == noErr && decoder;
}

- (BOOL)submit:(const uint8_t *)bytes length:(size_t)length keyframe:(BOOL)keyframe timestamp:(double)timestamp {
    (void)timestamp;
    activeSubmissions.fetch_add(1);
    struct SubmissionGuard {
        BHViewerHost *host;
        ~SubmissionGuard() { [host finishSubmission]; }
    } submission{self};
    if (!prepared.load() || destroyed.load() || !bytes || !length || length > kMaximumAccessUnit) return NO;
    std::lock_guard<std::mutex> guard(stateLock);
    @autoreleasepool {
        auto nals = parseAnnexB(bytes, length);
        if (nals.empty() || (keyframe && !containsIDR(self, nals))) return NO;
        CMVideoFormatDescriptionRef format = nullptr;
        bool hasSets = makeParameterSetFormat(self, nals, &format);
        if (hasSets) {
            BOOL sameFormat = decoderFormat && CMFormatDescriptionEqual(format, decoderFormat);
            if (!sameFormat) {
                BOOL rebuilt = [self rebuildDecoderFor:format];
                CFRelease(format);
                if (!rebuilt) return NO;
            } else {
                CFRelease(format);
            }
        } else if (!decoder || keyframe) {
            return NO;
        }
        std::vector<uint8_t> sampleBytes;
        if (!makeAccessUnit(nals, &sampleBytes)) return NO;
        CMBlockBufferRef block = nullptr;
        if (CMBlockBufferCreateWithMemoryBlock(kCFAllocatorDefault, nullptr, sampleBytes.size(),
                kCFAllocatorDefault, nullptr, 0, sampleBytes.size(), kCMBlockBufferAssureMemoryNowFlag, &block) != noErr)
            return NO;
        if (CMBlockBufferReplaceDataBytes(sampleBytes.data(), block, 0, sampleBytes.size()) != noErr) {
            CFRelease(block); return NO;
        }
        size_t sampleSize = sampleBytes.size();
        CMSampleTimingInfo timing = {CMTimeMake(1, cadence), CMTimeMakeWithSeconds(CACurrentMediaTime(), 1e9), kCMTimeInvalid};
        CMSampleBufferRef sample = nullptr;
        OSStatus sampleStatus = CMSampleBufferCreateReady(kCFAllocatorDefault, block, decoderFormat,
            1, 1, &timing, 1, &sampleSize, &sample);
        CFRelease(block);
        if (sampleStatus != noErr || !sample) return NO;
        auto *wait = new DecodeWait{dispatch_semaphore_create(0), nullptr, noErr, 2, true};
        OSStatus decodeStatus = VTDecompressionSessionDecodeFrame(decoder, sample,
            kVTDecodeFrame_EnableAsynchronousDecompression, wait, nullptr);
        CFRelease(sample);
        if (decodeStatus != noErr && wait->callbackReference.exchange(false)) releaseDecodeWait(wait);
        if (decodeStatus != noErr || dispatch_semaphore_wait(wait->semaphore,
                dispatch_time(DISPATCH_TIME_NOW, 500 * NSEC_PER_MSEC)) != 0 || wait->status != noErr || !wait->image) {
            releaseDecodeWait(wait);
            return NO;
        }
        CFTypeRef usingHardware = nullptr;
        OSStatus hardwareStatus = VTSessionCopyProperty(decoder,
            kVTDecompressionPropertyKey_UsingHardwareAcceleratedVideoDecoder, nullptr, &usingHardware);
        BOOL hardware = hardwareStatus == noErr && usingHardware
            && CFGetTypeID(usingHardware) == CFBooleanGetTypeID() && CFBooleanGetValue((CFBooleanRef)usingHardware);
        if (usingHardware) CFRelease(usingHardware);
        if (!hardware) { releaseDecodeWait(wait); return NO; }
        auto rendered = std::make_shared<std::atomic<bool>>(false);
        dispatch_semaphore_t fence = dispatch_semaphore_create(0);
        if (NSThread.isMainThread) {
            [self renderDecodedBuffer:wait->image completion:fence result:rendered];
        } else {
            dispatch_sync(dispatch_get_main_queue(), ^{
                [self renderDecodedBuffer:wait->image completion:fence result:rendered];
            });
        }
        bool completed = dispatch_semaphore_wait(fence,
            dispatch_time(DISPATCH_TIME_NOW, 500 * NSEC_PER_MSEC)) == 0 && rendered->load();
        releaseDecodeWait(wait);
        if (completed && keyframe) firstFramePresented = true;
        return completed && (!keyframe || firstFramePresented.load());
    }
}

- (void)renderDecodedBuffer:(CVPixelBufferRef)pixelBuffer completion:(dispatch_semaphore_t)completion
                     result:(std::shared_ptr<std::atomic<bool>>)result {
    if (!pixelBuffer || destroyed.load() || !view || !view.metalLayer) {
        dispatch_semaphore_signal(completion); return;
    }
    id<CAMetalDrawable> drawable = [view.metalLayer nextDrawable];
    if (!drawable) { dispatch_semaphore_signal(completion); return; }
    CVMetalTextureRef yTexture = nullptr, uvTexture = nullptr;
    size_t w = CVPixelBufferGetWidthOfPlane(pixelBuffer, 0);
    size_t h = CVPixelBufferGetHeightOfPlane(pixelBuffer, 0);
    CVReturn yResult = CVMetalTextureCacheCreateTextureFromImage(kCFAllocatorDefault, textureCache,
        pixelBuffer, nullptr, MTLPixelFormatR8Unorm, w, h, 0, &yTexture);
    CVReturn uvResult = CVMetalTextureCacheCreateTextureFromImage(kCFAllocatorDefault, textureCache,
        pixelBuffer, nullptr, MTLPixelFormatRG8Unorm, CVPixelBufferGetWidthOfPlane(pixelBuffer, 1),
        CVPixelBufferGetHeightOfPlane(pixelBuffer, 1), 1, &uvTexture);
    id<MTLTexture> y = yTexture ? CVMetalTextureGetTexture(yTexture) : nil;
    id<MTLTexture> uv = uvTexture ? CVMetalTextureGetTexture(uvTexture) : nil;
    id<MTLCommandBuffer> command = [commandQueue commandBuffer];
    MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor renderPassDescriptor];
    pass.colorAttachments[0].texture = drawable.texture;
    pass.colorAttachments[0].loadAction = MTLLoadActionClear;
    pass.colorAttachments[0].storeAction = MTLStoreActionStore;
    pass.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 1);
    id<MTLRenderCommandEncoder> encoder = command ? [command renderCommandEncoderWithDescriptor:pass] : nil;
    BOOL valid = yResult == kCVReturnSuccess && uvResult == kCVReturnSuccess && y && uv && encoder;
    if (valid) {
        [encoder setRenderPipelineState:pipeline];
        [encoder setFragmentTexture:y atIndex:0];
        [encoder setFragmentTexture:uv atIndex:1];
        float crop[4] = {(float)visibleX / width, (float)visibleY / height,
                         (float)visibleWidth / width, (float)visibleHeight / height};
        [encoder setVertexBytes:&crop length:sizeof(crop) atIndex:0];
        [encoder drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
        [encoder endEncoding];
        [command presentDrawable:drawable];
        [command addCompletedHandler:^(id<MTLCommandBuffer> completed) {
            result->store(completed.status == MTLCommandBufferStatusCompleted);
            if (yTexture) CFRelease(yTexture);
            if (uvTexture) CFRelease(uvTexture);
            dispatch_semaphore_signal(completion);
        }];
        [command commit];
    } else {
        if (encoder) [encoder endEncoding];
        if (yTexture) CFRelease(yTexture);
        if (uvTexture) CFRelease(uvTexture);
        dispatch_semaphore_signal(completion);
    }
}

- (BOOL)open {
    if (!prepared.load() || !firstFramePresented.load() || opened.exchange(true) || closing.load()) return NO;
    if (![NSThread isMainThread]) return NO;
    [window orderFrontRegardless];
    transitionIn = true;
    transitionStart = CVGetCurrentHostTime();
    CVDisplayLinkStart(displayLink);
    return YES;
}

- (BOOL)transitionComplete {
    return transitionStart.load() == 0;
}

- (void)closeImmediately:(BOOL)immediate {
    if (destroyed.load()) return;
    closing = true;
    opened = false;
    firstFramePresented = false;
    auto finish = ^{
        if (displayLink) CVDisplayLinkStop(displayLink);
        transitionStart = 0;
        if (window) {
            if (immediate || !prepared.load()) [window orderOut:nil];
            else {
                transitionIn = false;
                transitionStart = CVGetCurrentHostTime();
                window.alphaValue = 1;
                CVDisplayLinkStart(displayLink);
            }
        }
    };
    if (NSThread.isMainThread) finish();
    else dispatch_sync(dispatch_get_main_queue(), finish);
}

- (void)destroy {
    if (destroyed.exchange(true)) return;
    if (displayLink) { CVDisplayLinkStop(displayLink); CVDisplayLinkRelease(displayLink); displayLink = nullptr; }
    auto dispose = ^{
        if (window) { window.delegate = nil; [window orderOut:nil]; [window close]; window = nil; view = nil; }
    };
    if (NSThread.isMainThread) dispose();
    else dispatch_sync(dispatch_get_main_queue(), dispose);
    if (activeSubmissions.load() == 0) [self releaseDecoderResources];
}

- (void)finishSubmission {
    if (activeSubmissions.fetch_sub(1) == 1 && destroyed.load()) [self releaseDecoderResources];
}

- (void)releaseDecoderResources {
    if (resourcesReleased.exchange(true)) return;
    if (decoder) { VTDecompressionSessionInvalidate(decoder); CFRelease(decoder); decoder = nullptr; }
    if (decoderFormat) { CFRelease(decoderFormat); decoderFormat = nullptr; }
    if (textureCache) { CFRelease(textureCache); textureCache = nullptr; }
}

- (void)windowWillClose:(NSNotification *)notification {
    (void)notification;
    closing = true;
    opened = false;
    firstFramePresented = false;
}
@end

static BOOL valid(uint32_t width, uint32_t height, uint32_t scale, uint32_t x, uint32_t y,
                  uint32_t visibleWidth, uint32_t visibleHeight, uint32_t cadence,
                  const char *codec, const char *edge) {
    if (!width || !height || width > 8192 || height > 8192 || (uint64_t)width * height > 40000000ULL
            || (scale != 1 && scale != 2) || width % scale || height % scale
            || !visibleWidth || !visibleHeight || visibleWidth % scale || visibleHeight % scale
            || x > width || y > height || visibleWidth > width - x || visibleHeight > height - y
            || (cadence != 30 && cadence != 60) || !codec || !edge) return NO;
    if (!((strcmp(codec, "hevc") == 0 && (cadence == 30 || cadence == 60))
            || (strcmp(codec, "h264") == 0 && cadence == 30))) return NO;
    return strcmp(edge, "left") == 0 || strcmp(edge, "right") == 0
        || strcmp(edge, "top") == 0 || strcmp(edge, "bottom") == 0;
}

static void onMainSync(dispatch_block_t block) {
    if (NSThread.isMainThread) block();
    else dispatch_sync(dispatch_get_main_queue(), block);
}

extern "C" void *BHViewerCreate(const char *outputID, uint32_t width, uint32_t height, uint32_t scale,
                                uint32_t outputPixelWidth, uint32_t outputPixelHeight,
                                uint32_t visibleX, uint32_t visibleY, uint32_t visibleWidth,
                                uint32_t visibleHeight, uint32_t cadence, const char *codec,
                                const char *departureEdge) {
    if (!outputID || !outputPixelWidth || !outputPixelHeight
            || outputPixelWidth > 16384 || outputPixelHeight > 16384
            || (uint64_t)outputPixelWidth * outputPixelHeight > 100000000ULL
            || !valid(width, height, scale, visibleX, visibleY, visibleWidth, visibleHeight,
                            cadence, codec, departureEdge)) return nullptr;
    char *end = nullptr;
    unsigned long output = strtoul(outputID, &end, 10);
    if (!output || !end || *end != '\0' || output > std::numeric_limits<CGDirectDisplayID>::max()) return nullptr;
    __block BHViewerHost *host = nil;
    onMainSync(^{
        host = [[BHViewerHost alloc] initWithOutput:(CGDirectDisplayID)output modeWidth:width modeHeight:height
            scale:scale outputPixelWidth:outputPixelWidth outputPixelHeight:outputPixelHeight
            visibleX:visibleX visibleY:visibleY visibleWidth:visibleWidth visibleHeight:visibleHeight
            cadence:cadence codec:[NSString stringWithUTF8String:codec]
            edge:[NSString stringWithUTF8String:departureEdge]];
    });
    if (!host) return nullptr;
    return (__bridge_retained void *)host;
}

extern "C" bool BHViewerPrepare(void *viewer) {
    if (!viewer) return false;
    __block BOOL result = NO;
    BHViewerHost *host = (__bridge BHViewerHost *)viewer;
    onMainSync(^{ result = [host prepare]; });
    return result;
}

extern "C" bool BHViewerSubmitAccessUnit(void *viewer, const void *bytes, size_t length,
                                         bool keyframe, double timestamp) {
    if (!viewer || !bytes || length > kMaximumAccessUnit || !isfinite(timestamp)) return false;
    BHViewerHost *host = (__bridge BHViewerHost *)viewer;
    return [host submit:static_cast<const uint8_t *>(bytes) length:length keyframe:keyframe timestamp:timestamp];
}

extern "C" bool BHViewerOpen(void *viewer) {
    if (!viewer) return false;
    __block BOOL result = NO;
    BHViewerHost *host = (__bridge BHViewerHost *)viewer;
    onMainSync(^{ result = [host open]; });
    return result;
}

extern "C" bool BHViewerTransitionComplete(void *viewer) {
    if (!viewer) return true;
    BHViewerHost *host = (__bridge BHViewerHost *)viewer;
    return [host transitionComplete];
}

extern "C" void BHViewerClose(void *viewer, bool immediate) {
    if (!viewer) return;
    BHViewerHost *host = (__bridge BHViewerHost *)viewer;
    [host closeImmediately:immediate];
}

extern "C" void BHViewerDestroy(void *viewer) {
    if (!viewer) return;
    BHViewerHost *host = (__bridge_transfer BHViewerHost *)viewer;
    [host destroy];
}
