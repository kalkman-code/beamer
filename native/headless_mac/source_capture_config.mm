#import "source_capture_config.h"
#import <CoreMedia/CoreMedia.h>
#import <CoreVideo/CoreVideo.h>

SCStreamConfiguration *BHMakeSourceCaptureConfiguration(BHMode mode) {
    SCStreamConfiguration *configuration = [[SCStreamConfiguration alloc] init];
    configuration.width = mode.width;
    configuration.height = mode.height;
    configuration.pixelFormat = kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange;
    configuration.minimumFrameInterval = CMTimeMake(1, static_cast<int32_t>(mode.refreshRate));
    configuration.queueDepth = 3;
    if (@available(macOS 13.0, *)) configuration.capturesAudio = NO;
    configuration.showsCursor = YES;
    return configuration;
}
