// Loaded into a throwaway copy of Meridian.app by beads_maintain_app.sh. It reads the app's own window from inside,
// writes to stderr when the maintenance notice appears and goes, saves an image of it and then hides the app.
#import <Cocoa/Cocoa.h>
#import <UserNotifications/UserNotifications.h>
#import <objc/runtime.h>

static NSDate *launched;

static void say(NSString *text) { fprintf(stderr, "PROBE %s, %.0f s after launch\n", text.UTF8String, -launched.timeIntervalSinceNow); }

static NSString *notice(id element, int depth) {
    for (NSString *name in @[@"accessibilityLabel", @"accessibilityTitle", @"accessibilityValue"]) {
        SEL selector = NSSelectorFromString(name);
        if (![element respondsToSelector:selector]) continue;
        id value = ((id (*)(id, SEL))[element methodForSelector:selector])(element, selector);
        if ([value isKindOfClass:NSString.class] && [value hasPrefix:@"Probe: Meridian stopped"]) return value;
    }
    if (depth > 60 || ![element respondsToSelector:@selector(accessibilityChildren)]) return nil;
    for (id child in [element accessibilityChildren]) {
        NSString *found = notice(child, depth + 1);
        if (found) return found;
    }
    return nil;
}

static void save(NSWindow *window) {
    NSString *path = NSProcessInfo.processInfo.environment[@"PROBE_IMAGE"];
    if (!path.length) return;
    NSView *content = window.contentView;
    NSBitmapImageRep *image = [content bitmapImageRepForCachingDisplayInRect:content.bounds];
    [content cacheDisplayInRect:content.bounds toBitmapImageRep:image];
    [[image representationUsingType:NSBitmapImageFileTypePNG properties:@{}] writeToFile:path atomically:YES];
}

__attribute__((constructor)) static void load(void) {
    // Only the app itself is probed, not the tools it starts.
    unsetenv("DYLD_INSERT_LIBRARIES");
    launched = NSDate.date;
    Method ask = class_getInstanceMethod(UNUserNotificationCenter.class, @selector(requestAuthorizationWithOptions:completionHandler:));
    // The throwaway copy must not ask the owner for notifications.
    method_setImplementation(ask, imp_implementationWithBlock(^(id center, NSUInteger options, void (^reply)(BOOL, NSError *)) { reply(NO, nil); }));
    __block NSString *shown = nil;
    dispatch_async(dispatch_get_main_queue(), ^{
        [NSTimer scheduledTimerWithTimeInterval:1 repeats:YES block:^(NSTimer *timer) {
            NSWindow *window = nil;
            for (NSWindow *w in NSApp.windows) if ([w.identifier hasPrefix:@"dashboard"]) window = w;
            if (!window) return;
            // SwiftUI builds its accessibility tree only for an assistive client.
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
            [NSApp accessibilitySetValue:@YES forAttribute:@"AXEnhancedUserInterface"];
#pragma clang diagnostic pop
            NSString *now = notice(window, 0);
            if (now && !shown) {
                say([@"notice on screen: " stringByAppendingString:now]);
                save(window);
                [NSTimer scheduledTimerWithTimeInterval:15 repeats:NO block:^(NSTimer *t) { [NSApp hide:nil]; }];
            }
            if (!now && shown) say(@"notice gone");
            shown = now;
        }];
    });
}
