#import "Foreground.h"
#import <XCTest/XCTest.h>

// Private XCTest queries. Keep OS-dependent selectors out of the command loop.
@interface NSObject (RunnerQueries)
+ (id)defaultWorkspace;
- (NSArray *)allInstalledApplications;
- (id)accessibilityInterface;
- (NSArray *)activeApplications;
- (pid_t)processID;
@end

pid_t ForegroundPID(void) {
    @try {
        id interface = [XCUIDevice.sharedDevice accessibilityInterface];
        id front = [[interface activeApplications] firstObject];
        return [[front valueForKey:@"processIdentifier"] intValue];
    } @catch (NSException *exception) { return 0; }
}

pid_t BundlePID(NSString *identifier) {
    @try {
        return [[[XCUIApplication alloc] initWithBundleIdentifier:identifier] processID];
    } @catch (NSException *exception) { return 0; }
}

// The system's synthesis path avoids an element lookup and XCTest's idle wait.
@interface XCPointerEventPath : NSObject
- (instancetype)initForTextInput;
- (void)typeText:(NSString *)text atOffset:(double)offset typingSpeed:(unsigned long long)speed shouldRedact:(BOOL)redact;
- (instancetype)initForTouchAtPoint:(CGPoint)p offset:(NSTimeInterval)t;
- (void)pressDownAtOffset:(NSTimeInterval)t;
- (void)moveToPoint:(CGPoint)p atOffset:(NSTimeInterval)t;
- (void)liftUpAtOffset:(NSTimeInterval)t;
@end
@interface XCSynthesizedEventRecord : NSObject
- (instancetype)initWithName:(NSString *)name;
- (void)addPointerEventPath:(XCPointerEventPath *)path;
- (BOOL)synthesizeWithError:(NSError **)error;
@end

BOOL SendTap(double x, double y) {
    @try {
        XCPointerEventPath *path = [[NSClassFromString(@"XCPointerEventPath") alloc]
            initForTouchAtPoint:CGPointMake(x, y) offset:0];
        [path pressDownAtOffset:0];
        [path liftUpAtOffset:0.05];
        XCSynthesizedEventRecord *record =
            [[NSClassFromString(@"XCSynthesizedEventRecord") alloc] initWithName:@"Tap"];
        [record addPointerEventPath:path];
        return [record synthesizeWithError:NULL];
    } @catch (NSException *exception) { return NO; }
}

#import <objc/runtime.h>

// Inside this test process only. Take the next frame even on animated screens.
void SkipAnimationWaits(void) {
    Class process = NSClassFromString(@"XCUIApplicationProcess");
    for (NSString *name in @[@"waitForQuiescenceIncludingAnimationsIdle:",
                             @"waitForQuiescenceIncludingAnimationsIdle:isPreEvent:"]) {
        Method method = class_getInstanceMethod(process, NSSelectorFromString(name));
        if (method && method_getNumberOfArguments(method) == 3)
            method_setImplementation(method, imp_implementationWithBlock(^(id app, BOOL animations) {}));
        if (method && method_getNumberOfArguments(method) == 4)
            method_setImplementation(method, imp_implementationWithBlock(^(id app, BOOL animations, BOOL before) {}));
    }
}

#if TARGET_OS_SIMULATOR || ATTENDED_PROFILE
@interface NSObject (LabEventSynthesizer)
- (id)eventSynthesizer;
- (void)synthesizeEvent:(XCSynthesizedEventRecord *)record completion:(void (^)(BOOL, NSError *))completion;
@end

// Measure through the completion callback, not just submission. No retry on failure.
static BOOL AwaitLabEvent(XCSynthesizedEventRecord *record, double duration) {
    id sender = [XCUIDevice.sharedDevice eventSynthesizer];
    if (![sender respondsToSelector:@selector(synthesizeEvent:completion:)]) return NO;
    dispatch_semaphore_t finished = dispatch_semaphore_create(0);
    __block BOOL success = NO;
    [sender synthesizeEvent:record completion:^(BOOL ok, NSError *error) {
        success = ok && !error;
        dispatch_semaphore_signal(finished);
    }];
    double deadline = NSProcessInfo.processInfo.systemUptime + 4 + duration;
    while (dispatch_semaphore_wait(finished, DISPATCH_TIME_NOW) != 0) {
        if (NSProcessInfo.processInfo.systemUptime >= deadline) return NO;
        [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.002]];
    }
    return success;
}

// Submit the whole string through the same bounded completion path as taps.
BOOL SendControlText(NSString *text) {
    @try {
        XCPointerEventPath *path = [[NSClassFromString(@"XCPointerEventPath") alloc] initForTextInput];
        [path typeText:text atOffset:0 typingSpeed:60 shouldRedact:YES];
        XCSynthesizedEventRecord *record = [[NSClassFromString(@"XCSynthesizedEventRecord") alloc] initWithName:@"Text"];
        [record addPointerEventPath:path];
        return AwaitLabEvent(record, 0);
    } @catch (NSException *error) { return NO; }
}

// One complete tap or an explicitly requested same-target double tap.
// Never combine independent targets or cross a visual decision boundary.
BOOL SendLabTaps(double x, double y, int count) {
    if (count != 1 && count != 2) return NO;
    @try {
        XCSynthesizedEventRecord *record = [[NSClassFromString(@"XCSynthesizedEventRecord") alloc]
            initWithName:@"Lab taps"];
        for (int i=0; i<count; ++i) {
            double t = i * 0.24;
            XCPointerEventPath *path = [[NSClassFromString(@"XCPointerEventPath") alloc]
                initForTouchAtPoint:CGPointMake(x, y) offset:t];
            [path pressDownAtOffset:t];
            [path liftUpAtOffset:t+0.05];
            [record addPointerEventPath:path];
        }
        return AwaitLabEvent(record, 0);
    } @catch (NSException *e) { return NO; }
}

BOOL SendLabStroke(NSArray<NSArray<NSNumber *> *> *points, double lift) {
    @try {
        XCPointerEventPath *path = [[NSClassFromString(@"XCPointerEventPath") alloc]
            initForTouchAtPoint:CGPointMake(points[0][0].doubleValue, points[0][1].doubleValue) offset:0];
        [path pressDownAtOffset:0];
        for (NSUInteger i = 1; i < points.count; i++) {
            NSArray<NSNumber *> *p = points[i];
            [path moveToPoint:CGPointMake(p[0].doubleValue, p[1].doubleValue) atOffset:p[2].doubleValue];
        }
        [path liftUpAtOffset:lift];
        XCSynthesizedEventRecord *record = [[NSClassFromString(@"XCSynthesizedEventRecord") alloc]
            initWithName:@"Timed contact"];
        [record addPointerEventPath:path];
        return AwaitLabEvent(record, lift);
    } @catch (NSException *exception) { return NO; }
}

// A single timed contact. Slow the last samples and hold briefly to avoid a fling.
BOOL SendLabDrag(double x, double y, double endX, double endY, int milliseconds, BOOL asynchronous, BOOL spaced) {
    @try {
        const double scale = milliseconds / 380.0;
        XCPointerEventPath *path = [[NSClassFromString(@"XCPointerEventPath") alloc]
            initForTouchAtPoint:CGPointMake(x, y) offset:0];
        [path pressDownAtOffset:0];
        // Preserve move spacing and a pause before lift on shorter paths.
        int steps = spaced ? (milliseconds == 250 ? 6 : milliseconds == 180 ? 3 : milliseconds == 120 ? 2 : 12) : 12;
        for (int i = 1; i <= steps; ++i) {
            double t = (double)i / steps, fraction = t * (2 - t);
            CGPoint point = CGPointMake(x + (endX - x) * fraction, y + (endY - y) * fraction);
            double offset = spaced ? 0.02 + 0.02 * i : (0.02 + 0.24 * t) * scale;
            [path moveToPoint:point atOffset:offset];
        }
        [path liftUpAtOffset:0.38 * scale];
        XCSynthesizedEventRecord *record =
            [[NSClassFromString(@"XCSynthesizedEventRecord") alloc] initWithName:@"Lab drag"];
        [record addPointerEventPath:path];
        return asynchronous ? AwaitLabEvent(record, 0) : [record synthesizeWithError:NULL];
    } @catch (NSException *exception) { NSLog(@"LabDrag %@", exception.name); return NO; }
}
#endif

#if TARGET_OS_SIMULATOR
BOOL LabMoving(const uint8_t *a, const uint8_t *b, size_t count) {
    int changed = 0;
    for (size_t i = 0; i + 3 < count; i += 4) {
        if (abs(a[i] - b[i]) >= 16 || abs(a[i+1] - b[i+1]) >= 16 ||
            abs(a[i+2] - b[i+2]) >= 16) {
            if (++changed >= 8) return YES;
        }
    }
    return NO;
}
#endif

#if ATTENDED_PROFILE
// XCTest test-manager JPEG path used by WebDriverAgent's MJPEG service.
// Only in development runners. Fail closed if the installed XCTest differs.
@interface NSObject (LabImageRequest)
+ (id)sharedSession;
- (id)daemonProxy;
- (long long)displayID;
- (id)initWithUniformTypeIdentifier:(NSString *)type compressionQuality:(CGFloat)quality;
- (id)initWithScreenID:(long long)screen rect:(CGRect)rect encoding:(id)encoding;
- (void)_XCT_requestScreenshot:(id)request withReply:(void (^)(id,NSError *))reply;
- (NSData *)data;
@end

static BOOL RequestOn(id proxy, long long display, void (^completion)(NSData *)) {
    @try {
        id format = [[NSClassFromString(@"XCTImageEncoding") alloc]
            initWithUniformTypeIdentifier:@"public.jpeg" compressionQuality:0.55];
        if (!format || !proxy) return NO;
        id request = [[NSClassFromString(@"XCTScreenshotRequest") alloc]
            initWithScreenID:display rect:CGRectNull encoding:format];
        if (!request) return NO;
        [proxy _XCT_requestScreenshot:request withReply:^(id reply, NSError *err) {
            completion(!err && [reply respondsToSelector:@selector(data)] ? [reply data] : nil);
        }];
        return YES;
    } @catch (NSException *e) { return NO; }
}

LabJPEGReader LabMakeReader(void) {
    @try {
        if (!NSThread.isMainThread) return nil;
        id proxy = [[NSClassFromString(@"XCTRunnerDaemonSession") sharedSession] daemonProxy];
        if (![proxy respondsToSelector:@selector(_XCT_requestScreenshot:withReply:)]) return nil;
        long long display = [XCUIScreen.mainScreen displayID];
#if ACTIVITY_SIM || TARGET_OS_SIMULATOR
        BOOL simulateTimeout = [NSProcessInfo.processInfo.arguments containsObject:@"--queue-timeout"];
#endif
        return ^NSData *(void) {
            if (NSThread.isMainThread || getenv("CONTROL_REVOKED")) return nil;
            __block NSData *result = nil;
            dispatch_semaphore_t ready = dispatch_semaphore_create(0);
            if (!RequestOn(proxy, display, ^(NSData *data) {
#if ACTIVITY_SIM || TARGET_OS_SIMULATOR
                if (simulateTimeout) return;
#endif
                result = data;
                dispatch_semaphore_signal(ready);
            })) return nil;
            if (dispatch_semaphore_wait(ready, dispatch_time(DISPATCH_TIME_NOW, 2*NSEC_PER_SEC))) return nil;
            return result;
        };
    } @catch (NSException *e) { return nil; }
}
NSData *LabScreenshotJPEG(void) {
    @try {
        id proxy = [[NSClassFromString(@"XCTRunnerDaemonSession") sharedSession] daemonProxy];
        id format = [[NSClassFromString(@"XCTImageEncoding") alloc]
            initWithUniformTypeIdentifier:@"public.jpeg" compressionQuality:0.55];
        if (!format || !proxy) return nil;
        id request = [[NSClassFromString(@"XCTScreenshotRequest") alloc]
            initWithScreenID:[XCUIScreen.mainScreen displayID] rect:CGRectNull encoding:format];
        if (!request) return nil;
        __block NSData *result = nil;
        dispatch_semaphore_t ready = dispatch_semaphore_create(0);
        [proxy _XCT_requestScreenshot:request withReply:^(id reply, NSError *err) {
            if (!err && [reply respondsToSelector:@selector(data)]) result = [reply data];
            dispatch_semaphore_signal(ready);
        }];
        if (dispatch_semaphore_wait(ready, dispatch_time(DISPATCH_TIME_NOW, 2*NSEC_PER_SEC))) return nil;
        return result;
    } @catch (NSException *e) { return nil; }
}
#endif

#import <notify.h>
// No cached unlock decision. A failed query cannot authorize a frame or input.
BOOL ScreenUnlocked(void) {
#if TARGET_OS_SIMULATOR
    return YES;
#else
    static int token = -1;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        if (notify_register_check("com.apple.springboard.lockstate", &token) != NOTIFY_STATUS_OK)
            token = -1;
    });
    uint64_t state = UINT64_MAX;
    return token >= 0 && notify_get_state(token, &state) == NOTIFY_STATUS_OK && state == 0;
#endif
}

@interface NSObject (FocusProcess)
- (id)applicationProcessTracker;
- (id)monitoredApplicationWithProcessIdentifier:(int)pid;
@end

// XCTest needs a process handle for role inspection and targeted typing.
// No bundle lookup and no comparison to an expected application.
id ActiveApplication(pid_t pid) {
    if (pid <= 0) return nil;
    @try {
        id ax = [XCUIDevice.sharedDevice accessibilityInterface];
        return [[ax applicationProcessTracker] monitoredApplicationWithProcessIdentifier:pid];
    } @catch (NSException *e) { return nil; }
}

NSArray *InputApplications(void) {
    @try {
        id ax = [XCUIDevice.sharedDevice accessibilityInterface];
        NSMutableArray *apps = [NSMutableArray array];
        for (id element in [ax activeApplications]) {
            id app = ActiveApplication([[element valueForKey:@"processIdentifier"] intValue]);
            if (app && ![apps containsObject:app]) [apps addObject:app];
        }
        return apps;
    } @catch (NSException *e) { return nil; }
}
BOOL KeyboardFocus(id node) {
    @try { return [[node valueForKey:@"hasKeyboardFocus"] boolValue]; }
    @catch (NSException *e) { return NO; }
}

// Best effort only. Some OS versions restrict LaunchServices enumeration.
NSArray *InstalledApplications(void) {
    NSMutableArray *rows = [NSMutableArray array];
    @try {
        id workspace = [NSClassFromString(@"LSApplicationWorkspace") defaultWorkspace];
        NSArray *apps = [workspace allInstalledApplications];
        for (id proxy in apps) {
            @try {
                NSString *identifier = [proxy valueForKey:@"applicationIdentifier"];
                NSString *name = [proxy valueForKey:@"localizedName"];
                NSString *kind = [proxy valueForKey:@"applicationType"];
                if (![kind isEqual:@"User"] && ![kind isEqual:@"System"]) continue;
                if (![identifier isKindOfClass:NSString.class] || !identifier.length ||
                    ![name isKindOfClass:NSString.class] || !name.length) continue;
                NSArray *tags = [proxy valueForKey:@"appTags"];
                if ([tags containsObject:@"hidden"]) continue;
                [rows addObject:@{@"name":name, @"bundle_id":identifier}];
            } @catch (NSException *exception) { continue; }
        }
    } @catch (NSException *exception) { return @[]; }
    return rows;
}
