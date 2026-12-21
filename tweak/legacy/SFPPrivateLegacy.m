/*
 * SFPPrivate.m — Clean-room iOS 5.1.1+ / armv7 tweak for The Sims FreePlay v5.26.1 Private Server.
 *
 * Features:
 *   1. Private Server Login (swizzles GKLocalPlayer & GKPlayer):
 *      - Native username/password login & registration against /private/login & /private/register
 *      - Unlocks Cloud Saves (10508/10509), Ad-Hoc Gifts (10480), and Party Boat neighbors (/private/friends)
 *   2. Native Playtime Store (swizzles SKProductsRequest, SKPayment, SKPaymentQueue, NSNumberFormatter):
 *      - Zero real money, zero Apple StoreKit requests
 *      - Displays every in-game Store bundle priced in Playtime Points ("250 PT", "FREE")
 *      - Earns Playtime Points automatically via /private/heartbeat while playing in foreground
 *      - Purchases deduct PT on server and verify via Cloudcell SubSync 89 (STORE_RECEIPT)
 *   3. Small draggable "SFP" button that opens a plain settings table
 *   4. Fast buy-mode catalog (SFPBuyCatalogLite.h), iPhone and iPad
 *
 * Build: MRC (-fno-objc-arc) for universal iOS 5.1.1 + iOS 6.1.6 + iOS 8.4.1 armv7 compatibility,
 *        pure <objc/runtime.h> swizzling (works via Cydia Substrate .deb OR LC_LOAD_DYLIB IPA injection).
 */

#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#import <QuartzCore/QuartzCore.h>
#import <StoreKit/StoreKit.h>
#import <GameKit/GameKit.h>
#import <CommonCrypto/CommonCryptor.h>
#import <CommonCrypto/CommonKeyDerivation.h>
#import <mach-o/nlist.h>
#import <objc/runtime.h>
#import <dlfcn.h>
#import <execinfo.h>
#import <fcntl.h>
#import <libkern/OSAtomic.h>
#import <mach/mach.h>
#import <mach-o/dyld.h>
#import <mach-o/loader.h>
#import <math.h>
#import <pthread.h>
#import <signal.h>
#import <stdio.h>
#import <stdlib.h>
#import <string.h>
#import <sys/sysctl.h>
#import <sys/ucontext.h>
#import <time.h>
#import <unistd.h>

#define SFP_TWEAK_VERSION "1.9.4"

static void SFPRequestWeatherReapply(void);

// Public community server. Set the URL to http://cdn.skum.eamobile.com for the DNS mode
// (LAN DNS + CA certificate), or to your own server's address.
static NSString *const kSFPDefaultServerURL = @"http://fp.idobyte.com";
static NSString *const kSFPPrefDirectMode   = @"sfp_priv_direct_mode";   // old saved default cleared
static NSString *const kSFPPrefServerURL    = @"sfp_priv_server_url";
static NSString *const kSFPPrefAuthToken    = @"sfp_priv_auth_token";
static NSString *const kSFPPrefAccountID    = @"sfp_priv_account_id";
static NSString *const kSFPPrefGCPlayerID   = @"sfp_priv_gc_player_id";
static NSString *const kSFPPrefUsername     = @"sfp_priv_username";
static NSString *const kSFPPrefDisplayName  = @"sfp_priv_display_name";
static NSString *const kSFPPrefUserRole     = @"sfp_priv_user_role";
static NSString *const kSFPPrefPoints       = @"sfp_priv_playtime_points";
static NSString *const kSFPPrefPlaySeconds  = @"sfp_priv_playtime_seconds";
static NSString *const kSFPPrefPtsPerMin    = @"sfp_priv_pts_per_min";
static NSString *const kSFPPrefPillNormX    = @"sfp_pill_norm_x";
static NSString *const kSFPPrefPillNormY    = @"sfp_pill_norm_y";
static NSString *const kSFPPref60FPS        = @"sfp_pref_60fps";
static NSString *const kSFPPrefVRAMSaver    = @"sfp_pref_vram_saver";
static NSString *const kSFPPrefTurboMode    = @"sfp_pref_turbo_mode";
static NSString *const kSFPPrefRenderScale  = @"sfp_pref_render_scale";

static void SFPUpdateServerRedirect(NSString *serverURL);

// Engine registry & weather forward declarations (implemented near engine hooks)
static int  SFPVramSaverMode(void);
static BOOL SFPComputeEffectiveDiscardMips(void);
static void SFPSetVramSaverMode(int mode);
static int  SFPTurboMode(void);
static BOOL SFPComputeEffectiveTurboMode(void);
static void SFPSetTurboMode(int mode);
static int  SFPRenderScaleMode(void);
static float SFPEffectiveContentScaleFloat(void);
static void SFPSetRenderScaleMode(int mode);
static NSString *SFPServerWeatherDisplayText(void);
static void SFPApplyServerWorldWeather(BOOL enabled, NSString *weather, NSString *tod, NSInteger rev);

static BOOL SFPCStringEqual(const char *a, const char *b) {
    if (!a || !b) return NO;
    while (*a && (*a == *b)) {
        a++;
        b++;
    }
    return (*a == *b);
}

static NSString *SFPJsonStr(NSDictionary *d, NSString *k, NSString *defVal) {
    if (![d isKindOfClass:[NSDictionary class]] || !k) return defVal;
    id v = [d objectForKey:k];
    return [v isKindOfClass:[NSString class]] ? (NSString *)v : defVal;
}

static NSInteger SFPJsonInt(NSDictionary *d, NSString *k, NSInteger defVal) {
    if (![d isKindOfClass:[NSDictionary class]] || !k) return defVal;
    id v = [d objectForKey:k];
    if ([v isKindOfClass:[NSNumber class]] || [v isKindOfClass:[NSString class]]) {
        return [v integerValue];
    }
    return defVal;
}

static BOOL SFPJsonBool(NSDictionary *d, NSString *k) {
    if (![d isKindOfClass:[NSDictionary class]] || !k) return NO;
    id v = [d objectForKey:k];
    if ([v isKindOfClass:[NSNumber class]] || [v isKindOfClass:[NSString class]]) {
        return [v boolValue];
    }
    return NO;
}

static char kSFPRequestedProductIDsKey;
static char kSFPCancelledRequestKey;
static NSBundle *sSFPMainBundle = nil;
static CFAbsoluteTime sSFPLaunchTime = 0.0;
static BOOL sSFPIsLegacyIOS6 = NO;
static CADisplayLink *sSFPTrackedDisplayLink = nil;
static volatile BOOL sSFP60FPSEnabled = NO;
static volatile int32_t sSFPCachedVramMode = -1;
static volatile int32_t sSFPCachedTurboMode = -1;
static volatile int32_t sSFPCachedRenderScale = -1;
static float sSFPNativeScreenScale = 0.0f;
static BOOL sSFPLeanCacheConfigured = NO;
static Class sSFPEAGLLayerClass = Nil;
static double sSFPFramePaceLastPresent = 0.0;
static pthread_mutex_t sSFPDisplayLinkLock = PTHREAD_MUTEX_INITIALIZER;
static int sSFPEngineNCPU = 1;
static uint64_t sSFPEnginePhysMem = 0;

static void SFPInitHardwareCaps(void) {
    int ncpu = 1;
    size_t ncpuSz = sizeof(ncpu);
    if (sysctlbyname("hw.ncpu", &ncpu, &ncpuSz, NULL, 0) == 0 && ncpu >= 1) {
        sSFPEngineNCPU = ncpu;
    } else {
        sSFPEngineNCPU = 1;
    }
    uint64_t mem = 0;
    size_t memSz = sizeof(mem);
    if (sysctlbyname("hw.memsize", &mem, &memSz, NULL, 0) != 0 || mem == 0) {
        uint32_t phys32 = 0;
        size_t pSz = sizeof(phys32);
        if (sysctlbyname("hw.physmem", &phys32, &pSz, NULL, 0) == 0 && phys32 > 0) {
            mem = (uint64_t)phys32;
        }
    }
    sSFPEnginePhysMem = mem;
}

static BOOL SFPDefault60FPSForHardware(void) {
    return (sSFPEngineNCPU >= 2 && sSFPEnginePhysMem >= 805306368ULL);
}

static BOOL SFPIs60FPSEnabled(void) {
    id val = [[NSUserDefaults standardUserDefaults] objectForKey:kSFPPref60FPS];
    if (val != nil && [val respondsToSelector:@selector(boolValue)]) {
        return [val boolValue];
    }
    return SFPDefault60FPSForHardware();
}

static void SFPSet60FPSEnabled(BOOL enabled) {
    sSFP60FPSEnabled = enabled;
    if (enabled) {
        sSFPFramePaceLastPresent = 0.0;
    }
    OSMemoryBarrier();
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    [ud setObject:[NSNumber numberWithBool:enabled] forKey:kSFPPref60FPS];
    [ud synchronize];
    pthread_mutex_lock(&sSFPDisplayLinkLock);
    CADisplayLink *dl = [sSFPTrackedDisplayLink retain];
    pthread_mutex_unlock(&sSFPDisplayLinkLock);
    if (dl != nil) {
        NSInteger targetInterval = enabled ? 1 : 2;
        if ([NSThread isMainThread]) {
            [dl setFrameInterval:targetInterval];
        } else {
            dispatch_async(dispatch_get_main_queue(), ^{
                [dl setFrameInterval:targetInterval];
            });
        }
        [dl release];
    }
}

@implementation CADisplayLink (SFP60FPS)
+ (CADisplayLink *)sfp_displayLinkWithTarget:(id)target selector:(SEL)sel {
    CADisplayLink *dl = [self sfp_displayLinkWithTarget:target selector:sel];
    if (dl && sel) {
        const char *sname = sel_getName(sel);
        if (sname && SFPCStringEqual(sname, "onDisplayLink")) {
            pthread_mutex_lock(&sSFPDisplayLinkLock);
            sSFPTrackedDisplayLink = dl;
            pthread_mutex_unlock(&sSFPDisplayLinkLock);
            if (!sSFP60FPSEnabled && [dl respondsToSelector:@selector(setFrameInterval:)]) {
                [dl setFrameInterval:2];
            }
        }
    }
    return dl;
}
- (void)sfp_setFrameInterval:(NSInteger)interval {
    if (interval == 1 || interval == 2) {
        pthread_mutex_lock(&sSFPDisplayLinkLock);
        if (sSFPTrackedDisplayLink == nil) {
            sSFPTrackedDisplayLink = self;
        }
        BOOL isTracked = (self == sSFPTrackedDisplayLink);
        pthread_mutex_unlock(&sSFPDisplayLinkLock);
        if (isTracked) {
            interval = sSFP60FPSEnabled ? 1 : 2;
        }
    }
    [self sfp_setFrameInterval:interval];
}
- (void)sfp_removeFromRunLoop:(NSRunLoop *)runloop forMode:(NSString *)mode {
    pthread_mutex_lock(&sSFPDisplayLinkLock);
    if (self == sSFPTrackedDisplayLink) {
        sSFPTrackedDisplayLink = nil;
    }
    pthread_mutex_unlock(&sSFPDisplayLinkLock);
    [self sfp_removeFromRunLoop:runloop forMode:mode];
}
- (void)sfp_invalidate {
    pthread_mutex_lock(&sSFPDisplayLinkLock);
    if (self == sSFPTrackedDisplayLink) {
        sSFPTrackedDisplayLink = nil;
    }
    pthread_mutex_unlock(&sSFPDisplayLinkLock);
    [self sfp_invalidate];
}
@end

static float SFPGetNativeScreenScale(void) {
    if (sSFPNativeScreenScale >= 1.0f) {
        return sSFPNativeScreenScale;
    }
    if ([NSThread isMainThread]) {
        UIScreen *scr = [UIScreen mainScreen];
        float s = scr ? (float)[scr scale] : 1.0f;
        if (s < 1.0f) s = 1.0f;
        sSFPNativeScreenScale = s;
        return s;
    }
    return 1.0f;
}

static NSString *SFPEAGLConst(const char *symName, NSString *fallback) {
    NSString * const *ptr = (NSString * const *)dlsym(RTLD_DEFAULT, symName);
    if (ptr && *ptr) {
        return *ptr;
    }
    return fallback;
}

@interface UIView (SFPGLScale)
- (void)sfp_setContentScaleFactor:(CGFloat)scale;
@end

@implementation UIView (SFPGLScale)
- (void)sfp_setContentScaleFactor:(CGFloat)scale {
    if (sSFPEAGLLayerClass && [self.layer isKindOfClass:sSFPEAGLLayerClass]) {
        float eff = SFPEffectiveContentScaleFloat();
        if (eff > 0.5f) {
            scale = (CGFloat)eff;
        }
    }
    [self sfp_setContentScaleFactor:scale];
}
@end

@interface CALayer (SFPGLProps)
- (void)sfp_setContentsScale:(CGFloat)scale;
- (void)sfp_setDrawableProperties:(NSDictionary *)props;
@end

@implementation CALayer (SFPGLProps)
- (void)sfp_setContentsScale:(CGFloat)scale {
    float eff = SFPEffectiveContentScaleFloat();
    if (eff > 0.5f) {
        scale = (CGFloat)eff;
    }
    [self sfp_setContentsScale:scale];
}

- (void)sfp_setDrawableProperties:(NSDictionary *)props {
    float eff = SFPEffectiveContentScaleFloat();
    if (eff > 0.5f && [self respondsToSelector:@selector(setContentsScale:)]) {
        double diff = (double)self.contentsScale - (double)eff;
        if (diff < 0.0) diff = -diff;
        if (diff > 0.05) {
            [self setContentsScale:(CGFloat)eff];
        }
    }
    NSMutableDictionary *mut = props
        ? [NSMutableDictionary dictionaryWithDictionary:props]
        : [NSMutableDictionary dictionary];
    NSString *retKey = SFPEAGLConst("kEAGLDrawablePropertyRetainedBacking", @"EAGLDrawablePropertyRetainedBacking");
    [mut setObject:[NSNumber numberWithBool:NO] forKey:retKey];
    if (SFPComputeEffectiveTurboMode()) {
        NSString *fmtKey = SFPEAGLConst("kEAGLDrawablePropertyColorFormat", @"EAGLDrawablePropertyColorFormat");
        NSString *rgb565 = SFPEAGLConst("kEAGLColorFormatRGB565", @"EAGLColorFormatRGB565");
        [mut setObject:rgb565 forKey:fmtKey];
    }
    [self sfp_setDrawableProperties:mut];
}
@end

static void SFPSwizzleInstance(Class cls, SEL origSel, SEL swizSel) {
    if (!cls) return;
    Method orig = class_getInstanceMethod(cls, origSel);
    Method swiz = class_getInstanceMethod(cls, swizSel);
    if (!swiz) return;
    if (orig) {
        if (class_addMethod(cls, origSel, method_getImplementation(swiz), method_getTypeEncoding(swiz))) {
            class_replaceMethod(cls, swizSel, method_getImplementation(orig), method_getTypeEncoding(orig));
        } else {
            method_exchangeImplementations(orig, swiz);
        }
    } else {
        class_addMethod(cls, origSel, method_getImplementation(swiz), method_getTypeEncoding(swiz));
    }
}

static void SFPSwizzleClass(Class cls, SEL origSel, SEL swizSel) {
    if (!cls) return;
    Class meta = object_getClass((id)cls);
    SFPSwizzleInstance(meta, origSel, swizSel);
}

static UIWindow *SFPMainAppWindow(void) {
    if (![NSThread isMainThread]) {
        return nil;
    }
    UIApplication *app = [UIApplication sharedApplication];
    id<UIApplicationDelegate> appDel = [app delegate];
    if (appDel && [appDel respondsToSelector:@selector(window)]) {
        UIWindow *delWin = [appDel window];
        if (delWin && delWin.windowLevel == UIWindowLevelNormal) {
            return delWin;
        }
    }
    NSArray *wins = [app windows];
    for (UIWindow *w in wins) {
        if (w.windowLevel == UIWindowLevelNormal && !w.hidden) {
            return w;
        }
    }
    UIWindow *kw = [app keyWindow];
    if (kw && kw.windowLevel == UIWindowLevelNormal) {
        return kw;
    }
    return ([wins count] > 0) ? [wins objectAtIndex:0] : kw;
}

static UIViewController *SFPTopViewController(void) {
    if (![NSThread isMainThread]) {
        return nil;
    }
    UIWindow *win = SFPMainAppWindow();
    UIViewController *vc = [win rootViewController];
    while (vc && [vc presentedViewController]) {
        vc = [vc presentedViewController];
    }
    return vc;
}

static void SFPShowAlert(NSString *title, NSString *message) {
    dispatch_async(dispatch_get_main_queue(), ^{
        UIAlertView *av = [[UIAlertView alloc] initWithTitle:title
                                                     message:message
                                                    delegate:nil
                                           cancelButtonTitle:@"OK"
                                           otherButtonTitles:nil];
        [av show];
        [av release];
    });
}

// ============================================================================
// Forward declarations
// ============================================================================
@class SFPPrivateManager;
@class SFPLoginViewController;
@class SFPControlPanelViewController;
static BOOL SFPHasDownloadedDataPushDLC(void);
static int SFPClearStaleDLCStateFiles(void);
static void SFPTuneThumbnailCacheBudgetsIfReady(void);

// ============================================================================
// Synthetic StoreKit & GameKit Objects (zero private _internal dereferences)
// ============================================================================
static NSLocale *SFPPlaytimePriceLocale(void) {
    static NSLocale *loc = nil;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        // Genuine Apple NSCFLocale tagged with ISO-4217 test currency XTS (100% toll-free safe on iOS 6 & 8)
        loc = [[NSLocale localeWithLocaleIdentifier:@"en_US@currency=XTS"] retain];
    });
    return loc;
}

static BOOL SFPIsPlaytimeLocale(NSLocale *loc) {
    if (!loc) return NO;
    NSString *code = [loc objectForKey:NSLocaleCurrencyCode];
    if ([code isEqualToString:@"XTS"]) return YES;
    NSString *ident = [loc localeIdentifier];
    return (ident && [ident rangeOfString:@"XTS"].location != NSNotFound);
}

@interface SFPPlaytimeProduct : SKProduct {
    NSString *_sfpProductId;
    NSString *_sfpTitle;
    NSString *_sfpDescription;
    NSDecimalNumber *_sfpPrice;
    NSLocale *_sfpLocale;
}
- (id)initWithProductId:(NSString *)pid title:(NSString *)title desc:(NSString *)desc points:(NSInteger)pts;
@end

@implementation SFPPlaytimeProduct
- (id)initWithProductId:(NSString *)pid title:(NSString *)title desc:(NSString *)desc points:(NSInteger)pts {
    self = [super init];
    if (self) {
        _sfpProductId = [pid copy];
        _sfpTitle = [title copy];
        _sfpDescription = [desc copy];
        _sfpPrice = [[NSDecimalNumber decimalNumberWithString:[NSString stringWithFormat:@"%ld", (long)pts]] retain];
        _sfpLocale = [SFPPlaytimePriceLocale() retain];
    }
    return self;
}
- (void)dealloc {
    [_sfpProductId release];
    [_sfpTitle release];
    [_sfpDescription release];
    [_sfpPrice release];
    [_sfpLocale release];
    [super dealloc];
}
- (NSString *)productIdentifier { return _sfpProductId; }
- (NSString *)localizedTitle { return _sfpTitle; }
- (NSString *)localizedDescription { return _sfpDescription; }
- (NSDecimalNumber *)price { return _sfpPrice; }
- (NSLocale *)priceLocale { return _sfpLocale; }
- (BOOL)isDownloadable { return NO; }
- (BOOL)downloadable { return NO; }
@end

@interface SFPPlaytimeProductsResponse : SKProductsResponse {
    NSArray *_sfpProducts;
    NSArray *_sfpInvalid;
}
- (id)initWithProducts:(NSArray *)products invalid:(NSArray *)invalid;
@end

@implementation SFPPlaytimeProductsResponse
- (id)initWithProducts:(NSArray *)products invalid:(NSArray *)invalid {
    self = [super init];
    if (self) {
        _sfpProducts = [products copy];
        _sfpInvalid = [invalid copy];
    }
    return self;
}
- (void)dealloc {
    [_sfpProducts release];
    [_sfpInvalid release];
    [super dealloc];
}
- (NSArray *)products { return _sfpProducts; }
- (NSArray *)invalidProductIdentifiers { return _sfpInvalid; }
@end

@interface SFPPlaytimePayment : SKMutablePayment {
    NSString *_sfpProductId;
    NSInteger _sfpQuantity;
    NSData *_sfpRequestData;
    NSString *_sfpAppUser;
}
- (id)initWithProductId:(NSString *)pid;
@end

@implementation SFPPlaytimePayment
- (id)initWithProductId:(NSString *)pid {
    self = [super init];
    if (self) {
        _sfpProductId = [pid copy];
        _sfpQuantity = 1;
    }
    return self;
}
- (void)dealloc {
    [_sfpProductId release];
    [_sfpRequestData release];
    [_sfpAppUser release];
    [super dealloc];
}
- (NSString *)productIdentifier { return _sfpProductId; }
- (void)setProductIdentifier:(NSString *)pid {
    if (_sfpProductId != pid) {
        [_sfpProductId release];
        _sfpProductId = [pid copy];
    }
}
- (NSInteger)quantity { return _sfpQuantity > 0 ? _sfpQuantity : 1; }
- (void)setQuantity:(NSInteger)q { _sfpQuantity = q > 0 ? q : 1; }
- (NSData *)requestData { return _sfpRequestData; }
- (void)setRequestData:(NSData *)d {
    if (_sfpRequestData != d) {
        [_sfpRequestData release];
        _sfpRequestData = [d copy];
    }
}
- (NSString *)applicationUsername { return _sfpAppUser; }
- (void)setApplicationUsername:(NSString *)u {
    if (_sfpAppUser != u) {
        [_sfpAppUser release];
        _sfpAppUser = [u copy];
    }
}
- (id)copyWithZone:(NSZone *)zone {
    SFPPlaytimePayment *cp = [[SFPPlaytimePayment allocWithZone:zone] initWithProductId:_sfpProductId];
    [cp setQuantity:_sfpQuantity];
    [cp setRequestData:_sfpRequestData];
    [cp setApplicationUsername:_sfpAppUser];
    return cp;
}
@end

@interface SFPPlaytimeTransaction : SKPaymentTransaction {
    SKPayment *_sfpPayment;
    SKPaymentTransactionState _sfpState;
    NSString *_sfpTxId;
    NSDate *_sfpDate;
    NSData *_sfpReceipt;
    NSError *_sfpError;
}
- (id)initWithPayment:(SKPayment *)payment
                state:(SKPaymentTransactionState)state
                 txId:(NSString *)txId
              receipt:(NSData *)receipt
                error:(NSError *)error;
- (void)updateState:(SKPaymentTransactionState)state
               txId:(NSString *)txId
            receipt:(NSData *)receipt
              error:(NSError *)error;
@end

@implementation SFPPlaytimeTransaction
- (id)initWithPayment:(SKPayment *)payment
                state:(SKPaymentTransactionState)state
                 txId:(NSString *)txId
              receipt:(NSData *)receipt
                error:(NSError *)error {
    self = [super init];
    if (self) {
        _sfpPayment = [payment retain];
        _sfpState = state;
        _sfpTxId = [txId copy];
        _sfpDate = [[NSDate date] retain];
        _sfpReceipt = [receipt copy];
        _sfpError = [error retain];
    }
    return self;
}
- (void)updateState:(SKPaymentTransactionState)state
               txId:(NSString *)txId
            receipt:(NSData *)receipt
              error:(NSError *)error {
    _sfpState = state;
    if (_sfpTxId != txId) {
        [_sfpTxId release];
        _sfpTxId = [txId copy];
    }
    if (_sfpReceipt != receipt) {
        [_sfpReceipt release];
        _sfpReceipt = [receipt copy];
    }
    if (_sfpError != error) {
        [_sfpError release];
        _sfpError = [error retain];
    }
    [_sfpDate release];
    _sfpDate = [[NSDate date] retain];
}
- (void)dealloc {
    [_sfpPayment release];
    [_sfpTxId release];
    [_sfpDate release];
    [_sfpReceipt release];
    [_sfpError release];
    [super dealloc];
}
- (SKPayment *)payment { return _sfpPayment; }
- (SKPaymentTransactionState)transactionState { return _sfpState; }
- (NSString *)transactionIdentifier { return _sfpTxId; }
- (NSDate *)transactionDate { return _sfpDate; }
- (NSData *)transactionReceipt { return _sfpReceipt; }
- (NSError *)error { return _sfpError; }
- (SKPaymentTransaction *)originalTransaction { return nil; }
- (NSArray *)downloads { return [NSArray array]; }
@end

@interface SFPPrivatePlayer : GKPlayer {
    NSString *_sfpPlayerId;
    NSString *_sfpAlias;
    NSString *_sfpDisplayName;
}
- (id)initWithPlayerId:(NSString *)pid alias:(NSString *)alias displayName:(NSString *)disp;
@end

@implementation SFPPrivatePlayer
- (id)initWithPlayerId:(NSString *)pid alias:(NSString *)alias displayName:(NSString *)disp {
    self = [super init];
    if (self) {
        _sfpPlayerId = [pid copy];
        _sfpAlias = [alias copy];
        _sfpDisplayName = [(disp.length ? disp : alias) copy];
    }
    return self;
}
- (void)dealloc {
    [_sfpPlayerId release];
    [_sfpAlias release];
    [_sfpDisplayName release];
    [super dealloc];
}
- (NSString *)playerID { return _sfpPlayerId; }
- (NSString *)alias { return _sfpAlias; }
- (NSString *)displayName { return _sfpDisplayName; }
- (BOOL)isFriend { return YES; }
@end

// ============================================================================
// Landscape-Aware Pass-Through HUD Overlay View (iOS 6 & iOS 8 compatible)
// ============================================================================
@interface SFPHUDOverlayView : UIView
@end

@implementation SFPHUDOverlayView
- (UIView *)hitTest:(CGPoint)point withEvent:(UIEvent *)event {
    UIView *hit = [super hitTest:point withEvent:event];
    return (hit == self) ? nil : hit;
}
@end

// ============================================================================
// 30 FPS pacing at buffer present
// ============================================================================
static BOOL sSFPRunLoopHooked = NO;
static int sSFPBuyHookCount = 0;   // 0 = stock store (other game build)
typedef BOOL (*SFPPresentRenderbufferFn)(id self, SEL _cmd, NSUInteger target);
static SFPPresentRenderbufferFn sOrigPresentRenderbuffer = NULL;

static BOOL sfp_presentRenderbuffer(id self, SEL _cmd, NSUInteger target) {
    // im::ThreadedRunLoop does not use CADisplayLink, so enforce 30 FPS pacing directly
    // at presentRenderbuffer: (target 31.0 ms so wakeups reliably hit every 2nd 60 Hz VSync).
    if (!sSFP60FPSEnabled && sSFPTrackedDisplayLink == nil && sSFPFramePaceLastPresent > 0.0) {
        double now = CACurrentMediaTime();
        double rem = (sSFPFramePaceLastPresent + 0.0310) - now;
        if (rem > 0.0005 && rem < 0.032) {
            int32_t sleepUs = (int32_t)(rem * 1000000.0);
            if (sleepUs > 0) {
                usleep((useconds_t)sleepUs);
            }
        }
    }
    BOOL ok = sOrigPresentRenderbuffer ? sOrigPresentRenderbuffer(self, _cmd, target) : NO;
    sSFPFramePaceLastPresent = CACurrentMediaTime();
    return ok;
}

// ============================================================================
// Async-Signal-Safe Crash Capture, Exception Logger & Auto-Upload Helpers
// ============================================================================
#define SFP_MAX_IMAGES 640
#define SFP_BREADCRUMB_SLOTS 24
#define SFP_BREADCRUMB_LEN 96
#define SFP_CRASH_STACK_SIZE 32768

typedef struct {
    uint32_t start;
    uint32_t end;
    uint32_t slide;
    char name[48];
} SFPImageEntry;

static SFPImageEntry sImageTable[SFP_MAX_IMAGES];
static uint32_t sImageCount = 0;
static char sCrashDirPath[512];
static char sDeviceModel[64] = "unknown";
static char sIOSVersion[32] = "";
static char sAppVersion[32] = "";
static char sCrashMetaHeader[1024];
static char sBreadcrumbs[SFP_BREADCRUMB_SLOTS][SFP_BREADCRUMB_LEN];
static volatile int sBreadcrumbSeq = 0;
static volatile int32_t sInCrashHandler = 0;
static uint8_t sCrashAltStack[SFP_CRASH_STACK_SIZE];
static NSUncaughtExceptionHandler *sPrevExceptionHandler = NULL;
static BOOL sCrashHandlersInstalled = NO;

static void SFPRecordBreadcrumbC(const char *tag, const char *detail) {
    unsigned int seq = (unsigned int)__sync_fetch_and_add(&sBreadcrumbSeq, 1);
    unsigned int idx = seq % (unsigned int)SFP_BREADCRUMB_SLOTS;
    char *slot = sBreadcrumbs[idx];
    size_t pos = 0;
    if (tag) {
        for (size_t i = 0; tag[i] && pos < 16; i++) {
            slot[pos++] = tag[i];
        }
    }
    if (pos + 2 < SFP_BREADCRUMB_LEN) {
        slot[pos++] = ':';
        slot[pos++] = ' ';
    }
    if (detail) {
        for (size_t i = 0; detail[i] && pos < SFP_BREADCRUMB_LEN - 1; i++) {
            char c = detail[i];
            slot[pos++] = (c == '\n' || c == '\r') ? ' ' : c;
        }
    }
    slot[pos] = '\0';
}

static void sfp_write_raw(int fd, const char *buf, size_t len) {
    size_t sent = 0;
    while (sent < len) {
        ssize_t n = write(fd, buf + sent, len - sent);
        if (n <= 0) break;
        sent += (size_t)n;
    }
}

static void sfp_write_str(int fd, const char *s) {
    if (!s) return;
    size_t len = 0;
    while (s[len]) len++;
    sfp_write_raw(fd, s, len);
}

static void sfp_write_hex32(int fd, uint32_t v) {
    static const char kHex[] = "0123456789abcdef";
    char buf[10];
    buf[0] = '0';
    buf[1] = 'x';
    for (int i = 7; i >= 0; i--) {
        buf[2 + i] = kHex[v & 0xFU];
        v >>= 4;
    }
    sfp_write_raw(fd, buf, 10);
}

static void sfp_write_u32(int fd, uint32_t v) {
    char tmp[16];
    int n = 0;
    if (v == 0) {
        sfp_write_raw(fd, "0", 1);
        return;
    }
    while (v > 0 && n < 15) {
        tmp[n++] = (char)('0' + (v % 10U));
        v /= 10U;
    }
    char out[16];
    for (int i = 0; i < n; i++) {
        out[i] = tmp[n - 1 - i];
    }
    sfp_write_raw(fd, out, (size_t)n);
}

static void sfp_write_i32(int fd, int v) {
    if (v < 0) {
        sfp_write_raw(fd, "-", 1);
        uint32_t uv = (uint32_t)(-(v + 1)) + 1U;
        sfp_write_u32(fd, uv);
    } else {
        sfp_write_u32(fd, (uint32_t)v);
    }
}

static const SFPImageEntry *sfp_find_image(uint32_t addr) {
    for (uint32_t i = 0; i < sImageCount; i++) {
        if (addr >= sImageTable[i].start && addr < sImageTable[i].end) {
            return &sImageTable[i];
        }
    }
    return NULL;
}

static void sfp_write_addr_sym(int fd, uint32_t addr) {
    sfp_write_hex32(fd, addr);
    const SFPImageEntry *img = sfp_find_image(addr);
    if (img) {
        uint32_t off = addr - img->start;
        uint32_t unslid = addr - img->slide;
        sfp_write_str(fd, " ");
        sfp_write_str(fd, img->name);
        sfp_write_str(fd, " + ");
        sfp_write_hex32(fd, off);
        sfp_write_str(fd, " (unslid ");
        sfp_write_hex32(fd, unslid);
        sfp_write_str(fd, ")");
    }
}

static const char *sfp_signal_name(int sig) {
    switch (sig) {
        case SIGSEGV: return "SIGSEGV";
        case SIGBUS:  return "SIGBUS";
        case SIGABRT: return "SIGABRT";
        case SIGILL:  return "SIGILL";
        case SIGFPE:  return "SIGFPE";
        case SIGTRAP: return "SIGTRAP";
        default:      return "SIGNAL";
    }
}

static void sfp_write_breadcrumbs(int fd) {
    sfp_write_str(fd, "\n--- BREADCRUMBS ---\n");
    unsigned int total = (unsigned int)sBreadcrumbSeq;
    unsigned int start = (total > (unsigned int)SFP_BREADCRUMB_SLOTS)
        ? (total - (unsigned int)SFP_BREADCRUMB_SLOTS)
        : 0U;
    for (unsigned int seq = start; seq < total; seq++) {
        const char *msg = sBreadcrumbs[seq % (unsigned int)SFP_BREADCRUMB_SLOTS];
        if (msg[0]) {
            sfp_write_str(fd, "[");
            sfp_write_u32(fd, seq);
            sfp_write_str(fd, "] ");
            sfp_write_str(fd, msg);
            sfp_write_str(fd, "\n");
        }
    }
}

static size_t sfp_append_u32_buf(char *dst, size_t pos, size_t maxLen, uint32_t v) {
    char tmp[16];
    int n = 0;
    if (v == 0) {
        if (pos + 1 < maxLen) dst[pos++] = '0';
        return pos;
    }
    while (v > 0 && n < 15) {
        tmp[n++] = (char)('0' + (v % 10U));
        v /= 10U;
    }
    for (int i = 0; i < n && pos + 1 < maxLen; i++) {
        dst[pos++] = tmp[n - 1 - i];
    }
    return pos;
}

static size_t sfp_append_str_buf(char *dst, size_t pos, size_t maxLen, const char *s) {
    if (!s) return pos;
    while (*s && pos + 1 < maxLen) {
        dst[pos++] = *s++;
    }
    return pos;
}

static void sfp_signal_handler(int sig, siginfo_t *info, void *uctx) {
    if (!OSAtomicCompareAndSwap32Barrier(0, 1, &sInCrashHandler)) {
        signal(sig, SIG_DFL);
        if (sig == SIGABRT) {
            pthread_kill(pthread_self(), sig);
        }
        return;
    }

    if (sCrashDirPath[0]) {
        char path[576];
        size_t pos = 0;
        pos = sfp_append_str_buf(path, pos, sizeof(path), sCrashDirPath);
        pos = sfp_append_str_buf(path, pos, sizeof(path), "/crash_");
        pos = sfp_append_u32_buf(path, pos, sizeof(path), (uint32_t)time(NULL));
        pos = sfp_append_str_buf(path, pos, sizeof(path), "_sig");
        pos = sfp_append_u32_buf(path, pos, sizeof(path), (uint32_t)(sig >= 0 ? sig : 0));
        pos = sfp_append_str_buf(path, pos, sizeof(path), ".txt");
        path[pos] = '\0';

        int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
        if (fd >= 0) {
            sfp_write_str(fd, sCrashMetaHeader);
            sfp_write_str(fd, "Crash-Time-Unix: ");
            sfp_write_u32(fd, (uint32_t)time(NULL));
            sfp_write_str(fd, "\nException-Type: ");
            sfp_write_str(fd, sfp_signal_name(sig));
            sfp_write_str(fd, " (sig=");
            sfp_write_i32(fd, sig);
            sfp_write_str(fd, ")\n");
            if (info) {
                sfp_write_str(fd, "Signal-Code: ");
                sfp_write_i32(fd, info->si_code);
                sfp_write_str(fd, "\nFault-Address: ");
                sfp_write_hex32(fd, (uint32_t)(uintptr_t)info->si_addr);
                sfp_write_str(fd, "\n");
            }

#if defined(__arm__) && !defined(__arm64__)
            if (uctx) {
                ucontext_t *uc = (ucontext_t *)uctx;
                if (uc->uc_mcontext) {
                    sfp_write_str(fd, "\n--- ARMv7 REGISTERS ---\n");
                    sfp_write_str(fd, "pc = ");
                    sfp_write_addr_sym(fd, uc->uc_mcontext->__ss.__pc);
                    sfp_write_str(fd, "\nlr = ");
                    sfp_write_addr_sym(fd, uc->uc_mcontext->__ss.__lr);
                    sfp_write_str(fd, "\nsp = ");
                    sfp_write_hex32(fd, uc->uc_mcontext->__ss.__sp);
                    sfp_write_str(fd, "  cpsr = ");
                    sfp_write_hex32(fd, uc->uc_mcontext->__ss.__cpsr);
                    sfp_write_str(fd, "\nes.exc = ");
                    sfp_write_hex32(fd, uc->uc_mcontext->__es.__exception);
                    sfp_write_str(fd, "  fsr = ");
                    sfp_write_hex32(fd, uc->uc_mcontext->__es.__fsr);
                    sfp_write_str(fd, "  far = ");
                    sfp_write_hex32(fd, uc->uc_mcontext->__es.__far);
                    sfp_write_str(fd, "\n");
                    for (int r = 0; r < 13; r++) {
                        sfp_write_str(fd, "r");
                        sfp_write_u32(fd, (uint32_t)r);
                        sfp_write_str(fd, (r < 10) ? "  = " : " = ");
                        sfp_write_hex32(fd, uc->uc_mcontext->__ss.__r[r]);
                        sfp_write_str(fd, ((r % 3) == 2 || r == 12) ? "\n" : "  ");
                    }
                }
            }
#endif

            sfp_write_str(fd, "\n--- CRASHING THREAD BACKTRACE ---\n");
            void *frames[48];
            int frameCount = backtrace(frames, 48);
            for (int i = 0; i < frameCount; i++) {
                sfp_write_str(fd, "#");
                sfp_write_u32(fd, (uint32_t)i);
                sfp_write_str(fd, " ");
                sfp_write_addr_sym(fd, (uint32_t)(uintptr_t)frames[i]);
                sfp_write_str(fd, "\n");
            }

            sfp_write_breadcrumbs(fd);
            close(fd);
        }
    }

    signal(sig, SIG_DFL);
    if (sig == SIGABRT) {
        pthread_kill(pthread_self(), sig);
    }
}

static void sfp_uncaught_exception_handler(NSException *exc) {
    if (sCrashDirPath[0] && exc) {
        NSAutoreleasePool *pool = [[NSAutoreleasePool alloc] init];
        NSMutableString *txt = [NSMutableString stringWithUTF8String:sCrashMetaHeader];
        if (!txt) txt = [NSMutableString string];
        [txt appendFormat:@"Crash-Time-Unix: %lu\n", (unsigned long)time(NULL)];
        [txt appendFormat:@"Exception-Type: NSException (%@)\n", [exc name] ?: @"Unknown"];
        [txt appendFormat:@"Reason: %@\n\n--- CALL STACK ---\n", [exc reason] ?: @"(none)"];

        NSArray *addrs = [exc callStackReturnAddresses];
        NSArray *syms = [exc callStackSymbols];
        NSUInteger count = addrs.count;
        for (NSUInteger i = 0; i < count; i++) {
            uint32_t addr = (uint32_t)[[addrs objectAtIndex:i] unsignedLongValue];
            const SFPImageEntry *img = sfp_find_image(addr);
            NSString *sym = (i < syms.count) ? [syms objectAtIndex:i] : @"";
            if (img) {
                [txt appendFormat:@"#%lu 0x%08lx %s + 0x%08lx (unslid 0x%08lx) %@\n",
                    (unsigned long)i, (unsigned long)addr, img->name,
                    (unsigned long)(addr - img->start), (unsigned long)(addr - img->slide), sym];
            } else {
                [txt appendFormat:@"#%lu 0x%08lx %@\n", (unsigned long)i, (unsigned long)addr, sym];
            }
        }

        [txt appendString:@"\n--- BREADCRUMBS ---\n"];
        unsigned int total = (unsigned int)sBreadcrumbSeq;
        unsigned int start = (total > (unsigned int)SFP_BREADCRUMB_SLOTS)
            ? (total - (unsigned int)SFP_BREADCRUMB_SLOTS)
            : 0U;
        for (unsigned int seq = start; seq < total; seq++) {
            const char *msg = sBreadcrumbs[seq % (unsigned int)SFP_BREADCRUMB_SLOTS];
            if (msg[0]) {
                [txt appendFormat:@"[%u] %s\n", seq, msg];
            }
        }

        NSString *dirStr = [NSString stringWithUTF8String:sCrashDirPath];
        NSString *filePath = [dirStr stringByAppendingPathComponent:
            [NSString stringWithFormat:@"exc_%lu.txt", (unsigned long)time(NULL)]];
        [txt writeToFile:filePath atomically:YES encoding:NSUTF8StringEncoding error:nil];
        [pool drain];
    }
    if (sPrevExceptionHandler) {
        sPrevExceptionHandler(exc);
    }
}

static void SFPInstallSignalAction(int sig) {
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_sigaction = sfp_signal_handler;
    sa.sa_flags = SA_SIGINFO | SA_ONSTACK;
    sigemptyset(&sa.sa_mask);
    sigaction(sig, &sa, NULL);
}

static void SFPVerifyCrashSignalHandlers(void) {
    if (!sCrashHandlersInstalled) return;
    static const int kSignals[] = { SIGSEGV, SIGBUS, SIGABRT, SIGILL, SIGFPE, SIGTRAP };
    for (size_t i = 0; i < sizeof(kSignals) / sizeof(kSignals[0]); i++) {
        struct sigaction cur;
        if (sigaction(kSignals[i], NULL, &cur) == 0) {
            if (!(cur.sa_flags & SA_SIGINFO) || cur.sa_sigaction != sfp_signal_handler) {
                SFPInstallSignalAction(kSignals[i]);
            }
        }
    }
}

static void SFPSnapshotLoadedImages(void) {
    uint32_t cnt = _dyld_image_count();
    if (cnt > SFP_MAX_IMAGES) cnt = SFP_MAX_IMAGES;
    sImageCount = 0;
    for (uint32_t i = 0; i < cnt; i++) {
        const struct mach_header *mh = _dyld_get_image_header(i);
        if (!mh || mh->magic != MH_MAGIC) continue;
        uint32_t textSize = (i == 0) ? 0x02000000U : 0x00100000U;
        const uint8_t *cmdPtr = (const uint8_t *)(mh + 1);
        uint32_t ncmds = mh->ncmds;
        if (ncmds > 256) ncmds = 256;
        for (uint32_t c = 0; c < ncmds; c++) {
            const struct load_command *lc = (const struct load_command *)cmdPtr;
            if (lc->cmdsize < sizeof(struct load_command)) break;
            if (lc->cmd == LC_SEGMENT && lc->cmdsize >= sizeof(struct segment_command)) {
                const struct segment_command *seg = (const struct segment_command *)lc;
                const char *sn = seg->segname;
                if (sn[0] == '_' && sn[1] == '_' && sn[2] == 'T' && sn[3] == 'E' &&
                    sn[4] == 'X' && sn[5] == 'T' && sn[6] == '\0' && seg->vmsize > 0) {
                    textSize = seg->vmsize;
                    break;
                }
            }
            cmdPtr += lc->cmdsize;
        }
        SFPImageEntry *ent = &sImageTable[sImageCount++];
        ent->start = (uint32_t)(uintptr_t)mh;
        ent->end = ent->start + textSize;
        ent->slide = (uint32_t)_dyld_get_image_vmaddr_slide(i);
        const char *full = _dyld_get_image_name(i);
        const char *base = full ? strrchr(full, '/') : NULL;
        const char *shortName = base ? (base + 1) : (full ? full : "?");
        strncpy(ent->name, shortName, sizeof(ent->name) - 1);
        ent->name[sizeof(ent->name) - 1] = '\0';
    }
}

static void SFPRefreshCrashMetadataSnapshot(void) {
    SFPSnapshotLoadedImages();
    uint32_t mainBase = (sImageCount > 0) ? sImageTable[0].start : 0;
    uint32_t mainSlide = (sImageCount > 0) ? sImageTable[0].slide : 0;
    uint32_t tweakBase = 0, tweakSlide = 0;
    for (uint32_t i = 0; i < sImageCount; i++) {
        if (strstr(sImageTable[i].name, "SFPPrivate") != NULL) {
            tweakBase = sImageTable[i].start;
            tweakSlide = sImageTable[i].slide;
            break;
        }
    }

    snprintf(sCrashMetaHeader, sizeof(sCrashMetaHeader),
        "SFPPrivate Crash Report\nTweak: %s\nApp: %s\nDevice: %s\niOS: %s\nMain-Base: 0x%08lx (slide 0x%08lx)\nTweak-Base: 0x%08lx (slide 0x%08lx)\n",
        SFP_TWEAK_VERSION, sAppVersion, sDeviceModel, sIOSVersion,
        (unsigned long)mainBase, (unsigned long)mainSlide,
        (unsigned long)tweakBase, (unsigned long)tweakSlide);
}

static void SFPInstallCrashHandlers(void) {
    NSString *dir = [NSHomeDirectory() stringByAppendingPathComponent:@"Library/Caches/sfp_crashes"];
    [[NSFileManager defaultManager] createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:nil error:nil];
    const char *dirCStr = [dir UTF8String];
    if (dirCStr) {
        strncpy(sCrashDirPath, dirCStr, sizeof(sCrashDirPath) - 1);
        sCrashDirPath[sizeof(sCrashDirPath) - 1] = '\0';
    }

    size_t msz = sizeof(sDeviceModel) - 1;
    if (sysctlbyname("hw.machine", sDeviceModel, &msz, NULL, 0) != 0 || msz == 0) {
        strncpy(sDeviceModel, "unknown", sizeof(sDeviceModel) - 1);
    } else {
        sDeviceModel[msz] = '\0';
    }

    NSString *iosVer = [[UIDevice currentDevice] systemVersion] ?: @"";
    strncpy(sIOSVersion, [iosVer UTF8String] ?: "", sizeof(sIOSVersion) - 1);
    sIOSVersion[sizeof(sIOSVersion) - 1] = '\0';

    NSBundle *mb = [NSBundle mainBundle];
    NSString *appVer = [[mb infoDictionary] objectForKey:@"CFBundleShortVersionString"]
        ?: [[mb infoDictionary] objectForKey:@"CFBundleVersion"]
        ?: @"5.26.1";
    strncpy(sAppVersion, [appVer UTF8String] ?: "5.26.1", sizeof(sAppVersion) - 1);
    sAppVersion[sizeof(sAppVersion) - 1] = '\0';

    SFPRefreshCrashMetadataSnapshot();

    stack_t altStack;
    altStack.ss_sp = sCrashAltStack;
    altStack.ss_size = sizeof(sCrashAltStack);
    altStack.ss_flags = 0;
    sigaltstack(&altStack, NULL);

    static const int kSignals[] = { SIGSEGV, SIGBUS, SIGABRT, SIGILL, SIGFPE, SIGTRAP };
    for (size_t i = 0; i < sizeof(kSignals) / sizeof(kSignals[0]); i++) {
        SFPInstallSignalAction(kSignals[i]);
    }
    sCrashHandlersInstalled = YES;

    sPrevExceptionHandler = NSGetUncaughtExceptionHandler();
    NSSetUncaughtExceptionHandler(&sfp_uncaught_exception_handler);
}

// ============================================================================
// Central Private Server Session, Playtime Heartbeat, Store & HUD Manager
// ============================================================================
typedef void (^SFPJSONCallback)(NSDictionary *json, NSError *error);
typedef void (^SFPLoginDoneBlock)(BOOL loggedIn);

@interface SFPPrivateManager : NSObject <UIAlertViewDelegate> {
    NSString *_serverURL;
    NSString *_authToken;
    NSInteger _accountID;
    NSString *_gcPlayerID;
    NSString *_username;
    NSString *_displayName;
    NSString *_userRole;
    NSInteger _playtimePoints;
    NSInteger _playtimeSeconds;
    NSInteger _pointsPerMinute;

    NSMutableArray *_storeObservers;
    NSMutableArray *_activeTransactions;
    NSMutableDictionary *_friendsById; // gc_player_id -> NSDictionary
    NSMutableSet *_shownAnnouncementIds;
    NSOperationQueue *_netQueue;
    NSTimer *_heartbeatTimer;
    NSURL *_lastReceiptFileURL;

    SFPHUDOverlayView *_hudOverlay;
    UIButton *_hudPill;
    BOOL _hasSavedPillPos;
    double _pillNormX;
    double _pillNormY;
    BOOL _pillHidden;
    BOOL _pillCovered;
    BOOL _isDraggingPill;
    BOOL _panelVisible;
    void (^_storedGCAuthHandler)(UIViewController *, NSError *);
}
+ (instancetype)shared;

- (NSString *)serverURL;
- (void)setServerURL:(NSString *)url;
- (BOOL)isLoggedIn;
- (NSString *)authToken;
- (NSInteger)accountID;
- (NSString *)gcPlayerID;
- (NSString *)username;
- (NSString *)displayName;
- (NSInteger)playtimePoints;
- (NSInteger)playtimeSeconds;
- (NSInteger)pointsPerMinute;
- (NSArray *)cachedFriendIDs;
- (NSArray *)cachedFriendPlayersForIDs:(NSArray *)ids;
- (NSURL *)lastReceiptFileURL;

- (void)saveAccountDict:(NSDictionary *)acct pointsPerMin:(NSInteger)ppm;
- (void)logout;

- (void)requestPath:(NSString *)path
             method:(NSString *)method
               body:(NSDictionary *)body
         completion:(SFPJSONCallback)completion;

- (void)refreshProfileWithCompletion:(void (^)(BOOL ok))completion;
- (void)fetchFriendsWithCompletion:(void (^)(NSArray *friendIDs, NSError *err))completion;
- (void)sendHeartbeat;
- (void)fetchWorldWeather;
- (void)handleWorldWeatherFromJSON:(NSDictionary *)json;

- (void)addStoreObserver:(id<SKPaymentTransactionObserver>)obs;
- (void)removeStoreObserver:(id<SKPaymentTransactionObserver>)obs;
- (NSArray *)activeTransactions;
- (void)finishStoreTransaction:(SKPaymentTransaction *)tx;
- (void)handleStoreProductsRequest:(SKProductsRequest *)req productIDs:(NSSet *)pids;
- (void)handleStoreAddPayment:(SKPayment *)payment queue:(SKPaymentQueue *)queue;
- (void)handleStoreRestoreOnQueue:(SKPaymentQueue *)queue;

- (void (^)(UIViewController *, NSError *))storedGCAuthHandler;
- (void)setStoredGCAuthHandler:(void (^)(UIViewController *, NSError *))handler;
- (void)notifyGCAuthStateChanged;
- (void)presentLoginFrom:(UIViewController *)presenter completion:(SFPLoginDoneBlock)done;
- (void)presentControlPanel;
- (void)ensureHUDPill;
- (void)updateHUDPill;
- (UIView *)hudOverlayInFront;          // landscape pass-through view over the game, nil without a window
- (void)setPillCovered:(BOOL)covered;   // hide the pill while the buy list is open
- (void)hideHUDPill;
- (void)savePillNormalizedPosition;
- (void)resetHUDPillPosition;
- (void)uploadPendingCrashReports;
- (BOOL)diagnosticsEnabled;
- (void)setDiagnosticsEnabled:(BOOL)enabled;
- (void)askDiagnosticsConsentIfNeeded;
- (NSString *)devDeviceIdentifier;
@end

// ============================================================================
// Native iOS 6 / iOS 8 Login View Controller
// ============================================================================
@interface SFPLoginViewController : UIViewController <UITextFieldDelegate> {
    UIScrollView *_scrollView;
    UIView *_cardView;
    UITextField *_serverField;
    UITextField *_userField;
    UITextField *_passField;
    UILabel *_statusLabel;
    UIButton *_loginBtn;
    UIButton *_regBtn;
    SFPLoginDoneBlock _completion;
    BOOL _notifyGCOnSuccess;
    BOOL _dismissing;
}
@property (nonatomic, assign) BOOL notifyGCOnSuccess;
- (id)initWithCompletion:(SFPLoginDoneBlock)completion;
@end

@implementation SFPLoginViewController
@synthesize notifyGCOnSuccess = _notifyGCOnSuccess;
- (id)initWithCompletion:(SFPLoginDoneBlock)completion {
    self = [super init];
    if (self) {
        _completion = [completion copy];
        _notifyGCOnSuccess = YES;
        self.modalPresentationStyle = UIModalPresentationFormSheet;
    }
    return self;
}
- (void)releaseViews {
    [[NSNotificationCenter defaultCenter] removeObserver:self];
    _serverField.delegate = nil;
    _userField.delegate = nil;
    _passField.delegate = nil;
    [_scrollView release]; _scrollView = nil;
    [_cardView release]; _cardView = nil;
    [_serverField release]; _serverField = nil;
    [_userField release]; _userField = nil;
    [_passField release]; _passField = nil;
    [_statusLabel release]; _statusLabel = nil;
    [_loginBtn release]; _loginBtn = nil;
    [_regBtn release]; _regBtn = nil;
}
- (void)viewDidUnload {
    [self releaseViews];
    [super viewDidUnload];
}
- (void)dealloc {
    [self releaseViews];
    [_completion release];
    [super dealloc];
}
- (BOOL)shouldAutorotate { return YES; }
- (UIInterfaceOrientationMask)supportedInterfaceOrientations { return UIInterfaceOrientationMaskLandscape; }
- (BOOL)shouldAutorotateToInterfaceOrientation:(UIInterfaceOrientation)orientation {
    return UIInterfaceOrientationIsLandscape(orientation);
}
- (UIInterfaceOrientation)preferredInterfaceOrientationForPresentation {
    UIInterfaceOrientation cur = [[UIApplication sharedApplication] statusBarOrientation];
    return UIInterfaceOrientationIsLandscape(cur) ? cur : UIInterfaceOrientationLandscapeRight;
}

- (UITextField *)makeField:(NSString *)placeholder frame:(CGRect)f secure:(BOOL)sec text:(NSString *)val {
    UITextField *tf = [[UITextField alloc] initWithFrame:f];
    tf.placeholder = placeholder;
    tf.text = val;
    tf.secureTextEntry = sec;
    tf.autocapitalizationType = UITextAutocapitalizationTypeNone;
    tf.autocorrectionType = UITextAutocorrectionTypeNo;
    tf.contentVerticalAlignment = UIControlContentVerticalAlignmentCenter;
    tf.borderStyle = UITextBorderStyleRoundedRect;
    tf.font = [UIFont systemFontOfSize:14.0f];
    tf.delegate = self;
    tf.autoresizingMask = UIViewAutoresizingFlexibleWidth;
    return [tf autorelease];
}

- (UIButton *)makeButton:(NSString *)title frame:(CGRect)f action:(SEL)sel {
    UIButton *b = [UIButton buttonWithType:UIButtonTypeRoundedRect];
    b.frame = f;
    [b setTitle:title forState:UIControlStateNormal];
    [b addTarget:self action:sel forControlEvents:UIControlEventTouchUpInside];
    return b;
}

- (void)onKeyboardWillShow:(NSNotification *)note {
    if (!_scrollView) return;
    NSDictionary *info = [note userInfo];
    NSValue *kbVal = [info objectForKey:UIKeyboardFrameEndUserInfoKey];
    if (!kbVal) return;
    CGRect kbWinRect = [kbVal CGRectValue];
    CGRect kbLocal = [self.view convertRect:kbWinRect fromView:nil];
    CGFloat overlap = CGRectGetMaxY(self.view.bounds) - kbLocal.origin.y;
    if (overlap < 0.0f) overlap = 0.0f;
    UIEdgeInsets insets = UIEdgeInsetsMake(0.0f, 0.0f, overlap + 12.0f, 0.0f);
    _scrollView.contentInset = insets;
    _scrollView.scrollIndicatorInsets = insets;
}

- (void)onKeyboardWillHide:(NSNotification *)note {
    (void)note;
    if (!_scrollView) return;
    _scrollView.contentInset = UIEdgeInsetsZero;
    _scrollView.scrollIndicatorInsets = UIEdgeInsetsZero;
}

- (void)viewDidLoad {
    [super viewDidLoad];
    [self releaseViews];
    self.view.backgroundColor = [UIColor whiteColor];
    [[NSNotificationCenter defaultCenter] addObserver:self
                                             selector:@selector(onKeyboardWillShow:)
                                                 name:UIKeyboardWillShowNotification
                                               object:nil];
    [[NSNotificationCenter defaultCenter] addObserver:self
                                             selector:@selector(onKeyboardWillHide:)
                                                 name:UIKeyboardWillHideNotification
                                               object:nil];

    _scrollView = [[UIScrollView alloc] initWithFrame:self.view.bounds];
    _scrollView.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    [self.view addSubview:_scrollView];

    CGFloat landscapeW = MAX(self.view.bounds.size.width, self.view.bounds.size.height);
    CGFloat w = MIN(landscapeW - 36.0f, 384.0f);
    CGFloat x = MAX(12.0f, (self.view.bounds.size.width - w) * 0.5f);
    _cardView = [[UIView alloc] initWithFrame:CGRectMake(x, 8.0f, w, 296.0f)];
    _cardView.backgroundColor = [UIColor whiteColor];
    [_scrollView addSubview:_cardView];
    UIView *card = _cardView;

    UILabel *title = [[UILabel alloc] initWithFrame:CGRectMake(0, 4, w, 24)];
    title.font = [UIFont boldSystemFontOfSize:17.0f];
    title.textAlignment = NSTextAlignmentCenter;
    title.text = @"Private Server Login";
    [card addSubview:title];
    [title release];

    _userField = [[self makeField:@"Username (2-32 chars)" frame:CGRectMake(0, 34, w, 34) secure:NO
                             text:[[SFPPrivateManager shared] username] ?: @""] retain];
    [card addSubview:_userField];
    _passField = [[self makeField:@"Password (4+ chars)" frame:CGRectMake(0, 74, w, 34) secure:YES text:@""] retain];
    [card addSubview:_passField];
    _serverField = [[self makeField:@"Server (empty = http://fp.idobyte.com)" frame:CGRectMake(0, 114, w, 34) secure:NO
                               text:[[SFPPrivateManager shared] serverURL]] retain];
    _serverField.keyboardType = UIKeyboardTypeURL;
    [card addSubview:_serverField];

    _statusLabel = [[UILabel alloc] initWithFrame:CGRectMake(0, 150, w, 32)];
    _statusLabel.textColor = [UIColor darkGrayColor];
    _statusLabel.font = [UIFont systemFontOfSize:12.0f];
    _statusLabel.numberOfLines = 2;
    _statusLabel.textAlignment = NSTextAlignmentCenter;
    _statusLabel.text = @"Sign in or create a free private server account.";
    [card addSubview:_statusLabel];

    CGFloat halfW = floorf((w - 10.0f) * 0.5f);
    _loginBtn = [[self makeButton:@"Log In" frame:CGRectMake(0, 186, halfW, 38) action:@selector(onLogin)] retain];
    [card addSubview:_loginBtn];
    _regBtn = [[self makeButton:@"Create Account" frame:CGRectMake(halfW + 10.0f, 186, halfW, 38)
                         action:@selector(onRegister)] retain];
    [card addSubview:_regBtn];
    [card addSubview:[self makeButton:@"Cancel" frame:CGRectMake(0, 230, w, 34) action:@selector(onCancel)]];

    _scrollView.contentSize = CGSizeMake(self.view.bounds.size.width, 320.0f);
}

- (void)viewDidLayoutSubviews {
    [super viewDidLayoutSubviews];
    if (_scrollView && _cardView) {
        CGFloat bw = self.view.bounds.size.width;
        _scrollView.frame = self.view.bounds;
        CGRect f = _cardView.frame;
        f.origin.x = MAX(12.0f, (bw - f.size.width) * 0.5f);
        _cardView.frame = f;
        _scrollView.contentSize = CGSizeMake(bw, f.origin.y + f.size.height + 24.0f);
    }
}

- (BOOL)textFieldShouldReturn:(UITextField *)textField {
    [textField resignFirstResponder];
    return YES;
}

// Login hash sent instead of the password (server: sfp_server.storage.login_prehash).
// PBKDF2-HMAC-SHA1, salt "sfp-login-v1:" + lowercased username, 10000 rounds, 32 bytes, hex.
static NSString *SFPLoginPrehash(NSString *username, NSString *password) {
    NSString *saltStr = [@"sfp-login-v1:" stringByAppendingString:
                         [[username stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]] lowercaseString]];
    NSData *pw = [password dataUsingEncoding:NSUTF8StringEncoding];
    NSData *salt = [saltStr dataUsingEncoding:NSUTF8StringEncoding];
    if (!pw || !salt) return nil;
    uint8_t dk[32];
    int rc = CCKeyDerivationPBKDF(kCCPBKDF2, (const char *)[pw bytes], [pw length],
                                  (const uint8_t *)[salt bytes], [salt length],
                                  kCCPRFHmacAlgSHA1, 10000, dk, sizeof(dk));
    if (rc != kCCSuccess) return nil;
    NSMutableString *hex = [NSMutableString stringWithCapacity:64];
    for (size_t i = 0; i < sizeof(dk); i++) [hex appendFormat:@"%02x", dk[i]];
    return hex;
}

- (void)submitAuthPath:(NSString *)path {
    [_userField resignFirstResponder];
    [_passField resignFirstResponder];
    [_serverField resignFirstResponder];

    NSString *srv = [_serverField.text stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
    // An empty field means the default (public) server
    [[SFPPrivateManager shared] setServerURL:(srv ?: @"")];
    _serverField.text = [[SFPPrivateManager shared] serverURL];
    NSString *u = [_userField.text stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
    NSString *p = _passField.text ?: @"";
    if (u.length < 2 || p.length < 4) {
        _statusLabel.text = @"Enter username (2+ chars) and password (4+ chars).";
        return;
    }

    _loginBtn.enabled = NO;
    _regBtn.enabled = NO;
    _statusLabel.text = @"Connecting to private server...";

    [self sendAuthPath:path user:u password:p hashed:YES];
}

// Same as Core: only the hash goes over the network; an account made before hashing is asked
// for its password once ("needs_password").
- (void)sendAuthPath:(NSString *)path user:(NSString *)u password:(NSString *)p hashed:(BOOL)hashed {
    NSString *pre = hashed ? SFPLoginPrehash(u, p) : nil;
    NSDictionary *body = [NSDictionary dictionaryWithObjectsAndKeys:
                          u, @"username",
                          (pre ?: p), (pre ? @"password_prehash" : @"password"),
                          u, @"display_name",
                          nil];
    [[SFPPrivateManager shared] requestPath:path method:@"POST" body:body completion:^(NSDictionary *json, NSError *err) {
        if (_dismissing) return;
        if (!err && json && pre && !SFPJsonBool(json, @"ok") &&
            [SFPJsonStr(json, @"code", @"") isEqualToString:@"needs_password"]) {
            _statusLabel.text = @"Upgrading account security...";
            [self sendAuthPath:path user:u password:p hashed:NO];
            return;
        }
        _loginBtn.enabled = YES;
        _regBtn.enabled = YES;
        if (err || !json) {
            _statusLabel.text = [NSString stringWithFormat:@"Connection failed: %@", err ? [err localizedDescription] : @"No response"];
            return;
        }
        if (!SFPJsonBool(json, @"ok")) {
            _statusLabel.text = SFPJsonStr(json, @"message", nil) ?: (SFPJsonStr(json, @"error", @"Authentication failed."));
            return;
        }
        NSDictionary *acct = [json objectForKey:@"account"];
        if (![acct isKindOfClass:[NSDictionary class]]) acct = nil;
        NSInteger ppm = SFPJsonInt(json, @"points_per_minute", 10);
        [[SFPPrivateManager shared] saveAccountDict:acct pointsPerMin:(ppm > 0 ? ppm : 10)];
        [[SFPPrivateManager shared] fetchFriendsWithCompletion:nil];

        SFPLoginDoneBlock done = [[_completion copy] autorelease];
        [_completion release];
        _completion = nil;
        _dismissing = YES;
        BOOL shouldNotifyGC = _notifyGCOnSuccess;
        [self dismissViewControllerAnimated:YES completion:^{
            if (shouldNotifyGC) {
                [[SFPPrivateManager shared] notifyGCAuthStateChanged];
            }
            if (done) {
                done(YES);
            }
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(1.5 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
                [[SFPPrivateManager shared] askDiagnosticsConsentIfNeeded];
            });
        }];
    }];
}

- (void)onLogin { [self submitAuthPath:@"/private/login"]; }
- (void)onRegister { [self submitAuthPath:@"/private/register"]; }
- (void)onCancel {
    if (_dismissing) return;
    _dismissing = YES;
    [_userField resignFirstResponder];
    [_passField resignFirstResponder];
    [_serverField resignFirstResponder];
    SFPLoginDoneBlock done = [[_completion copy] autorelease];
    [_completion release];
    _completion = nil;
    [self dismissViewControllerAnimated:YES completion:^{
        if (done) {
            done(NO);
        }
    }];
}
@end

// ============================================================================
// Native In-Game Control Panel (Opened by tapping floating SFP Pill)
// ============================================================================
// A stock table: nothing to lay out, only visible rows exist, and it looks the same on iOS 5-7.
typedef enum {
    SFPRowAccount, SFPRowPoints, SFPRowSignIn, SFPRowSync, SFPRowLogOut,
    SFPRowFPS, SFPRowTurbo, SFPRowVRAM, SFPRowScale,
    SFPRowFixUpdate, SFPRowResetPill, SFPRowHidePill, SFPRowDiag,
    SFPRowServer, SFPRowWeather, SFPRowDLC, SFPRowCatalog, SFPRowVersion
} SFPPanelRow;

@interface SFPControlPanelViewController : UIViewController <UITableViewDataSource, UITableViewDelegate, UIAlertViewDelegate> {
    UIAlertView *_serverAlert;
    UITableView *_table;
    NSArray *_sections;     // of NSArray of SFPPanelRow numbers
    NSString *_note;        // result of the last action, shown under the first section
}
@end

@implementation SFPControlPanelViewController
- (void)releaseViews {
    [[NSNotificationCenter defaultCenter] removeObserver:self];
    _serverAlert.delegate = nil;
    [_serverAlert release]; _serverAlert = nil;
    _table.dataSource = nil;
    _table.delegate = nil;
    [_table release]; _table = nil;
}
- (void)viewDidUnload {
    [self releaseViews];
    [super viewDidUnload];
}
- (void)dealloc {
    [self releaseViews];
    [_sections release];
    [_note release];
    [super dealloc];
}
- (BOOL)shouldAutorotate { return YES; }
- (UIInterfaceOrientationMask)supportedInterfaceOrientations { return UIInterfaceOrientationMaskLandscape; }
- (BOOL)shouldAutorotateToInterfaceOrientation:(UIInterfaceOrientation)orientation {
    return UIInterfaceOrientationIsLandscape(orientation);
}
- (UIInterfaceOrientation)preferredInterfaceOrientationForPresentation {
    UIInterfaceOrientation cur = [[UIApplication sharedApplication] statusBarOrientation];
    return UIInterfaceOrientationIsLandscape(cur) ? cur : UIInterfaceOrientationLandscapeRight;
}

static NSArray *SFPRows(int n, const SFPPanelRow *rows) {
    NSMutableArray *a = [NSMutableArray arrayWithCapacity:(NSUInteger)n];
    for (int i = 0; i < n; i++) [a addObject:[NSNumber numberWithInt:(int)rows[i]]];
    return a;
}

- (void)reload {
    BOOL in = [[SFPPrivateManager shared] isLoggedIn];
    const SFPPanelRow acctIn[] = { SFPRowAccount, SFPRowPoints, SFPRowSync, SFPRowSignIn, SFPRowLogOut };
    const SFPPanelRow acctOut[] = { SFPRowAccount, SFPRowSignIn };
    const SFPPanelRow perf[] = { SFPRowFPS, SFPRowTurbo, SFPRowVRAM, SFPRowScale };
    const SFPPanelRow tools[] = { SFPRowFixUpdate, SFPRowResetPill, SFPRowHidePill, SFPRowDiag };
    const SFPPanelRow about[] = { SFPRowServer, SFPRowWeather, SFPRowDLC, SFPRowCatalog, SFPRowVersion };
    BOOL retina = SFPGetNativeScreenScale() > 1.25f;
    [_sections release];
    _sections = [[NSArray alloc] initWithObjects:(in ? SFPRows(5, acctIn) : SFPRows(2, acctOut)),
                 SFPRows(retina ? 4 : 3, perf), SFPRows(4, tools), SFPRows(5, about), nil];
    [_table reloadData];
}

- (void)note:(NSString *)text {
    [_note release];
    _note = [text copy];
    [self reload];
}

- (void)viewDidLoad {
    [super viewDidLoad];
    [self releaseViews];
    CGRect b = self.view.bounds;
    UINavigationBar *bar = [[UINavigationBar alloc] initWithFrame:CGRectMake(0.0f, 0.0f, b.size.width, 44.0f)];
    bar.autoresizingMask = UIViewAutoresizingFlexibleWidth;
    UINavigationItem *item = [[UINavigationItem alloc] initWithTitle:@"SFP Private Server"];
    UIBarButtonItem *done = [[UIBarButtonItem alloc] initWithBarButtonSystemItem:UIBarButtonSystemItemDone
                                                                         target:self action:@selector(onClose)];
    item.rightBarButtonItem = done;
    [bar setItems:[NSArray arrayWithObject:item] animated:NO];
    [self.view addSubview:bar];
    [done release];
    [item release];
    [bar release];

    _table = [[UITableView alloc] initWithFrame:CGRectMake(0.0f, 44.0f, b.size.width, b.size.height - 44.0f)
                                          style:UITableViewStylePlain];
    _table.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    _table.rowHeight = 38.0f;
    _table.dataSource = self;
    _table.delegate = self;
    [self.view addSubview:_table];
    [[NSNotificationCenter defaultCenter] addObserver:self selector:@selector(reload)
                                                 name:@"SFPWorldWeatherChanged" object:nil];
    [self reload];
}

- (void)viewDidAppear:(BOOL)animated {
    [super viewDidAppear:animated];
    [[SFPPrivateManager shared] setValue:[NSNumber numberWithBool:NO] forKey:@"_panelVisible"];
}

- (SFPPanelRow)rowAt:(NSIndexPath *)ip {
    return (SFPPanelRow)[[[_sections objectAtIndex:(NSUInteger)ip.section] objectAtIndex:(NSUInteger)ip.row] intValue];
}
- (NSInteger)numberOfSectionsInTableView:(UITableView *)tv { return (NSInteger)[_sections count]; }
- (NSInteger)tableView:(UITableView *)tv numberOfRowsInSection:(NSInteger)section {
    return (NSInteger)[[_sections objectAtIndex:(NSUInteger)section] count];
}
- (NSString *)tableView:(UITableView *)tv titleForHeaderInSection:(NSInteger)section {
    if (section == 0) return _note ?: @"Account";
    return section == 1 ? @"Speed" : (section == 2 ? @"Tools" : @"Status");
}

static NSString *SFPModeText(int mode, BOOL effective) {
    return mode == 1 ? @"On" : (mode == 0 ? @"Off" : (effective ? @"Auto (on)" : @"Auto (off)"));
}

- (UITableViewCell *)tableView:(UITableView *)tv cellForRowAtIndexPath:(NSIndexPath *)ip {
    UITableViewCell *c = [tv dequeueReusableCellWithIdentifier:@"r"];
    if (!c) {
        c = [[[UITableViewCell alloc] initWithStyle:UITableViewCellStyleValue1 reuseIdentifier:@"r"] autorelease];
        c.textLabel.font = [UIFont systemFontOfSize:15.0f];
        c.detailTextLabel.font = [UIFont systemFontOfSize:13.0f];
        c.detailTextLabel.adjustsFontSizeToFitWidth = YES;
    }
    SFPPrivateManager *m = [SFPPrivateManager shared];
    NSString *t = @"", *d = nil;
    BOOL tap = YES;
    switch ([self rowAt:ip]) {
        case SFPRowAccount:
            tap = NO;
            t = [m isLoggedIn] ? ([m displayName] ?: @"Player") : @"Not signed in";
            d = [m isLoggedIn] ? [NSString stringWithFormat:@"@%@", [m username] ?: @"-"] : nil;
            break;
        case SFPRowPoints: {
            long mins = (long)[m playtimeSeconds] / 60;
            tap = NO;
            t = @"Playtime Points";
            d = [NSString stringWithFormat:@"%ld PT (%ldh %ldm played)", (long)[m playtimePoints], mins / 60, mins % 60];
            break;
        }
        case SFPRowSignIn:    t = [m isLoggedIn] ? @"Switch Account" : @"Log In"; break;
        case SFPRowSync:      t = @"Sync Now"; break;
        case SFPRowLogOut:    t = @"Log Out"; break;
        case SFPRowFPS:       t = @"60 FPS"; d = SFPIs60FPSEnabled() ? @"On" : @"Off"; break;
        case SFPRowTurbo:     t = @"Turbo"; d = SFPModeText(SFPTurboMode(), SFPComputeEffectiveTurboMode()); break;
        case SFPRowVRAM:      t = @"Smaller textures"; d = SFPModeText(SFPVramSaverMode(), SFPComputeEffectiveDiscardMips()); break;
        case SFPRowScale: {
            int sc = SFPRenderScaleMode();
            t = @"3D resolution";
            d = sc == 2 ? @"1.0x" : (sc == 1 ? @"1.5x" : (sc == 0 ? @"Native" : @"Auto"));
            break;
        }
        case SFPRowFixUpdate: t = @"Fix Stuck Update"; break;
        case SFPRowResetPill: t = @"Reset Button Position"; break;
        case SFPRowHidePill:  t = @"Hide Button Until Restart"; break;
        case SFPRowDiag:      t = @"Send crash reports"; d = [m diagnosticsEnabled] ? @"On" : @"Off"; break;
        case SFPRowServer:    t = @"Change Server"; d = [m serverURL]; break;
        case SFPRowWeather:   tap = NO; t = @"Weather"; d = [SFPServerWeatherDisplayText() stringByReplacingOccurrencesOfString:@"World Weather: " withString:@""]; break;
        case SFPRowDLC:       tap = NO; t = @"Game update"; d = SFPHasDownloadedDataPushDLC() ? @"Ready" : @"Pending"; break;
        case SFPRowCatalog:   tap = NO; t = @"Fast buy list"; d = sSFPBuyHookCount > 0 ? @"On" : @"Not available"; break;
        case SFPRowVersion:
            tap = NO;
            t = @"Version";
            d = [NSString stringWithFormat:@"%s, iOS %@", SFP_TWEAK_VERSION, [[UIDevice currentDevice] systemVersion]];
            break;
    }
    c.textLabel.text = t;
    c.detailTextLabel.text = d;
    c.textLabel.textColor = tap ? [UIColor blueColor] : [UIColor blackColor];
    c.selectionStyle = tap ? UITableViewCellSelectionStyleGray : UITableViewCellSelectionStyleNone;
    return c;
}

- (void)tableView:(UITableView *)tv didSelectRowAtIndexPath:(NSIndexPath *)ip {
    [tv deselectRowAtIndexPath:ip animated:NO];
    SFPPrivateManager *m = [SFPPrivateManager shared];
    int cur;
    switch ([self rowAt:ip]) {
        case SFPRowSignIn:
            [self dismissViewControllerAnimated:YES completion:^{
                [m presentLoginFrom:SFPTopViewController() completion:nil];
            }];
            break;
        case SFPRowSync:
            [self note:@"Syncing..."];
            [m refreshProfileWithCompletion:^(BOOL ok) {
                if (ok) [m sendHeartbeat];
                [self note:ok ? @"Synced" : @"Sync failed"];
            }];
            break;
        case SFPRowLogOut:
            [m logout];
            [self note:nil];
            break;
        case SFPRowFPS:
            SFPSet60FPSEnabled(!SFPIs60FPSEnabled());
            [self note:nil];
            break;
        case SFPRowTurbo:       // auto -> on -> off
            cur = SFPTurboMode();
            SFPSetTurboMode(cur == -1 ? 1 : (cur == 1 ? 0 : -1));
            [self note:@"Turbo: restart the game to apply fully"];
            break;
        case SFPRowVRAM:
            cur = SFPVramSaverMode();
            SFPSetVramSaverMode(cur == -1 ? 1 : (cur == 1 ? 0 : -1));
            [self note:@"Textures change as they load"];
            break;
        case SFPRowScale:       // auto -> 1.0x -> 1.5x -> native
            cur = SFPRenderScaleMode();
            SFPSetRenderScaleMode(cur == -1 ? 2 : (cur == 2 ? 1 : (cur == 1 ? 0 : -1)));
            [self note:@"3D resolution: restart the game to apply"];
            break;
        case SFPRowFixUpdate: {
            int cleared = SFPClearStaleDLCStateFiles();
            [self note:nil];
            SFPShowAlert(@"Fix Stuck Update",
                         [NSString stringWithFormat:@"Cleared %d stuck file(s). Close the game fully and open it again%@.",
                          cleared, SFPHasDownloadedDataPushDLC() ? @"" : @" to download the update"]);
            break;
        }
        case SFPRowServer: {
            _serverAlert.delegate = nil;
            [_serverAlert release];
            _serverAlert = [[UIAlertView alloc] initWithTitle:@"Server Address"
                                                      message:@"Your own server's address, or Use Default for fp.idobyte.com."
                                                     delegate:self
                                            cancelButtonTitle:@"Cancel"
                                            otherButtonTitles:@"Save", @"Use Default", nil];
            _serverAlert.alertViewStyle = UIAlertViewStylePlainTextInput;
            UITextField *tf = [_serverAlert textFieldAtIndex:0];
            tf.text = [m serverURL];
            tf.keyboardType = UIKeyboardTypeURL;
            tf.autocorrectionType = UITextAutocorrectionTypeNo;
            tf.autocapitalizationType = UITextAutocapitalizationTypeNone;
            [_serverAlert show];
            break;
        }
        case SFPRowResetPill:
            [m resetHUDPillPosition];
            [self note:@"Button moved back to the top right"];
            break;
        case SFPRowDiag:
            [m setDiagnosticsEnabled:![m diagnosticsEnabled]];
            [self note:[m diagnosticsEnabled] ? @"Crash reports on: thank you!" : @"Crash reports off: server copies deleted"];
            break;
        case SFPRowHidePill:
            [m hideHUDPill];
            [self dismissViewControllerAnimated:YES completion:nil];
            break;
        default:
            break;
    }
}

- (void)alertView:(UIAlertView *)av didDismissWithButtonIndex:(NSInteger)i {
    if (av != _serverAlert || i == av.cancelButtonIndex) return;
    SFPPrivateManager *m = [SFPPrivateManager shared];
    NSString *old = [m serverURL];
    NSString *typed = (i == av.firstOtherButtonIndex) ? [[av textFieldAtIndex:0] text] : @"";
    typed = [typed stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
    NSString *full = [typed rangeOfString:@"://"].location == NSNotFound ? [@"http://" stringByAppendingString:typed] : typed;
    if ([typed length] && ![[[NSURL URLWithString:full] host] length]) {
        [self note:@"That is not a valid server address"];
        return;
    }
    [m setServerURL:(typed ?: @"")];
    if ([[m serverURL] isEqualToString:old]) return;
    if ([m isLoggedIn]) [m logout];     // the login belongs to the old server
    [self note:@"Server changed: log in, then restart the game"];
}

- (void)onClose {
    [self dismissViewControllerAnimated:YES completion:^{
        [[SFPPrivateManager shared] ensureHUDPill];
    }];
}
@end


// ============================================================================
// SFPPrivateManager Implementation
// ============================================================================
@implementation SFPPrivateManager

+ (instancetype)shared {
    static SFPPrivateManager *inst = nil;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        inst = [[SFPPrivateManager alloc] init];
    });
    return inst;
}

- (id)init {
    self = [super init];
    if (self) {
        _storeObservers = [[NSMutableArray alloc] init];
        _activeTransactions = [[NSMutableArray alloc] init];
        _friendsById = [[NSMutableDictionary alloc] init];
        _shownAnnouncementIds = [[NSMutableSet alloc] init];
        _netQueue = [[NSOperationQueue alloc] init];
        _netQueue.maxConcurrentOperationCount = 4;
        [self loadPrefs];

        [[NSNotificationCenter defaultCenter] addObserver:self
                                                 selector:@selector(onAppDidBecomeActive)
                                                     name:UIApplicationDidBecomeActiveNotification
                                                   object:nil];
        [[NSNotificationCenter defaultCenter] addObserver:self
                                                 selector:@selector(onAppDidEnterBackground)
                                                     name:UIApplicationDidEnterBackgroundNotification
                                                   object:nil];
        [[NSNotificationCenter defaultCenter] addObserver:self
                                                 selector:@selector(onOrientationChanged)
                                                     name:UIApplicationDidChangeStatusBarOrientationNotification
                                                   object:nil];
        [[NSNotificationCenter defaultCenter] addObserver:self
                                                 selector:@selector(onOrientationChanged)
                                                     name:UIDeviceOrientationDidChangeNotification
                                                   object:nil];
        [[NSNotificationCenter defaultCenter] addObserver:self
                                                 selector:@selector(onMemoryWarning)
                                                     name:UIApplicationDidReceiveMemoryWarningNotification
                                                   object:nil];
    }
    return self;
}

- (void)dealloc {
    [[NSNotificationCenter defaultCenter] removeObserver:self];
    [_heartbeatTimer invalidate];
    [_heartbeatTimer release];
    _heartbeatTimer = nil;
    [_serverURL release];
    [_authToken release];
    [_gcPlayerID release];
    [_username release];
    [_displayName release];
    [_userRole release];
    [_storeObservers release];
    [_activeTransactions release];
    [_friendsById release];
    [_shownAnnouncementIds release];
    [_netQueue release];
    [_lastReceiptFileURL release];
    [_hudOverlay release];
    [_hudPill release];
    [_storedGCAuthHandler release];
    [super dealloc];
}

- (void)loadPrefs {
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    NSString *savedURL = [ud stringForKey:kSFPPrefServerURL];
    _serverURL = [(savedURL.length ? savedURL : kSFPDefaultServerURL) copy];
    _authToken = [[ud stringForKey:kSFPPrefAuthToken] copy];
    _accountID = [ud integerForKey:kSFPPrefAccountID];
    _gcPlayerID = [[ud stringForKey:kSFPPrefGCPlayerID] copy];
    _username = [[ud stringForKey:kSFPPrefUsername] copy];
    _displayName = [[ud stringForKey:kSFPPrefDisplayName] copy];
    _userRole = [[ud stringForKey:kSFPPrefUserRole] copy];
    _playtimePoints = [ud integerForKey:kSFPPrefPoints];
    _playtimeSeconds = [ud integerForKey:kSFPPrefPlaySeconds];
    _pointsPerMinute = [ud integerForKey:kSFPPrefPtsPerMin];
    if (_pointsPerMinute <= 0) _pointsPerMinute = 10;
    if ([ud objectForKey:kSFPPrefPillNormX] && [ud objectForKey:kSFPPrefPillNormY]) {
        double nx = [ud doubleForKey:kSFPPrefPillNormX];
        double ny = [ud doubleForKey:kSFPPrefPillNormY];
        if (nx >= 0.0 && nx <= 1.0 && ny >= 0.0 && ny <= 1.0) {
            _hasSavedPillPos = YES;
            _pillNormX = nx;
            _pillNormY = ny;
        }
    }
}

- (void)persistPrefs {
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    if (_serverURL) [ud setObject:_serverURL forKey:kSFPPrefServerURL];
    if (_authToken) [ud setObject:_authToken forKey:kSFPPrefAuthToken];
    else [ud removeObjectForKey:kSFPPrefAuthToken];
    [ud setInteger:_accountID forKey:kSFPPrefAccountID];
    if (_gcPlayerID) [ud setObject:_gcPlayerID forKey:kSFPPrefGCPlayerID];
    else [ud removeObjectForKey:kSFPPrefGCPlayerID];
    if (_username) [ud setObject:_username forKey:kSFPPrefUsername];
    if (_displayName) [ud setObject:_displayName forKey:kSFPPrefDisplayName];
    [ud setObject:(_userRole ?: @"player") forKey:kSFPPrefUserRole];
    [ud setInteger:_playtimePoints forKey:kSFPPrefPoints];
    [ud setInteger:_playtimeSeconds forKey:kSFPPrefPlaySeconds];
    [ud setInteger:_pointsPerMinute forKey:kSFPPrefPtsPerMin];
    [ud synchronize];
}

- (NSString *)serverURL {
    @synchronized (self) {
        return [[(_serverURL ?: kSFPDefaultServerURL) retain] autorelease];
    }
}
- (void)setServerURL:(NSString *)url {
    NSString *clean = [url stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
    while ([clean hasSuffix:@"/"]) clean = [clean substringToIndex:clean.length - 1];
    if (clean.length == 0) clean = kSFPDefaultServerURL;
    if (![clean hasPrefix:@"http://"] && ![clean hasPrefix:@"https://"]) {
        clean = [@"http://" stringByAppendingString:clean];
    }
    @synchronized (self) {
        [_serverURL release];
        _serverURL = [clean copy];
        [self persistPrefs];
    }
    SFPUpdateServerRedirect(clean);
}

- (BOOL)isLoggedIn {
    @synchronized (self) {
        return (_authToken.length > 0 && _gcPlayerID.length > 0);
    }
}
- (NSString *)authToken {
    @synchronized (self) {
        return [[_authToken retain] autorelease];
    }
}
- (NSInteger)accountID {
    @synchronized (self) {
        return _accountID;
    }
}
- (NSString *)gcPlayerID {
    @synchronized (self) {
        return [[_gcPlayerID retain] autorelease];
    }
}
- (NSString *)username {
    @synchronized (self) {
        return [[_username retain] autorelease];
    }
}
- (NSString *)displayName {
    @synchronized (self) {
        NSString *res = _displayName.length ? _displayName : (_username ?: @"Player");
        return [[res retain] autorelease];
    }
}
- (NSInteger)playtimePoints {
    @synchronized (self) {
        return _playtimePoints;
    }
}
- (NSInteger)playtimeSeconds {
    @synchronized (self) {
        return _playtimeSeconds;
    }
}
- (NSInteger)pointsPerMinute {
    @synchronized (self) {
        return _pointsPerMinute;
    }
}
- (NSURL *)lastReceiptFileURL {
    @synchronized (self) {
        return [[_lastReceiptFileURL retain] autorelease];
    }
}

- (void)saveAccountDict:(NSDictionary *)acct pointsPerMin:(NSInteger)ppm {
    if (![acct isKindOfClass:[NSDictionary class]]) return;
    @synchronized (self) {
        id tokObj = [acct objectForKey:@"auth_token"];
        NSString *tok = [tokObj isKindOfClass:[NSString class]] ? (NSString *)tokObj : nil;
        if (tok.length > 0) {
            [_authToken release];
            _authToken = [tok copy];
        }
        id aid = [acct objectForKey:@"account_id"];
        if ([aid isKindOfClass:[NSNumber class]]) _accountID = [aid integerValue];
        id gidObj = [acct objectForKey:@"gc_player_id"];
        NSString *gcid = [gidObj isKindOfClass:[NSString class]] ? (NSString *)gidObj : nil;
        if (gcid.length > 0) {
            [_gcPlayerID release];
            _gcPlayerID = [gcid copy];
        }
        id uObj = [acct objectForKey:@"username"];
        NSString *u = [uObj isKindOfClass:[NSString class]] ? (NSString *)uObj : nil;
        if (u.length > 0) {
            [_username release];
            _username = [u copy];
        }
        id dObj = [acct objectForKey:@"display_name"];
        NSString *d = [dObj isKindOfClass:[NSString class]] ? (NSString *)dObj : nil;
        if (d.length > 0) {
            [_displayName release];
            _displayName = [d copy];
        }
        id rObj = [acct objectForKey:@"role"];
        if ([rObj isKindOfClass:[NSString class]] && [(NSString *)rObj length] > 0) {
            [_userRole release];
            _userRole = [[(NSString *)rObj lowercaseString] copy];
        }
        id pts = [acct objectForKey:@"playtime_points"];
        if ([pts isKindOfClass:[NSNumber class]]) _playtimePoints = [pts integerValue];
        id sec = [acct objectForKey:@"playtime_seconds"];
        if ([sec isKindOfClass:[NSNumber class]]) _playtimeSeconds = [sec integerValue];
        if (ppm > 0) _pointsPerMinute = ppm;

        [self persistPrefs];
    }
    [self updateHUDPill];
}

- (void)logout {
    @synchronized (self) {
        [_authToken release]; _authToken = nil;
        [_gcPlayerID release]; _gcPlayerID = nil;
        [_userRole release]; _userRole = nil;
        _accountID = 0;
        _playtimePoints = 0;
        _playtimeSeconds = 0;
        [self persistPrefs];
    }
    @synchronized (_friendsById) {
        [_friendsById removeAllObjects];
    }
    @synchronized (_shownAnnouncementIds) {
        [_shownAnnouncementIds removeAllObjects];
    }
    [self updateHUDPill];
}

- (void)requestPath:(NSString *)path
             method:(NSString *)method
               body:(NSDictionary *)body
         completion:(SFPJSONCallback)completion {
    NSString *tok = [self authToken];
    NSString *fullURL = [NSString stringWithFormat:@"%@%@", [self serverURL], path];
    NSURL *url = [NSURL URLWithString:fullURL];
    if (!url) {
        if (completion) {
            dispatch_async(dispatch_get_main_queue(), ^{
                completion(nil, [NSError errorWithDomain:@"SFPPrivate" code:-1 userInfo:nil]);
            });
        }
        return;
    }

    // Runtime class lookup avoids iOS 6 (Foundation) vs iOS 8+ (CFNetwork) two-level symbol move
    Class reqCls = objc_getClass("NSMutableURLRequest");
    NSMutableURLRequest *req = [reqCls requestWithURL:url
                                          cachePolicy:NSURLRequestReloadIgnoringLocalCacheData
                                      timeoutInterval:12.0];
    [req setHTTPMethod:method];
    [req setValue:@"application/json" forHTTPHeaderField:@"Accept"];
    if (tok.length > 0) {
        [req setValue:[NSString stringWithFormat:@"Bearer %@", tok] forHTTPHeaderField:@"Authorization"];
    }
    NSString *reqTokCopy = [tok copy];
    if (body) {
        [req setHTTPBody:[NSJSONSerialization dataWithJSONObject:body options:0 error:nil]];
        [req setValue:@"application/json" forHTTPHeaderField:@"Content-Type"];
    }

    SFPJSONCallback cbCopy = [[completion copy] autorelease];
    BOOL canClearAuth = (reqTokCopy.length > 0 && ![path hasPrefix:@"/private/login"] && ![path hasPrefix:@"/private/register"]);
    Class connCls = objc_getClass("NSURLConnection");
    [connCls sendAsynchronousRequest:req queue:_netQueue completionHandler:^(NSURLResponse *resp, NSData *data, NSError *err) {
        NSDictionary *parsed = nil;
        NSError *parseErr = err;
        BOOL isUnauthorized = NO;
        NSInteger status = 0;
        Class httpRespCls = NSClassFromString(@"NSHTTPURLResponse");
        if (httpRespCls && [resp isKindOfClass:httpRespCls]) {
            status = [(id)resp statusCode];
            if (status == 401 && canClearAuth) {
                isUnauthorized = YES;
            }
        }
        if (!err && data.length > 0) {
            id obj = [NSJSONSerialization JSONObjectWithData:data options:0 error:&parseErr];
            if ([obj isKindOfClass:[NSDictionary class]]) {
                parsed = (NSDictionary *)obj;
                if (canClearAuth && !SFPJsonBool(parsed, @"ok") &&
                    [SFPJsonStr(parsed, @"error", @"") isEqualToString:@"not_authenticated"]) {
                    isUnauthorized = YES;
                }
            }
        }
        dispatch_async(dispatch_get_main_queue(), ^{
            if (isUnauthorized && reqTokCopy.length > 0 && [[self authToken] isEqualToString:reqTokCopy]) {
                [self logout];
            }
            if (cbCopy) {
                cbCopy(parsed, parseErr);
            }
            [reqTokCopy release];
        });
    }];
}

- (void)handleAnnouncementFromJSON:(NSDictionary *)json {
    if (![json isKindOfClass:[NSDictionary class]]) return;
    NSDictionary *ann = [json objectForKey:@"announcement"];
    if (![ann isKindOfClass:[NSDictionary class]]) return;
    NSString *body = [ann objectForKey:@"body"];
    if (![body isKindOfClass:[NSString class]] || body.length == 0) return;
    id rawId = [ann objectForKey:@"id"];
    if (rawId) {
        NSString *key = [NSString stringWithFormat:@"%@", rawId];
        @synchronized (_shownAnnouncementIds) {
            if ([_shownAnnouncementIds containsObject:key]) {
                return;
            }
            [_shownAnnouncementIds addObject:key];
        }
    }
    NSString *title = [ann objectForKey:@"title"];
    if (![title isKindOfClass:[NSString class]] || title.length == 0) {
        title = @"Server Announcement";
    }
    SFPShowAlert(title, body);
}

- (void)refreshProfileWithCompletion:(void (^)(BOOL ok))completion {
    NSString *tok = [self authToken];
    if (tok.length == 0 || ![self isLoggedIn]) {
        if (completion) completion(NO);
        return;
    }
    void (^cbCopy)(BOOL) = [[completion copy] autorelease];
    NSString *tokCopy = [tok copy];
    NSString *path = [NSString stringWithFormat:@"/private/me?token=%@", tokCopy];
    [self requestPath:path method:@"GET" body:nil completion:^(NSDictionary *json, NSError *err) {
        BOOL ok = (!err && SFPJsonBool(json, @"ok") && [[self authToken] isEqualToString:tokCopy]);
        if (ok) {
            NSDictionary *acct = [json objectForKey:@"account"];
            if (![acct isKindOfClass:[NSDictionary class]]) acct = nil;
            NSInteger ppm = SFPJsonInt(json, @"points_per_minute", 10);
            [self saveAccountDict:acct pointsPerMin:ppm];
            NSArray *fr = [json objectForKey:@"friends"];
            if ([fr isKindOfClass:[NSArray class]]) {
                [self cacheFriendsArray:fr];
            }
            [self handleAnnouncementFromJSON:json];
            [self handleWorldWeatherFromJSON:json];
        }
        [tokCopy release];
        if (cbCopy) {
            cbCopy(ok);
        }
    }];
}

- (NSString *)devDeviceIdentifier {
    NSString *idfv = nil;
    UIDevice *dev = [UIDevice currentDevice];
    if ([dev respondsToSelector:@selector(identifierForVendor)]) {
        NSUUID *u = [dev identifierForVendor];
        if (u) idfv = [u UUIDString];
    }
    if (idfv.length > 0) return idfv;
    NSString *m = [NSString stringWithUTF8String:(sDeviceModel[0] ? sDeviceModel : "iPad")];
    return [NSString stringWithFormat:@"%@-%@", m, ([self username].length > 0 ? [self username] : @"anon")];
}

- (void)handleWorldWeatherFromJSON:(NSDictionary *)json {
    if (![json isKindOfClass:[NSDictionary class]]) return;
    NSDictionary *ww = [json objectForKey:@"world_weather"];
    if (![ww isKindOfClass:[NSDictionary class]]) return;
    BOOL enabled = SFPJsonBool(ww, @"enabled");
    NSString *weather = SFPJsonStr(ww, @"weather", @"");
    NSString *tod = SFPJsonStr(ww, @"time_of_day", @"");
    NSInteger rev = SFPJsonInt(ww, @"revision", 0);
    SFPApplyServerWorldWeather(enabled, weather, tod, rev);
    dispatch_async(dispatch_get_main_queue(), ^{
        [[NSNotificationCenter defaultCenter] postNotificationName:@"SFPWorldWeatherChanged" object:nil];
    });
}

- (void)fetchWorldWeather {
    NSString *devId = [[self devDeviceIdentifier] stringByAddingPercentEscapesUsingEncoding:NSUTF8StringEncoding] ?: @"ios";
    NSString *rawModel = [NSString stringWithUTF8String:(sDeviceModel[0] ? sDeviceModel : "iPad")];
    NSString *model = [rawModel stringByAddingPercentEscapesUsingEncoding:NSUTF8StringEncoding] ?: @"iPad";
    NSString *path = [NSString stringWithFormat:@"/private/world?device_id=%@&model=%@&tweak_ver=%s",
                      devId, model, SFP_TWEAK_VERSION];
    [self requestPath:path method:@"GET" body:nil completion:^(NSDictionary *json, NSError *err) {
        if (!err && SFPJsonBool(json, @"ok")) {
            [self handleWorldWeatherFromJSON:json];
        }
    }];
}

- (void)cacheFriendsArray:(NSArray *)friends {
    @synchronized (_friendsById) {
        [_friendsById removeAllObjects];
        for (NSDictionary *f in friends) {
            if (![f isKindOfClass:[NSDictionary class]]) continue;
            NSString *gid = SFPJsonStr(f, @"gc_player_id", nil);
            if (gid.length > 0) {
                [_friendsById setObject:f forKey:gid];
            }
        }
    }
}

- (NSArray *)cachedFriendIDs {
    @synchronized (_friendsById) {
        return [_friendsById allKeys];
    }
}

- (NSArray *)cachedFriendPlayersForIDs:(NSArray *)ids {
    NSMutableArray *out = [NSMutableArray array];
    @synchronized (_friendsById) {
        for (NSString *pid in ids) {
            NSDictionary *f = [_friendsById objectForKey:pid];
            NSString *alias = SFPJsonStr(f, @"username", pid) ?: pid;
            NSString *disp = SFPJsonStr(f, @"display_name", alias) ?: alias;
            SFPPrivatePlayer *p = [[SFPPrivatePlayer alloc] initWithPlayerId:pid alias:alias displayName:disp];
            [out addObject:p];
            [p release];
        }
    }
    return out;
}

- (void)fetchFriendsWithCompletion:(void (^)(NSArray *friendIDs, NSError *err))completion {
    void (^cbCopy)(NSArray *, NSError *) = [[completion copy] autorelease];
    NSString *tok = [self authToken];
    NSString *path = (tok.length > 0)
        ? [NSString stringWithFormat:@"/private/friends?token=%@", tok]
        : @"/private/friends";
    [self requestPath:path method:@"GET" body:nil completion:^(NSDictionary *json, NSError *err) {
        NSArray *fr = [json objectForKey:@"friends"];
        if ([fr isKindOfClass:[NSArray class]]) {
            [self cacheFriendsArray:fr];
        }
        if (cbCopy) {
            cbCopy([self cachedFriendIDs], nil);
        }
    }];
}

- (void)sendHeartbeat {
    if ([[UIApplication sharedApplication] applicationState] != UIApplicationStateActive) return;
    NSString *tok = [self authToken];
    if (tok.length == 0 || ![self isLoggedIn]) {
        [self fetchWorldWeather];
        return;
    }
    NSString *tokCopy = [tok copy];
    NSDictionary *body = [NSDictionary dictionaryWithObjectsAndKeys:
                          tokCopy, @"token",
                          [NSNumber numberWithInteger:60], @"elapsed_sec",
                          nil];
    [self requestPath:@"/private/heartbeat" method:@"POST" body:body completion:^(NSDictionary *json, NSError *err) {
        if (!err && SFPJsonBool(json, @"ok") && [[self authToken] isEqualToString:tokCopy]) {
            @synchronized (self) {
                _playtimeSeconds = SFPJsonInt(json, @"playtime_seconds", _playtimeSeconds);
                _playtimePoints = SFPJsonInt(json, @"playtime_points", _playtimePoints);
                NSInteger ppm = SFPJsonInt(json, @"points_per_minute", 0);
                if (ppm > 0) _pointsPerMinute = ppm;
                NSString *hbRole = SFPJsonStr(json, @"role", nil);
                if (hbRole.length > 0) {
                    [_userRole release];
                    _userRole = [[hbRole lowercaseString] copy];
                }
                [self persistPrefs];
            }
            [self updateHUDPill];
            [self handleAnnouncementFromJSON:json];
            [self handleWorldWeatherFromJSON:json];
        }
        [tokCopy release];
    }];
}

static volatile BOOL sSFPCrashUploadInFlight = NO;
static volatile BOOL sSFPCrashUploadDone = NO;

- (void)uploadNextCrashItemAtIndex:(NSUInteger)idx items:(NSArray *)items uploadedCount:(NSInteger)uploadedCount hadFailure:(BOOL)hadFailure {
    if (idx >= items.count) {
        sSFPCrashUploadInFlight = NO;
        if (!hadFailure) {
            sSFPCrashUploadDone = YES;
        }
        return;
    }

    NSDictionary *item = [items objectAtIndex:idx];
    NSString *path = [item objectForKey:@"path"];
    NSString *filename = [item objectForKey:@"filename"] ?: @"crash.txt";
    NSString *source = [item objectForKey:@"source"] ?: @"signal";

    dispatch_async(dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_LOW, 0), ^{
        NSFileManager *fm = [[[NSFileManager alloc] init] autorelease];
        NSData *rawData = [NSData dataWithContentsOfFile:path];
        if (!rawData || rawData.length == 0) {
            if (![source isEqualToString:@"apple_ips"]) {
                [fm removeItemAtPath:path error:nil];
            }
            dispatch_async(dispatch_get_main_queue(), ^{
                [self uploadNextCrashItemAtIndex:(idx + 1) items:items uploadedCount:uploadedCount hadFailure:hadFailure];
            });
            return;
        }

        NSUInteger maxBytes = 524288;
        NSData *slice = (rawData.length > maxBytes)
            ? [rawData subdataWithRange:NSMakeRange(0, maxBytes)]
            : rawData;
        NSString *reportText = [[[NSString alloc] initWithData:slice encoding:NSUTF8StringEncoding] autorelease];
        if (!reportText) {
            reportText = [[[NSString alloc] initWithData:slice encoding:NSISOLatin1StringEncoding] autorelease];
        }
        if (!reportText || reportText.length == 0) {
            if (![source isEqualToString:@"apple_ips"]) {
                [fm removeItemAtPath:path error:nil];
            }
            dispatch_async(dispatch_get_main_queue(), ^{
                [self uploadNextCrashItemAtIndex:(idx + 1) items:items uploadedCount:uploadedCount hadFailure:hadFailure];
            });
            return;
        }

        NSDictionary *attrs = [fm attributesOfItemAtPath:path error:nil];
        NSDate *mtime = [attrs objectForKey:NSFileModificationDate];
        NSString *crashedAt = mtime ? [NSString stringWithFormat:@"%.0f", [mtime timeIntervalSince1970]] : @"";
        NSString *sigStr = @"";
        NSRange sigRange = [reportText rangeOfString:@"Exception-Type: "];
        if (sigRange.location != NSNotFound) {
            NSUInteger lineStart = sigRange.location + sigRange.length;
            NSRange lineEnd = [reportText rangeOfString:@"\n" options:0 range:NSMakeRange(lineStart, reportText.length - lineStart)];
            if (lineEnd.location != NSNotFound && lineEnd.location > lineStart) {
                sigStr = [reportText substringWithRange:NSMakeRange(lineStart, MIN((NSUInteger)64, lineEnd.location - lineStart))];
            }
        }
        NSString *reportTweakVer = @SFP_TWEAK_VERSION;
        NSRange tvRange = [reportText rangeOfString:@"Tweak: "];
        if (tvRange.location != NSNotFound) {
            NSUInteger tvStart = tvRange.location + tvRange.length;
            NSRange tvEnd = [reportText rangeOfString:@"\n" options:0 range:NSMakeRange(tvStart, reportText.length - tvStart)];
            if (tvEnd.location != NSNotFound && tvEnd.location > tvStart) {
                NSString *cand = [[reportText substringWithRange:NSMakeRange(tvStart, MIN((NSUInteger)32, tvEnd.location - tvStart))]
                                  stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
                if (cand.length > 0) reportTweakVer = cand;
            }
        }

        NSDictionary *payload = [NSDictionary dictionaryWithObjectsAndKeys:
            [NSNumber numberWithBool:YES], @"consent",
            source, @"source",
            filename, @"filename",
            [NSString stringWithUTF8String:sDeviceModel], @"device_model",
            [NSString stringWithUTF8String:sIOSVersion], @"ios_version",
            reportTweakVer, @"tweak_version",
            [NSString stringWithUTF8String:sAppVersion], @"app_version",
            sigStr, @"signal",
            crashedAt, @"crashed_at",
            reportText, @"report",
            nil];

        dispatch_async(dispatch_get_main_queue(), ^{
            [self requestPath:@"/private/crash-report" method:@"POST" body:payload completion:^(NSDictionary *json, NSError *err) {
                NSInteger nextUploaded = uploadedCount;
                BOOL nextFail = hadFailure;
                if (!err && SFPJsonBool(json, @"ok")) {
                    if (![source isEqualToString:@"apple_ips"]) {
                        [[NSFileManager defaultManager] removeItemAtPath:path error:nil];
                    } else {
                        NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
                        NSMutableArray *sent = [NSMutableArray arrayWithArray:([ud arrayForKey:@"sfp_uploaded_apple_crashes"] ?: [NSArray array])];
                        if (![sent containsObject:filename]) {
                            [sent addObject:filename];
                            while (sent.count > 50) {
                                [sent removeObjectAtIndex:0];
                            }
                            [ud setObject:sent forKey:@"sfp_uploaded_apple_crashes"];
                            [ud synchronize];
                        }
                    }
                    if (!SFPJsonBool(json, @"duplicate")) {
                        nextUploaded++;
                    }
                } else {
                    nextFail = YES;
                }
                [self uploadNextCrashItemAtIndex:(idx + 1) items:items uploadedCount:nextUploaded hadFailure:nextFail];
            }];
        });
    });
}

// Crash reports: nothing is sent until the player agrees (asked once after signing in; panel row).
// Same setting and server endpoint as the iOS 8+ tweak; turning it off deletes the server's copies.
static NSString *const kSFPPrefDiagnosticsConsent = @"sfp_diagnostics_consent";
static UIAlertView *sSFPDiagAlert = nil;

- (BOOL)diagnosticsEnabled {
    return [[NSUserDefaults standardUserDefaults] boolForKey:kSFPPrefDiagnosticsConsent];
}

- (void)setDiagnosticsEnabled:(BOOL)enabled {
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    [ud setBool:enabled forKey:kSFPPrefDiagnosticsConsent];
    [ud synchronize];
    if ([self isLoggedIn]) {
        NSDictionary *body = [NSDictionary dictionaryWithObjectsAndKeys:
                              [NSNumber numberWithBool:enabled], @"enabled",
                              @SFP_TWEAK_VERSION, @"tweak_version", nil];
        [self requestPath:@"/private/diagnostics/consent" method:@"POST" body:body completion:nil];
    }
    if (enabled) {
        sSFPCrashUploadDone = NO;
        [self uploadPendingCrashReports];
    }
}

- (void)askDiagnosticsConsentIfNeeded {
    if (sSFPDiagAlert || ![self isLoggedIn] ||
        [[NSUserDefaults standardUserDefaults] objectForKey:kSFPPrefDiagnosticsConsent] != nil) return;
    sSFPDiagAlert = [[UIAlertView alloc] initWithTitle:@"Help fix crashes?"
        message:@"Send crash reports to this server, linked to your account. They are used only to fix bugs, "
                @"kept up to 30 days, and you can turn this off any time in the SFP menu, which also deletes "
                @"what was sent."
        delegate:self cancelButtonTitle:@"No Thanks" otherButtonTitles:@"Send Reports", nil];
    [sSFPDiagAlert show];
}

- (void)alertView:(UIAlertView *)av didDismissWithButtonIndex:(NSInteger)i {
    if (av != sSFPDiagAlert) return;
    [sSFPDiagAlert autorelease];
    sSFPDiagAlert = nil;
    [self setDiagnosticsEnabled:(i != av.cancelButtonIndex)];
}

- (void)uploadPendingCrashReports {
    if (sSFPCrashUploadInFlight || sSFPCrashUploadDone || ![self diagnosticsEnabled]) return;
    sSFPCrashUploadInFlight = YES;
    NSArray *sentSnapshot = [[NSUserDefaults standardUserDefaults] arrayForKey:@"sfp_uploaded_apple_crashes"] ?: [NSArray array];
    NSArray *alreadySent = [[NSArray alloc] initWithArray:sentSnapshot];

    dispatch_async(dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_LOW, 0), ^{
        NSFileManager *fm = [[[NSFileManager alloc] init] autorelease];
        NSMutableArray *queue = [NSMutableArray array];

        // 1. Tweak's own signal / uncaught-exception logs
        if (sCrashDirPath[0]) {
            NSString *crashDir = [NSString stringWithUTF8String:sCrashDirPath];
            NSArray *files = [fm contentsOfDirectoryAtPath:crashDir error:nil];
            NSArray *sorted = [files sortedArrayUsingSelector:@selector(compare:)];
            for (NSString *fn in sorted) {
                if (![fn hasSuffix:@".txt"]) continue;
                NSString *src = [fn hasPrefix:@"exc_"] ? @"exception" : @"signal";
                [queue addObject:[NSDictionary dictionaryWithObjectsAndKeys:
                    [crashDir stringByAppendingPathComponent:fn], @"path",
                    fn, @"filename",
                    src, @"source",
                    nil]];
                if (queue.count >= 10) break;
            }
        }

        // 2. Opportunistically collect recent Apple ReportCrash logs if readable
        NSString *appleCrashDir = @"/var/mobile/Library/Logs/CrashReporter";
        NSArray *appleFiles = [fm contentsOfDirectoryAtPath:appleCrashDir error:nil];
        if (appleFiles && appleFiles.count > 0) {
            NSSet *sentSet = [NSSet setWithArray:alreadySent];
            NSTimeInterval now = [[NSDate date] timeIntervalSince1970];
            NSMutableArray *candidates = [NSMutableArray array];
            for (NSString *fn in appleFiles) {
                if (![fn hasPrefix:@"SIMS3_UNIVERSAL"]) continue;
                if ([fn rangeOfString:@".synced"].location != NSNotFound) continue;
                if (![fn hasSuffix:@".ips"] && ![fn hasSuffix:@".crash"] && ![fn hasSuffix:@".plist"]) continue;
                if ([sentSet containsObject:fn]) continue;
                NSString *fullPath = [appleCrashDir stringByAppendingPathComponent:fn];
                NSDictionary *attrs = [fm attributesOfItemAtPath:fullPath error:nil];
                NSDate *mtime = [attrs objectForKey:NSFileModificationDate];
                if (!mtime || (now - [mtime timeIntervalSince1970]) > (7.0 * 86400.0)) continue;
                [candidates addObject:[NSDictionary dictionaryWithObjectsAndKeys:
                    fullPath, @"path",
                    fn, @"filename",
                    @"apple_ips", @"source",
                    [NSNumber numberWithDouble:[mtime timeIntervalSince1970]], @"mtime",
                    nil]];
            }
            [candidates sortUsingComparator:^NSComparisonResult(NSDictionary *a, NSDictionary *b) {
                return [[b objectForKey:@"mtime"] compare:[a objectForKey:@"mtime"]];
            }];
            NSUInteger added = 0;
            for (NSDictionary *c in candidates) {
                [queue addObject:c];
                if (++added >= 3) break;
            }
        }
        [alreadySent release];

        NSArray *immutableQueue = [[NSArray alloc] initWithArray:queue];
        dispatch_async(dispatch_get_main_queue(), ^{
            if (immutableQueue.count > 0) {
                [self uploadNextCrashItemAtIndex:0 items:immutableQueue uploadedCount:0 hadFailure:NO];
            } else {
                sSFPCrashUploadInFlight = NO;
                sSFPCrashUploadDone = YES;
            }
            [immutableQueue release];
        });
    });
}

// ============================================================================
// Lifecycle & Floating HUD Pill
// ============================================================================
- (void)onAppDidBecomeActive {
    SFPRecordBreadcrumbC("life", "didBecomeActive");
    SFPVerifyCrashSignalHandlers();
    SFPTuneThumbnailCacheBudgetsIfReady();
    if (!_heartbeatTimer) {
        _heartbeatTimer = [[NSTimer scheduledTimerWithTimeInterval:60.0
                                                            target:self
                                                          selector:@selector(sendHeartbeat)
                                                          userInfo:nil
                                                           repeats:YES] retain];
    }
    SFPRequestWeatherReapply();
    [self fetchWorldWeather];
    if ([self isLoggedIn]) {
        [self refreshProfileWithCompletion:nil];
    }
    if (!sSFPLeanCacheConfigured) {
        sSFPLeanCacheConfigured = YES;
        NSUInteger memCacheCap = (sSFPEnginePhysMem > 0 && sSFPEnginePhysMem < 402653184ULL) ? (256U * 1024U) : (512U * 1024U);
        NSUInteger diskCacheCap = (sSFPEnginePhysMem > 0 && sSFPEnginePhysMem < 402653184ULL) ? (1024U * 1024U) : (2U * 1024U * 1024U);
        Class urlCacheCls = objc_getClass("NSURLCache");
        if (urlCacheCls && [urlCacheCls respondsToSelector:@selector(sharedURLCache)]) {
            id leanCache = [urlCacheCls performSelector:@selector(sharedURLCache)];
            if (leanCache && [leanCache respondsToSelector:@selector(setMemoryCapacity:)]) {
                [leanCache setMemoryCapacity:memCacheCap];
            }
            if (leanCache && [leanCache respondsToSelector:@selector(setDiskCapacity:)]) {
                [leanCache setDiskCapacity:diskCacheCap];
            }
        }
    }
    if (!sSFPCrashUploadDone && !sSFPCrashUploadInFlight) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(4.0 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            if ([self diagnosticsEnabled]) [self uploadPendingCrashReports];
            else [self askDiagnosticsConsentIfNeeded];
        });
    }
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(2.5 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        SFPTuneThumbnailCacheBudgetsIfReady();
        [self ensureHUDPill];
    });
}

- (void)onAppDidEnterBackground {
    SFPRecordBreadcrumbC("life", "didEnterBackground");
    [_heartbeatTimer invalidate];
    [_heartbeatTimer release];
    _heartbeatTimer = nil;
    sSFPFramePaceLastPresent = 0.0;
}

- (void)onMemoryWarning {
    SFPRecordBreadcrumbC("mem", "warning_purge");
    Class urlCacheCls = objc_getClass("NSURLCache");
    if (urlCacheCls && [urlCacheCls respondsToSelector:@selector(sharedURLCache)]) {
        id sharedCache = [urlCacheCls performSelector:@selector(sharedURLCache)];
        if (sharedCache && [sharedCache respondsToSelector:@selector(removeAllCachedResponses)]) {
            [sharedCache performSelector:@selector(removeAllCachedResponses)];
        }
    }
    NSLog(@"[SFPPrivate] Low-memory warning: purged NSURLCache.");
}

- (void)onOrientationChanged {
    dispatch_async(dispatch_get_main_queue(), ^{
        if (!_isDraggingPill) {
            [self syncHUDOverlayLayout];
        }
    });
    // Re-check briefly after rotation finishes so iOS 6 statusBarOrientation has settled
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.25 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        if (!_isDraggingPill) {
            [self syncHUDOverlayLayout];
        }
    });
}

#define SFP_PILL_W 92.0f
#define SFP_PILL_H 26.0f

- (CGPoint)pillCenterInSize:(CGSize)os {
    CGFloat cx = os.width - SFP_PILL_W * 0.5f - 10.0f;
    CGFloat cy = ((os.height <= 400.0f) ? 10.0f : 22.0f) + SFP_PILL_H * 0.5f;
    if (_hasSavedPillPos) {
        cx = (CGFloat)(os.width * _pillNormX);
        cy = (CGFloat)(os.height * _pillNormY);
    }
    cx = MAX(SFP_PILL_W * 0.5f + 4.0f, MIN(os.width - SFP_PILL_W * 0.5f - 4.0f, cx));
    cy = MAX(SFP_PILL_H * 0.5f + 4.0f, MIN(os.height - SFP_PILL_H * 0.5f - 4.0f, cy));
    return CGPointMake(floorf(cx), floorf(cy));
}

- (void)syncHUDOverlayLayout {
    if (!_hudOverlay) return;
    UIWindow *win = [_hudOverlay window];
    if (!win || win.windowLevel != UIWindowLevelNormal) {
        win = SFPMainAppWindow();
    }
    if (!win) return;
    if ([_hudOverlay superview] != win) {
        [win addSubview:_hudOverlay];
    }

    CGSize ws = win.bounds.size;
    if (ws.width >= ws.height) {
        // iOS 8+: UIWindow already rotates natively into landscape coordinate space
        _hudOverlay.transform = CGAffineTransformIdentity;
        _hudOverlay.frame = win.bounds;
        _hudOverlay.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    } else {
        // iOS 5-7: UIWindow stays permanently in portrait (e.g. 320x480 on iPhone 3GS).
        // Rotate our transparent pass-through overlay into the active landscape orientation.
        _hudOverlay.autoresizingMask = UIViewAutoresizingNone;
        CGFloat angle = (CGFloat)M_PI_2; // Default matches Info.plist UIInterfaceOrientationLandscapeRight
        UIInterfaceOrientation orient = [[UIApplication sharedApplication] statusBarOrientation];
        if (orient == UIInterfaceOrientationLandscapeLeft) {
            angle = -(CGFloat)M_PI_2;
        } else if (orient == UIInterfaceOrientationLandscapeRight) {
            angle = (CGFloat)M_PI_2;
        } else if (win.rootViewController && win.rootViewController.view) {
            CGAffineTransform rt = win.rootViewController.view.transform;
            CGFloat rvAngle = (CGFloat)atan2((double)rt.b, (double)rt.a);
            if (fabs((double)rvAngle) > 0.5) {
                angle = rvAngle;
            }
        }
        _hudOverlay.transform = CGAffineTransformIdentity;
        _hudOverlay.bounds = CGRectMake(0.0f, 0.0f, ws.height, ws.width);
        _hudOverlay.center = CGPointMake(ws.width * 0.5f, ws.height * 0.5f);
        _hudOverlay.transform = CGAffineTransformMakeRotation(angle);
    }
    if (_hudPill && !_isDraggingPill) {
        _hudPill.center = [self pillCenterInSize:_hudOverlay.bounds.size];
    }
}

- (UIView *)hudOverlayInFront {
    UIWindow *win = SFPMainAppWindow();
    if (!win) return nil;
    if (!_hudOverlay) {
        _hudOverlay = [[SFPHUDOverlayView alloc] initWithFrame:win.bounds];
        _hudOverlay.backgroundColor = [UIColor clearColor];
        _hudOverlay.opaque = NO;
    }
    [self syncHUDOverlayLayout];
    UIViewController *topVC = SFPTopViewController();
    if (![topVC isKindOfClass:[SFPControlPanelViewController class]] &&
        ![topVC isKindOfClass:[SFPLoginViewController class]] &&
        [[win subviews] lastObject] != _hudOverlay) {
        [win bringSubviewToFront:_hudOverlay];
    }
    return _hudOverlay;
}

- (void)ensureHUDPill {
    if (_pillHidden || ![self hudOverlayInFront]) return;
    if (!_hudPill) {
        // Flat and opaque: shadow, gradient and translucency over the game cost frames on old GPUs.
        _hudPill = [[UIButton buttonWithType:UIButtonTypeCustom] retain];
        _hudPill.bounds = CGRectMake(0.0f, 0.0f, SFP_PILL_W, SFP_PILL_H);
        _hudPill.opaque = YES;
        _hudPill.backgroundColor = [UIColor colorWithRed:0.10f green:0.20f blue:0.34f alpha:1.0f];
        _hudPill.titleLabel.font = [UIFont boldSystemFontOfSize:11.0f];
        _hudPill.titleLabel.adjustsFontSizeToFitWidth = YES;
        [_hudPill setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
        [_hudPill addTarget:self action:@selector(presentControlPanel) forControlEvents:UIControlEventTouchUpInside];
        UIPanGestureRecognizer *pan = [[UIPanGestureRecognizer alloc] initWithTarget:self action:@selector(onPillDragged:)];
        [_hudPill addGestureRecognizer:pan];
        [pan release];
        _hudPill.center = [self pillCenterInSize:_hudOverlay.bounds.size];
    }
    if ([_hudPill superview] != _hudOverlay) {
        [_hudOverlay addSubview:_hudPill];
    }
    _hudPill.hidden = _pillCovered;
    [self updateHUDPill];
}

- (void)setPillCovered:(BOOL)covered {
    _pillCovered = covered;
    _hudPill.hidden = covered || _pillHidden;
}

- (void)savePillNormalizedPosition {
    if (!_hudPill || !_hudOverlay) return;
    CGSize os = _hudOverlay.bounds.size;
    if (os.width <= 0.0f || os.height <= 0.0f) return;
    _hasSavedPillPos = YES;
    _pillNormX = (double)_hudPill.center.x / (double)os.width;
    _pillNormY = (double)_hudPill.center.y / (double)os.height;
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    [ud setDouble:_pillNormX forKey:kSFPPrefPillNormX];
    [ud setDouble:_pillNormY forKey:kSFPPrefPillNormY];
    [ud synchronize];
}

- (void)resetHUDPillPosition {
    _hasSavedPillPos = NO;
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    [ud removeObjectForKey:kSFPPrefPillNormX];
    [ud removeObjectForKey:kSFPPrefPillNormY];
    [ud synchronize];
    [self syncHUDOverlayLayout];
}

- (void)onPillDragged:(UIPanGestureRecognizer *)pan {
    UIView *superv = [_hudPill superview];
    if (!superv) return;
    UIGestureRecognizerState st = [pan state];
    if (st == UIGestureRecognizerStateBegan) _isDraggingPill = YES;
    CGPoint delta = [pan translationInView:superv], c = _hudPill.center;
    CGSize os = superv.bounds.size;
    c.x = MAX(SFP_PILL_W * 0.5f + 4.0f, MIN(os.width - SFP_PILL_W * 0.5f - 4.0f, c.x + delta.x));
    c.y = MAX(SFP_PILL_H * 0.5f + 4.0f, MIN(os.height - SFP_PILL_H * 0.5f - 4.0f, c.y + delta.y));
    _hudPill.center = c;
    [pan setTranslation:CGPointZero inView:superv];
    if (st == UIGestureRecognizerStateEnded || st == UIGestureRecognizerStateCancelled) {
        _isDraggingPill = NO;
        [self savePillNormalizedPosition];
    }
}

- (void)updateHUDPill {
    dispatch_async(dispatch_get_main_queue(), ^{
        if (!_hudPill) return;
        NSString *txt = [self isLoggedIn] ? [NSString stringWithFormat:@"SFP %ld PT", (long)_playtimePoints] : @"SFP Sign In";
        if (![txt isEqualToString:[_hudPill titleForState:UIControlStateNormal]]) {
            [_hudPill setTitle:txt forState:UIControlStateNormal];
        }
    });
}

- (void)hideHUDPill {
    _pillHidden = YES;
    [_hudPill removeFromSuperview];
}


- (void)presentLoginFrom:(UIViewController *)presenter completion:(SFPLoginDoneBlock)done {
    dispatch_async(dispatch_get_main_queue(), ^{
        UIViewController *host = presenter ?: SFPTopViewController();
        if (!host) {
            if (done) done(NO);
            return;
        }
        SFPLoginViewController *vc = [[SFPLoginViewController alloc] initWithCompletion:done];
        [host presentViewController:vc animated:YES completion:nil];
        [vc release];
    });
}

- (void)presentControlPanel {
    dispatch_async(dispatch_get_main_queue(), ^{
        if (_panelVisible) return;
        UIViewController *host = SFPTopViewController();
        if (!host || [host presentedViewController] != nil ||
            [host isKindOfClass:[SFPLoginViewController class]] ||
            [host isKindOfClass:[SFPControlPanelViewController class]]) {
            return;
        }
        _panelVisible = YES;
        SFPControlPanelViewController *vc = [[SFPControlPanelViewController alloc] init];
        vc.modalPresentationStyle = UIModalPresentationFormSheet;
        [host presentViewController:vc animated:YES completion:^{
            _panelVisible = NO;
        }];
        [vc release];
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(1.5 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            _panelVisible = NO;
        });
    });
}

- (void (^)(UIViewController *, NSError *))storedGCAuthHandler {
    @synchronized (self) {
        return [[_storedGCAuthHandler retain] autorelease];
    }
}

- (void)setStoredGCAuthHandler:(void (^)(UIViewController *, NSError *))handler {
    @synchronized (self) {
        [_storedGCAuthHandler release];
        _storedGCAuthHandler = [handler copy];
    }
}

- (void)notifyGCAuthStateChanged {
    void (^h)(UIViewController *, NSError *) = [self storedGCAuthHandler];
    if (h && [self isLoggedIn]) {
        void (^hCopy)(UIViewController *, NSError *) = [[h copy] autorelease];
        dispatch_async(dispatch_get_main_queue(), ^{
            hCopy(nil, nil);
        });
    }
}

// ============================================================================
// Playtime Store Engine (replaces Apple StoreKit completely)
// ============================================================================
- (void)addStoreObserver:(id<SKPaymentTransactionObserver>)obs {
    if (!obs) return;
    @synchronized (_storeObservers) {
        if (![_storeObservers containsObject:obs]) {
            [_storeObservers addObject:obs];
        }
    }
}

- (void)removeStoreObserver:(id<SKPaymentTransactionObserver>)obs {
    if (!obs) return;
    @synchronized (_storeObservers) {
        [_storeObservers removeObject:obs];
    }
}

- (NSArray *)activeTransactions {
    @synchronized (_activeTransactions) {
        return [NSArray arrayWithArray:_activeTransactions];
    }
}

- (void)finishStoreTransaction:(SKPaymentTransaction *)tx {
    if (!tx) return;
    [[tx retain] autorelease];
    @synchronized (_activeTransactions) {
        [_activeTransactions removeObject:tx];
    }
    NSArray *obsCopy = nil;
    @synchronized (_storeObservers) {
        obsCopy = [[NSArray alloc] initWithArray:_storeObservers];
    }
    SKPaymentQueue *q = [SKPaymentQueue defaultQueue];
    NSArray *removedList = [NSArray arrayWithObject:tx];
    for (id<SKPaymentTransactionObserver> obs in obsCopy) {
        if ([obs respondsToSelector:@selector(paymentQueue:removedTransactions:)]) {
            [obs paymentQueue:q removedTransactions:removedList];
        }
    }
    [obsCopy release];
}

- (void)deliverTransaction:(SFPPlaytimeTransaction *)tx onQueue:(SKPaymentQueue *)queue {
    if (!tx) return;
    @synchronized (_activeTransactions) {
        if (![_activeTransactions containsObject:tx]) {
            [_activeTransactions addObject:tx];
        }
    }
    NSArray *obsCopy = nil;
    @synchronized (_storeObservers) {
        obsCopy = [[NSArray alloc] initWithArray:_storeObservers];
    }
    NSArray *txList = [NSArray arrayWithObject:tx];
    for (id<SKPaymentTransactionObserver> obs in obsCopy) {
        if ([obs respondsToSelector:@selector(paymentQueue:updatedTransactions:)]) {
            [obs paymentQueue:queue updatedTransactions:txList];
        }
    }
    [obsCopy release];
}

- (void)writeLatestReceiptFile:(NSData *)receiptData {
    if (!receiptData || receiptData.length == 0) return;
    NSString *path = [NSTemporaryDirectory() stringByAppendingPathComponent:@"sfp_playtime_receipt.bin"];
    if ([receiptData writeToFile:path atomically:YES]) {
        NSURL *u = [NSURL fileURLWithPath:path];
        @synchronized (self) {
            [_lastReceiptFileURL release];
            _lastReceiptFileURL = [u retain];
        }
    }
}

- (void)handleStoreProductsRequest:(SKProductsRequest *)req productIDs:(NSSet *)pids {
    NSArray *pidArray = pids ? [pids allObjects] : [NSArray array];
    NSString *tok = [self authToken];
    NSDictionary *body = [NSDictionary dictionaryWithObjectsAndKeys:
                          tok ?: @"", @"token",
                          pidArray, @"product_ids",
                          nil];
    [self requestPath:@"/private/store/catalog" method:@"POST" body:body completion:^(NSDictionary *json, NSError *err) {
        if (objc_getAssociatedObject(req, &kSFPCancelledRequestKey) != nil) {
            return;
        }
        id<SKProductsRequestDelegate> del = [req delegate];
        if (!del) {
            return;
        }
        if (err || !json || !SFPJsonBool(json, @"ok")) {
            if ([del respondsToSelector:@selector(request:didFailWithError:)]) {
                NSError *outErr = err ?: [NSError errorWithDomain:@"SFPPlaytimeStore" code:-2 userInfo:nil];
                [del request:req didFailWithError:outErr];
            }
            return;
        }

        id bal = [json objectForKey:@"balance"];
        if ([bal isKindOfClass:[NSNumber class]] && [self isLoggedIn]) {
            @synchronized (self) {
                _playtimePoints = [bal integerValue];
                [self persistPrefs];
            }
            [self updateHUDPill];
        }

        id rawProdsObj = [json objectForKey:@"products"];
        NSArray *rawProds = [rawProdsObj isKindOfClass:[NSArray class]] ? (NSArray *)rawProdsObj : nil;
        NSMutableArray *skProds = [NSMutableArray arrayWithCapacity:[rawProds count]];
        for (NSDictionary *d in rawProds) {
            if (![d isKindOfClass:[NSDictionary class]]) continue;
            SFPPlaytimeProduct *p = [[SFPPlaytimeProduct alloc]
                initWithProductId:SFPJsonStr(d, @"product_id", @"")
                            title:SFPJsonStr(d, @"title", @"Playtime Item")
                             desc:SFPJsonStr(d, @"description", @"")
                           points:SFPJsonInt(d, @"points_cost", 0)];
            [skProds addObject:p];
            [p release];
        }

        SFPPlaytimeProductsResponse *resp = [[SFPPlaytimeProductsResponse alloc]
            initWithProducts:skProds invalid:[NSArray array]];
        if ([del respondsToSelector:@selector(productsRequest:didReceiveResponse:)]) {
            [del productsRequest:req didReceiveResponse:resp];
        }
        if ([del respondsToSelector:@selector(requestDidFinish:)]) {
            [del requestDidFinish:req];
        }
        [resp release];
    }];
}

- (void)executeStorePurchaseForPayment:(SKPayment *)payment queue:(SKPaymentQueue *)queue {
    NSString *pid = [payment productIdentifier] ?: @"";
    // Mirror Apple's real StoreKit lifecycle: deliver Purchasing first, then update same tx object
    SFPPlaytimeTransaction *tx = [[[SFPPlaytimeTransaction alloc]
        initWithPayment:payment
                  state:SKPaymentTransactionStatePurchasing
                   txId:@"sfp-tx-pending"
                receipt:nil
                  error:nil] autorelease];
    [self deliverTransaction:tx onQueue:queue];

    NSString *tok = [self authToken];
    NSString *tokCopy = [tok copy];
    NSDictionary *body = [NSDictionary dictionaryWithObjectsAndKeys:
                          tokCopy ?: @"", @"token",
                          pid, @"product_id",
                          nil];
    [self requestPath:@"/private/store/purchase" method:@"POST" body:body completion:^(NSDictionary *json, NSError *err) {
        if (!err && SFPJsonBool(json, @"ok")) {
            NSInteger txNum = SFPJsonInt(json, @"tx_id", 0);
            NSString *receiptTok = SFPJsonStr(json, @"receipt_token", @"sfp-pt-0");
            NSInteger newBal = SFPJsonInt(json, @"balance", 0);
            NSInteger cost = SFPJsonInt(json, @"cost", 0);
            NSString *itemTitle = SFPJsonStr(json, @"title", pid);

            if (tokCopy.length > 0 && [[self authToken] isEqualToString:tokCopy]) {
                @synchronized (self) {
                    _playtimePoints = newBal;
                    [self persistPrefs];
                }
                [self updateHUDPill];
            }

            NSData *receiptData = [receiptTok dataUsingEncoding:NSUTF8StringEncoding];
            [self writeLatestReceiptFile:receiptData];
            NSString *txId = [NSString stringWithFormat:@"sfp-tx-%ld", (long)txNum];
            [tx updateState:SKPaymentTransactionStatePurchased
                       txId:txId
                    receipt:receiptData
                      error:nil];
            [self deliverTransaction:tx onQueue:queue];

            NSLog(@"[SFPPrivate] Redeemed %@ for %ld PT (remaining: %ld PT, tx=%@)",
                  itemTitle, (long)cost, (long)newBal, txId);
        } else {
            NSString *errCode = SFPJsonStr(json, @"error", @"");
            if ([errCode isEqualToString:@"insufficient_points"]) {
                NSInteger bal = SFPJsonInt(json, @"balance", 0);
                NSInteger reqPts = SFPJsonInt(json, @"required", 0);
                NSInteger ppm = SFPJsonInt(json, @"points_per_minute", 0);
                if (ppm <= 0) ppm = [self pointsPerMinute];
                NSString *msg = [NSString stringWithFormat:
                    @"You need %ld PT for this item, but you have %ld PT.\n\nKeep playing to earn +%ld PT per minute!",
                    (long)reqPts, (long)bal, (long)ppm];
                SFPShowAlert(@"Not Enough Playtime Points", msg);
            } else {
                NSString *msg = SFPJsonStr(json, @"message", nil)
                    ?: (err ? [err localizedDescription] : @"Could not complete Playtime Store purchase.");
                SFPShowAlert(@"Playtime Store", msg);
            }
            NSError *cancelErr = [NSError errorWithDomain:SKErrorDomain
                                                     code:SKErrorPaymentCancelled
                                                 userInfo:[NSDictionary dictionaryWithObject:@"Cancelled"
                                                                                      forKey:NSLocalizedDescriptionKey]];
            [tx updateState:SKPaymentTransactionStateFailed
                       txId:@"sfp-tx-failed"
                    receipt:nil
                      error:cancelErr];
            [self deliverTransaction:tx onQueue:queue];
        }
        [tokCopy release];
    }];
}

- (void)handleStoreAddPayment:(SKPayment *)payment queue:(SKPaymentQueue *)queue {
    if (![self isLoggedIn]) {
        [self presentLoginFrom:SFPTopViewController() completion:^(BOOL loggedIn) {
            if (loggedIn) {
                [self executeStorePurchaseForPayment:payment queue:queue];
            } else {
                NSError *cancelErr = [NSError errorWithDomain:SKErrorDomain
                                                         code:SKErrorPaymentCancelled
                                                     userInfo:nil];
                SFPPlaytimeTransaction *tx = [[SFPPlaytimeTransaction alloc]
                    initWithPayment:payment
                              state:SKPaymentTransactionStateFailed
                               txId:@"sfp-tx-cancelled"
                            receipt:nil
                              error:cancelErr];
                [self deliverTransaction:tx onQueue:queue];
                [tx release];
            }
        }];
        return;
    }
    [self executeStorePurchaseForPayment:payment queue:queue];
}

- (void)handleStoreRestoreOnQueue:(SKPaymentQueue *)queue {
    dispatch_async(dispatch_get_main_queue(), ^{
        NSArray *obsCopy = nil;
        @synchronized (_storeObservers) {
            obsCopy = [[NSArray alloc] initWithArray:_storeObservers];
        }
        for (id<SKPaymentTransactionObserver> obs in obsCopy) {
            if ([obs respondsToSelector:@selector(paymentQueueRestoreCompletedTransactionsFinished:)]) {
                [obs paymentQueueRestoreCompletedTransactionsFinished:queue];
            }
        }
        [obsCopy release];
    });
}

@end

// ============================================================================
// Category Swizzles — StoreKit & NSBundle (Playtime Store, Zero Real Money)
// ============================================================================
@implementation NSNumberFormatter (SFPPlaytimeFormat)
- (NSString *)sfp_stringFromNumber:(NSNumber *)number {
    if (SFPIsPlaytimeLocale([self locale])) {
        double v = [number doubleValue];
        if (v <= 0.001) return @"FREE";
        return [NSString stringWithFormat:@"%ld PT", (long)llround(v)];
    }
    return [self sfp_stringFromNumber:number];
}
@end

static BOOL sSFPDataPushDLCReady = NO;
static int sSFPClearedDLCStateCount = 0;

static BOOL SFPIsSkippableScanDir(NSString *name) {
    if (!name || [name length] == 0) return YES;
    if ([name hasPrefix:@"com.apple."]) return YES;
    return ([name caseInsensitiveCompare:@"savegames"] == NSOrderedSame ||
            [name caseInsensitiveCompare:@"Crashes"] == NSOrderedSame ||
            [name caseInsensitiveCompare:@"Cookies"] == NSOrderedSame ||
            [name caseInsensitiveCompare:@"WebKit"] == NSOrderedSame ||
            [name caseInsensitiveCompare:@"Snapshots"] == NSOrderedSame ||
            [name caseInsensitiveCompare:@"Preferences"] == NSOrderedSame ||
            [name caseInsensitiveCompare:@"models"] == NSOrderedSame ||
            [name caseInsensitiveCompare:@"textures"] == NSOrderedSame ||
            [name caseInsensitiveCompare:@"textures_cas"] == NSOrderedSame ||
            [name caseInsensitiveCompare:@"sound"] == NSOrderedSame ||
            [name caseInsensitiveCompare:@"animations"] == NSOrderedSame);
}

static BOOL SFPScanDirForDataPushDLC(NSFileManager *fm, NSString *dir, int depth,
                                     NSData *needle1, NSData *needle2) {
    if (!fm || !dir || depth > 5) return NO;
    NSAutoreleasePool *pool = [[NSAutoreleasePool alloc] init];
    NSArray *entries = [fm contentsOfDirectoryAtPath:dir error:nil];
    BOOL found = NO;
    for (NSString *entry in entries) {
        NSString *lower = [entry lowercaseString];
        NSString *full = [dir stringByAppendingPathComponent:entry];
        BOOL isDir = NO;
        if (![fm fileExistsAtPath:full isDirectory:&isDir]) {
            continue;
        }
        if (!isDir) {
            if ([lower isEqualToString:@"universal_dlc_streaming.sb"] ||
                [lower isEqualToString:@"universal_dlc_streaming.sba"]) {
                found = YES;
                break;
            }
            if ([lower isEqualToString:@"datapush_manifest.sb"]) {
                NSDictionary *attrs = [fm attributesOfItemAtPath:full error:nil];
                unsigned long long fsize = [attrs fileSize];
                if (fsize > 512ULL && fsize <= 8ULL * 1024ULL * 1024ULL) {
                    NSData *blob = [NSData dataWithContentsOfFile:full];
                    if (blob && [blob length] > 512) {
                        NSRange fullRange = NSMakeRange(0, [blob length]);
                        if ((needle1 && [blob rangeOfData:needle1 options:0 range:fullRange].location != NSNotFound) ||
                            (needle2 && [blob rangeOfData:needle2 options:0 range:fullRange].location != NSNotFound)) {
                            found = YES;
                            break;
                        }
                    }
                }
            }
        } else if (depth < 5 && !SFPIsSkippableScanDir(entry)) {
            if (SFPScanDirForDataPushDLC(fm, full, depth + 1, needle1, needle2)) {
                found = YES;
                break;
            }
        }
    }
    [pool drain];
    return found;
}

static BOOL SFPHasDownloadedDataPushDLC(void) {
    if (sSFPDataPushDLCReady) return YES;

    NSString *home = NSHomeDirectory();
    if (!home || [home length] == 0) return NO;

    NSAutoreleasePool *pool = [[NSAutoreleasePool alloc] init];
    NSFileManager *fm = [[[NSFileManager alloc] init] autorelease];
    NSArray *roots = [NSArray arrayWithObjects:
        [home stringByAppendingPathComponent:@"Library/Caches"],
        [home stringByAppendingPathComponent:@"Documents"],
        [home stringByAppendingPathComponent:@"Library/Application Support"],
        nil];

    // 1. Direct fast-path check for extracted universal_dlc_streaming.sb in common mount roots
    NSArray *streamingRelPaths = [NSArray arrayWithObjects:
        @"download_updates/published/texturepacks_universal/universal_dlc_streaming.sb",
        @"download_updates/texturepacks_universal/universal_dlc_streaming.sb",
        @"download_to/published.updates/published/texturepacks_universal/universal_dlc_streaming.sb",
        @"download_to/published.updates/texturepacks_universal/universal_dlc_streaming.sb",
        @"download_to/published/texturepacks_universal/universal_dlc_streaming.sb",
        @"published.updates/published/texturepacks_universal/universal_dlc_streaming.sb",
        @"published.updates/texturepacks_universal/universal_dlc_streaming.sb",
        @"published/texturepacks_universal/universal_dlc_streaming.sb",
        nil];

    for (NSString *root in roots) {
        for (NSString *rel in streamingRelPaths) {
            if ([fm fileExistsAtPath:[root stringByAppendingPathComponent:rel]]) {
                sSFPDataPushDLCReady = YES;
                [pool drain];
                return YES;
            }
        }
    }

    // 2. Bounded recursive scan (depth <= 5) catches dp_update_* mounts, nested
    //    datapush_manifest.sb referencing manifest_400 packs, and universal_dlc_streaming.sb/.sba
    NSData *needle1 = [@"universal_dlc_streaming.sb" dataUsingEncoding:NSASCIIStringEncoding];
    NSData *needle2 = [@"datapush_dlc_" dataUsingEncoding:NSASCIIStringEncoding];
    for (NSString *root in roots) {
        if (SFPScanDirForDataPushDLC(fm, root, 0, needle1, needle2)) {
            sSFPDataPushDLCReady = YES;
            [pool drain];
            return YES;
        }
    }

    [pool drain];
    return NO;
}

static int SFPClearStaleDLCStateInDir(NSFileManager *fm, NSString *dir, int depth) {
    if (!fm || !dir || depth > 4) return 0;
    NSAutoreleasePool *pool = [[NSAutoreleasePool alloc] init];
    NSArray *entries = [fm contentsOfDirectoryAtPath:dir error:nil];
    int cleared = 0;
    for (NSString *entry in entries) {
        NSString *lower = [entry lowercaseString];
        NSString *full = [dir stringByAppendingPathComponent:entry];
        BOOL isDir = NO;
        if (![fm fileExistsAtPath:full isDirectory:&isDir]) {
            continue;
        }
        if (!isDir) {
            if ([lower isEqualToString:@"dlc_state.sb"] ||
                [lower isEqualToString:@"dlc_state.sb.tmp"] ||
                [lower isEqualToString:@"dlc_state.sb.bak"]) {
                if ([fm removeItemAtPath:full error:nil]) {
                    NSLog(@"[SFPPrivate] Cleared stale %@ to prevent stuck Post-Lv10 404 update loop", full);
                    cleared++;
                }
            }
        } else if (depth < 4 &&
                   !SFPIsSkippableScanDir(entry) &&
                   [entry caseInsensitiveCompare:@"published"] != NSOrderedSame &&
                   [entry caseInsensitiveCompare:@"published.updates"] != NSOrderedSame &&
                   [entry caseInsensitiveCompare:@"texturepacks_universal"] != NSOrderedSame) {
            cleared += SFPClearStaleDLCStateInDir(fm, full, depth + 1);
        }
    }
    [pool drain];
    return cleared;
}

static int SFPClearStaleDLCStateFiles(void) {
    NSString *home = NSHomeDirectory();
    if (!home || [home length] == 0) return 0;

    NSAutoreleasePool *pool = [[NSAutoreleasePool alloc] init];
    NSFileManager *fm = [[[NSFileManager alloc] init] autorelease];
    NSArray *roots = [NSArray arrayWithObjects:
        [home stringByAppendingPathComponent:@"Documents"],
        [home stringByAppendingPathComponent:@"Library/Caches"],
        [home stringByAppendingPathComponent:@"Library/Application Support"],
        nil];

    int removed = 0;
    for (NSString *root in roots) {
        removed += SFPClearStaleDLCStateInDir(fm, root, 0);
    }
    if (removed > 0) {
        char buf[48];
        snprintf(buf, sizeof(buf), "cleared=%d", removed);
        SFPRecordBreadcrumbC("dlc_reset", buf);
    }
    [pool drain];
    return removed;
}

@implementation NSBundle (SFPPlaytimeReceipt)
- (NSURL *)sfp_appStoreReceiptURL {
    if (self == sSFPMainBundle) {
        NSURL *u = [[SFPPrivateManager shared] lastReceiptFileURL];
        if (u) return u;
    }
    return [self sfp_appStoreReceiptURL];
}
- (id)sfp_objectForInfoDictionaryKey:(NSString *)key {
    if (self == sSFPMainBundle && key && [key isEqualToString:@"EnableDLC"]) {
        // Post-Level-10 & Bridging DLC assets are delivered directly via DataPush (manifest_400)
        // and mounted over /published. Only set EnableDLC = @"NO" (m_HasFullAssets = 1) once
        // manifest_400 has actually been downloaded onto disk — otherwise a fresh device without
        // universal_dlc_streaming.sb crashes on startup before DataPushProcess can download it!
        if (SFPHasDownloadedDataPushDLC()) {
            NSLog(@"[SFPPrivate] EnableDLC -> NO (DataPush DLC mounted on disk)");
            return @"NO";
        }
        NSLog(@"[SFPPrivate] EnableDLC -> passthrough YES (waiting for DataPush manifest_400 download)");
    }
    return [self sfp_objectForInfoDictionaryKey:key];
}
@end

@implementation SKProductsRequest (SFPPlaytimeStore)
- (id)sfp_initWithProductIdentifiers:(NSSet *)productIdentifiers {
    id res = [self sfp_initWithProductIdentifiers:productIdentifiers];
    if (res && productIdentifiers) {
        objc_setAssociatedObject(res, &kSFPRequestedProductIDsKey, productIdentifiers, OBJC_ASSOCIATION_COPY_NONATOMIC);
    }
    return res;
}
- (void)sfp_start {
    NSSet *pids = objc_getAssociatedObject(self, &kSFPRequestedProductIDsKey);
    [[SFPPrivateManager shared] handleStoreProductsRequest:self productIDs:pids];
}
- (void)sfp_cancel {
    objc_setAssociatedObject(self, &kSFPCancelledRequestKey, [NSNumber numberWithBool:YES], OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    [self setDelegate:nil];
}
@end

@implementation SKPayment (SFPPlaytimeStore)
+ (id)sfp_paymentWithProduct:(SKProduct *)product {
    NSString *pid = [product productIdentifier] ?: @"";
    return [[[SFPPlaytimePayment alloc] initWithProductId:pid] autorelease];
}
+ (id)sfp_paymentWithProductIdentifier:(NSString *)identifier {
    return [[[SFPPlaytimePayment alloc] initWithProductId:(identifier ?: @"")] autorelease];
}
@end

@implementation SKMutablePayment (SFPPlaytimeStore)
+ (id)sfp_mutablePaymentWithProduct:(SKProduct *)product {
    NSString *pid = [product productIdentifier] ?: @"";
    return [[[SFPPlaytimePayment alloc] initWithProductId:pid] autorelease];
}
+ (id)sfp_mutablePaymentWithProductIdentifier:(NSString *)identifier {
    return [[[SFPPlaytimePayment alloc] initWithProductId:(identifier ?: @"")] autorelease];
}
@end

@implementation SKPaymentQueue (SFPPlaytimeStore)
+ (BOOL)sfp_canMakePayments { return YES; }
- (void)sfp_addTransactionObserver:(id<SKPaymentTransactionObserver>)observer {
    [[SFPPrivateManager shared] addStoreObserver:observer];
}
- (void)sfp_removeTransactionObserver:(id<SKPaymentTransactionObserver>)observer {
    [[SFPPrivateManager shared] removeStoreObserver:observer];
}
- (NSArray *)sfp_transactions {
    return [[SFPPrivateManager shared] activeTransactions];
}
- (void)sfp_addPayment:(SKPayment *)payment {
    [[SFPPrivateManager shared] handleStoreAddPayment:payment queue:self];
}
- (void)sfp_finishTransaction:(SKPaymentTransaction *)transaction {
    [[SFPPrivateManager shared] finishStoreTransaction:transaction];
}
- (void)sfp_restoreCompletedTransactions {
    [[SFPPrivateManager shared] handleStoreRestoreOnQueue:self];
}
@end

// ============================================================================
// Category Swizzles — GameKit (Private Server Login & Party Boat Neighbors)
// ============================================================================
@implementation GKLocalPlayer (SFPPrivateLogin)
- (BOOL)sfp_isAuthenticated {
    return [[SFPPrivateManager shared] isLoggedIn];
}
- (BOOL)sfp_isUnderage {
    return NO;
}
- (NSString *)sfp_playerID {
    return [[SFPPrivateManager shared] gcPlayerID];
}
- (NSString *)sfp_alias {
    return [[SFPPrivateManager shared] displayName];
}
- (NSString *)sfp_displayName {
    return [[SFPPrivateManager shared] displayName];
}
- (NSArray *)sfp_friends {
    return [[SFPPrivateManager shared] cachedFriendIDs];
}
- (void (^)(UIViewController *, NSError *))sfp_authenticateHandler {
    return [[SFPPrivateManager shared] storedGCAuthHandler];
}
- (void)sfp_authenticateWithCompletionHandler:(void (^)(NSError *error))completionHandler {
    void (^cbCopy)(NSError *) = [[completionHandler copy] autorelease];
    if ([[SFPPrivateManager shared] isLoggedIn]) {
        [[SFPPrivateManager shared] refreshProfileWithCompletion:^(BOOL ok) {
            if (ok || [[SFPPrivateManager shared] isLoggedIn]) {
                if (cbCopy) {
                    cbCopy(nil);
                }
                return;
            }
            [[SFPPrivateManager shared] presentLoginFrom:nil completion:^(BOOL loggedIn) {
                if (cbCopy) {
                    NSError *err = loggedIn ? nil : [NSError errorWithDomain:GKErrorDomain code:GKErrorCancelled userInfo:nil];
                    cbCopy(err);
                }
            }];
        }];
        return;
    }
    [[SFPPrivateManager shared] presentLoginFrom:nil completion:^(BOOL loggedIn) {
        if (cbCopy) {
            NSError *err = loggedIn ? nil : [NSError errorWithDomain:GKErrorDomain code:GKErrorCancelled userInfo:nil];
            cbCopy(err);
        }
    }];
}
- (void)sfp_setAuthenticateHandler:(void (^)(UIViewController *viewController, NSError *error))handler {
    [[SFPPrivateManager shared] setStoredGCAuthHandler:handler];
    if (!handler) return;
    void (^hCopy)(UIViewController *, NSError *) = [[handler copy] autorelease];
    if ([[SFPPrivateManager shared] isLoggedIn]) {
        [[SFPPrivateManager shared] refreshProfileWithCompletion:^(BOOL ok) {
            dispatch_async(dispatch_get_main_queue(), ^{
                if (ok || [[SFPPrivateManager shared] isLoggedIn]) {
                    hCopy(nil, nil);
                    return;
                }
                SFPLoginViewController *loginVC = [[SFPLoginViewController alloc] initWithCompletion:^(BOOL loggedIn) {
                    NSError *err = loggedIn ? nil : [NSError errorWithDomain:GKErrorDomain code:GKErrorCancelled userInfo:nil];
                    hCopy(nil, err);
                }];
                loginVC.notifyGCOnSuccess = NO;
                hCopy(loginVC, nil);
                [loginVC release];
            });
        }];
        return;
    }
    dispatch_async(dispatch_get_main_queue(), ^{
        SFPLoginViewController *loginVC = [[SFPLoginViewController alloc] initWithCompletion:^(BOOL loggedIn) {
            NSError *err = loggedIn ? nil : [NSError errorWithDomain:GKErrorDomain code:GKErrorCancelled userInfo:nil];
            hCopy(nil, err);
        }];
        // Prevent double callback: done() above directly invokes hCopy(nil, err)
        loginVC.notifyGCOnSuccess = NO;
        hCopy(loginVC, nil);
        [loginVC release];
    });
}
- (void)sfp_loadFriendsWithCompletionHandler:(void (^)(NSArray *friends, NSError *error))completionHandler {
    [[SFPPrivateManager shared] fetchFriendsWithCompletion:completionHandler];
}
- (void)sfp_loadFriendPlayersWithCompletionHandler:(void (^)(NSArray *friendPlayers, NSError *error))completionHandler {
    void (^cbCopy)(NSArray *, NSError *) = [[completionHandler copy] autorelease];
    [[SFPPrivateManager shared] fetchFriendsWithCompletion:^(NSArray *friendIDs, NSError *err) {
        NSArray *players = [[SFPPrivateManager shared] cachedFriendPlayersForIDs:friendIDs];
        if (cbCopy) {
            cbCopy(players, nil);
        }
    }];
}
@end

@implementation GKPlayer (SFPPrivateLogin)
+ (void)sfp_loadPlayersForIdentifiers:(NSArray *)identifiers
                withCompletionHandler:(void (^)(NSArray *players, NSError *error))completionHandler {
    void (^cbCopy)(NSArray *, NSError *) = [[completionHandler copy] autorelease];
    NSArray *idsCopy = [[identifiers copy] autorelease];
    [[SFPPrivateManager shared] fetchFriendsWithCompletion:^(NSArray *friendIDs, NSError *err) {
        NSArray *players = [[SFPPrivateManager shared] cachedFriendPlayersForIDs:idsCopy];
        if (cbCopy) {
            cbCopy(players, nil);
        }
    }];
}
@end

@implementation GKAchievement (SFPPrivateLogin)
- (void)sfp_reportAchievementWithCompletionHandler:(void (^)(NSError *error))completionHandler {
    if (completionHandler) {
        void (^cbCopy)(NSError *) = [[completionHandler copy] autorelease];
        dispatch_async(dispatch_get_main_queue(), ^{
            cbCopy(nil);
        });
    }
}
+ (void)sfp_loadAchievementsWithCompletionHandler:(void (^)(NSArray *achievements, NSError *error))completionHandler {
    if (completionHandler) {
        void (^cbCopy)(NSArray *, NSError *) = [[completionHandler copy] autorelease];
        dispatch_async(dispatch_get_main_queue(), ^{
            cbCopy([NSArray array], nil);
        });
    }
}
@end

// ============================================================================
// iOS 6 Early-Boot AppDelegate Race Guard
// ============================================================================
// On single-core iOS 6 devices (e.g. iPhone 3GS), Thread 7 (Run Loop) takes
// 10-20s to finish booting the scene and mutates EventDispatcher's listener
// vector without a mutex. If a system alert, CoreLocation prompt, lock, or
// Home press fires -[AppDelegate applicationWillResignActive:] during boot,
// EA's handler fires EventDispatcher synchronously on Thread 0 and crashes
// with EXC_ARM_DA_ALIGN (SIGBUS). Defer/skip only during the early boot window
// on iOS < 7.
static IMP sOrigAppWillResignActive = NULL;
static void sfp_applicationWillResignActive(id self, SEL _cmd, UIApplication *application) {
    if (sSFPIsLegacyIOS6 && (CFAbsoluteTimeGetCurrent() - sSFPLaunchTime) < 25.0) {
        NSLog(@"[SFPPrivate] Guarded early-boot applicationWillResignActive: race on iOS 6 (t=%.1fs)",
              CFAbsoluteTimeGetCurrent() - sSFPLaunchTime);
        return;
    }
    if (sOrigAppWillResignActive) {
        ((void (*)(id, SEL, UIApplication *))sOrigAppWillResignActive)(self, _cmd, application);
    }
}

typedef void (*SFPMSHookFunctionFn)(void *symbol, void *replace, void **result);

static SFPMSHookFunctionFn SFPResolveMSHookFunction(void) {
    static SFPMSHookFunctionFn sCachedHookFn = NULL;
    static BOOL sAttempted = NO;
    if (sCachedHookFn) return sCachedHookFn;
    if (sAttempted) return NULL;
    sAttempted = YES;
    SFPMSHookFunctionFn fn = (SFPMSHookFunctionFn)dlsym(RTLD_DEFAULT, "MSHookFunction");
    if (!fn) {
        void *subHandle = dlopen("/Library/Frameworks/CydiaSubstrate.framework/CydiaSubstrate", RTLD_LAZY);
        if (!subHandle) {
            subHandle = dlopen("/usr/lib/libsubstrate.dylib", RTLD_LAZY);
        }
        if (subHandle) {
            fn = (SFPMSHookFunctionFn)dlsym(subHandle, "MSHookFunction");
        }
    }
    sCachedHookFn = fn;
    return fn;
}

typedef void *(*SFPThumbProviderCtorFn)(void *self, uint32_t flags);
static SFPThumbProviderCtorFn sOrigThumbProviderCtor = NULL;
static BOOL sSFPHomeStoreSigVerified = NO;
static BOOL sSFPThumbCacheTuned = NO;
static uintptr_t sSFPBinarySlide = 0;
static int sSFPDeviceNCPU = 1;
static int sSFPThumbDim = 128;

static void *sfp_ThumbnailProviderCtor(void *self, uint32_t flags) {
    void *res = sOrigThumbProviderCtor ? sOrigThumbProviderCtor(self, flags) : self;
    if (self && sSFPThumbDim > 0 && sSFPThumbDim < 128) {
        *(int *)((uint8_t *)self + 0x30) = sSFPThumbDim;
        *(int *)((uint8_t *)self + 0x34) = sSFPThumbDim;
    }
    return res;
}

static void SFPTuneThumbnailCacheBudgetsIfReady(void) {
    if (!sSFPHomeStoreSigVerified || sSFPThumbCacheTuned) {
        return;
    }
    uint8_t *cache = *(uint8_t **)(sSFPBinarySlide + 0x01305d14);
    if (!cache) {
        return;
    }
    int *maxBg     = (int *)(cache + 0x14);
    int *maxRender = (int *)(cache + 0x1c);
    int *maxEvict  = (int *)(cache + 0x20);
    if (*maxBg == 1 && ((*maxRender == 1 && *maxEvict == 4) || (*maxRender == 2 && *maxEvict == 12))) {
        int newRender = (sSFPDeviceNCPU >= 2) ? 3 : 2;
        int newEvict  = (sSFPDeviceNCPU >= 2) ? 16 : 12;
        *maxRender = newRender;
        *maxEvict  = newEvict;
        sSFPThumbCacheTuned = YES;
        char bbuf[64];
        snprintf(bbuf, sizeof(bbuf), "render=%d evict=%d dim=%d", newRender, newEvict, sSFPThumbDim);
        SFPRecordBreadcrumbC("thumb_opt", bbuf);
        NSLog(@"[SFPPrivate] Tuned ThumbnailCache: render/frame=%d evict/frame=%d thumbDim=%d (ncpu=%d)",
              newRender, newEvict, sSFPThumbDim, sSFPDeviceNCPU);
    }
}

static void SFPInstallHomeStoreEngineOptimizations(NSString *bundleID) {
    if (!bundleID || ![bundleID hasPrefix:@"com.ea.sims3"]) {
        return;
    }
    const struct mach_header *mh = _dyld_get_image_header(0);
    if (!mh || mh->magic != MH_MAGIC || mh->cputype != CPU_TYPE_ARM) {
        return;
    }
    uintptr_t slide = (uintptr_t)_dyld_get_image_vmaddr_slide(0);
    const uint32_t *consts = (const uint32_t *)(slide + 0x00762150);
    const uint32_t *ctorInsns = (const uint32_t *)(slide + 0x007635b0);
    BOOL stockConsts = (consts[0] == 1 && consts[1] == 0 && consts[2] == 1 && consts[3] == 4);
    BOOL patchedConsts = (consts[0] == 1 && consts[1] == 0 && consts[2] == 2 && consts[3] == 12);
    if ((!stockConsts && !patchedConsts) ||
        ctorInsns[0] != 0xe30228b4 || ctorInsns[1] != 0xe3a03000 ||
        *(const uint32_t *)(slide + 0x007635f4) != 0xe3a01080) {
        NSLog(@"[SFPPrivate] HomeStore binary signature mismatch; skipping engine hooks.");
        return;
    }

    sSFPBinarySlide = slide;
    sSFPHomeStoreSigVerified = YES;

    int ncpu = (sSFPEngineNCPU >= 1) ? sSFPEngineNCPU : 1;
    sSFPDeviceNCPU = ncpu;
    uint64_t physmem = sSFPEnginePhysMem;

    if (ncpu <= 1 || (physmem > 0 && physmem < 402653184ULL)) {
        sSFPThumbDim = 64;   // iPhone 3GS / low-RAM single-core: 4x less thumbnail VRAM
    } else if (physmem > 0 && physmem < 805306368ULL) {
        sSFPThumbDim = 96;   // iPad 2 / 512MB dual-core: ~44% less thumbnail VRAM
    } else {
        sSFPThumbDim = 128;  // Retina / 1GB+ devices keep native 128px sharpness
    }

    if (sSFPThumbDim < 128) {
        SFPMSHookFunctionFn hookFn = SFPResolveMSHookFunction();
        if (hookFn) {
            hookFn((void *)(slide + 0x007635b0), (void *)sfp_ThumbnailProviderCtor, (void **)&sOrigThumbProviderCtor);
            NSLog(@"[SFPPrivate] Hooked ThumbnailProvider::ctor -> %dx%d thumbnails", sSFPThumbDim, sSFPThumbDim);
        }
    }
    SFPTuneThumbnailCacheBudgetsIfReady();
}

// ============================================================================
// Dead Ad/Analytics/Crashlytics SDK Neutering & Engine Registry Bridge
// ============================================================================
static id sfp_cls_noop(id self, SEL _cmd, ...) {
    (void)self;
    (void)_cmd;
    return nil;
}

static BOOL sfp_bool_no_noop(id self, SEL _cmd, ...) {
    (void)self;
    (void)_cmd;
    return NO;
}

static void sfp_void_noop(id self, SEL _cmd, ...) {
    (void)self;
    (void)_cmd;
}

static void SFPNeuterClassMethod(Class cls, SEL sel, IMP impFn) {
    if (!cls || !sel) return;
    Method m = class_getClassMethod(cls, sel);
    if (m) {
        method_setImplementation(m, impFn);
    }
}

static void SFPNeuterInstanceMethod(Class cls, SEL sel, IMP impFn) {
    if (!cls || !sel) return;
    Method m = class_getInstanceMethod(cls, sel);
    if (m) {
        method_setImplementation(m, impFn);
    }
}

static int SFPDisableDeadSDKs(void) {
    int count = 0;
    Class adColony = objc_getClass("AdColony");
    if (adColony) {
        SFPNeuterClassMethod(adColony, NSSelectorFromString(@"configureWithAppID:zoneIDs:delegate:logging:"), (IMP)sfp_void_noop);
        SFPNeuterClassMethod(adColony, NSSelectorFromString(@"playVideoAdForZone:withDelegate:"), (IMP)sfp_void_noop);
        SFPNeuterClassMethod(adColony, NSSelectorFromString(@"playVideoAdForZone:withDelegate:withV4VCPrePopup:andV4VCPostPopup:"), (IMP)sfp_void_noop);
        SFPNeuterClassMethod(adColony, NSSelectorFromString(@"zoneStatusForZone:"), (IMP)sfp_cls_noop);
        count++;
    }
    Class crashlytics = objc_getClass("Crashlytics");
    if (crashlytics) {
        SFPNeuterClassMethod(crashlytics, NSSelectorFromString(@"startWithAPIKey:"), (IMP)sfp_cls_noop);
        SFPNeuterClassMethod(crashlytics, NSSelectorFromString(@"startWithAPIKey:delegate:"), (IMP)sfp_cls_noop);
        SFPNeuterClassMethod(crashlytics, NSSelectorFromString(@"startWithAPIKey:delegate:afterDelay:"), (IMP)sfp_cls_noop);
        SFPNeuterClassMethod(crashlytics, NSSelectorFromString(@"startWithAPIKey:delegate:afterDelay:environment:"), (IMP)sfp_cls_noop);
        SFPNeuterClassMethod(crashlytics, NSSelectorFromString(@"sharedInstance"), (IMP)sfp_cls_noop);
        SFPNeuterInstanceMethod(crashlytics, NSSelectorFromString(@"setObjectValue:forKey:"), (IMP)sfp_void_noop);
        SFPNeuterInstanceMethod(crashlytics, NSSelectorFromString(@"setUserIdentifier:"), (IMP)sfp_void_noop);
        SFPNeuterInstanceMethod(crashlytics, NSSelectorFromString(@"setUserName:"), (IMP)sfp_void_noop);
        SFPNeuterInstanceMethod(crashlytics, NSSelectorFromString(@"setUserEmail:"), (IMP)sfp_void_noop);
        SFPNeuterInstanceMethod(crashlytics, NSSelectorFromString(@"recordError:"), (IMP)sfp_void_noop);
        SFPNeuterInstanceMethod(crashlytics, NSSelectorFromString(@"logEvent:"), (IMP)sfp_void_noop);
        count++;
    }
    Class supersonic = objc_getClass("Supersonic");
    if (supersonic) {
        SFPNeuterInstanceMethod(supersonic, NSSelectorFromString(@"initRVWithAppKey:withUserId:"), (IMP)sfp_void_noop);
        SFPNeuterInstanceMethod(supersonic, NSSelectorFromString(@"initOWWithAppKey:withUserId:"), (IMP)sfp_void_noop);
        SFPNeuterInstanceMethod(supersonic, NSSelectorFromString(@"initISWithAppKey:withUserId:"), (IMP)sfp_void_noop);
        count++;
    }
    Class fbAppEvents = objc_getClass("FBAppEvents");
    if (fbAppEvents) {
        SFPNeuterClassMethod(fbAppEvents, NSSelectorFromString(@"activateApp"), (IMP)sfp_void_noop);
        SFPNeuterClassMethod(fbAppEvents, NSSelectorFromString(@"logEvent:"), (IMP)sfp_void_noop);
        SFPNeuterClassMethod(fbAppEvents, NSSelectorFromString(@"logEvent:parameters:"), (IMP)sfp_void_noop);
        SFPNeuterClassMethod(fbAppEvents, NSSelectorFromString(@"logEvent:valueToSum:"), (IMP)sfp_void_noop);
        SFPNeuterClassMethod(fbAppEvents, NSSelectorFromString(@"logEvent:valueToSum:parameters:"), (IMP)sfp_void_noop);
        SFPNeuterClassMethod(fbAppEvents, NSSelectorFromString(@"logPurchase:currency:"), (IMP)sfp_void_noop);
        SFPNeuterClassMethod(fbAppEvents, NSSelectorFromString(@"flush"), (IMP)sfp_void_noop);
        count++;
    }
    Class gadWebView = objc_getClass("GADSDKCoreWebView");
    if (gadWebView) {
        SFPNeuterInstanceMethod(gadWebView, NSSelectorFromString(@"initWithFrame:"), (IMP)sfp_cls_noop);
        SFPNeuterInstanceMethod(gadWebView, NSSelectorFromString(@"loadHTMLString:baseURL:"), (IMP)sfp_void_noop);
        SFPNeuterInstanceMethod(gadWebView, NSSelectorFromString(@"loadRequest:"), (IMP)sfp_void_noop);
        count++;
    }
    Class gadBanner = objc_getClass("GADBannerView");
    if (gadBanner) {
        SFPNeuterInstanceMethod(gadBanner, NSSelectorFromString(@"initWithAdSize:"), (IMP)sfp_cls_noop);
        SFPNeuterInstanceMethod(gadBanner, NSSelectorFromString(@"initWithAdSize:origin:"), (IMP)sfp_cls_noop);
        SFPNeuterInstanceMethod(gadBanner, NSSelectorFromString(@"loadRequest:"), (IMP)sfp_void_noop);
        count++;
    }
    Class gadInterstitial = objc_getClass("GADInterstitial");
    if (gadInterstitial) {
        SFPNeuterInstanceMethod(gadInterstitial, NSSelectorFromString(@"initWithAdUnitID:"), (IMP)sfp_cls_noop);
        SFPNeuterInstanceMethod(gadInterstitial, NSSelectorFromString(@"loadRequest:"), (IMP)sfp_void_noop);
        SFPNeuterInstanceMethod(gadInterstitial, NSSelectorFromString(@"presentFromRootViewController:"), (IMP)sfp_void_noop);
        SFPNeuterInstanceMethod(gadInterstitial, NSSelectorFromString(@"isReady"), (IMP)sfp_bool_no_noop);
        count++;
    }
    Class gadActiveView = objc_getClass("GADActiveViewMonitor");
    if (gadActiveView) {
        SFPNeuterInstanceMethod(gadActiveView, NSSelectorFromString(@"initWithView:adFormat:activeViewID:adViewKey:delegate:"), (IMP)sfp_cls_noop);
        SFPNeuterInstanceMethod(gadActiveView, NSSelectorFromString(@"startMonitoring"), (IMP)sfp_void_noop);
        SFPNeuterInstanceMethod(gadActiveView, NSSelectorFromString(@"sample"), (IMP)sfp_void_noop);
        count++;
    }
    Class flurry = objc_getClass("Flurry");
    if (flurry) {
        SFPNeuterClassMethod(flurry, NSSelectorFromString(@"startSession:"), (IMP)sfp_void_noop);
        SFPNeuterClassMethod(flurry, NSSelectorFromString(@"logEvent:"), (IMP)sfp_void_noop);
        SFPNeuterClassMethod(flurry, NSSelectorFromString(@"logEvent:withParameters:"), (IMP)sfp_void_noop);
        SFPNeuterClassMethod(flurry, NSSelectorFromString(@"logEvent:timed:"), (IMP)sfp_void_noop);
        SFPNeuterClassMethod(flurry, NSSelectorFromString(@"endTimedEvent:withParameters:"), (IMP)sfp_void_noop);
        SFPNeuterClassMethod(flurry, NSSelectorFromString(@"setUserID:"), (IMP)sfp_void_noop);
        count++;
    }
    NSLog(@"[SFPPrivate] Neutered %d dead ad/analytics/crash SDK classes.", count);
    return count;
}

typedef void (*SFPBoostInvokerFn)(const void **functorPtr);
typedef struct {
    BOOL ready;
    SFPBoostInvokerFn invoker;
    uint32_t functorWords[4];
} SFPWeatherSlot;

static BOOL sSFPEngineHooksInstalled = NO;
static uintptr_t sSFPEngineSlide = 0;
static uint8_t *sSFPEngineDisableFogPtr = NULL;
static int *sSFPEngineDiscardMipsPtr = NULL;
static int *sSFPEngineMergePrimLimitPtr = NULL;
static int sSFPOrigMergePrimLimit = -1;
static int sSFPMergePrimMin = 0;
static int sSFPMergePrimMax = 4096;
static int *sSFPEngineMaxSkinWeightPtr = NULL;
static int sSFPOrigMaxSkinWeight = -1;
static int sSFPSkinMin = 1;
static int sSFPSkinMax = 4;
static float *sSFPEngineLODBiasPtr = NULL;
static SFPWeatherSlot sSFPWeatherActions[7];
static volatile int32_t sSFPPendingDiscardMipsVal = -1;
static volatile int32_t sSFPPendingTurboVal = -1;
static volatile BOOL sSFPServerWeatherActive = NO;
static volatile BOOL sSFPServerWeatherWasEnabled = NO;
static volatile BOOL sSFPServerWeatherRestoreOnce = NO;
static volatile int32_t sSFPServerWeatherDesiredTime = -1;
static volatile int32_t sSFPServerWeatherDesiredWthr = -1;
static volatile int32_t sSFPServerWeatherDesiredRev = -1;
static volatile int32_t sSFPServerWeatherAppliedRev = -1;
static volatile int32_t sSFPWeatherReapplyTicks = 0;
static volatile int32_t sSFPDesiredWeatherSymIdx = 0;
static volatile int32_t sSFPDesiredTodSymIdx = 0;
static volatile int32_t sSFPLastAppliedTodSymIdx = 0;
static volatile BOOL sSFPWeatherGettersHooked = NO;
static void * volatile sSFPActiveWeatherSystem = NULL;
static volatile uint32_t sSFPLastKnownWeatherSym = 0;
static NSString *sSFPServerWeatherSummary = nil;

typedef uint32_t (*SFPGetLotAttrFn)(void *weatherSystem);
typedef uint32_t *(*SFPGetSymbolHashFn)(uint32_t *outSym, uint32_t symIdx);
typedef void *(*SFPGetGameInstanceFn)(void);
typedef void *(*SFPGetSceneManagerFn)(void *gameInstance);
typedef void (*SFPReloadCurrentSceneFn)(void *sceneMgr);

static SFPGetLotAttrFn sOrigGetLotWeather = NULL;
static SFPGetLotAttrFn sOrigGetLotToD = NULL;
static SFPGetSymbolHashFn sSFPGetSymbolHash = NULL;
static SFPGetGameInstanceFn sSFPGetGameInstance = NULL;
static SFPGetSceneManagerFn sSFPGetSceneManager = NULL;
static SFPReloadCurrentSceneFn sSFPReloadCurrentScene = NULL;

static uint32_t sfp_GetLotWeather(void *ws) {
    if (ws) sSFPActiveWeatherSystem = ws;
    if (sSFPServerWeatherActive && sSFPDesiredWeatherSymIdx > 0 && sSFPGetSymbolHash) {
        int32_t idx = sSFPDesiredWeatherSymIdx;
        if ((idx == 0x0a56 || idx == 0x0a57 || idx == 0x0a58) && sSFPEngineDisableFogPtr != NULL) {
            *sSFPEngineDisableFogPtr = 0;
        }
        uint32_t sym = 0;
        sSFPGetSymbolHash(&sym, (uint32_t)idx);
        sSFPLastKnownWeatherSym = sym;
        return sym;
    }
    uint32_t sym = sOrigGetLotWeather ? sOrigGetLotWeather(ws) : 0;
    sSFPLastKnownWeatherSym = sym;
    return sym;
}

static uint32_t sfp_GetLotToD(void *ws) {
    if (ws) sSFPActiveWeatherSystem = ws;
    if (sSFPServerWeatherActive && sSFPDesiredTodSymIdx > 0 && sSFPGetSymbolHash) {
        int32_t idx = sSFPDesiredTodSymIdx;
        sSFPLastAppliedTodSymIdx = idx;
        uint32_t sym = 0;
        sSFPGetSymbolHash(&sym, (uint32_t)idx);
        return sym;
    }
    return sOrigGetLotToD ? sOrigGetLotToD(ws) : 0;
}

static void SFPRequestWeatherReapply(void) {
    sSFPServerWeatherAppliedRev = -1;
    OSMemoryBarrier();
}

typedef void (*SFPGameTickFn)(void *appEngine);
static SFPGameTickFn sOrigGameTick = NULL;

typedef void *(*SFPWeatherTeardownFn)(void *self);
static SFPWeatherTeardownFn sOrigWeatherTeardown = NULL;

static void *sfp_WeatherTeardown(void *self) {
    if (self == sSFPActiveWeatherSystem) {
        sSFPActiveWeatherSystem = NULL;
    }
    for (int i = 0; i < 7; i++) {
        sSFPWeatherActions[i].ready = NO;
    }
    sSFPServerWeatherAppliedRev = -1;
    sSFPWeatherReapplyTicks = 0;
    OSMemoryBarrier();
    return sOrigWeatherTeardown ? sOrigWeatherTeardown(self) : self;
}

// 64-byte 16-byte-aligned scratch sink for unmapped v119 animation channels (slotIdx < 0 or out-of-bounds).
// Stock v5.26.1 0x00e64fe8 (`ldrsh r1, [r2], 2`) passes -1 into 0x00e61dd0 without checking `r1 < 0`,
// reading `[slotsBegin - 4]` and writing interpolated quaternions `(0, 0, 0, 1.0f = 0x3f800000)` into
// adjacent heap allocations. Redirecting out-of-bounds slots here prevents heap corruption completely.
static uint8_t sSFPDummyAnimSlot[64] __attribute__((aligned(16)));
typedef void *(*SFPAnimGetSlotFn)(void *animState, int32_t slotIdx);
static SFPAnimGetSlotFn sOrigAnimGetSlot = NULL;

static void *sfp_AnimGetSlotBuffer(void *animState, int32_t slotIdx) {
    if (!animState || slotIdx < 0) {
        return (void *)sSFPDummyAnimSlot;
    }
    uint8_t *channelMap = *(uint8_t **)((uint8_t *)animState + 0x0c);
    uint8_t *evalBuf    = *(uint8_t **)((uint8_t *)animState + 0x20);
    if (!channelMap || !evalBuf) {
        return (void *)sSFPDummyAnimSlot;
    }
    uint32_t *slotsBegin = *(uint32_t **)(channelMap + 0xcc);
    uint32_t *slotsEnd   = *(uint32_t **)(channelMap + 0xd0);
    uint32_t  bufSize    = *(uint32_t *)(channelMap + 0xdc);
    if (!slotsBegin || slotsEnd <= slotsBegin || bufSize == 0U) {
        return (void *)sSFPDummyAnimSlot;
    }
    uint32_t count = (uint32_t)(slotsEnd - slotsBegin);
    if ((uint32_t)slotIdx >= count) {
        return (void *)sSFPDummyAnimSlot;
    }
    uint32_t byteOff = slotsBegin[slotIdx];
    if (byteOff >= bufSize) {
        return (void *)sSFPDummyAnimSlot;
    }
    return (void *)(evalBuf + byteOff);
}

static int SFPVramSaverMode(void) {
    id obj = [[NSUserDefaults standardUserDefaults] objectForKey:kSFPPrefVRAMSaver];
    if (obj != nil && [obj respondsToSelector:@selector(intValue)]) {
        int v = [obj intValue];
        if (v == 0 || v == 1 || v == -1) return v;
    }
    return -1; // Auto
}

static BOOL SFPComputeEffectiveDiscardMips(void) {
    int mode = SFPVramSaverMode();
    if (mode == 1) return YES;
    if (mode == 0) return NO;
    return (sSFPEngineNCPU <= 1 || (sSFPEnginePhysMem > 0 && sSFPEnginePhysMem < 402653184ULL));
}

static void SFPSetVramSaverMode(int mode) {
    sSFPCachedVramMode = (int32_t)mode;
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    [ud setInteger:mode forKey:kSFPPrefVRAMSaver];
    [ud synchronize];
    int32_t val = SFPComputeEffectiveDiscardMips() ? 1 : 0;
    if (sSFPRunLoopHooked) {
        sSFPPendingDiscardMipsVal = val;
        OSMemoryBarrier();
    } else if (sSFPEngineDiscardMipsPtr != NULL) {
        *sSFPEngineDiscardMipsPtr = (int)val;
    }
}

static int SFPTurboMode(void) {
    id obj = [[NSUserDefaults standardUserDefaults] objectForKey:kSFPPrefTurboMode];
    if (obj != nil && [obj respondsToSelector:@selector(intValue)]) {
        int v = [obj intValue];
        if (v == 0 || v == 1 || v == -1) return v;
    }
    return -1; // Auto
}

static BOOL SFPComputeEffectiveTurboMode(void) {
    int32_t cached = sSFPCachedTurboMode;
    int mode = (cached == 0 || cached == 1 || cached == -1) ? (int)cached : SFPTurboMode();
    if (mode == 1) return YES;
    if (mode == 0) return NO;
    return (sSFPEngineNCPU <= 1 || (sSFPEnginePhysMem > 0 && sSFPEnginePhysMem < 805306368ULL));
}

static float SFPComputeTargetLODBias(BOOL turbo) {
    if (turbo) {
        return 0.75f;
    }
    if (sSFPEngineNCPU >= 2 && (sSFPEnginePhysMem == 0 || sSFPEnginePhysMem >= 805306368ULL)) {
        return -0.5f;
    }
    if (sSFPEngineNCPU <= 1 || (sSFPEnginePhysMem > 0 && sSFPEnginePhysMem < 402653184ULL)) {
        return 0.5f;
    }
    return 0.0f;
}

static int SFPClampInt(int v, int mn, int mx) {
    if (mx >= mn) {
        if (v < mn) return mn;
        if (v > mx) return mx;
    }
    return v;
}

static void SFPApplyTurboVarsToEngine(BOOL turbo) {
    if (sSFPEngineDisableFogPtr != NULL) {
        *sSFPEngineDisableFogPtr = turbo ? 1 : 0;
    }
    if (sSFPEngineMergePrimLimitPtr != NULL) {
        int targetPrim = turbo
            ? SFPClampInt((sSFPOrigMergePrimLimit > 256 ? sSFPOrigMergePrimLimit : 256), sSFPMergePrimMin, sSFPMergePrimMax)
            : ((sSFPOrigMergePrimLimit >= 0) ? sSFPOrigMergePrimLimit : *sSFPEngineMergePrimLimitPtr);
        *sSFPEngineMergePrimLimitPtr = targetPrim;
    }
    if (sSFPEngineMaxSkinWeightPtr != NULL) {
        int targetSkin = turbo
            ? SFPClampInt(2, sSFPSkinMin, sSFPSkinMax)
            : ((sSFPOrigMaxSkinWeight >= 0) ? sSFPOrigMaxSkinWeight : *sSFPEngineMaxSkinWeightPtr);
        *sSFPEngineMaxSkinWeightPtr = targetSkin;
    }
    if (sSFPEngineLODBiasPtr != NULL) {
        *sSFPEngineLODBiasPtr = SFPComputeTargetLODBias(turbo);
    }
}

static void SFPSetTurboMode(int mode) {
    sSFPCachedTurboMode = (int32_t)mode;
    OSMemoryBarrier();
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    [ud setInteger:mode forKey:kSFPPrefTurboMode];
    [ud synchronize];
    int32_t val = SFPComputeEffectiveTurboMode() ? 1 : 0;
    if (sSFPRunLoopHooked) {
        sSFPPendingTurboVal = val;
        OSMemoryBarrier();
    } else {
        SFPApplyTurboVarsToEngine(val != 0);
    }
}

static int SFPRenderScaleMode(void) {
    id obj = [[NSUserDefaults standardUserDefaults] objectForKey:kSFPPrefRenderScale];
    if (obj != nil && [obj respondsToSelector:@selector(intValue)]) {
        int v = [obj intValue];
        if (v == 0 || v == 1 || v == 2 || v == -1) return v;
    }
    return -1; // Auto
}

static int32_t SFPResolveEffectiveRenderScale(int prefMode) {
    float nativeScale = SFPGetNativeScreenScale();
    if (nativeScale <= 1.25f) {
        return 0; // Native 1.0x already on non-Retina screens (3GS / iPad 2)
    }
    if (prefMode == 1 || prefMode == 2 || prefMode == 0) {
        return (int32_t)prefMode;
    }
    // Auto: drop 2.0x Retina screens to 1.0x on single-core/<=384MB, or 1.5x on <=512MB dual-core
    if (sSFPEngineNCPU <= 1 || (sSFPEnginePhysMem > 0 && sSFPEnginePhysMem < 402653184ULL)) {
        return 2; // 1.0x
    }
    if (sSFPEnginePhysMem > 0 && sSFPEnginePhysMem < 805306368ULL) {
        return 1; // 1.5x
    }
    return 0; // Native
}

static float SFPEffectiveContentScaleFloat(void) {
    float nativeScale = SFPGetNativeScreenScale();
    int32_t resolved = sSFPCachedRenderScale;
    if (resolved < 0) {
        resolved = SFPResolveEffectiveRenderScale(SFPRenderScaleMode());
        sSFPCachedRenderScale = resolved;
        OSMemoryBarrier();
    }
    if (resolved == 2) return 1.0f;
    if (resolved == 1) return (nativeScale >= 1.75f) ? 1.5f : nativeScale;
    return nativeScale;
}

static void SFPSetRenderScaleMode(int mode) {
    sSFPCachedRenderScale = SFPResolveEffectiveRenderScale(mode);
    OSMemoryBarrier();
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    [ud setInteger:mode forKey:kSFPPrefRenderScale];
    [ud synchronize];
}

static NSString *SFPServerWeatherDisplayText(void) {
    @synchronized (@"SFPWW") {
        if (sSFPServerWeatherSummary) {
            return [[sSFPServerWeatherSummary retain] autorelease];
        }
    }
    return @"World Weather: Syncing with server...";
}

static void SFPApplyServerWorldWeather(BOOL enabled, NSString *weather, NSString *tod, NSInteger rev) {
    if (!enabled) {
        sSFPServerWeatherActive = NO;
        sSFPDesiredWeatherSymIdx = 0;
        sSFPDesiredTodSymIdx = 0;
        if (sSFPServerWeatherWasEnabled) {
            sSFPServerWeatherRestoreOnce = YES;
        }
        sSFPServerWeatherWasEnabled = NO;
        sSFPServerWeatherDesiredRev = (int32_t)rev;
        sSFPServerWeatherAppliedRev = -1;
        @synchronized (@"SFPWW") {
            [sSFPServerWeatherSummary release];
            sSFPServerWeatherSummary = [@"World Weather: Local Day/Night (Server Off)" copy];
        }
        OSMemoryBarrier();
        return;
    }
    int32_t wIdx = -1;
    int32_t wSymIdx = 0x0a55;
    NSString *wLbl = @"Sunny";
    if ([weather isEqualToString:@"sunny"])          { wIdx = 3; wSymIdx = 0x0a55; wLbl = @"Sunny"; }
    else if ([weather isEqualToString:@"auto"])      { wIdx = 3; wSymIdx = 0x0a55; wLbl = @"Auto (Sunny)"; }
    else if ([weather isEqualToString:@"snow"])      { wIdx = 4; wSymIdx = 0x0a56; wLbl = @"Snow"; }
    else if ([weather isEqualToString:@"snow_xmas"]) { wIdx = 5; wSymIdx = 0x0a57; wLbl = @"Xmas Snow"; }
    else if ([weather isEqualToString:@"stormy"])    { wIdx = 6; wSymIdx = 0x0a58; wLbl = @"Storm"; }

    int32_t tIdx = -1;
    int32_t tSymIdx = 0x0a5c;
    NSString *tLbl = @"Day/Night";
    if ([tod isEqualToString:@"day"])           { tIdx = 0; tSymIdx = 0x0a5a; tLbl = @"Day"; }
    else if ([tod isEqualToString:@"night"])    { tIdx = 1; tSymIdx = 0x0a5b; tLbl = @"Night"; }
    else if ([tod isEqualToString:@"daynight"]) { tIdx = 2; tSymIdx = 0x0a5c; tLbl = @"Day/Night"; }
    else if ([tod isEqualToString:@"auto"])     { tIdx = 2; tSymIdx = 0x0a5c; tLbl = @"Auto (Day/Night)"; }

    NSString *summary = [NSString stringWithFormat:@"World Weather: %@ · %@ (Server)", tLbl, wLbl];
    @synchronized (@"SFPWW") {
        [sSFPServerWeatherSummary release];
        sSFPServerWeatherSummary = [summary copy];
    }

    sSFPServerWeatherWasEnabled = YES;
    sSFPServerWeatherRestoreOnce = NO;
    sSFPServerWeatherDesiredTime = tIdx;
    sSFPServerWeatherDesiredWthr = wIdx;
    sSFPDesiredWeatherSymIdx = wSymIdx;
    sSFPDesiredTodSymIdx = tSymIdx;
    OSMemoryBarrier();
    sSFPServerWeatherDesiredRev = (int32_t)rev;
    sSFPServerWeatherActive = YES;
    OSMemoryBarrier();
}

static BOOL SFPVerifyWords4(uintptr_t addr, uint32_t w0, uint32_t w1, uint32_t w2, uint32_t w3) {
    const uint32_t *insns = (const uint32_t *)addr;
    return (insns[0] == w0 && insns[1] == w1 && insns[2] == w2 && insns[3] == w3);
}

// ============================================================================
// Fast buy-mode catalog (the stock store builds every item card at once)
// ============================================================================
#import "SFPBuyCatalogLite.h"

static void sfp_InvokeWeatherSlot(int32_t idx) {
    if (idx < 0 || idx >= 7) return;
    if (sSFPWeatherActions[idx].ready && sSFPWeatherActions[idx].invoker) {
        SFPWeatherSlot slot = sSFPWeatherActions[idx];
        const void *pPtr = slot.functorWords;
        SFPRecordBreadcrumbC("weather", "runloop");
        slot.invoker(&pPtr);
    }
}

static void SFPTriggerWeatherReloadIfNeeded(void) {
    void *ws = sSFPActiveWeatherSystem;
    if (!ws || !sSFPGetGameInstance || !sSFPGetSceneManager || !sSFPReloadCurrentScene || !sSFPGetSymbolHash) return;
    void *gi = sSFPGetGameInstance();
    void *sm = gi ? sSFPGetSceneManager(gi) : NULL;
    if (!sm || (((*(uint32_t *)((uint8_t *)sm + 0x4c)) & ~1U) != 6U)) return;

    int32_t dRev = sSFPServerWeatherDesiredRev;
    int32_t wIdx = sSFPServerWeatherDesiredWthr;
    if (sSFPServerWeatherActive) {
        if ((wIdx == 4 || wIdx == 5 || wIdx == 6) && sSFPEngineDisableFogPtr != NULL) {
            *sSFPEngineDisableFogPtr = 0;
        }
        uint32_t curSym = *(uint32_t *)((uint8_t *)ws + 0x2c);
        sSFPLastKnownWeatherSym = curSym;
        uint32_t targetSym = 0;
        if (sSFPDesiredWeatherSymIdx > 0) {
            sSFPGetSymbolHash(&targetSym, (uint32_t)sSFPDesiredWeatherSymIdx);
        }
        BOOL todChanged = (sSFPDesiredTodSymIdx > 0 && sSFPLastAppliedTodSymIdx > 0 &&
                           sSFPLastAppliedTodSymIdx != sSFPDesiredTodSymIdx);
        sSFPServerWeatherAppliedRev = dRev;
        if ((targetSym != 0 && curSym != targetSym) || todChanged) {
            SFPRecordBreadcrumbC("weather", "scene_reload");
            sSFPReloadCurrentScene(sm);
        }
    } else if (sSFPServerWeatherRestoreOnce) {
        sSFPServerWeatherRestoreOnce = NO;
        sSFPLastAppliedTodSymIdx = 0;
        SFPRecordBreadcrumbC("weather", "scene_restore");
        sSFPReloadCurrentScene(sm);
    }
}

static void sfp_GameRunLoopTick(void *appEngine) {
    int32_t dVal = sSFPPendingDiscardMipsVal;
    if (dVal >= 0 && OSAtomicCompareAndSwap32Barrier(dVal, -1, &sSFPPendingDiscardMipsVal)) {
        if (sSFPEngineDiscardMipsPtr != NULL) {
            *sSFPEngineDiscardMipsPtr = (int)dVal;
        }
    }
    int32_t tVal = sSFPPendingTurboVal;
    if (tVal >= 0 && OSAtomicCompareAndSwap32Barrier(tVal, -1, &sSFPPendingTurboVal)) {
        SFPApplyTurboVarsToEngine(tVal != 0);
    }
    if (sSFPServerWeatherActive) {
        int32_t dRev = sSFPServerWeatherDesiredRev;
        int32_t tIdx = sSFPServerWeatherDesiredTime;
        int32_t wIdx = sSFPServerWeatherDesiredWthr;
        if (sSFPWeatherGettersHooked) {
            if (sSFPActiveWeatherSystem != NULL && dRev >= 0 && dRev != sSFPServerWeatherAppliedRev) {
                sSFPWeatherReapplyTicks = 0;
                SFPTriggerWeatherReloadIfNeeded();
            }
        } else {
            BOOL tReady = (tIdx < 0) || (tIdx < 7 && sSFPWeatherActions[tIdx].ready);
            BOOL wReady = (wIdx < 0) || (wIdx < 7 && sSFPWeatherActions[wIdx].ready);
            if (dRev >= 0 && dRev != sSFPServerWeatherAppliedRev) {
                if (tReady && wReady && (tIdx >= 0 || wIdx >= 0)) {
                    sSFPServerWeatherAppliedRev = dRev;
                    sSFPWeatherReapplyTicks = 90;
                    if (tIdx >= 0) sfp_InvokeWeatherSlot(tIdx);
                    if (wIdx >= 0) sfp_InvokeWeatherSlot(wIdx);
                    if ((wIdx == 4 || wIdx == 5 || wIdx == 6) && sSFPEngineDisableFogPtr != NULL) {
                        *sSFPEngineDisableFogPtr = 0;
                    }
                }
            } else if (sSFPWeatherReapplyTicks > 0) {
                sSFPWeatherReapplyTicks--;
                if (sSFPWeatherReapplyTicks == 0 && tReady && wReady && (tIdx >= 0 || wIdx >= 0)) {
                    if (tIdx >= 0) sfp_InvokeWeatherSlot(tIdx);
                    if (wIdx >= 0) sfp_InvokeWeatherSlot(wIdx);
                    if ((wIdx == 4 || wIdx == 5 || wIdx == 6) && sSFPEngineDisableFogPtr != NULL) {
                        *sSFPEngineDisableFogPtr = 0;
                    }
                }
            }
        }
    } else if (sSFPServerWeatherRestoreOnce) {
        sSFPWeatherReapplyTicks = 0;
        if (sSFPWeatherGettersHooked) {
            if (sSFPActiveWeatherSystem != NULL) {
                SFPTriggerWeatherReloadIfNeeded();
            }
        } else if (sSFPWeatherActions[2].ready && sSFPWeatherActions[3].ready) {
            sSFPServerWeatherRestoreOnce = NO;
            sfp_InvokeWeatherSlot(2);
            sfp_InvokeWeatherSlot(3);
        }
    }
    SFPBuyCatalogTick();
    if (sOrigGameTick) {
        sOrigGameTick(appEngine);
    }
}

static void sfp_DebugZeroOut(void *outPtr) {
    if (outPtr) {
        ((uint32_t *)outPtr)[0] = 0;
        ((uint32_t *)outPtr)[1] = 0;
    }
}

static void *(*sOrigDebugAddBool)(void *outPtr, const void *nameStr, uint8_t *varPtr) = NULL;
static void *sfp_DebugAddBool(void *outPtr, const void *nameStr, uint8_t *varPtr) {
    sfp_DebugZeroOut(outPtr);
    const char *cname = nameStr ? *(const char * const *)nameStr : NULL;
    if (cname && varPtr) {
        if (SFPCStringEqual(cname, "Core/Renderer/Merge Draw Calls")) {
            *varPtr = 1;
            NSLog(@"[SFPPrivate] Renderer Merge Draw Calls forced ON");
        } else if (SFPCStringEqual(cname, "Core/Renderer/Disable Fog")) {
            sSFPEngineDisableFogPtr = varPtr;
            *varPtr = SFPComputeEffectiveTurboMode() ? 1 : 0;
        }
    }
    return outPtr;
}

static void *(*sOrigDebugAddInt)(void *outPtr, const void *nameStr, int *varPtr, int mn, int mx) = NULL;
static void *sfp_DebugAddInt(void *outPtr, const void *nameStr, int *varPtr, int mn, int mx) {
    sfp_DebugZeroOut(outPtr);
    const char *cname = nameStr ? *(const char * const *)nameStr : NULL;
    if (cname && varPtr) {
        if (SFPCStringEqual(cname, "Core/Renderer/Discard Highest N Mip-Maps")) {
            sSFPEngineDiscardMipsPtr = varPtr;
            *varPtr = SFPComputeEffectiveDiscardMips() ? 1 : 0;
            SFPRecordBreadcrumbC("eng", *varPtr ? "discard_mips_1" : "discard_mips_0");
            NSLog(@"[SFPPrivate] Renderer DiscardMips=%d", *varPtr);
        } else if (SFPCStringEqual(cname, "Core/Renderer/Merge Mesh Primitive Limit")) {
            sSFPEngineMergePrimLimitPtr = varPtr;
            sSFPOrigMergePrimLimit = *varPtr;
            sSFPMergePrimMin = mn;
            sSFPMergePrimMax = mx;
            if (SFPComputeEffectiveTurboMode()) {
                *varPtr = SFPClampInt((sSFPOrigMergePrimLimit > 256 ? sSFPOrigMergePrimLimit : 256), mn, mx);
            }
        } else if (SFPCStringEqual(cname, "Core/Renderer/Max Skin Weight Count")) {
            sSFPEngineMaxSkinWeightPtr = varPtr;
            sSFPOrigMaxSkinWeight = *varPtr;
            sSFPSkinMin = mn;
            sSFPSkinMax = mx;
            if (SFPComputeEffectiveTurboMode()) {
                *varPtr = SFPClampInt(2, mn, mx);
            }
        }
    }
    return outPtr;
}

static void *(*sOrigDebugAddFloat)(void *outPtr, const void *nameStr, float *varPtr, float mn, float mx) = NULL;
static void *sfp_DebugAddFloat(void *outPtr, const void *nameStr, float *varPtr, float mn, float mx) {
    sfp_DebugZeroOut(outPtr);
    const char *cname = nameStr ? *(const char * const *)nameStr : NULL;
    if (cname && varPtr) {
        if (SFPCStringEqual(cname, "Core/Renderer/LOD Bias Offset")) {
            sSFPEngineLODBiasPtr = varPtr;
            *varPtr = SFPComputeTargetLODBias(SFPComputeEffectiveTurboMode());
            NSLog(@"[SFPPrivate] Renderer LODBias=%.2f", *varPtr);
        }
    }
    return outPtr;
}

static void *(*sOrigDebugAddAction)(void *outPtr, const void *nameStr, const void * const *bfn) = NULL;
static void *sfp_DebugAddAction(void *outPtr, const void *nameStr, const void * const *bfn) {
    sfp_DebugZeroOut(outPtr);
    const char *cname = nameStr ? *(const char * const *)nameStr : NULL;
    if (!cname || !bfn || !bfn[0] || !bfn[1]) {
        return outPtr;
    }
    int idx = -1;
    if      (SFPCStringEqual(cname, "Game/Cheats/Weather/Day"))      idx = 0;
    else if (SFPCStringEqual(cname, "Game/Cheats/Weather/Night"))    idx = 1;
    else if (SFPCStringEqual(cname, "Game/Cheats/Weather/DayNight")) idx = 2;
    else if (SFPCStringEqual(cname, "Game/Cheats/Weather/Sunny"))    idx = 3;
    else if (SFPCStringEqual(cname, "Game/Cheats/Weather/Snow"))     idx = 4;
    else if (SFPCStringEqual(cname, "Game/Cheats/Weather/SnowXmas")) idx = 5;
    else if (SFPCStringEqual(cname, "Game/Cheats/Weather/Stormy"))   idx = 6;

    if (idx >= 0 && (((uintptr_t)bfn[0] & 1UL) == 0)) {
        const void * const *vtable = (const void * const *)bfn[0];
        SFPBoostInvokerFn inv = (SFPBoostInvokerFn)vtable[1];
        uintptr_t invAddr = (uintptr_t)inv;
        if (invAddr > sSFPEngineSlide && invAddr < sSFPEngineSlide + 0x01208000UL) {
            const uint32_t *words = (const uint32_t *)bfn[1];
            sSFPWeatherActions[idx].invoker = inv;
            sSFPWeatherActions[idx].functorWords[0] = words[0];
            sSFPWeatherActions[idx].functorWords[1] = words[1];
            sSFPWeatherActions[idx].functorWords[2] = words[2];
            sSFPWeatherActions[idx].functorWords[3] = words[3];
            OSMemoryBarrier();
            sSFPWeatherActions[idx].ready = YES;
            sSFPServerWeatherAppliedRev = -1;
            sSFPWeatherReapplyTicks = 0;
            OSMemoryBarrier();
        }
    }
    return outPtr;
}

static BOOL SFPVerifyDebugStubSig(uintptr_t addr) {
    const uint32_t *insns = (const uint32_t *)addr;
    return (insns[0] == 0xf2c00010U && insns[1] == 0xedc00b00U && insns[2] == 0xe12fff1eU);
}

static void SFPInstallEngineRegistryHooks(NSString *bundleID) {
    if (!bundleID || ![bundleID hasPrefix:@"com.ea.sims3"]) {
        return;
    }
    const struct mach_header *mh = _dyld_get_image_header(0);
    if (!mh || mh->magic != MH_MAGIC || mh->cputype != CPU_TYPE_ARM) {
        return;
    }
    uintptr_t slide = (uintptr_t)_dyld_get_image_vmaddr_slide(0);
    uintptr_t addrBool   = slide + 0x00ced0c4UL;
    uintptr_t addrFloat  = slide + 0x00ced124UL;
    uintptr_t addrInt    = slide + 0x00ced130UL;
    uintptr_t addrAction = slide + 0x00ced148UL;

    if (!SFPVerifyDebugStubSig(addrBool) || !SFPVerifyDebugStubSig(addrFloat) ||
        !SFPVerifyDebugStubSig(addrInt)  || !SFPVerifyDebugStubSig(addrAction)) {
        NSLog(@"[SFPPrivate] Engine registry stub signature mismatch; skipping bridge.");
        return;
    }

    SFPMSHookFunctionFn hookFn = SFPResolveMSHookFunction();
    if (!hookFn) {
        return;
    }

    sSFPEngineSlide = slide;

    hookFn((void *)addrBool,   (void *)sfp_DebugAddBool,   (void **)&sOrigDebugAddBool);
    hookFn((void *)addrFloat,  (void *)sfp_DebugAddFloat,  (void **)&sOrigDebugAddFloat);
    hookFn((void *)addrInt,    (void *)sfp_DebugAddInt,    (void **)&sOrigDebugAddInt);
    hookFn((void *)addrAction, (void *)sfp_DebugAddAction, (void **)&sOrigDebugAddAction);
    sSFPEngineHooksInstalled = YES;
    SFPRecordBreadcrumbC("eng", "hooks_ok");

    uintptr_t addrAnimSlot = slide + 0x00e61dd0UL;
    const uint32_t *animInsns = (const uint32_t *)addrAnimSlot;
    if (animInsns[0] == 0xe590200cU && animInsns[1] == 0xe5900020U &&
        animInsns[2] == 0xe59220ccU && animInsns[3] == 0xe7921101U &&
        animInsns[4] == 0xe0800001U && animInsns[5] == 0xe12fff1eU) {
        hookFn((void *)addrAnimSlot, (void *)sfp_AnimGetSlotBuffer, (void **)&sOrigAnimGetSlot);
        NSLog(@"[SFPPrivate] Animation channel slot bounds guard installed at 0x00e61dd0.");
    } else {
        NSLog(@"[SFPPrivate] Animation slot getter signature mismatch at 0x00e61dd0.");
    }

    uintptr_t addrTick = slide + 0x000237f0UL;
    const uint32_t *tickInsns = (const uint32_t *)addrTick;
    if (tickInsns[0] == 0xe92d40f0U && tickInsns[1] == 0xe28d700cU &&
        tickInsns[2] == 0xe52d8004U && tickInsns[3] == 0xe24dd030U) {
        hookFn((void *)addrTick, (void *)sfp_GameRunLoopTick, (void **)&sOrigGameTick);
        sSFPRunLoopHooked = YES;
        sSFPBuyHookCount = SFPInstallBuyCatalogHooks(slide, hookFn);
        NSLog(@"[SFPPrivate] Run Loop frame hook installed cleanly for thread-safe weather.");
    } else {
        NSLog(@"[SFPPrivate] Run Loop signature mismatch; weather triggers disabled for safety.");
    }

    uintptr_t addrWeatherDtor = slide + 0x005d4d68UL;
    const uint32_t *wdtorInsns = (const uint32_t *)addrWeatherDtor;
    if (wdtorInsns[0] == 0xe92d40f0U && wdtorInsns[1] == 0xe28d700cU &&
        wdtorInsns[2] == 0xe92d0500U && wdtorInsns[3] == 0xe24dd008U &&
        wdtorInsns[4] == 0xe1a04000U) {
        hookFn((void *)addrWeatherDtor, (void *)sfp_WeatherTeardown, (void **)&sOrigWeatherTeardown);
        NSLog(@"[SFPPrivate] WeatherSystem destructor guard installed at 0x005d4d68.");
    } else {
        NSLog(@"[SFPPrivate] WeatherSystem destructor signature mismatch at 0x005d4d68.");
    }

    // Direct WeatherSystem override (works on every lot, even without a Weather Machine)
    uintptr_t addrGetLotWeather  = slide + 0x005d57dcUL;
    uintptr_t addrGetLotToD      = slide + 0x005d56f4UL;
    uintptr_t addrGetSymHash     = slide + 0x00216670UL;
    uintptr_t addrGetGameInst    = slide + 0x000348acUL;
    uintptr_t addrGetSceneMgr    = slide + 0x0003500cUL;
    uintptr_t addrReloadScene    = slide + 0x000dc168UL;
    if (SFPVerifyWords4(addrGetLotWeather, 0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24dd018U) &&
        SFPVerifyWords4(addrGetLotToD,     0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24dd018U) &&
        SFPVerifyWords4(addrGetSymHash,    0xe92d4090U, 0xe28d7004U, 0xe24dd004U, 0xe1a04000U)) {
        sSFPGetSymbolHash = (SFPGetSymbolHashFn)addrGetSymHash;
        if (SFPVerifyWords4(addrGetGameInst, 0xe30c03a0U, 0xe340012cU, 0xe79f0000U, 0xe12fff1eU) &&
            SFPVerifyWords4(addrGetSceneMgr, 0xe1a01000U, 0xe3a00000U, 0xe59120a4U, 0xe3520002U) &&
            SFPVerifyWords4(addrReloadScene, 0xe92d4090U, 0xe28d7004U, 0xe1a04000U, 0xe594004cU)) {
            sSFPGetGameInstance = (SFPGetGameInstanceFn)addrGetGameInst;
            sSFPGetSceneManager = (SFPGetSceneManagerFn)addrGetSceneMgr;
            sSFPReloadCurrentScene = (SFPReloadCurrentSceneFn)addrReloadScene;
        }
        hookFn((void *)addrGetLotWeather, (void *)sfp_GetLotWeather, (void **)&sOrigGetLotWeather);
        hookFn((void *)addrGetLotToD,     (void *)sfp_GetLotToD,     (void **)&sOrigGetLotToD);
        sSFPWeatherGettersHooked = YES;
        OSMemoryBarrier();
        NSLog(@"[SFPPrivate] WeatherSystem GetLotWeather/GetLotTimeOfDay direct hooks installed!");
    } else {
        NSLog(@"[SFPPrivate] WeatherSystem getter signatures mismatch; using action fallback.");
    }
    NSLog(@"[SFPPrivate] Engine Debug/Renderer/Weather registry bridge installed cleanly.");
}

// ============================================================================
// Direct server mode: send the game's EA traffic to the configured server URL
// ============================================================================
#import "../SFPServerRedirect.h"

// Points the game's own imports at our functions. Nothing in the system libraries is patched
// (that is fragile on iOS 5-7), and all engine and EA SDK code is inside the game binary.
static int SFPRebindGameImport(const char *name, void *repl, void **orig) {
    const struct mach_header *mh = _dyld_get_image_header(0);
    if (!mh || mh->magic != MH_MAGIC) return 0;
    uintptr_t slide = (uintptr_t)_dyld_get_image_vmaddr_slide(0);
    const struct symtab_command *st = NULL;
    const struct dysymtab_command *dt = NULL;
    const struct segment_command *le = NULL;
    const uint8_t *lc = (const uint8_t *)(mh + 1);
    for (uint32_t i = 0; i < mh->ncmds; i++, lc += ((const struct load_command *)lc)->cmdsize) {
        uint32_t c = ((const struct load_command *)lc)->cmd;
        if (c == LC_SYMTAB) st = (const struct symtab_command *)lc;
        else if (c == LC_DYSYMTAB) dt = (const struct dysymtab_command *)lc;
        else if (c == LC_SEGMENT && SFPCStringEqual(((const struct segment_command *)lc)->segname, "__LINKEDIT"))
            le = (const struct segment_command *)lc;
    }
    if (!st || !dt || !le || (*orig == NULL && (*orig = dlsym(RTLD_DEFAULT, name)) == NULL)) return 0;
    uintptr_t base = slide + le->vmaddr - le->fileoff;
    const struct nlist *syms = (const struct nlist *)(base + st->symoff);
    const char *strs = (const char *)(base + st->stroff);
    const uint32_t *ind = (const uint32_t *)(base + dt->indirectsymoff);
    int n = 0;
    lc = (const uint8_t *)(mh + 1);
    for (uint32_t i = 0; i < mh->ncmds; i++, lc += ((const struct load_command *)lc)->cmdsize) {
        const struct segment_command *seg = (const struct segment_command *)lc;
        if (seg->cmd != LC_SEGMENT || !SFPCStringEqual(seg->segname, "__DATA")) continue;
        const struct section *sec = (const struct section *)(seg + 1);
        for (uint32_t k = 0; k < seg->nsects; k++) {
            uint32_t type = sec[k].flags & SECTION_TYPE;
            if (type != S_LAZY_SYMBOL_POINTERS && type != S_NON_LAZY_SYMBOL_POINTERS) continue;
            void **ptrs = (void **)(slide + sec[k].addr);
            uint32_t count = sec[k].size / (uint32_t)sizeof(void *);
            for (uint32_t j = 0; j < count; j++) {
                uint32_t idx = ind[sec[k].reserved1 + j];
                if ((idx & (INDIRECT_SYMBOL_LOCAL | INDIRECT_SYMBOL_ABS)) || idx >= st->nsyms) continue;
                const char *sn = strs + syms[idx].n_un.n_strx;
                if (sn[0] == '_' && SFPCStringEqual(sn + 1, name)) {
                    ptrs[j] = repl;
                    n++;
                }
            }
        }
    }
    return n;
}

typedef id (*SFPReqInit3Fn)(id, SEL, NSURL *, NSURLRequestCachePolicy, NSTimeInterval);
typedef id (*SFPReqInit1Fn)(id, SEL, NSURL *);
typedef void (*SFPReqSetURLFn)(id, SEL, NSURL *);
static SFPReqInit3Fn sOrigReqInit3 = NULL;
static SFPReqInit1Fn sOrigReqInit1 = NULL;
static SFPReqSetURLFn sOrigReqSetURL = NULL;
static id sfp_reqInit3(id self, SEL _cmd, NSURL *url, NSURLRequestCachePolicy policy, NSTimeInterval timeout) {
    return sOrigReqInit3(self, _cmd, (SFPRedirectedURL(url) ?: url), policy, timeout);
}
static id sfp_reqInit1(id self, SEL _cmd, NSURL *url) {
    return sOrigReqInit1(self, _cmd, (SFPRedirectedURL(url) ?: url));
}
static void sfp_reqSetURL(id self, SEL _cmd, NSURL *url) {
    sOrigReqSetURL(self, _cmd, (SFPRedirectedURL(url) ?: url));
}

// Replaces a method the class implements itself (not an inherited one).
static void SFPReplaceOwnMethod(const char *cls, SEL sel, IMP repl, IMP *orig) {
    Class c = objc_getClass(cls);
    Method m = c ? class_getInstanceMethod(c, sel) : NULL;
    if (!m || (class_getSuperclass(c) && m == class_getInstanceMethod(class_getSuperclass(c), sel))) return;
    *orig = method_getImplementation(m);
    OSMemoryBarrier();
    method_setImplementation(m, repl);
}

static void SFPInstallServerRedirect(NSString *bundleID) {
    if (![bundleID hasPrefix:@"com.ea.sims3"]) return;
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    NSString *saved = [ud stringForKey:kSFPPrefServerURL];
    if (![ud boolForKey:kSFPPrefDirectMode]) {
        // Up to 1.9.2 every install saved the DNS-mode address, chosen or not. Move those to the
        // default server once; typing the address again afterwards selects DNS mode for good.
        if (SFPHostIsEAHost([[NSURL URLWithString:saved ?: @""] host])) {
            [ud removeObjectForKey:kSFPPrefServerURL];
            saved = nil;
        }
        [ud setBool:YES forKey:kSFPPrefDirectMode];
        [ud synchronize];
    }
    SFPUpdateServerRedirect(saved.length ? saved : kSFPDefaultServerURL);

    CFStringRef *k;
    if ((k = (CFStringRef *)dlsym(RTLD_DEFAULT, "kCFStreamPropertySSLSettings"))) sSFPKeySSLSettings = *k;
    if ((k = (CFStringRef *)dlsym(RTLD_DEFAULT, "kCFStreamPropertySocketSecurityLevel"))) sSFPKeySocketSecurityLevel = *k;
    if ((k = (CFStringRef *)dlsym(RTLD_DEFAULT, "kCFStreamSSLPeerName"))) sSFPKeySSLPeerName = *k;
    sSFPCopyRequestURL = (SFPCFHTTPMessageCopyRequestURLFn)dlsym(RTLD_DEFAULT, "CFHTTPMessageCopyRequestURL");

    int n = 0;
    n += SFPRebindGameImport("CFHTTPMessageCreateRequest", (void *)sfp_CFHTTPMessageCreateRequest, (void **)&sOrigCFHTTPMessageCreateRequest) > 0;
    n += SFPRebindGameImport("CFReadStreamCreateForHTTPRequest", (void *)sfp_CFReadStreamCreateForHTTPRequest, (void **)&sOrigCFReadStreamCreateForHTTPRequest) > 0;
    n += SFPRebindGameImport("CFHTTPMessageSetHeaderFieldValue", (void *)sfp_CFHTTPMessageSetHeaderFieldValue, (void **)&sOrigCFHTTPMessageSetHeaderFieldValue) > 0;
    n += SFPRebindGameImport("CFReadStreamSetProperty", (void *)sfp_CFReadStreamSetProperty, (void **)&sOrigCFReadStreamSetProperty) > 0;
    n += SFPRebindGameImport("CFReadStreamClose", (void *)sfp_CFReadStreamClose, (void **)&sOrigCFReadStreamClose) > 0;
    n += SFPRebindGameImport("gethostbyname", (void *)sfp_gethostbyname, (void **)&sOrigGetHostByName) > 0;
    SFPReplaceOwnMethod("NSURLRequest", @selector(initWithURL:cachePolicy:timeoutInterval:), (IMP)sfp_reqInit3, (IMP *)&sOrigReqInit3);
    SFPReplaceOwnMethod("NSURLRequest", @selector(initWithURL:), (IMP)sfp_reqInit1, (IMP *)&sOrigReqInit1);
    SFPReplaceOwnMethod("NSMutableURLRequest", @selector(setURL:), (IMP)sfp_reqSetURL, (IMP *)&sOrigReqSetURL);
    char msg[48];
    snprintf(msg, sizeof(msg), "imports=%d/6 req=%d%d%d", n, sOrigReqInit3 != NULL, sOrigReqInit1 != NULL, sOrigReqSetURL != NULL);
    SFPRecordBreadcrumbC("redirect", msg);
}

// ============================================================================
// Tweak Entry Point
// ============================================================================
__attribute__((constructor))
static void SFPPrivateInitialize(void) {
    NSAutoreleasePool *pool = [[NSAutoreleasePool alloc] init];
    if (getenv("SFP_PRIVATE_LOADED") != NULL) {
        NSLog(@"[SFPPrivate] Already loaded in process; skipping duplicate initialization.");
        [pool drain];
        return;
    }
    setenv("SFP_PRIVATE_LOADED", "1", 1);
    sSFPLaunchTime = CFAbsoluteTimeGetCurrent();
    sSFPIsLegacyIOS6 = ([[[UIDevice currentDevice] systemVersion] floatValue] < 7.0f);
    SFPInitHardwareCaps();
    NSString *bid = [[NSBundle mainBundle] bundleIdentifier];
    SFPInstallCrashHandlers();
    SFPRecordBreadcrumbC("init", [bid UTF8String] ?: "app");
    SFPInstallServerRedirect(bid);   // before the game makes requests
    sSFPClearedDLCStateCount = SFPClearStaleDLCStateFiles();
    BOOL dlcReady = SFPHasDownloadedDataPushDLC();
    NSLog(@"[SFPPrivate] Boot DLC check: ready=%d cleared_dlc_state=%d",
          (int)dlcReady, sSFPClearedDLCStateCount);
    NSLog(@"[SFPPrivate] Initializing Private Server Tweak v%s inside %@ (iOS6=%d)",
          SFP_TWEAK_VERSION, bid, (int)sSFPIsLegacyIOS6);

    if (sSFPIsLegacyIOS6) {
        Class appDelCls = objc_getClass("AppDelegate");
        if (appDelCls) {
            Method m = class_getInstanceMethod(appDelCls, @selector(applicationWillResignActive:));
            if (m) {
                sOrigAppWillResignActive = method_setImplementation(m, (IMP)sfp_applicationWillResignActive);
            }
        }
    }

    // 1. Price formatter, EnableDLC unlock, CADisplayLink 60 FPS & iOS 7+ App Store receipt URL swizzles
    sSFPMainBundle = [[NSBundle mainBundle] retain];
    sSFP60FPSEnabled = SFPIs60FPSEnabled();
    sSFPCachedVramMode = (int32_t)SFPVramSaverMode();
    sSFPCachedTurboMode = (int32_t)SFPTurboMode();
    sSFPEAGLLayerClass = objc_getClass("CAEAGLLayer");
    OSMemoryBarrier();
    NSLog(@"[SFPPrivate] Adaptive 60 FPS initial state: %d (turbo=%d ncpu=%d)",
          (int)sSFP60FPSEnabled, (int)SFPComputeEffectiveTurboMode(),
          sSFPEngineNCPU);
    if (!sSFPIsLegacyIOS6) {
        if (sSFPEAGLLayerClass) {
            if ([sSFPEAGLLayerClass instancesRespondToSelector:@selector(setDrawableProperties:)]) {
                SFPSwizzleInstance(sSFPEAGLLayerClass, @selector(setDrawableProperties:), @selector(sfp_setDrawableProperties:));
            }
            if ([sSFPEAGLLayerClass instancesRespondToSelector:@selector(setContentsScale:)]) {
                SFPSwizzleInstance(sSFPEAGLLayerClass, @selector(setContentsScale:), @selector(sfp_setContentsScale:));
            }
        }
        if ([UIView instancesRespondToSelector:@selector(setContentScaleFactor:)]) {
            SFPSwizzleInstance([UIView class], @selector(setContentScaleFactor:), @selector(sfp_setContentScaleFactor:));
        }
    }
    Class eaglCls = objc_getClass("EAGLContext");
    SEL presentSel = sel_registerName("presentRenderbuffer:");
    if (eaglCls && presentSel) {
        Method pm = class_getInstanceMethod(eaglCls, presentSel);
        if (pm) {
            const char *enc = method_getTypeEncoding(pm);
            IMP prevImp = method_getImplementation(pm);
            if (class_addMethod(eaglCls, presentSel, (IMP)sfp_presentRenderbuffer, enc)) {
                sOrigPresentRenderbuffer = (SFPPresentRenderbufferFn)prevImp;
            } else {
                sOrigPresentRenderbuffer = (SFPPresentRenderbufferFn)method_setImplementation(pm, (IMP)sfp_presentRenderbuffer);
            }
        }
    }
    if ([CADisplayLink class]) {
        SFPSwizzleClass([CADisplayLink class], @selector(displayLinkWithTarget:selector:), @selector(sfp_displayLinkWithTarget:selector:));
    }
    if ([CADisplayLink instancesRespondToSelector:@selector(setFrameInterval:)]) {
        SFPSwizzleInstance([CADisplayLink class], @selector(setFrameInterval:), @selector(sfp_setFrameInterval:));
        SFPSwizzleInstance([CADisplayLink class], @selector(removeFromRunLoop:forMode:), @selector(sfp_removeFromRunLoop:forMode:));
        SFPSwizzleInstance([CADisplayLink class], @selector(invalidate), @selector(sfp_invalidate));
    }
    SFPSwizzleInstance([NSNumberFormatter class], @selector(stringFromNumber:), @selector(sfp_stringFromNumber:));
    SFPSwizzleInstance([NSBundle class], @selector(objectForInfoDictionaryKey:), @selector(sfp_objectForInfoDictionaryKey:));
    SEL receiptURLSel = NSSelectorFromString(@"appStoreReceiptURL");
    if (receiptURLSel && [NSBundle instancesRespondToSelector:receiptURLSel]) {
        SFPSwizzleInstance([NSBundle class], receiptURLSel, @selector(sfp_appStoreReceiptURL));
    }

    // 2. StoreKit swizzles (Playtime Store — zero Apple IAP)
    SFPSwizzleInstance([SKProductsRequest class], @selector(initWithProductIdentifiers:), @selector(sfp_initWithProductIdentifiers:));
    SFPSwizzleInstance([SKProductsRequest class], @selector(start), @selector(sfp_start));
    SFPSwizzleInstance([SKProductsRequest class], @selector(cancel), @selector(sfp_cancel));

    SFPSwizzleClass([SKPayment class], @selector(paymentWithProduct:), @selector(sfp_paymentWithProduct:));
    SFPSwizzleClass([SKPayment class], @selector(paymentWithProductIdentifier:), @selector(sfp_paymentWithProductIdentifier:));
    SFPSwizzleClass([SKMutablePayment class], @selector(paymentWithProduct:), @selector(sfp_mutablePaymentWithProduct:));
    SFPSwizzleClass([SKMutablePayment class], @selector(paymentWithProductIdentifier:), @selector(sfp_mutablePaymentWithProductIdentifier:));

    SFPSwizzleClass([SKPaymentQueue class], @selector(canMakePayments), @selector(sfp_canMakePayments));
    SFPSwizzleInstance([SKPaymentQueue class], @selector(addTransactionObserver:), @selector(sfp_addTransactionObserver:));
    SFPSwizzleInstance([SKPaymentQueue class], @selector(removeTransactionObserver:), @selector(sfp_removeTransactionObserver:));
    SFPSwizzleInstance([SKPaymentQueue class], @selector(transactions), @selector(sfp_transactions));
    SFPSwizzleInstance([SKPaymentQueue class], @selector(addPayment:), @selector(sfp_addPayment:));
    SFPSwizzleInstance([SKPaymentQueue class], @selector(finishTransaction:), @selector(sfp_finishTransaction:));
    SFPSwizzleInstance([SKPaymentQueue class], @selector(restoreCompletedTransactions), @selector(sfp_restoreCompletedTransactions));

    // 3. GameKit swizzles (Private Server Login + Party Boat Friends)
    Class gkLocal = objc_getClass("GKLocalPlayer");
    if (gkLocal) {
        SFPSwizzleInstance(gkLocal, @selector(isAuthenticated), @selector(sfp_isAuthenticated));
        SFPSwizzleInstance(gkLocal, @selector(isUnderage), @selector(sfp_isUnderage));
        SFPSwizzleInstance(gkLocal, @selector(playerID), @selector(sfp_playerID));
        SFPSwizzleInstance(gkLocal, @selector(alias), @selector(sfp_alias));
        if ([gkLocal instancesRespondToSelector:@selector(displayName)]) {
            SFPSwizzleInstance(gkLocal, @selector(displayName), @selector(sfp_displayName));
        }
        SFPSwizzleInstance(gkLocal, @selector(friends), @selector(sfp_friends));
        SFPSwizzleInstance(gkLocal, @selector(authenticateWithCompletionHandler:), @selector(sfp_authenticateWithCompletionHandler:));
        if ([gkLocal instancesRespondToSelector:@selector(setAuthenticateHandler:)]) {
            SFPSwizzleInstance(gkLocal, @selector(authenticateHandler), @selector(sfp_authenticateHandler));
            SFPSwizzleInstance(gkLocal, @selector(setAuthenticateHandler:), @selector(sfp_setAuthenticateHandler:));
        }
        SFPSwizzleInstance(gkLocal, @selector(loadFriendsWithCompletionHandler:), @selector(sfp_loadFriendsWithCompletionHandler:));
        SEL loadFriendPlayersSel = NSSelectorFromString(@"loadFriendPlayersWithCompletionHandler:");
        if (loadFriendPlayersSel && [gkLocal instancesRespondToSelector:loadFriendPlayersSel]) {
            SFPSwizzleInstance(gkLocal, loadFriendPlayersSel, @selector(sfp_loadFriendPlayersWithCompletionHandler:));
        }
    }

    Class gkPlayer = objc_getClass("GKPlayer");
    if (gkPlayer) {
        SFPSwizzleClass(gkPlayer, @selector(loadPlayersForIdentifiers:withCompletionHandler:), @selector(sfp_loadPlayersForIdentifiers:withCompletionHandler:));
    }

    Class gkAch = objc_getClass("GKAchievement");
    if (gkAch) {
        SFPSwizzleInstance(gkAch, @selector(reportAchievementWithCompletionHandler:), @selector(sfp_reportAchievementWithCompletionHandler:));
        SFPSwizzleClass(gkAch, @selector(loadAchievementsWithCompletionHandler:), @selector(sfp_loadAchievementsWithCompletionHandler:));
    }

    // 4. Verified Home Store ThumbnailCache, dead SDK neutering & engine registry bridge
    SFPDisableDeadSDKs();
    SFPInstallHomeStoreEngineOptimizations(bid);
    SFPInstallEngineRegistryHooks(bid);
    SFPRefreshCrashMetadataSnapshot();

    // Touch singleton so lifecycle notifications register immediately
    [SFPPrivateManager shared];
    NSLog(@"[SFPPrivate] Hooks installed cleanly.");
    [pool drain];
}
