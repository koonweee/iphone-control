#import <Foundation/Foundation.h>
pid_t ForegroundPID(void);
pid_t BundlePID(NSString * _Nonnull identifier);
BOOL SendTap(double x, double y);
void SkipAnimationWaits(void);

#if TARGET_OS_SIMULATOR || ATTENDED_PROFILE
BOOL LabMoving(const uint8_t * _Nonnull a, const uint8_t * _Nonnull b, size_t count);
BOOL SendControlText(NSString * _Nonnull text);
BOOL SendLabTaps(double x, double y, int count);
BOOL SendLabStroke(NSArray<NSArray<NSNumber *> *> * _Nonnull points, double lift);
BOOL SendLabDrag(double x, double y, double endX, double endY, int milliseconds, BOOL asynchronous, BOOL spaced);
#endif

#if ATTENDED_PROFILE
typedef NSData * _Nullable (^LabJPEGReader)(void);
LabJPEGReader _Nullable LabMakeReader(void);
NSData * _Nullable LabScreenshotJPEG(void);
#endif
BOOL ScreenUnlocked(void);
id _Nullable ActiveApplication(pid_t pid);
NSArray * _Nullable InputApplications(void);
BOOL KeyboardFocus(id _Nonnull node);
NSArray<NSDictionary<NSString *, NSString *> *> * _Nonnull InstalledApplications(void);
