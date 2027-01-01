#import <Foundation/Foundation.h>
pid_t ForegroundPID(void);
void SkipAnimationWaits(void);

BOOL SendCommandKey(NSString * _Nonnull key);
BOOL SendControlText(NSString * _Nonnull text);
BOOL SendLabTaps(double x, double y, int count);
BOOL SendLabStroke(NSArray<NSArray<NSNumber *> *> * _Nonnull points, double lift);
BOOL SendLabDrag(double x, double y, double endX, double endY);

typedef NSData * _Nullable (^LabJPEGReader)(void);
LabJPEGReader _Nullable LabMakeReader(void);
NSData * _Nullable LabScreenshotJPEG(void);
BOOL ScreenUnlocked(void);
id _Nullable ActiveApplication(pid_t pid);
NSArray * _Nullable InputApplications(void);
BOOL KeyboardFocus(id _Nonnull node);
