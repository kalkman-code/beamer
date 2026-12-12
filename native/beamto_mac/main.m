#import <AppKit/AppKit.h>
#import <CoreServices/CoreServices.h>
#import "BeamIPC.h"

static NSString *Text(NSString *value) { return NSLocalizedString(value, nil); }

@interface BeamFinder : NSObject
@property(nonatomic, copy) NSArray<NSString *> *paths;
@property(nonatomic) NSPopUpButton *destinations;
@property(nonatomic) NSButton *sendButton;
@end

@implementation BeamFinder

- (NSString *)socketPath {
    return [NSHomeDirectory() stringByAppendingPathComponent:@"Library/Application Support/Beamer/Beamer.sock"];
}

- (void)message:(NSString *)message {
    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = Text(@"Couldn’t send with Beamer");
    alert.informativeText = message;
    [alert addButtonWithTitle:Text(@"OK")];
    [NSApp activateIgnoringOtherApps:YES];
    [alert runModal];
}

- (void)destinationChanged:(id)sender {
    self.sendButton.enabled = self.destinations.selectedItem.enabled;
}

- (void)chooseDestination {
    NSError *error;
    NSDictionary *reply = BeamRequest(self.socketPath, @{@"version": @1, @"op": @"peers"}, &error);
    if (!reply) {
        NSAlert *alert = [[NSAlert alloc] init];
        alert.messageText = Text(@"Open Beamer to choose a recipient");
        alert.informativeText = Text(error.localizedDescription);
        [alert addButtonWithTitle:Text(@"Open Beamer to choose a recipient")];
        [alert addButtonWithTitle:Text(@"Cancel")];
        [NSApp activateIgnoringOtherApps:YES];
        if ([alert runModal] == NSAlertFirstButtonReturn) {
            NSURL *url = NSBundle.mainBundle.bundleURL;
            for (NSUInteger level = 0; level < 3; level++) url = url.URLByDeletingLastPathComponent;
            if ([NSWorkspace.sharedWorkspace openURL:url]) {
                [self retryAfterOpeningUntil:NSProcessInfo.processInfo.systemUptime + 10.0];
                return;
            }
            [self message:Text(@"Beamer could not be opened. Open it from Applications, then try again.")];
        }
        self.paths = nil;
        return;
    }
    [self presentDestinations:reply];
}

- (void)presentDestinations:(NSDictionary *)reply {
    NSError *error;
    NSArray *peers = reply[@"peers"];
    if (![peers isKindOfClass:[NSArray class]] || peers.count > 64) {
        [self message:Text(@"Beamer returned an invalid paired machine list.")];
        self.paths = nil;
        return;
    }
    if (!peers.count) {
        [self message:Text(@"Pair a computer in Beamer, then try again.")];
        self.paths = nil;
        return;
    }
    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = Text(@"Send with Beamer…");
    alert.informativeText = Text(@"Choose a paired device. The recipient will be asked to accept the copy.");
    self.sendButton = [alert addButtonWithTitle:Text(@"Send")];
    [alert addButtonWithTitle:Text(@"Cancel")];
    self.destinations = [[NSPopUpButton alloc] initWithFrame:NSMakeRect(0, 0, 320, 28) pullsDown:NO];
    self.destinations.autoenablesItems = NO;
    self.destinations.target = self;
    self.destinations.action = @selector(destinationChanged:);
    self.destinations.accessibilityLabel = Text(@"Paired device");
    NSInteger firstAvailable = -1;
    NSMutableSet *seen = [NSMutableSet set];
    NSCharacterSet *hex = [NSCharacterSet characterSetWithCharactersInString:@"0123456789abcdef"];
    for (id entry in peers) {
        if (![entry isKindOfClass:[NSDictionary class]]) break;
        NSString *ident = entry[@"id"], *name = entry[@"name"];
        id available = entry[@"available"];
        if (![ident isKindOfClass:[NSString class]] || ident.length != 32 ||
            [ident rangeOfCharacterFromSet:hex.invertedSet].location != NSNotFound ||
            [seen containsObject:ident] || ![name isKindOfClass:[NSString class]] ||
            !name.length || name.length > 512 ||
            CFGetTypeID((__bridge CFTypeRef)(available ?: [NSNull null])) != CFBooleanGetTypeID()) break;
        [seen addObject:ident];
        NSString *label = [available boolValue] ? name :
            [NSString stringWithFormat:Text(@"%@ — unavailable"), name];
        // NSPopUpButton's addItemWithTitle: merges duplicate names; peer IDs must remain distinct.
        NSMenuItem *item = [[NSMenuItem alloc] initWithTitle:label action:nil keyEquivalent:@""];
        item.representedObject = ident;
        item.enabled = [available boolValue];
        [self.destinations.menu addItem:item];
        if (item.enabled && firstAvailable < 0) firstAvailable = self.destinations.numberOfItems - 1;
    }
    if (seen.count != peers.count) {
        [self message:Text(@"Beamer returned an invalid paired machine list.")];
        self.paths = nil;
        return;
    }
    if (firstAvailable >= 0) [self.destinations selectItemAtIndex:firstAvailable];
    self.sendButton.enabled = firstAvailable >= 0;
    if (firstAvailable < 0)
        alert.informativeText = Text(@"Open Computers and connect a paired computer, then try again.");
    alert.accessoryView = self.destinations;
    [NSApp activateIgnoringOtherApps:YES];
    NSModalResponse choice = [alert runModal];
    if (choice == NSAlertFirstButtonReturn && self.destinations.selectedItem.enabled) {
        NSDictionary *sent = BeamRequest(self.socketPath, @{
            @"version": @1, @"op": @"send", @"peer": self.destinations.selectedItem.representedObject,
            @"paths": self.paths}, &error);
        if (!sent) [self message:Text(error.localizedDescription)];
        else if (![sent[@"transfer"] isKindOfClass:[NSString class]] || ![sent[@"transfer"] length])
            [self message:Text(@"Beamer returned an invalid response. Check its Transfers page before trying again.")];
    }
    self.paths = nil;
    self.destinations = nil;
    self.sendButton = nil;
}

- (void)retryAfterOpeningUntil:(NSTimeInterval)deadline {
    NSTimeInterval delay = MIN(0.5, MAX(0.0, deadline - NSProcessInfo.processInfo.systemUptime));
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(delay * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        if (NSProcessInfo.processInfo.systemUptime >= deadline) {
            [self message:Text(@"Beamer is still starting. Try Beam to again when it is ready.")];
            self.paths = nil;
            return;
        }
        NSDictionary *reply = BeamRequest(self.socketPath, @{@"version": @1, @"op": @"peers"}, NULL);
        if (reply) [self presentDestinations:reply];
        else [self retryAfterOpeningUntil:deadline];
    });
}

- (void)beamTo:(NSPasteboard *)pasteboard userData:(NSString *)userData error:(NSString **)error {
    if (self.paths) {
        if (error) *error = Text(@"Finish the current Beam to request first.");
        return;
    }
    NSArray<NSURL *> *urls = [pasteboard readObjectsForClasses:@[[NSURL class]]
        options:@{NSPasteboardURLReadingFileURLsOnlyKey: @YES}];
    if (!urls.count || urls.count > 256) {
        if (error) *error = Text(@"Choose between 1 and 256 files or folders.");
        return;
    }
    NSMutableArray *paths = [NSMutableArray array];
    for (NSURL *url in urls) {
        if (!url.isFileURL || !url.path.isAbsolutePath) {
            if (error) *error = Text(@"Choose local files or folders.");
            return;
        }
        [paths addObject:url.path];
    }
    self.paths = paths;
    // Return to Finder before showing the picker: user choice must not hit Services' timeout.
    dispatch_async(dispatch_get_main_queue(), ^{ [self chooseDestination]; });
}
@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc == 2 && strcmp(argv[1], "--register-services") == 0) {
            OSStatus result = LSRegisterURL((__bridge CFURLRef)NSBundle.mainBundle.bundleURL, true);
            if (result == noErr) NSUpdateDynamicServices();
            return result == noErr ? 0 : 1;
        }
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
        BeamFinder *provider = [[BeamFinder alloc] init];
        [NSApp setServicesProvider:provider];
        [NSApp run];
    }
    return 0;
}
