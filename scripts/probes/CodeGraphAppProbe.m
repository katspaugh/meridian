// Loaded into a throwaway copy of Meridian.app by code_graph_app.sh. It works the app's own window from inside: opens the
// workstream, reads the Inspector's Code graph row, presses its rebuild button and waits for the new count. Then it keeps
// the app running until both reviewers it starts have been given their packet.
#import <Cocoa/Cocoa.h>
#import <UserNotifications/UserNotifications.h>
#import <objc/runtime.h>

static void say(NSString *text) { printf("%s\n", text.UTF8String); fflush(stdout); }

static void pump(double seconds) {
    [NSRunLoop.mainRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:seconds]];
}

static NSString *label(id element) {
    for (NSString *name in @[@"accessibilityLabel", @"accessibilityTitle", @"accessibilityValue"]) {
        SEL selector = NSSelectorFromString(name);
        if (![element respondsToSelector:selector]) continue;
        id value = ((id (*)(id, SEL))[element methodForSelector:selector])(element, selector);
        if ([value isKindOfClass:NSString.class] && [value length]) return value;
    }
    return @"";
}

// A sidebar row's contents are reachable through its view, not through the outline's accessibility children.
static NSArray *children(id element) {
    NSMutableArray *found = [NSMutableArray array];
    if ([element respondsToSelector:@selector(accessibilityChildren)]) [found addObjectsFromArray:[element accessibilityChildren] ?: @[]];
    if ([element isKindOfClass:NSTableView.class] || [element isKindOfClass:NSTableRowView.class]
        || [element isKindOfClass:NSTableCellView.class]) [found addObjectsFromArray:[element subviews]];
    return found;
}

static id find(id element, BOOL (^matches)(NSString *), int depth) {
    if (matches(label(element))) return element;
    if (depth > 60) return nil;
    for (id child in children(element)) {
        id found = find(child, matches, depth + 1);
        if (found) return found;
    }
    return nil;
}

static void dump(id element, int depth);

static id await(NSWindow *window, BOOL (^matches)(NSString *), NSString *what) {
    for (int i = 0; i < 100; i++) {
        id found = find(window, matches, 0);
        if (found) return found;
        pump(0.2);
    }
    say([@"FAIL not found: " stringByAppendingString:what]);
    dump(window, 0);
    exit(1);
}

static void dump(id element, int depth) {
    if (depth > 60) return;
    if (label(element).length) say([NSString stringWithFormat:@"%*s%@ [%@]", depth, "", label(element), [element className]]);
    for (id child in children(element)) dump(child, depth + 1);
}

static NSString *summary(NSWindow *window, NSString *prefix) {
    return label(await(window, ^BOOL(NSString *l) { return [l hasPrefix:prefix] && [l containsString:@" symbol"]; }, prefix));
}

static void run(void) {
    NSDictionary *env = NSProcessInfo.processInfo.environment;
    NSString *title = env[@"PROBE_TITLE"];
    NSWindow *window = nil;
    for (int i = 0; i < 300 && !window; i++) {
        for (NSWindow *w in NSApp.windows) if ([w.identifier hasPrefix:@"dashboard"]) window = w;
        pump(0.2);
    }
    if (!window) { say(@"FAIL no main window"); exit(1); }
    say([NSString stringWithFormat:@"app pid %d, executable %@", getpid(), NSBundle.mainBundle.executablePath]);
    // SwiftUI builds its accessibility tree only for an assistive client.
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
    [NSApp accessibilitySetValue:@YES forAttribute:@"AXEnhancedUserInterface"];
#pragma clang diagnostic pop
    [await(window, ^BOOL(NSString *l) { return [l hasPrefix:title]; }, title) accessibilityPerformPress];
    say([@"Inspector row: Code graph → " stringByAppendingString:summary(window, @"3 files")]);
    [@"def more():\n    return 1\n" writeToFile:[env[@"PROBE_FOLDER"] stringByAppendingPathComponent:@"more.py"] atomically:YES
        encoding:NSUTF8StringEncoding error:nil];
    [await(window, ^BOOL(NSString *l) { return [l isEqual:@"Rebuild code graph"]; }, @"the rebuild button") accessibilityPerformPress];
    say([@"after adding a file and pressing the rebuild button: " stringByAppendingString:summary(window, @"4 files")]);
    NSView *content = window.contentView;
    NSBitmapImageRep *image = [content bitmapImageRepForCachingDisplayInRect:content.bounds];
    [content cacheDisplayInRect:content.bounds toBitmapImageRep:image];
    [[image representationUsingType:NSBitmapImageFileTypePNG properties:@{}] writeToFile:env[@"PROBE_IMAGE"] atomically:YES];
    say(@"PASS the Inspector shows the graph and rebuilds it");
    for (NSString *name in @[@"review-claude", @"review-codex"]) {
        NSString *path = [env[@"PROBE_SEEN"] stringByAppendingPathComponent:name];
        for (int i = 0; i < 450 && ![NSFileManager.defaultManager fileExistsAtPath:path]; i++) pump(0.2);
        if (![NSFileManager.defaultManager fileExistsAtPath:path]) { say([@"FAIL the app never started " stringByAppendingString:name]); exit(1); }
    }
    exit(0);
}

__attribute__((constructor)) static void load(void) {
    // Only the app itself is probed, not the tools it starts.
    unsetenv("DYLD_INSERT_LIBRARIES");
    Method ask = class_getInstanceMethod(UNUserNotificationCenter.class, @selector(requestAuthorizationWithOptions:completionHandler:));
    // The throwaway copy must not ask the owner for notifications.
    method_setImplementation(ask, imp_implementationWithBlock(^(id center, NSUInteger options, void (^reply)(BOOL, NSError *)) { reply(NO, nil); }));
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
        // A timer, so the main queue keeps draining while the probe waits.
        [NSTimer scheduledTimerWithTimeInterval:0 repeats:NO block:^(NSTimer *t) { run(); }];
    });
}
