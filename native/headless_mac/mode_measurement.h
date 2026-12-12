#import <Foundation/Foundation.h>
#import <CoreGraphics/CoreGraphics.h>

NSDictionary *BHMeasureDisplay(CGDirectDisplayID displayID);
NSDictionary *BHMeasureDisplayInFreshProcess(NSString *executable, CGDirectDisplayID displayID, NSError **error);
