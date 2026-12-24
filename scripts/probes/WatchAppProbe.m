// Loaded into a throwaway copy of Meridian.app by watch_app.sh. The copy never shows a window or takes focus from the
// owner, never asks for notifications, and quits the normal way, through -[NSApplication terminate:], on SIGUSR1.
#import <Cocoa/Cocoa.h>
#import <UserNotifications/UserNotifications.h>
#import <objc/runtime.h>

static dispatch_source_t quit;

__attribute__((constructor)) static void load(void) {
    // Only the app itself is probed, not the tools it starts.
    unsetenv("DYLD_INSERT_LIBRARIES");
    Method ask = class_getInstanceMethod(UNUserNotificationCenter.class, @selector(requestAuthorizationWithOptions:completionHandler:));
    method_setImplementation(ask, imp_implementationWithBlock(^(id center, NSUInteger options, void (^reply)(BOOL, NSError *)) { reply(NO, nil); }));
    [NSNotificationCenter.defaultCenter addObserverForName:NSApplicationWillFinishLaunchingNotification object:nil
                                                     queue:nil usingBlock:^(NSNotification *note) {
        [NSApp setActivationPolicy:NSApplicationActivationPolicyProhibited];
    }];
    [NSNotificationCenter.defaultCenter addObserverForName:NSApplicationDidFinishLaunchingNotification object:nil
                                                     queue:nil usingBlock:^(NSNotification *note) {
        [NSApp setActivationPolicy:NSApplicationActivationPolicyProhibited];
        // SwiftUI opens its window a little later, and again when the setup check finishes.
        [NSTimer scheduledTimerWithTimeInterval:0.2 repeats:YES block:^(NSTimer *timer) {
            for (NSWindow *window in NSApp.windows) if (window.visible) [window orderOut:nil];
        }];
    }];
    [NSNotificationCenter.defaultCenter addObserverForName:NSApplicationWillTerminateNotification object:nil
                                                     queue:nil usingBlock:^(NSNotification *note) {
        fprintf(stderr, "PROBE applicationWillTerminate\n");
    }];
    signal(SIGUSR1, SIG_IGN);
    quit = dispatch_source_create(DISPATCH_SOURCE_TYPE_SIGNAL, SIGUSR1, 0, dispatch_get_main_queue());
    dispatch_source_set_event_handler(quit, ^{ [NSApp terminate:nil]; });
    dispatch_resume(quit);
}
