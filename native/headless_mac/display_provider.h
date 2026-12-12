#import <Foundation/Foundation.h>
#import <CoreGraphics/CoreGraphics.h>

typedef struct { uint32_t width, height, scale; double refreshRate; } BHMode;
typedef NS_ENUM(NSInteger, BHDisplayError) {
    BHDisplayUnavailable = 1, BHDisplayInvalidMode, BHDisplayBusy,
    BHDisplayCreationFailed, BHDisplayModeMismatch, BHDisplayRemovalFailed
};

BOOL BHModeIsValid(BHMode mode);

@interface BHDisplayProvider : NSObject
@property(nonatomic, readonly) BOOL available;
@property(nonatomic, readonly) CGDirectDisplayID displayID;
@property(nonatomic, readonly) uint64_t generation;
@property(nonatomic, readonly, getter=isTerminated) BOOL terminated;
@property(nonatomic, copy) void (^terminationCallback)(uint64_t generation);
- (instancetype)initWithClassLookup:(Class (^)(NSString *))lookup;
- (instancetype)initWithClassLookup:(Class (^)(NSString *))lookup modeQueryExecutable:(NSString *)executable;
- (BOOL)prepareMode:(BHMode)mode error:(NSError **)error;
// Actual pixels, points and cadence are measured by headless-mode-query in a
// fresh process. Creator-process CGDisplay mode queries can remain nil.
- (NSDictionary *)measure;
- (NSDictionary *)diagnostics;
- (BOOL)destroy:(NSError **)error;
@end
