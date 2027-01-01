#import <UIKit/UIKit.h>

// Xcode's prebuilt host cannot acquire our linked simulator entitlements.
// The XCTest bootstrap ABI is private. Recheck this path on Xcode updates.
extern void _XCTestMain(id, id, id, id);

@interface ControlView : UIViewController
@property(nonatomic,strong) UIImageView *mark;
@property(nonatomic,strong) UILabel *status;
@end

@implementation ControlView
- (void)viewDidLoad {
    [super viewDidLoad];
    self.view.backgroundColor = UIColor.systemBackgroundColor;
    self.mark = [[UIImageView alloc] initWithImage:[UIImage imageNamed:@"ControlMark"]];
    self.mark.contentMode = UIViewContentModeScaleAspectFit;
    self.status = [UILabel new];
    self.status.text = @"Connecting…";
    self.status.font = [UIFont preferredFontForTextStyle:UIFontTextStyleHeadline];
    self.status.adjustsFontForContentSizeCategory = YES;
    self.status.textColor = UIColor.secondaryLabelColor;
    self.status.textAlignment = NSTextAlignmentCenter;
    self.status.numberOfLines = 0;
    UIStackView *stack = [[UIStackView alloc] initWithArrangedSubviews:@[self.mark, self.status]];
    stack.axis = UILayoutConstraintAxisVertical;
    stack.alignment = UIStackViewAlignmentCenter;
    stack.spacing = 14;
    stack.translatesAutoresizingMaskIntoConstraints = NO;
    [self.view addSubview:stack];
    [NSLayoutConstraint activateConstraints:@[
        [stack.centerXAnchor constraintEqualToAnchor:self.view.centerXAnchor],
        [stack.centerYAnchor constraintEqualToAnchor:self.view.centerYAnchor],
        [stack.widthAnchor constraintEqualToAnchor:self.view.layoutMarginsGuide.widthAnchor],
        [self.mark.widthAnchor constraintEqualToConstant:112],
        [self.mark.heightAnchor constraintEqualToConstant:112]
    ]];
    [NSNotificationCenter.defaultCenter addObserver:self selector:@selector(connected:)
        name:@"ControlRelayConnected" object:nil];
    if (!UIAccessibilityIsReduceMotionEnabled()) {
        self.mark.transform = CGAffineTransformMakeScale(0.88, 0.88);
        [UIView animateWithDuration:0.45 delay:0 options:UIViewAnimationOptionCurveEaseOut
            animations:^{ self.mark.transform = CGAffineTransformIdentity; } completion:nil];
    }
}

- (void)connected:(NSNotification *)note {
    self.status.text = @"Connected";
}
@end

@interface ControlScene : UIResponder <UIWindowSceneDelegate>
@property(nonatomic,strong) UIWindow *window;
@end

@implementation ControlScene
- (void)scene:(UIScene *)scene willConnectToSession:(UISceneSession *)session
      options:(UISceneConnectionOptions *)options {
    self.window = [[UIWindow alloc] initWithWindowScene:(UIWindowScene *)scene];
    self.window.rootViewController = [ControlView new];
    [self.window makeKeyAndVisible];
}
@end

@interface ControlHost : UIResponder <UIApplicationDelegate>
@end

@implementation ControlHost
- (UISceneConfiguration *)application:(UIApplication *)app
    configurationForConnectingSceneSession:(UISceneSession *)session
    options:(UISceneConnectionOptions *)options {
    UISceneConfiguration *config = [[UISceneConfiguration alloc] initWithName:nil
                                                              sessionRole:session.role];
    config.delegateClass = ControlScene.class;
    return config;
}

- (BOOL)application:(UIApplication *)app didFinishLaunchingWithOptions:(NSDictionary *)options {
    NSURL *status = [[NSFileManager.defaultManager URLsForDirectory:NSLibraryDirectory
        inDomains:NSUserDomainMask].firstObject URLByAppendingPathComponent:@"startup-status"];
    [@"launched" writeToURL:status atomically:YES encoding:NSUTF8StringEncoding error:nil];
    NSString *bundle = [NSBundle.mainBundle.builtInPlugInsPath
        stringByAppendingPathComponent:@"ControlTests.xctest"];
    setenv("XCTestBundlePath", bundle.fileSystemRepresentation, 1);
    // Run off the main dispatch queue so UIKit can deliver its APNs callbacks
    // while XCTest is pumping the main run loop.
    [NSTimer scheduledTimerWithTimeInterval:0.3 repeats:NO block:^(NSTimer *timer) {
        [@"bootstrap" writeToURL:status atomically:YES encoding:NSUTF8StringEncoding error:nil];
        _XCTestMain(nil, nil, nil, nil);
        exit(0);
    }];
    return YES;
}
@end

int main(int argc, char **argv) {
    @autoreleasepool {
        return UIApplicationMain(argc, argv, nil, NSStringFromClass(ControlHost.class));
    }
}
