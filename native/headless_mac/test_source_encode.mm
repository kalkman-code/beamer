#import "headless_source.h"
#import "source_encode_test_support.h"
#import <Foundation/Foundation.h>
#include <cstring>

static NSData *makeRecording(void) {
    const uint32_t width = 64, height = 64, count = 4;
    NSMutableData *recording = [NSMutableData data];
    const uint32_t header[] = {0x324e5642, width, height, count};
    [recording appendBytes:header length:sizeof(header)];
    for (uint32_t frame = 0; frame < count; frame++) {
        const uint64_t capturedNS = 8000000000ULL + frame * 16666667ULL;
        const uint32_t byteCount = width * height * 3 / 2;
        [recording appendBytes:&capturedNS length:sizeof(capturedNS)];
        [recording appendBytes:&byteCount length:sizeof(byteCount)];
        NSMutableData *pixels = [NSMutableData dataWithLength:byteCount];
        uint8_t *bytes = static_cast<uint8_t *>(pixels.mutableBytes);
        for (uint32_t y = 0; y < height; y++)
            for (uint32_t x = 0; x < width; x++)
                bytes[y * width + x] = static_cast<uint8_t>(32 + frame * 48 + (x + y) % 17);
        memset(bytes + width * height, static_cast<int>(96 + frame * 16), width * height / 2);
        [recording appendData:pixels];
    }
    return recording;
}

static BOOL writeData(NSData *data, NSString *path) {
    return [data writeToFile:path options:NSDataWritingAtomic error:nil];
}

int main(void) {
    @autoreleasepool {
        char invalidReceipt[4096] = {};
        if (BHHeadlessSourceEncodeSynthetic(63, 64, 0, invalidReceipt, sizeof(invalidReceipt)) != 10
                || BHHeadlessSourceEncodeSynthetic(64, 63, 0, invalidReceipt, sizeof(invalidReceipt)) != 10
                || BHHeadlessSourceEncodeSynthetic(8193, 64, 0, invalidReceipt, sizeof(invalidReceipt)) != 10
                || BHHeadlessSourceEncodeSynthetic(64, 8193, 0, invalidReceipt, sizeof(invalidReceipt)) != 10
                || BHHeadlessSourceEncodeSynthetic(64, 64, 2, invalidReceipt, sizeof(invalidReceipt)) != 10)
            return 1;
        NSString *fixtureDirectory = [NSString stringWithFormat:@"%@/fixtures",
            NSProcessInfo.processInfo.environment[@"BEAMER_HEADLESS_FIXTURE_DIR"] ?: @"/tmp"];
        if (![NSFileManager.defaultManager createDirectoryAtPath:fixtureDirectory
                withIntermediateDirectories:YES attributes:nil error:nil]) return 1;
        NSString *fixturePath = [fixtureDirectory stringByAppendingPathComponent:@"synthetic-nv12-recording.bhnv12"];
        NSData *fixture = makeRecording();
        if (!writeData(fixture, fixturePath)) return 1;
        NSMutableData *truncated = [fixture mutableCopy];
        [truncated setLength:truncated.length - 1];
        NSString *truncatedPath = [fixtureDirectory stringByAppendingPathComponent:@"truncated-nv12-recording.bhnv12"];
        if (!writeData(truncated, truncatedPath)) return 1;
        NSMutableData *badChronology = [fixture mutableCopy];
        const uint64_t repeatedNS = 8000000000ULL;
        const NSUInteger secondTimestampOffset = sizeof(uint32_t) * 4 + sizeof(uint64_t)
            + sizeof(uint32_t) + 64 * 64 * 3 / 2;
        memcpy(static_cast<uint8_t *>(badChronology.mutableBytes) + secondTimestampOffset,
            &repeatedNS, sizeof(repeatedNS));
        NSString *badChronologyPath = [fixtureDirectory stringByAppendingPathComponent:@"bad-chronology-nv12-recording.bhnv12"];
        if (!writeData(badChronology, badChronologyPath)) return 1;

        for (uint32_t codec = 0; codec <= 1; codec++) {
            char syntheticReceipt[4096] = {};
            if (BHHeadlessSourceEncodeSynthetic(64, 64, codec, syntheticReceipt,
                    sizeof(syntheticReceipt)) != 0) return 1;
            NSDictionary *synthetic = [NSJSONSerialization JSONObjectWithData:
                [NSData dataWithBytes:syntheticReceipt length:strlen(syntheticReceipt)] options:0 error:nil];
            if (![synthetic[@"using_hardware"] boolValue] || ![synthetic[@"keyframe"] boolValue]
                    || ![synthetic[@"annexb_start_code"] boolValue]
                    || [synthetic[@"width"] unsignedIntValue] != 64
                    || [synthetic[@"height"] unsignedIntValue] != 64
                    || [synthetic[@"access_unit_bytes"] unsignedIntegerValue] == 0) return 1;
            char receipt[4096] = {};
            const int status = BHHeadlessSourceEncodeRecordedNV12(fixturePath.UTF8String,
                codec, receipt, sizeof(receipt));
            if (status) {
                fprintf(stderr, "recording codec %u failed (%d)\n", codec, status);
                return 1;
            }
            NSData *data = [NSData dataWithBytes:receipt length:strlen(receipt)];
            NSDictionary *result = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
            NSArray *frames = result[@"frames"];
            if (![result[@"using_hardware"] boolValue] || frames.count != 4
                    || ![frames[0][@"keyframe"] boolValue]
                    || [frames[0][@"captured_ns"] unsignedLongLongValue] != 8000000000ULL) {
                fprintf(stderr, "recording codec %u did not produce the expected hardware IDR\n", codec);
                return 1;
            }
            for (NSUInteger index = 0; index < frames.count; index++) {
                NSDictionary *frame = frames[index];
                uint64_t expectedNS = 8000000000ULL + index * 16666667ULL;
                if ([frame[@"captured_ns"] unsignedLongLongValue] != expectedNS
                        || ![frame[@"annexb_start_code"] boolValue]
                        || [frame[@"access_unit_bytes"] unsignedIntegerValue] == 0
                        || (index > 0 && [frame[@"keyframe"] boolValue])) {
                    fprintf(stderr, "recording codec %u had invalid frame ordering/type at %lu\n",
                        codec, (unsigned long)index);
                    return 1;
                }
            }
            char rejected[4096] = {};
            if (BHHeadlessSourceEncodeRecordedNV12(truncatedPath.UTF8String, codec,
                    rejected, sizeof(rejected)) == 0) {
                fprintf(stderr, "truncated recording codec %u was accepted\n", codec);
                return 1;
            }
            if (BHHeadlessSourceEncodeRecordedNV12(badChronologyPath.UTF8String, codec,
                    rejected, sizeof(rejected)) == 0) {
                fprintf(stderr, "non-monotonic recording codec %u was accepted\n", codec);
                return 1;
            }
            fwrite(receipt, 1, strlen(receipt), stdout);
            fputc('\n', stdout);
        }
    }
    return 0;
}
