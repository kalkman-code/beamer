#import <Foundation/Foundation.h>
#import "../BeamIPC.h"

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc != 3) return 2;
        NSData *raw = [[NSString stringWithUTF8String:argv[2]] dataUsingEncoding:NSUTF8StringEncoding];
        NSDictionary *request = [NSJSONSerialization JSONObjectWithData:raw options:0 error:NULL];
        NSError *error;
        NSDictionary *reply = BeamRequest([NSString stringWithUTF8String:argv[1]], request, &error);
        NSDictionary *result = reply ?: @{@"ok": @NO, @"error": error.localizedDescription};
        NSData *encoded = [NSJSONSerialization dataWithJSONObject:result options:0 error:NULL];
        fwrite(encoded.bytes, 1, encoded.length, stdout);
        return reply ? 0 : 1;
    }
}
