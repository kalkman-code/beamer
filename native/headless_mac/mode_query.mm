#import "mode_measurement.h"

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc != 3 || strcmp(argv[1], "--measure-display") != 0) return 2;
        char *end = nullptr;
        unsigned long value = strtoul(argv[2], &end, 10);
        if (!value || value > UINT32_MAX || !end || *end) return 2;
        NSDictionary *actual = BHMeasureDisplay((CGDirectDisplayID)value);
        BOOL measured = actual != nil;
        if (!measured) {
            CGDirectDisplayID ids[64]; uint32_t count = 0;
            CGError listError = CGGetOnlineDisplayList(64, ids, &count);
            NSMutableArray *online = [NSMutableArray array];
            if (listError == kCGErrorSuccess) for (uint32_t i = 0; i < count; i++) [online addObject:@(ids[i])];
            CFArrayRef modes = CGDisplayCopyAllDisplayModes((CGDirectDisplayID)value, nil);
            actual = @{@"display_id": @(value), @"online": @(CGDisplayIsOnline((CGDirectDisplayID)value)),
                @"active": @(CGDisplayIsActive((CGDirectDisplayID)value)), @"online_ids": online,
                @"current_mode_available": @NO, @"mode_count": @(modes ? CFArrayGetCount(modes) : 0)};
            if (modes) CFRelease(modes);
        }
        NSData *data = [NSJSONSerialization dataWithJSONObject:actual options:NSJSONWritingSortedKeys error:nil];
        if (!data) return 1;
        fwrite(data.bytes, 1, data.length, stdout);
        fputc('\n', stdout);
        return measured ? 0 : 1;
    }
}
