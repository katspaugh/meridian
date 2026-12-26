// Loaded beside WatchAppProbe.m's library into a throwaway copy of Meridian.app by feed_app.py. It looks at the sidebar as
// VoiceOver would, and writes what the row of one workstream says, with the time, whenever that changes. The windows stay
// out of sight, so it lays them out itself. PROBE_TEXTS, separated by "|", are looked for outside the sidebar, and each
// is reported when it comes and goes. On SIGINFO it presses the row, and then "Start terminal".
#import <Cocoa/Cocoa.h>

static NSString *title;
static __weak NSTableRowView *shown;
static dispatch_source_t pressing;

static NSString *said(id element, int depth) {
    if ([element respondsToSelector:@selector(accessibilityLabel)]) {
        NSString *label = [element accessibilityLabel];
        if ([label isKindOfClass:NSString.class] && [label hasPrefix:title]) return label;
    }
    if (depth > 30) return nil;
    NSMutableArray *inside = [NSMutableArray array];
    if ([element respondsToSelector:@selector(accessibilityChildren)]) [inside addObjectsFromArray:[element accessibilityChildren] ?: @[]];
    if ([element isKindOfClass:NSView.class]) [inside addObjectsFromArray:[element subviews]];
    for (id one in inside) {
        NSString *found = said(one, depth + 1);
        if (found) return found;
    }
    return nil;
}

static void lists(NSView *view, NSMutableArray *found) {
    if ([view isKindOfClass:NSOutlineView.class]) [found addObject:view];
    for (NSView *one in view.subviews) lists(one, found);
}

/// Looks for the row in every list, scrolls to it and keeps it. Returns what it says.
static NSString *search(void) {
    NSMutableArray *found = [NSMutableArray array];
    for (NSWindow *window in NSApp.windows) if (window.contentView) lists(window.contentView, found);
    NSInteger rows = 0;
    for (NSOutlineView *list in found) for (NSInteger i = 0; i < list.numberOfRows; i++, rows++) {
        NSTableRowView *view = [list rowViewAtRow:i makeIfNecessary:YES];
        [view layoutSubtreeIfNeeded];
        NSString *label = said(view, 0);
        if (!label) continue;
        [list scrollRowToVisible:i];
        shown = [list rowViewAtRow:i makeIfNecessary:YES];
        return label;
    }
    fprintf(stderr, "ROW missing among %ld rows of %lu lists\n", (long)rows, (unsigned long)found.count);
    return nil;
}

/// The first element from here on with this text in its label or value, or a button with exactly this label.
static id element(id root, NSString *text, BOOL button, int depth) {
    if (!button || ([root respondsToSelector:@selector(accessibilityRole)] && [[root accessibilityRole] isEqual:NSAccessibilityButtonRole])) {
        for (NSString *name in @[@"accessibilityLabel", @"accessibilityTitle", @"accessibilityValue"]) {
            if (![root respondsToSelector:NSSelectorFromString(name)]) continue;
            id value = [root valueForKey:name];
            if ([value isKindOfClass:NSString.class] && (button ? [value hasPrefix:text] : [value containsString:text])) return root;
        }
    }
    if (depth > 60) return nil;
    NSMutableArray *inside = [NSMutableArray array];
    if ([root respondsToSelector:@selector(accessibilityChildren)]) [inside addObjectsFromArray:[root accessibilityChildren] ?: @[]];
    if (button && [root isKindOfClass:NSView.class]) [inside addObjectsFromArray:[root subviews]];
    for (id one in inside) {
        id found = element(one, text, button, depth + 1);
        if (found) return found;
    }
    return nil;
}

static id anywhere(NSString *text) {
    for (NSWindow *window in NSApp.windows) {
        id found = window.contentView ? element(window.contentView, text, NO, 0) : nil;
        if (found) return found;
    }
    return nil;
}

static void press(id found, NSString *what) {
    fprintf(stderr, "PRESS %s %s\n", [found accessibilityPerformPress] ? "yes" : "no", what.UTF8String);
}

__attribute__((constructor)) static void load(void) {
    if (!getenv("PROBE_ROW")) return;
    // As the sidebar labels it: the title, the agents, the status. Other views start with the title too.
    title = [@(getenv("PROBE_ROW")) stringByAppendingString:@" · "];
    [NSNotificationCenter.defaultCenter addObserverForName:NSApplicationDidFinishLaunchingNotification object:nil
                                                     queue:nil usingBlock:^(NSNotification *note) {
        // SwiftUI makes its accessibility elements only when something like VoiceOver asks for them.
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
        [NSApp accessibilitySetValue:@YES forAttribute:@"AXEnhancedUserInterface"];
#pragma clang diagnostic pop
        __block NSString *last = nil;
        __block int misses = 0;
        [NSTimer scheduledTimerWithTimeInterval:0.005 repeats:YES block:^(NSTimer *timer) {
            for (NSWindow *window in NSApp.windows) [window.contentView layoutSubtreeIfNeeded];
            // A row that the list has replaced lives on for a while, and says what it said.
            NSOutlineView *list = [shown.superview isKindOfClass:NSOutlineView.class] ? (NSOutlineView *)shown.superview : nil;
            NSString *now = list && !shown.hidden && [list rowForView:shown] >= 0 ? said(shown, 0) : nil;
            // The row moved to another view, or is gone. A search takes longer than a look, so it does not come each time.
            if (!now && misses % (last && misses < 50 ? 4 : 200) == 0) now = search();
            misses = now ? 0 : misses + 1;
            if (now && ![now isEqual:last]) {
                fprintf(stderr, "ROW %.4f %s\n", NSDate.date.timeIntervalSince1970, now.UTF8String);
                last = now.copy;
            }
        }];
        NSMutableSet *there = [NSMutableSet set];
        NSArray *texts = getenv("PROBE_TEXTS") ? [@(getenv("PROBE_TEXTS")) componentsSeparatedByString:@"|"] : @[];
        if (texts.count) [NSTimer scheduledTimerWithTimeInterval:0.1 repeats:YES block:^(NSTimer *timer) {
            for (NSString *text in texts) {
                BOOL found = anywhere(text) != nil;
                if (found == [there containsObject:text]) continue;
                fprintf(stderr, "TEXT %.4f %s %s\n", NSDate.date.timeIntervalSince1970, found ? "came" : "went", text.UTF8String);
                if (found) [there addObject:text]; else [there removeObject:text];
            }
        }];
        signal(SIGINFO, SIG_IGN);
        pressing = dispatch_source_create(DISPATCH_SOURCE_TYPE_SIGNAL, SIGINFO, 0, dispatch_get_main_queue());
        dispatch_source_set_event_handler(pressing, ^{
            press(shown ? element(shown, title, YES, 0) : nil, @"the row");
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
                for (NSWindow *window in NSApp.windows) {
                    id found = window.contentView ? element(window.contentView, @"Start terminal", YES, 0) : nil;
                    if (found) return press(found, @"Start terminal");
                }
                press(nil, @"Start terminal");
            });
        });
        dispatch_resume(pressing);
    }];
}
