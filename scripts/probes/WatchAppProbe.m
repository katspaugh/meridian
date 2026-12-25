// Loaded into a throwaway copy of Meridian.app by watch_app.sh. The copy never shows a window or takes focus from the
// owner, never asks for notifications, and quits the normal way, through -[NSApplication terminate:], on SIGUSR1.
#import <Cocoa/Cocoa.h>
#import <UserNotifications/UserNotifications.h>
#import <objc/runtime.h>

static dispatch_source_t quit, settings;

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
    // How long the main thread keeps a click waiting: asked ten times a second, the worst wait written each second.
    if (getenv("PROBE_LATENCY")) [NSThread detachNewThreadWithBlock:^{
        double worst = 0;
        for (int i = 1;; i++) {
            NSDate *asked = [NSDate date];
            dispatch_semaphore_t answered = dispatch_semaphore_create(0);
            dispatch_async(dispatch_get_main_queue(), ^{ dispatch_semaphore_signal(answered); });
            dispatch_semaphore_wait(answered, DISPATCH_TIME_FOREVER);
            worst = MAX(worst, -asked.timeIntervalSinceNow);
            if (i % 10 == 0) { fprintf(stderr, "LATENCY %.3f\n", worst); worst = 0; }
            usleep(100000);
        }
    }];
    // On SIGUSR2 it opens the settings out of sight and draws them to a PNG file.
    if (getenv("PROBE_SETTINGS")) {
        signal(SIGUSR2, SIG_IGN);
        settings = dispatch_source_create(DISPATCH_SOURCE_TYPE_SIGNAL, SIGUSR2, 0, dispatch_get_main_queue());
        dispatch_source_set_event_handler(settings, ^{
            NSSet *before = [NSSet setWithArray:NSApp.windows];
            NSMenu *menu = NSApp.mainMenu.itemArray.firstObject.submenu;
            for (NSMenuItem *item in menu.itemArray)
                if ([item.keyEquivalent isEqual:@","]) [menu performActionForItemAtIndex:[menu indexOfItem:item]];
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 6 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
                for (NSWindow *window in NSApp.windows) {
                    if ([before containsObject:window] || !window.contentView) continue;
                    NSScrollView *scroll = nil;
                    NSMutableArray *views = [NSMutableArray arrayWithObject:window.contentView];
                    for (NSUInteger i = 0; i < views.count; i++) {
                        if (!scroll && [views[i] isKindOfClass:NSScrollView.class]) scroll = views[i];
                        [views addObjectsFromArray:[views[i] subviews]];
                    }
                    // The core's line is the last one.
                    NSView *document = scroll.documentView;
                    [document scrollPoint:NSMakePoint(0, document.isFlipped ? NSMaxY(document.bounds) : 0)];
                    [window displayIfNeeded];
                    NSView *view = window.contentView;
                    NSBitmapImageRep *image = [view bitmapImageRepForCachingDisplayInRect:view.bounds];
                    [view cacheDisplayInRect:view.bounds toBitmapImageRep:image];
                    [[image representationUsingType:NSBitmapImageFileTypePNG properties:@{}]
                        writeToFile:@(getenv("PROBE_SETTINGS")) atomically:YES];
                }
            });
        });
        dispatch_resume(settings);
    }
    // On SIGUSR2 it opens the settings out of sight and presses the first button there with one of these titles.
    if (getenv("PROBE_PRESS")) {
        NSArray *titles = [@(getenv("PROBE_PRESS")) componentsSeparatedByString:@"|"];
        signal(SIGUSR2, SIG_IGN);
        settings = dispatch_source_create(DISPATCH_SOURCE_TYPE_SIGNAL, SIGUSR2, 0, dispatch_get_main_queue());
        dispatch_source_set_event_handler(settings, ^{
            NSMenu *menu = NSApp.mainMenu.itemArray.firstObject.submenu;
            for (NSMenuItem *item in menu.itemArray)
                if ([item.keyEquivalent isEqual:@","]) [menu performActionForItemAtIndex:[menu indexOfItem:item]];
            // SwiftUI makes its accessibility elements only when something like VoiceOver asks for them.
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
            [NSApp accessibilitySetValue:@YES forAttribute:@"AXEnhancedUserInterface"];
#pragma clang diagnostic pop
            __block int tries = 0;
            [NSTimer scheduledTimerWithTimeInterval:0.5 repeats:YES block:^(NSTimer *timer) {
                NSMutableArray *found = [NSMutableArray arrayWithArray:NSApp.windows];
                for (NSUInteger i = 0; i < found.count && i < 20000; i++) {
                    id element = found[i];
                    if ([element respondsToSelector:@selector(accessibilityRole)]
                        && [[element accessibilityRole] isEqual:NSAccessibilityButtonRole]) {
                        NSString *title = [element accessibilityTitle] ?: @"";
                        if (!title.length) title = [element accessibilityLabel] ?: @"";
                        if ([titles containsObject:title] && [element isAccessibilityEnabled]) {
                            BOOL done = [element accessibilityPerformPress];
                            fprintf(stderr, "PRESSED %s %s\n", done ? "yes" : "no", title.UTF8String);
                            [timer invalidate];
                            return;
                        }
                    }
                    if ([element respondsToSelector:@selector(accessibilityChildren)])
                        [found addObjectsFromArray:[element accessibilityChildren] ?: @[]];
                }
                if (++tries == 40) { fprintf(stderr, "PRESSED no button\n"); [timer invalidate]; }
            }];
        });
        dispatch_resume(settings);
    }
    signal(SIGUSR1, SIG_IGN);
    quit = dispatch_source_create(DISPATCH_SOURCE_TYPE_SIGNAL, SIGUSR1, 0, dispatch_get_main_queue());
    dispatch_source_set_event_handler(quit, ^{ [NSApp terminate:nil]; });
    dispatch_resume(quit);
}
