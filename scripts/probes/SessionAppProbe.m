// Loaded into a throwaway copy of Meridian.app by session_app.sh. It opens the probe's workstream, shows each of its
// terminals in turn and writes what each shows: the whole text with scrollback (from select all and copy, into a private
// pasteboard in this process, never the user's) and, for some, a picture of the rendered frame. On a reopen it also
// measures for each terminal the time from the app's attach (in its log) to the first text in the view.
#import <Cocoa/Cocoa.h>
#import <CoreImage/CoreImage.h>
#import <IOSurface/IOSurface.h>
#import <UserNotifications/UserNotifications.h>
#import <objc/runtime.h>

// What the app copies stays in this process: no pasteboard server, so the user's clipboard is never touched, and reading
// the text is quick enough to time the first frame with.
@interface ProbeBoard : NSPasteboard
@end

@implementation ProbeBoard {
    NSMutableDictionary *items;
}
- (NSInteger)clearContents { items = [NSMutableDictionary dictionary]; return 1; }
- (BOOL)setString:(NSString *)string forType:(NSPasteboardType)type { [self put:string as:type]; return YES; }
- (BOOL)setData:(NSData *)data forType:(NSPasteboardType)type { [self put:data as:type]; return YES; }
- (void)put:(id)value as:(NSString *)type { if (!items) items = [NSMutableDictionary dictionary]; if (value) items[type] = value; }
- (NSString *)stringForType:(NSPasteboardType)type { id value = items[type]; return [value isKindOfClass:NSString.class] ? value : nil; }
- (NSData *)dataForType:(NSPasteboardType)type { id value = items[type]; return [value isKindOfClass:NSData.class] ? value : nil; }
- (NSArray *)types { return items.allKeys ?: @[]; }
- (NSInteger)changeCount { return 0; }
@end

static ProbeBoard *board;

static NSPasteboard *probeBoard(id self, SEL _cmd) { return board; }

static void say(NSString *text) { printf("%s\n", text.UTF8String); fflush(stdout); }

static void fail(NSString *text) { say([@"FAIL " stringByAppendingString:text]); exit(1); }

static void pump(double seconds) { [NSRunLoop.mainRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:seconds]]; }

static NSString *label(id element) {
    for (NSString *name in @[@"accessibilityLabel", @"accessibilityTitle"]) {
        SEL selector = NSSelectorFromString(name);
        if (![element respondsToSelector:selector]) continue;
        id value = ((id (*)(id, SEL))[element methodForSelector:selector])(element, selector);
        if ([value isKindOfClass:NSString.class] && [value length]) return value;
    }
    return @"";
}

static NSArray *children(id element) {
    NSMutableArray *found = [NSMutableArray array];
    if ([element respondsToSelector:@selector(accessibilityChildren)]) [found addObjectsFromArray:[element accessibilityChildren] ?: @[]];
    if ([element isKindOfClass:NSTableView.class] || [element isKindOfClass:NSTableRowView.class]
        || [element isKindOfClass:NSTableCellView.class]) [found addObjectsFromArray:[element subviews]];
    return found;
}

static id find(id element, NSString *prefix, int depth) {
    if ([label(element) hasPrefix:prefix]) return element;
    if (depth > 60) return nil;
    for (id child in children(element)) {
        id found = find(child, prefix, depth + 1);
        if (found) return found;
    }
    return nil;
}

static void dump(id element, int depth) {
    if (depth > 14) return;
    if (label(element).length) say([NSString stringWithFormat:@"%*s%@ [%@]", depth, "", label(element), [element className]]);
    for (id child in children(element)) dump(child, depth + 1);
}

static NSArray *views(NSView *view, Class kind) {
    NSMutableArray *found = [NSMutableArray array];
    if ([view isKindOfClass:kind]) [found addObject:view];
    for (NSView *child in view.subviews) [found addObjectsFromArray:views(child, kind)];
    return found;
}

static NSArray *terminals(NSWindow *window, BOOL visibleOnly) {
    NSArray *all = views(window.contentView, NSClassFromString(@"Meridian.WorkstreamTerminalView"));
    if (!visibleOnly) return all;
    return [all filteredArrayUsingPredicate:[NSPredicate predicateWithBlock:^BOOL(NSView *view, id _) {
        for (NSView *v = view; v; v = v.superview) if (v.hidden) return NO;
        return YES;
    }]];
}

// Everything the terminal holds, scrollback included.
static NSString *text(NSView *view) {
    [board clearContents];
    [view performSelector:@selector(selectAll:) withObject:nil];
    [view performSelector:@selector(copy:) withObject:nil];
    return [board stringForType:NSPasteboardTypeString] ?: @"";
}

static void collect(CALayer *layer, NSMutableArray *into) {
    [into addObject:layer];
    for (CALayer *sub in layer.sublayers) collect(sub, into);
}

// The frame Ghostty rendered, from the IOSurface its layer shows.
static BOOL picture(NSView *view, NSString *path) {
    NSMutableArray *layers = [NSMutableArray array];
    collect(view.layer, layers);
    for (CALayer *layer in layers) {
        id contents = layer.contents;
        if (!contents || CFGetTypeID((__bridge CFTypeRef)contents) != IOSurfaceGetTypeID()) continue;
        CIImage *image = [CIImage imageWithIOSurface:(__bridge IOSurfaceRef)contents];
        NSBitmapImageRep *rep = [[NSBitmapImageRep alloc] initWithCIImage:image];
        return [[rep representationUsingType:NSBitmapImageFileTypePNG properties:@{}] writeToFile:path atomically:YES];
    }
    return NO;
}

static void show(NSString *stream, NSString *key) {
    NSString *json = [[NSString alloc] initWithData:[NSJSONSerialization dataWithJSONObject:@{stream: key} options:0 error:nil]
                                           encoding:NSUTF8StringEncoding];
    [NSUserDefaults.standardUserDefaults setObject:json forKey:@"selectedWorkstreamTerminals"];
}

// When this process's log says it attached to KEY, and how.
static NSDate *attached(NSString *log, NSString *key, NSString **how) {  // The latest one.
    NSString *me = [NSString stringWithFormat:@" app[%d] stream=%@ ", getpid(), key];
    NSISO8601DateFormatter *format = [NSISO8601DateFormatter new];
    format.formatOptions = NSISO8601DateFormatWithInternetDateTime | NSISO8601DateFormatWithFractionalSeconds;
    for (int i = 0; i < 100; i++) {
        NSDate *found = nil;
        for (NSString *line in [[NSString stringWithContentsOfFile:log encoding:NSUTF8StringEncoding error:nil] ?: @""
                                   componentsSeparatedByString:@"\n"]) {
            NSRange at = [line rangeOfString:me];
            if (at.location == NSNotFound || ![line hasSuffix:@"socket attached"]) continue;
            *how = [line substringFromIndex:NSMaxRange(at)];
            found = [format dateFromString:[line substringToIndex:[line rangeOfString:@" "].location]];
        }
        if (found) return found;
        pump(0.05);
    }
    return nil;
}

// What the app logged about sending this terminal's size.
static NSString *sizeLine(NSString *log, NSString *key) {
    NSString *me = [NSString stringWithFormat:@" app[%d] stream=%@ meridian-host size ", getpid(), key];
    NSString *found = @"no size sent in the log";
    for (NSString *line in [[NSString stringWithContentsOfFile:log encoding:NSUTF8StringEncoding error:nil] ?: @""
                               componentsSeparatedByString:@"\n"]) {
        NSRange at = [line rangeOfString:me];
        if (at.location != NSNotFound) found = [@"size " stringByAppendingString:[line substringFromIndex:NSMaxRange(at)]];
    }
    return found;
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

static void run(void) {
    NSDictionary *env = NSProcessInfo.processInfo.environment;
    NSString *stream = env[@"PROBE_STREAM"], *title = env[@"PROBE_TITLE"], *out = env[@"PROBE_OUT"];
    NSString *round = env[@"PROBE_ROUND"], *go = env[@"PROBE_GO"], *seen = env[@"PROBE_SEEN"], *typed = env[@"PROBE_TYPE"];
    NSArray *keys = [env[@"PROBE_KEYS"] componentsSeparatedByString:@","];
    NSArray *pictures = [env[@"PROBE_PICTURES"] componentsSeparatedByString:@","];
    if ([NSPasteboard generalPasteboard] != board) fail(@"the private pasteboard is not in place");
    NSWindow *window = nil;
    for (int i = 0; i < 600 && !window; i++) {
        for (NSWindow *w in NSApp.windows) if ([w.identifier hasPrefix:@"dashboard"]) window = w;
        pump(0.2);
    }
    if (!window) {
        for (NSWindow *w in NSApp.windows) say([NSString stringWithFormat:@"window %@ '%@' visible %d", w.identifier, w.title, w.visible]);
        fail(@"no main window");
    }
    say([NSString stringWithFormat:@"app pid %d, executable %@", getpid(), NSBundle.mainBundle.executablePath]);
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
    [NSApp accessibilitySetValue:@YES forAttribute:@"AXEnhancedUserInterface"];
#pragma clang diagnostic pop
    // The same size on every opening, so the texts can be compared.
    [window setFrame:NSMakeRect(40, 40, 1500, 940) display:YES];
    BOOL picturesNow = go || [round isEqual:@"1"];
    show(stream, keys[0]);
    id row = nil;
    for (int i = 0; i < 600 && !row; i++) { row = find(window, title, 0); if (!row) pump(0.2); }
    if (!row) {
        dump(window, 0);
        fail(@"no row for the workstream");
    }
    [row accessibilityPerformPress];
    if (go) {
        // The first opening: the programs print only once the app shows them.
        for (int i = 0; i < 600 && terminals(window, NO).count < keys.count; i++) pump(0.1);
        pump(1);
        [@"" writeToFile:go atomically:YES encoding:NSUTF8StringEncoding error:nil];
        for (NSString *key in keys)
            for (int i = 0; i < 600 && ![NSFileManager.defaultManager fileExistsAtPath:[seen stringByAppendingFormat:@"/%@.done", key]]; i++) pump(0.1);
        pump(2);
    }
    // On a reopen the app attaches to every terminal of the workstream at once, shown or not. Note when each view
    // first holds text; which terminal a view belongs to is learned below, when each is shown. Reading the text
    // selects all of it, so this is left out where pictures are due, which should show nothing selected.
    NSMapTable *firstText = [NSMapTable strongToStrongObjectsMapTable], *lastEmpty = [NSMapTable strongToStrongObjectsMapTable];
    // PROBE_COMPLETE: text that only the end of one terminal's content holds; the time it appears is noted too.
    NSMapTable *complete = [NSMapTable strongToStrongObjectsMapTable];
    NSString *mark = env[@"PROBE_COMPLETE"];
    BOOL timing = !go && !picturesNow && ![env[@"PROBE_TIMING"] isEqual:@"no"];
    if (timing) {
        NSDate *start = NSDate.date;
        while ((firstText.count < keys.count || (mark.length && !complete.count)) && -start.timeIntervalSinceNow < 60) {
            for (NSView *view in terminals(window, NO)) {
                if ([firstText objectForKey:view] && (!mark.length || complete.count)) continue;
                NSDate *asked = NSDate.date;
                NSString *now = text(view);
                if (![firstText objectForKey:view]) {
                    if ([now stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet].length)
                        [firstText setObject:asked forKey:view];
                    else
                        [lastEmpty setObject:NSDate.date forKey:view];
                }
                if (mark.length && [now containsString:mark]) [complete setObject:asked forKey:view];
            }
            pump(0.001);
        }
    }
    NSView *previous = nil;
    for (NSString *key in keys) {
        if (previous) show(stream, key);
        BOOL pictureNow = picturesNow && [pictures containsObject:key];
        NSView *view = nil;
        NSDate *asked = NSDate.date;
        for (int i = 0; !view && -asked.timeIntervalSinceNow < 30; i++) {
            NSArray *visible = terminals(window, YES);
            if (visible.count == 1 && visible[0] != previous) view = visible[0];
            else pump(0.005);
            if (!view && i % 400 == 399) show(stream, key);  // Once more, in case the app reset the selection meanwhile.
        }
        if (!view) {
            say([NSString stringWithFormat:@"visible terminals %lu of %lu, selection %@", terminals(window, YES).count,
                 terminals(window, NO).count, [NSUserDefaults.standardUserDefaults stringForKey:@"selectedWorkstreamTerminals"]]);
            fail([@"no view shown for " stringByAppendingString:key]);
        }
        NSDate *appeared = [firstText objectForKey:view];
        if (appeared) {
            NSString *how = nil;
            NSDate *at = attached(env[@"PROBE_LOG"], key, &how);
            if (!at) fail([@"no attach in the log for " stringByAppendingString:key]);
            // The text appeared between the last read that found none and the read that found it.
            NSDate *empty = [lastEmpty objectForKey:view];
            say([NSString stringWithFormat:@"TIME %@ %.1f ms from the attach (%@) to the first text; none %.1f ms after it; %@",
                 key, [appeared timeIntervalSinceDate:at] * 1000, how, empty ? [empty timeIntervalSinceDate:at] * 1000 : -1.0,
                 sizeLine(env[@"PROBE_LOG"], key)]);
        } else if (timing) fail([@"no text seen in time for " stringByAppendingString:key]);
        NSDate *done = [complete objectForKey:view];
        if (done) {
            NSString *how = nil;
            NSDate *at = attached(env[@"PROBE_LOG"], key, &how);
            say([NSString stringWithFormat:@"COMPLETE %@ %.1f ms from the attach to the end of its content", key,
                 [done timeIntervalSinceDate:at] * 1000]);
        }
        if (pictureNow) {
            pump(1.5);
            NSString *path = [out stringByAppendingFormat:@"/%@-%@.png", round, key];
            say([NSString stringWithFormat:@"picture %@: %@", key, picture(view, path) ? path : @"no IOSurface found"]);
        }
        // Then the text has to stay the same for half a second.
        NSString *last = nil;
        NSDate *steady = nil;
        for (int i = 0; i < 300; i++) {
            NSString *now = text(view);
            if (![now isEqual:last]) { last = now; steady = NSDate.date; }
            else if (-steady.timeIntervalSinceNow > 0.5) break;
            pump(0.05);
        }
        previous = view;
        [last writeToFile:[out stringByAppendingFormat:@"/%@-%@.txt", round, key] atomically:YES encoding:NSUTF8StringEncoding error:nil];
        say([NSString stringWithFormat:@"read %@: %lu characters, %lu lines", key, last.length,
             [last componentsSeparatedByString:@"\n"].count]);
        if (typed.length) {
            [window makeFirstResponder:view];
            pump(0.3);
            type(window, [NSString stringWithFormat:@"%@ %@\r", typed, key]);
            pump(1);
        }
    }
    say(@"done");
    exit(0);
}

__attribute__((constructor)) static void start(void) {
    // Only the app itself is probed, not the tools it starts.
    unsetenv("DYLD_INSERT_LIBRARIES");
    board = class_createInstance(ProbeBoard.class, 0);  // NSPasteboard's own allocation would ask the server.
    method_setImplementation(class_getClassMethod(NSPasteboard.class, @selector(generalPasteboard)), (IMP)probeBoard);
    // The throwaway copy must not ask the owner for notifications.
    Method ask = class_getInstanceMethod(UNUserNotificationCenter.class, @selector(requestAuthorizationWithOptions:completionHandler:));
    method_setImplementation(ask, imp_implementationWithBlock(^(id center, NSUInteger options, void (^reply)(BOOL, NSError *)) { reply(NO, nil); }));
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
        // A timer, so the main queue keeps draining while the probe waits.
        [NSTimer scheduledTimerWithTimeInterval:0 repeats:NO block:^(NSTimer *t) { run(); }];
    });
}
