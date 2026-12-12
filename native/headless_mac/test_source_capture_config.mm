#import "source_capture_config.h"

int main() {
    @autoreleasepool {
        const BHMode mode = {1920, 1080, 1, 60};
        SCStreamConfiguration *configuration = BHMakeSourceCaptureConfiguration(mode);
        if (!configuration || !configuration.showsCursor || configuration.width != 1920
                || configuration.height != 1080 || configuration.queueDepth != 3
                || configuration.pixelFormat != kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
                || CMTimeCompare(configuration.minimumFrameInterval, CMTimeMake(1, 60)) != 0)
            return 1;
        if (@available(macOS 13.0, *)) {
            if (configuration.capturesAudio) return 1;
        }
    }
    return 0;
}
