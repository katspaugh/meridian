// Loaded into a throwaway copy of Meridian.app by handoff_app.sh. It works the app's own window from inside: opens the
// workstream, adds a plain terminal, right-clicks the first tab, chooses each agent under "Hand off to…", then adds each
// agent with the + menu. It types into whatever has focus after each agent opens.
#import <Cocoa/Cocoa.h>
#import <UserNotifications/UserNotifications.h>
#import <objc/runtime.h>

static void say(NSString *text) { printf("%s\n", text.UTF8String); fflush(stdout); }

static void pump(double seconds) {
    [NSRunLoop.mainRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:seconds]];
}

static NSString *label(id element) {
    for (NSString *name in @[@"accessibilityLabel", @"accessibilityTitle"]) {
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

static NSArray *views(NSView *view, Class kind) {
    NSMutableArray *found = [NSMutableArray array];
    if ([view isKindOfClass:kind]) [found addObject:view];
    for (NSView *child in view.subviews) [found addObjectsFromArray:views(child, kind)];
    return found;
}

static NSArray *terminals(NSWindow *window) {
    return [views(window.contentView, NSClassFromString(@"Meridian.WorkstreamTerminalView"))
        filteredArrayUsingPredicate:[NSPredicate predicateWithBlock:^BOOL(NSView *view, id _) { return !view.hidden; }]];
}

static NSString *selected(NSString *stream) {
    NSString *json = [NSUserDefaults.standardUserDefaults stringForKey:@"selectedWorkstreamTerminals"] ?: @"{}";
    return [NSJSONSerialization JSONObjectWithData:[json dataUsingEncoding:NSUTF8StringEncoding] options:0 error:nil][stream] ?: @"";
}

static void type(NSWindow *window, NSString *text) {
    for (NSUInteger i = 0; i < text.length; i++) {
        NSString *key = [text substringWithRange:NSMakeRange(i, 1)];
        for (NSNumber *kind in @[@(NSEventTypeKeyDown), @(NSEventTypeKeyUp)])
            [window sendEvent:[NSEvent keyEventWithType:kind.unsignedIntegerValue location:NSZeroPoint modifierFlags:0
                timestamp:NSProcessInfo.processInfo.systemUptime windowNumber:window.windowNumber context:nil characters:key
                charactersIgnoringModifiers:key isARepeat:NO keyCode:[key isEqual:@"\r"] ? 36 : 0]];
    }
}

// The menu a right-click on the tab opens.
static NSMenu *tabMenu(NSWindow *window, NSString *prefix) {
    id tab = await(window, ^BOOL(NSString *l) { return [l hasPrefix:prefix]; }, prefix);
    NSRect frame = [window convertRectFromScreen:[tab accessibilityFrame]];
    NSPoint point = NSMakePoint(NSMidX(frame), NSMidY(frame));
    NSEvent *click = [NSEvent mouseEventWithType:NSEventTypeRightMouseDown location:point modifierFlags:0
        timestamp:NSProcessInfo.processInfo.systemUptime windowNumber:window.windowNumber context:nil eventNumber:0 clickCount:1 pressure:1];
    NSMenu *menu = nil;
    for (NSView *v = [window.contentView.superview hitTest:point]; v && !menu; v = v.superview) menu = [v menuForEvent:click];
    if ([menu.delegate respondsToSelector:@selector(menuNeedsUpdate:)]) [menu.delegate menuNeedsUpdate:menu];
    return menu;
}

// SwiftUI fills the + menu only while it is open, so open it for a moment.
static NSMenu *plusMenu(NSWindow *window) {
    for (int i = 0; i < 100; i++) {
        for (NSPopUpButton *button in views(window.contentView, NSPopUpButton.class)) {
            if (!button.enabled) continue;
            NSMenu *menu = button.menu;
            NSTimer *timer = [NSTimer timerWithTimeInterval:0.5 repeats:NO block:^(NSTimer *t) { [menu cancelTracking]; }];
            [NSRunLoop.mainRunLoop addTimer:timer forMode:NSRunLoopCommonModes];
            [button performClick:nil];
            if ([menu itemWithTitle:@"Plain terminal"].enabled) return menu;
        }
        pump(0.2);
    }
    for (NSPopUpButton *button in views(window.contentView, NSPopUpButton.class))
        say([NSString stringWithFormat:@"popup '%@' enabled %d", label(button), button.enabled]);
    say(@"FAIL no enabled + menu");
    exit(1);
}

// Chooses an item and waits until the terminal it opens is selected and has focus.
static void choose(NSWindow *window, NSString *stream, NSMenu *menu, NSString *item, NSString *name) {
    NSInteger index = [menu indexOfItemWithTitle:item];
    if (index < 0) { say([@"FAIL no menu item " stringByAppendingString:item]); exit(1); }
    NSString *before = selected(stream);
    NSView *old = terminals(window).firstObject;
    [menu performActionForItemAtIndex:index];
    for (int i = 0; i < 900 && [selected(stream) isEqual:before]; i++) pump(0.2);
    NSString *now = selected(stream);
    // The new terminal appears, may be replaced once as the app connects to its live session, and takes focus. A busy
    // Mac delays each step, so print the changes until it has kept focus for five seconds.
    BOOL changed = now.length && ![now isEqual:before], focused = NO;
    NSDate *start = NSDate.date, *since = nil;
    NSString *shown = nil;
    while (-start.timeIntervalSinceNow < 120 && !(since && -since.timeIntervalSinceNow > 5)) {
        NSArray *visible = terminals(window);
        BOOL isNew = visible.count == 1 && visible[0] != old;
        focused = isNew && window.firstResponder == visible[0];
        if (!focused) since = nil; else if (!since) since = NSDate.date;
        NSString *state = [NSString stringWithFormat:@"visible terminals %lu%@, focus on %@", visible.count,
            visible.count != 1 ? @"" : isNew ? @" (new)" : @" (earlier)",
            focused ? @"the new terminal" : [window.firstResponder className]];
        if (![state isEqual:shown]) say([NSString stringWithFormat:@"  %.1f s: %@", -start.timeIntervalSinceNow, state]);
        shown = state;
        pump(0.1);
    }
    say([NSString stringWithFormat:@"%@ selected %@, changed %d, new terminal visible with focus %d", name, now, changed, focused]);
    if (!changed || !focused) { say([@"FAIL selection or focus for " stringByAppendingString:item]); exit(1); }
}

static void run(void) {
    NSDictionary *env = NSProcessInfo.processInfo.environment;
    NSString *stream = env[@"PROBE_STREAM"], *title = env[@"PROBE_TITLE"];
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
    id row = await(window, ^BOOL(NSString *l) { return [l hasPrefix:title]; }, title);
    [row accessibilityPerformPress];
    NSArray *names = @[@[@"Codex", @"codex"], @[@"OpenCode", @"opencode"], @[@"Antigravity", @"agy"], @[@"Claude", @"claude"]];
    say(@"menu + → Plain terminal");
    choose(window, stream, plusMenu(window), @"Plain terminal", @"shell");
    NSArray *shell = [tabMenu(window, @"Terminal · ").itemArray valueForKey:@"title"];
    say([NSString stringWithFormat:@"menu of the plain terminal's tab: [%@]", [shell componentsJoinedByString:@", "]]);
    if (![shell isEqual:@[@"Close Terminal"]]) { say(@"FAIL the plain terminal's menu"); exit(1); }
    for (NSArray *agent in names) {
        NSMenuItem *entry = nil;
        for (int i = 0; i < 100 && !entry.enabled; i++) {
            entry = [tabMenu(window, @"Claude · ") itemWithTitle:@"Hand off to…"];
            pump(0.2);
        }
        NSMenu *submenu = entry.submenu;
        if ([submenu.delegate respondsToSelector:@selector(menuNeedsUpdate:)]) [submenu.delegate menuNeedsUpdate:submenu];
        say([NSString stringWithFormat:@"menu %@ → %@ of [%@]", entry.title, agent[0], [[submenu.itemArray valueForKey:@"title"] componentsJoinedByString:@", "]]);
        choose(window, stream, submenu, agent[0], agent[1]);
        type(window, [NSString stringWithFormat:@"typed for %@\r", agent[1]]);
        pump(3);
    }
    NSView *content = window.contentView;
    NSBitmapImageRep *image = [content bitmapImageRepForCachingDisplayInRect:content.bounds];
    [content cacheDisplayInRect:content.bounds toBitmapImageRep:image];
    [[image representationUsingType:NSBitmapImageFileTypePNG properties:@{}] writeToFile:env[@"PROBE_IMAGE"] atomically:YES];
    for (NSArray *agent in names) {
        say([NSString stringWithFormat:@"menu + → %@", agent[0]]);
        choose(window, stream, plusMenu(window), agent[0], agent[1]);
        type(window, [NSString stringWithFormat:@"typed for %@\r", agent[1]]);
        pump(3);
    }
    say(@"done");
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
