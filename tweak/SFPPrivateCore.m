/*
 * SFPPrivateCore.m — Stable Core iOS 8.0+ / armv7 tweak for The Sims FreePlay v5.26.1 Private Server.
 *
 * Responsibilities (Core-only, rock-solid):
 *   1. Private Server Login & Party Boat neighbors (swizzles GKLocalPlayer, GKPlayer, GKAchievement)
 *   2. Playtime Store (swizzles SKProductsRequest, SKPayment, SKMutablePayment, SKPaymentQueue, NSNumberFormatter)
 *   3. DataPush Full-DLC unlock (`EnableDLC`), stale `dlc_state.sb` cleanup & Crash Reporter
 *   4. Dead ad/analytics SDK neutering & v119 animation channel bounds guard (`0x00e61dd0`)
 *   5. Draggable "SFP" HUD Pill, SFP Control Panel & `SFPAddonHost` bridge for `SFPPrivateAddons.dylib`
 */

#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#import <QuartzCore/QuartzCore.h>
#import <StoreKit/StoreKit.h>
#import <GameKit/GameKit.h>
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
#import <CommonCrypto/CommonCryptor.h>
#import <CommonCrypto/CommonKeyDerivation.h>

#import "SFPAddonAPI.h"
#import "SFPTheme.h"

// Public community server. Set the URL to http://cdn.skum.eamobile.com for the DNS mode
// (LAN DNS + CA certificate), or to your own server's address.
static NSString *const kSFPDefaultServerURL = @"http://fp.idobyte.com";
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
static NSString *const kSFPPrefPluginDisPfx = @"sfp_plugin_dis_";
static NSString *const kSFPPrefPluginStrPfx = @"sfp_plugin_strike_";
static NSString *const kSFPPrefPluginBootPfx = @"sfp_plugin_boot_";
static NSString *const kSFPPluginsDirPath  = @"/Library/Application Support/SFPPlugins";

static void SFPUpdateServerRedirect(NSString *serverURL);

static NSInteger SFPRoleRank(NSString *role) {
    NSString *low = [[role ?: @"player" lowercaseString] stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
    if ([low isEqualToString:@"admin"]) return 3;
    if ([low isEqualToString:@"dev"]) return 2;
    return 1;
}

// ============================================================================
// Small Pure-C Helpers
// ============================================================================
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

static NSString *SFPEncodeQueryParam(NSString *s) {
    if (!s) return @"";
    NSCharacterSet *allowed = [NSCharacterSet URLQueryAllowedCharacterSet];
    NSMutableCharacterSet *strict = [[allowed mutableCopy] autorelease];
    [strict removeCharactersInString:@"&=?+"];
    return [s stringByAddingPercentEncodingWithAllowedCharacters:strict] ?: @"";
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

#import "SFPProfiler.h"

static char kSFPRequestedProductIDsKey;
static char kSFPCancelledRequestKey;
static NSBundle *sSFPMainBundle = nil;
static CFAbsoluteTime sSFPLaunchTime = 0.0;
static BOOL sSFPLeanCacheConfigured = NO;
static int sSFPEngineNCPU = 1;
static uint64_t sSFPEnginePhysMem = 0;
static uintptr_t sSFPBinarySlide = 0;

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

// Cydia updates: the server serves a flat repo at <server>/repo/ (sfp_server/private/cydia_repo.py).
// saurik's share page offers to add the source if it is missing, then opens the Core package.
static NSString *SFPCydiaUpdateURLString(NSString *serverURL) {
    NSString *base = [serverURL stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
    while ([base hasSuffix:@"/"]) base = [base substringToIndex:base.length - 1];
    if (base.length == 0) base = @"http://fp.idobyte.com";
    return [NSString stringWithFormat:
            @"cydia://url/https://cydia.saurik.com/api/share#?source=%@/repo/&package=com.sfp.private.core", base];
}

static BOOL SFPOpenURLString(NSString *str) {
    if (![str isKindOfClass:[NSString class]] || str.length == 0) return NO;
    NSURL *u = [NSURL URLWithString:str];
    if (!u) {
        // The share URL carries a raw "#?source=http://..." fragment; escape anything NSURL refuses.
        u = [NSURL URLWithString:[str stringByAddingPercentEscapesUsingEncoding:NSUTF8StringEncoding]];
    }
    return u ? [[UIApplication sharedApplication] openURL:u] : NO;
}

// Opens Cydia on the SFP repo; without Cydia, falls back to the server's /tweak page in Safari.
static void SFPOpenUpdateInCydia(NSString *serverURL) {
    if (SFPOpenURLString(SFPCydiaUpdateURLString(serverURL))) return;
    NSString *base = serverURL.length ? serverURL : @"http://fp.idobyte.com";
    while ([base hasSuffix:@"/"]) base = [base substringToIndex:base.length - 1];
    if (!SFPOpenURLString([base stringByAppendingString:@"/tweak"])) {
        SFPShowAlert(@"Cydia Not Found", @"Open Cydia, add the source <server>/repo/ and upgrade Sims FreePlay Private Core and Addons.");
    }
}

// UIAlertView with a second button that opens a URL (UIAlertController needs iOS 8; keep one path).
@interface SFPURLAlert : NSObject <UIAlertViewDelegate>
@property (nonatomic, copy) NSString *url;
@end
@implementation SFPURLAlert
- (void)alertView:(UIAlertView *)alertView clickedButtonAtIndex:(NSInteger)buttonIndex {
    if (buttonIndex != alertView.cancelButtonIndex) {
        if (!SFPOpenURLString(self.url)) {
            SFPShowAlert(@"Couldn't Open Link", @"Install Cydia, or download the update from your server's /tweak page.");
        }
    }
    alertView.delegate = nil;
    [self release]; // retained in SFPShowAlertWithURL until the alert is dismissed
}
- (void)dealloc {
    [_url release];
    [super dealloc];
}
@end

static void SFPShowAlertWithURL(NSString *title, NSString *message, NSString *buttonTitle, NSString *url) {
    dispatch_async(dispatch_get_main_queue(), ^{
        SFPURLAlert *handler = [[SFPURLAlert alloc] init]; // released in clickedButtonAtIndex
        handler.url = url;
        UIAlertView *av = [[UIAlertView alloc] initWithTitle:title
                                                     message:message
                                                    delegate:handler
                                           cancelButtonTitle:@"Later"
                                           otherButtonTitles:(buttonTitle.length ? buttonTitle : @"Open"), nil];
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

// ============================================================================
// Synthetic StoreKit & GameKit Objects (zero private _internal dereferences)
// ============================================================================
static NSLocale *SFPPlaytimePriceLocale(void) {
    static NSLocale *loc = nil;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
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
// Pass-Through HUD Overlay View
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
// Async-Signal-Safe Crash Capture, Exception Logger & Auto-Upload Helpers
// ============================================================================
#define SFP_MAX_IMAGES 640
#ifndef SFP_CORE_BUILD_VERSION
#define SFP_CORE_BUILD_VERSION SFP_TWEAK_VERSION
#endif
#define SFP_BREADCRUMB_SLOTS 64
#define SFP_BREADCRUMB_LEN 128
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
static char sAddonsBuild[24] = "not-loaded";
static char sBreadcrumbs[SFP_BREADCRUMB_SLOTS][SFP_BREADCRUMB_LEN];
// How many times each slot's message repeated back-to-back (collapsed as "(xN)"),
// so chatty sources like /time polling cannot flush the useful history.
static volatile int32_t sBreadcrumbRepeat[SFP_BREADCRUMB_SLOTS];
static volatile int sBreadcrumbSeq = 0;
static volatile int32_t sInCrashHandler = 0;
static uint8_t sCrashAltStack[SFP_CRASH_STACK_SIZE];
static NSUncaughtExceptionHandler *sPrevExceptionHandler = NULL;
static BOOL sCrashHandlersInstalled = NO;

static void SFPRecordBreadcrumbC(const char *tag, const char *detail) {
    char msg[SFP_BREADCRUMB_LEN];
    size_t pos = 0;
    if (tag) {
        for (size_t i = 0; tag[i] && pos < 16; i++) {
            msg[pos++] = tag[i];
        }
    }
    if (pos + 2 < SFP_BREADCRUMB_LEN) {
        msg[pos++] = ':';
        msg[pos++] = ' ';
    }
    if (detail) {
        for (size_t i = 0; detail[i] && pos < SFP_BREADCRUMB_LEN - 1; i++) {
            char c = detail[i];
            msg[pos++] = (c == '\n' || c == '\r') ? ' ' : c;
        }
    }
    msg[pos] = '\0';

    // Collapse an exact repeat of the most recent breadcrumb into a counter.
    unsigned int cur = (unsigned int)sBreadcrumbSeq;
    if (cur > 0) {
        unsigned int prevIdx = (cur - 1U) % (unsigned int)SFP_BREADCRUMB_SLOTS;
        const char *prev = sBreadcrumbs[prevIdx];
        size_t k = 0;
        while (k < pos && prev[k] == msg[k]) k++;
        if (k == pos && prev[pos] == '\0') {
            OSAtomicIncrement32Barrier(&sBreadcrumbRepeat[prevIdx]);
            return;
        }
    }

    unsigned int seq = (unsigned int)__sync_fetch_and_add(&sBreadcrumbSeq, 1);
    unsigned int idx = seq % (unsigned int)SFP_BREADCRUMB_SLOTS;
    sBreadcrumbRepeat[idx] = 0;
    // volatile: keeps clang from turning this into memcpy, which this dylib's
    // link setup does not resolve (same pattern as the other helpers here).
    volatile char *dst = sBreadcrumbs[idx];
    for (size_t k = 0; k <= pos; k++) {
        dst[k] = msg[k];
    }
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
            int32_t rep = sBreadcrumbRepeat[seq % (unsigned int)SFP_BREADCRUMB_SLOTS];
            if (rep > 0) {
                sfp_write_str(fd, " (x");
                sfp_write_u32(fd, (uint32_t)rep + 1U);
                sfp_write_str(fd, ")");
            }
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

// ----------------------------------------------------------------------------
// Crash attachments: addons register memory to include in the next crash report.
// A snapshot is copied at attach time; a live address is read (fault-safely) at
// crash time. Exported as C symbols and resolved by SFPPrivateAddons via dlsym.
// ----------------------------------------------------------------------------
#define SFP_ATTACH_SLOTS 4
#define SFP_ATTACH_MAX   256

typedef struct {
    char label[24];
    volatile uint32_t liveAddr;
    volatile uint32_t liveLen;
    volatile uint32_t snapLen;
    uint32_t snap[SFP_ATTACH_MAX / 4];
} SFPCrashAttachment;

static SFPCrashAttachment sCrashAttach[SFP_ATTACH_SLOTS];

static void sfp_attach_label(uint32_t slot, const char *label) {
    volatile char *dst = sCrashAttach[slot].label;
    size_t i = 0;
    for (; label && label[i] && i < sizeof(sCrashAttach[slot].label) - 1; i++) dst[i] = label[i];
    dst[i] = '\0';
}

__attribute__((visibility("default")))
void SFPCrashAttachSnapshot(uint32_t slot, const char *label, const void *data, uint32_t len) {
    if (slot >= SFP_ATTACH_SLOTS) return;
    if (len > SFP_ATTACH_MAX) len = SFP_ATTACH_MAX;
    sCrashAttach[slot].snapLen = 0;
    sfp_attach_label(slot, label);
    volatile uint8_t *dst = (volatile uint8_t *)sCrashAttach[slot].snap;
    const uint8_t *src = (const uint8_t *)data;
    for (uint32_t i = 0; data && i < len; i++) dst[i] = src[i];
    sCrashAttach[slot].liveAddr = 0;
    sCrashAttach[slot].snapLen = data ? len : 0;
}

__attribute__((visibility("default")))
void SFPCrashAttachLive(uint32_t slot, const char *label, const void *addr, uint32_t len) {
    if (slot >= SFP_ATTACH_SLOTS) return;
    if (len > SFP_ATTACH_MAX) len = SFP_ATTACH_MAX;
    sCrashAttach[slot].snapLen = 0;
    sfp_attach_label(slot, label);
    sCrashAttach[slot].liveLen = len;
    sCrashAttach[slot].liveAddr = (uint32_t)(uintptr_t)addr;
}

// Reads memory without faulting (a bad pointer returns NO instead of re-crashing
// inside the handler). Mach traps are safe to call from a signal handler.
static BOOL sfp_safe_read(uint32_t addr, void *buf, uint32_t len) {
    if (addr < 0x1000U || len == 0) return NO;
    vm_size_t got = 0;
    kern_return_t kr = vm_read_overwrite(mach_task_self(), (vm_address_t)addr, (vm_size_t)len,
                                         (vm_address_t)buf, &got);
    return (kr == KERN_SUCCESS && got == len);
}

// Writes a word; if it points into a loaded image, appends "<image+unslid>" so
// vtables (object class) and return addresses can be identified offline.
static void sfp_write_word_annotated(int fd, uint32_t w) {
    sfp_write_hex32(fd, w);
    const SFPImageEntry *img = sfp_find_image(w);
    if (img) {
        sfp_write_str(fd, "<");
        sfp_write_str(fd, img->name);
        sfp_write_str(fd, "+");
        sfp_write_hex32(fd, w - img->slide);
        sfp_write_str(fd, ">");
    }
}

// 16 words starting 16 bytes before `addr` (so headers/vtables just before an
// interior pointer are visible), 4 per line.
static void sfp_dump_memory(int fd, const char *label, uint32_t addr) {
    sfp_write_str(fd, label);
    sfp_write_str(fd, " ");
    sfp_write_hex32(fd, addr);
    uint32_t base = (addr - 16U) & ~3U;
    uint32_t words[16];
    if (!sfp_safe_read(base, words, sizeof(words))) {
        if (!sfp_safe_read(addr & ~3U, words, 16U)) {
            sfp_write_str(fd, ": unreadable\n");
            return;
        }
        base = addr & ~3U;
        for (int i = 4; i < 16; i++) words[i] = 0;
        sfp_write_str(fd, ": (partial)\n");
    } else {
        sfp_write_str(fd, ":\n");
    }
    for (int i = 0; i < 16; i++) {
        if ((i % 4) == 0) {
            sfp_write_str(fd, "  ");
            int32_t rel = (int32_t)((base + (uint32_t)i * 4U) - addr);
            sfp_write_str(fd, rel < 0 ? "-" : "+");
            sfp_write_hex32(fd, (uint32_t)(rel < 0 ? -rel : rel));
            sfp_write_str(fd, ":");
        }
        sfp_write_str(fd, " ");
        sfp_write_word_annotated(fd, words[i]);
        if ((i % 4) == 3) sfp_write_str(fd, "\n");
    }
}

static void sfp_dump_words(int fd, const uint32_t *words, uint32_t count) {
    for (uint32_t i = 0; i < count; i++) {
        if ((i % 4) == 0) {
            sfp_write_str(fd, "  +");
            sfp_write_hex32(fd, i * 4U);
            sfp_write_str(fd, ":");
        }
        sfp_write_str(fd, " ");
        sfp_write_word_annotated(fd, words[i]);
        if ((i % 4) == 3 || i + 1 == count) sfp_write_str(fd, "\n");
    }
}

static void sfp_write_attachments(int fd) {
    sfp_write_str(fd, "\n--- ATTACHMENTS ---\n");
    for (uint32_t slot = 0; slot < SFP_ATTACH_SLOTS; slot++) {
        SFPCrashAttachment *a = &sCrashAttach[slot];
        if (a->snapLen > 0) {
            sfp_write_str(fd, a->label);
            sfp_write_str(fd, " (snapshot, ");
            sfp_write_u32(fd, a->snapLen);
            sfp_write_str(fd, " bytes):\n");
            sfp_dump_words(fd, a->snap, a->snapLen / 4U);
        } else if (a->liveAddr != 0 && a->liveLen > 0) {
            uint32_t words[SFP_ATTACH_MAX / 4];
            uint32_t n = a->liveLen / 4U;
            sfp_write_str(fd, a->label);
            sfp_write_str(fd, " (live @ ");
            sfp_write_hex32(fd, a->liveAddr);
            if (sfp_safe_read(a->liveAddr, words, n * 4U)) {
                sfp_write_str(fd, "):\n");
                sfp_dump_words(fd, words, n);
            } else {
                sfp_write_str(fd, "): unreadable\n");
            }
        }
    }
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

                    sfp_write_str(fd, "\n--- REGISTER MEMORY ---\n");
                    static const char *kRegNames[13] = {
                        "r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8", "r9", "r10", "r11", "r12"
                    };
                    for (int r = 0; r < 13; r++) {
                        uint32_t v = uc->uc_mcontext->__ss.__r[r];
                        if (v < 0x4000U) continue;          // small ints / near-NULL
                        if (r == 7) continue;               // frame pointer: covered by STACK
                        sfp_dump_memory(fd, kRegNames[r], v);
                    }
                    if (info && (uint32_t)(uintptr_t)info->si_addr >= 0x4000U) {
                        sfp_dump_memory(fd, "far", (uint32_t)(uintptr_t)info->si_addr);
                    }

                    sfp_write_str(fd, "\n--- STACK (from sp) ---\n");
                    uint32_t sp = uc->uc_mcontext->__ss.__sp;
                    for (uint32_t i = 0; i < 128U; i++) {
                        uint32_t w = 0;
                        if (!sfp_safe_read(sp + i * 4U, &w, 4U)) {
                            sfp_write_str(fd, "  (end of readable stack)\n");
                            break;
                        }
                        if (w == 0) continue;
                        sfp_write_str(fd, "  sp+");
                        sfp_write_hex32(fd, i * 4U);
                        sfp_write_str(fd, ": ");
                        sfp_write_word_annotated(fd, w);
                        sfp_write_str(fd, "\n");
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

            sfp_write_attachments(fd);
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
                int32_t rep = sBreadcrumbRepeat[seq % (unsigned int)SFP_BREADCRUMB_SLOTS];
                if (rep > 0) {
                    [txt appendFormat:@"[%u] %s (x%d)\n", seq, msg, (int)rep + 1];
                } else {
                    [txt appendFormat:@"[%u] %s\n", seq, msg];
                }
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
    // Addons exports its build string; read it so reports name the exact pair of builds.
    const char *addonsVer = (const char *)dlsym(RTLD_DEFAULT, "SFPAddonsBuildVersion");
    if (addonsVer && addonsVer[0]) {
        snprintf(sAddonsBuild, sizeof(sAddonsBuild), "%s", addonsVer);
    }
    uint32_t mainBase = (sImageCount > 0) ? sImageTable[0].start : 0;
    uint32_t mainSlide = (sImageCount > 0) ? sImageTable[0].slide : 0;
    uint32_t coreBase = 0, coreSlide = 0;
    uint32_t addonsBase = 0, addonsSlide = 0;
    for (uint32_t i = 0; i < sImageCount; i++) {
        if (strstr(sImageTable[i].name, "SFPPrivateCore") != NULL ||
            (coreBase == 0 && strstr(sImageTable[i].name, "SFPPrivate") != NULL &&
             strstr(sImageTable[i].name, "Addons") == NULL)) {
            coreBase = sImageTable[i].start;
            coreSlide = sImageTable[i].slide;
        } else if (strstr(sImageTable[i].name, "SFPPrivateAddons") != NULL) {
            addonsBase = sImageTable[i].start;
            addonsSlide = sImageTable[i].slide;
        }
    }

    snprintf(sCrashMetaHeader, sizeof(sCrashMetaHeader),
        "SFPPrivate Crash Report\nTweak: %s\nCore-Build: %s\nAddons-Build: %s\nApp: %s\nDevice: %s\niOS: %s\nMain-Base: 0x%08lx (slide 0x%08lx)\nCore-Base: 0x%08lx (slide 0x%08lx)\nAddons-Base: 0x%08lx (slide 0x%08lx)\n",
        SFP_TWEAK_VERSION, SFP_CORE_BUILD_VERSION, sAddonsBuild, sAppVersion, sDeviceModel, sIOSVersion,
        (unsigned long)mainBase, (unsigned long)mainSlide,
        (unsigned long)coreBase, (unsigned long)coreSlide,
        (unsigned long)addonsBase, (unsigned long)addonsSlide);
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
// Core Manager Interface
// ============================================================================
typedef void (^SFPLoginDoneBlock)(BOOL loggedIn);

// ----------------------------------------------------------------------------
// HUD pill rendering
// The pill floats over the game's EAGL view for the whole session, so it must
// composite in a single pass: its rounded gradient is a pre-rendered image at the
// pill's exact size (no masksToBounds), and its shadow uses an explicit path.
// ----------------------------------------------------------------------------
#define SFP_HUD_PILL_RADIUS 17.0f

static UIImage *SFPHUDPillBackgroundImage(CGSize size) {
    static NSMutableDictionary *cache = nil;
    if (size.width < 1.0f || size.height < 1.0f) return nil;
    if (!cache) cache = [[NSMutableDictionary alloc] init];
    NSString *key = [NSString stringWithFormat:@"%.0fx%.0f", (double)size.width, (double)size.height];
    UIImage *hit = [cache objectForKey:key];
    if (hit) return hit;

    CGRect rect = CGRectMake(0.0f, 0.0f, size.width, size.height);
    UIGraphicsBeginImageContextWithOptions(size, NO, 0.0f);
    CGContextRef ctx = UIGraphicsGetCurrentContext();
    UIBezierPath *shape = [UIBezierPath bezierPathWithRoundedRect:rect cornerRadius:MIN(SFP_HUD_PILL_RADIUS, size.height * 0.5f)];
    [shape addClip];
    // Same stack as before: solid top colour @0.94 under a diagonal gradient @0.95.
    [SFPColorFromHex(SFP_M3_PILL_TOP_HEX, 0.94f) setFill];
    UIRectFill(rect);
    CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
    CGColorRef top = SFPColorFromHex(SFP_M3_PILL_TOP_HEX, 0.95f).CGColor;
    CGColorRef bot = SFPColorFromHex(SFP_M3_PILL_BOT_HEX, 0.95f).CGColor;
    CFArrayRef colors = (CFArrayRef)[NSArray arrayWithObjects:(id)top, (id)bot, nil];
    CGGradientRef grad = CGGradientCreateWithColors(cs, colors, NULL);
    if (ctx && grad) {
        CGContextDrawLinearGradient(ctx, grad, CGPointMake(0.0f, 0.0f), CGPointMake(size.width, size.height), 0);
    }
    if (grad) CGGradientRelease(grad);
    CGColorSpaceRelease(cs);
    UIImage *img = UIGraphicsGetImageFromCurrentImageContext();
    UIGraphicsEndImageContext();
    if (img) [cache setObject:img forKey:key];
    return img;
}

static void SFPHUDPillApplyBackground(UIButton *pill) {
    if (!pill) return;
    [pill setBackgroundImage:SFPHUDPillBackgroundImage(pill.bounds.size) forState:UIControlStateNormal];
    SFPMaterialSyncShadowPath(pill, SFP_HUD_PILL_RADIUS);
}

// Returns a copy of `obj` that NSJSONSerialization can always encode: non-finite
// numbers become null, dictionary keys become strings, and anything that is not a
// JSON type (NSDate, NSData, ...) is replaced by its description.
static id SFPJSONSafeObject(id obj) {
    if (obj == nil || obj == [NSNull null]) return [NSNull null];
    if ([obj isKindOfClass:[NSString class]]) return obj;
    if ([obj isKindOfClass:[NSNumber class]]) {
        double d = [obj doubleValue];
        return (isnan(d) || isinf(d)) ? (id)[NSNull null] : obj;
    }
    if ([obj isKindOfClass:[NSDictionary class]]) {
        NSMutableDictionary *out = [NSMutableDictionary dictionaryWithCapacity:[obj count]];
        for (id key in (NSDictionary *)obj) {
            NSString *k = [key isKindOfClass:[NSString class]] ? key : [key description];
            if (k) [out setObject:SFPJSONSafeObject([obj objectForKey:key]) forKey:k];
        }
        return out;
    }
    if ([obj isKindOfClass:[NSArray class]]) {
        NSMutableArray *out = [NSMutableArray arrayWithCapacity:[obj count]];
        for (id item in (NSArray *)obj) {
            [out addObject:SFPJSONSafeObject(item)];
        }
        return out;
    }
    NSString *desc = [obj description];
    return desc ?: (id)[NSNull null];
}

@interface SFPPrivateManager : NSObject {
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
    NSMutableDictionary *_friendsById;
    NSMutableSet *_shownAnnouncementIds;
    NSOperationQueue *_netQueue;
    NSTimer *_heartbeatTimer;
    NSTimer *_worldSyncTimer;
    NSURL *_lastReceiptFileURL;

    SFPHUDOverlayView *_hudOverlay;
    UIButton *_hudPill;
    UIView *_hudDotHalo;
    UIView *_hudStatusDot;
    UIView *_snackbarView;
    NSUInteger _snackbarSeq;
    NSString *_hudStatusText;
    CFAbsoluteTime _hudStatusExpiry;
    BOOL _hudStatusIsError;
    NSUInteger _hudStatusSeq;
    NSUInteger _hudDimSeq;
    BOOL _hasSavedPillPos;
    double _pillNormX;
    double _pillNormY;
    BOOL _pillHidden;
    BOOL _isDraggingPill;
    BOOL _panelVisible;
    void (^_storedGCAuthHandler)(UIViewController *, NSError *);

    // Addon extension registries
    NSMutableArray *_panelDelegates;
    NSMutableArray *_worldHandlers;
    NSMutableArray *_telemetryProviders;
    NSMutableArray *_networkTapHandlers;
    NSMutableArray *_devCommandHandlers;
    NSMutableArray *_pendingOverlaySubviews;
    NSMutableArray *_dynamicPluginEntries;
    SFPAddonEngineVarSetter _engVarSetter;
    SFPAddonEngineVarResetter _engVarResetter;
    SFPAddonEngineActionTrigger _engActionTrigger;
    SFPAddonEngineVarReader _engVarReader;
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
- (NSString *)userRole;
- (BOOL)isDevUser;
- (BOOL)isAdminUser;
- (NSArray *)loadedPluginsInfo;
- (BOOL)isPluginEnabled:(NSString *)pluginId;
- (void)setPluginId:(NSString *)pluginId enabled:(BOOL)enabled;
- (void)resetPluginCrashStrike:(NSString *)pluginId;
- (void)loadExternalPlugins;
- (NSInteger)playtimePoints;
- (NSInteger)playtimeSeconds;
- (NSInteger)pointsPerMinute;
- (NSArray *)cachedFriendIDs;
- (NSArray *)cachedFriendPlayersForIDs:(NSArray *)ids;
- (NSURL *)lastReceiptFileURL;
- (SFPHUDOverlayView *)hudOverlayView;

- (void)saveAccountDict:(NSDictionary *)acct pointsPerMin:(NSInteger)ppm;
- (void)logout;

- (void)requestPath:(NSString *)path
             method:(NSString *)method
               body:(NSDictionary *)body
         completion:(SFPAddonJSONCallback)completion;

- (void)refreshProfileWithCompletion:(void (^)(BOOL ok))completion;
- (void)fetchFriendsWithCompletion:(void (^)(NSArray *friendIDs, NSError *err))completion;
- (void)sendHeartbeat;
- (void)fetchWorldSync;
- (void)handleWorldPayloadFromJSON:(NSDictionary *)json;
- (void)redeemRewardKey:(NSString *)key completion:(void (^)(BOOL ok, NSString *msg))completion;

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
- (void)syncHUDOverlayLayout;
- (void)updateHUDPill;
- (void)setHUDStatus:(NSString *)text duration:(NSTimeInterval)duration isError:(BOOL)isError;
- (void)showSnackbarTitle:(NSString *)title message:(NSString *)message isError:(BOOL)isError;
- (void)hideHUDPill;
- (void)savePillNormalizedPosition;
- (void)resetHUDPillPosition;
- (void)uploadPendingCrashReports;
- (NSString *)devDeviceIdentifier;

// Diagnostics (crash + performance reports): off until the player agrees
- (BOOL)diagnosticsEnabled;
- (BOOL)diagnosticsConsentAsked;
- (void)setDiagnosticsEnabled:(BOOL)enabled;
- (void)applyDiagnosticsState;
- (void)askDiagnosticsConsentIfNeeded;
- (void)uploadPerfLogWithTrigger:(NSString *)trigger;

// Addon host support
- (void)registerAddonPanelDelegate:(id<SFPAddonPanelDelegate>)delegate;
- (NSArray *)panelDelegatesSnapshot;
- (void)registerWorldPayloadHandler:(SFPAddonWorldPayloadHandler)handler;
- (void)registerHeartbeatTelemetryProvider:(SFPAddonTelemetryProvider)provider;
- (void)registerNetworkTapHandler:(SFPAddonNetworkTapHandler)handler;
- (void)registerDevCommandHandler:(SFPAddonCommandHandler)handler;
- (void)attachHUDOverlaySubview:(UIView *)view;
- (void)registerEngineBridgeWithSetter:(SFPAddonEngineVarSetter)setter
                              resetter:(SFPAddonEngineVarResetter)resetter
                               trigger:(SFPAddonEngineActionTrigger)trigger
                                reader:(SFPAddonEngineVarReader)reader;
- (BOOL)isEngineBridgeReady;
- (BOOL)setEngineVar:(NSString *)name value:(double)value;
- (BOOL)resetEngineVar:(NSString *)name;
- (BOOL)triggerEngineAction:(NSString *)name;
- (BOOL)readEngineVar:(NSString *)name value:(double *)outVal min:(double *)outMin max:(double *)outMax;
@end

// ============================================================================
// Native Login View Controller (Material 3 · iOS 8+)
// ============================================================================
@interface SFPLoginViewController : UIViewController <UITextFieldDelegate> {
    UIVisualEffectView *_blurView;
    UIScrollView *_scrollView;
    UIView *_shadowHost;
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
        self.modalPresentationStyle = UIModalPresentationOverFullScreen;
        self.modalTransitionStyle = UIModalTransitionStyleCrossDissolve;
    }
    return self;
}
- (void)releaseViews {
    [[NSNotificationCenter defaultCenter] removeObserver:self];
    _serverField.delegate = nil;
    _userField.delegate = nil;
    _passField.delegate = nil;
    [_blurView release]; _blurView = nil;
    [_scrollView release]; _scrollView = nil;
    [_shadowHost release]; _shadowHost = nil;
    [_cardView release]; _cardView = nil;
    [_serverField release]; _serverField = nil;
    [_userField release]; _userField = nil;
    [_passField release]; _passField = nil;
    [_statusLabel release]; _statusLabel = nil;
    [_loginBtn release]; _loginBtn = nil;
    [_regBtn release]; _regBtn = nil;
}
- (void)dealloc {
    [self releaseViews];
    [_completion release];
    [super dealloc];
}
- (BOOL)shouldAutorotate { return YES; }
- (UIInterfaceOrientationMask)supportedInterfaceOrientations { return UIInterfaceOrientationMaskLandscape; }
- (UIInterfaceOrientation)preferredInterfaceOrientationForPresentation {
    UIInterfaceOrientation cur = [[UIApplication sharedApplication] statusBarOrientation];
    return UIInterfaceOrientationIsLandscape(cur) ? cur : UIInterfaceOrientationLandscapeRight;
}

- (UITextField *)makeField:(NSString *)placeholder frame:(CGRect)f secure:(BOOL)sec text:(NSString *)val {
    UITextField *tf = [[UITextField alloc] initWithFrame:f];
    tf.text = val;
    tf.secureTextEntry = sec;
    tf.autocapitalizationType = UITextAutocapitalizationTypeNone;
    tf.autocorrectionType = UITextAutocorrectionTypeNo;
    SFPMaterialStyleTextField(tf, placeholder, NO);
    tf.delegate = self;
    tf.autoresizingMask = UIViewAutoresizingFlexibleWidth;
    return [tf autorelease];
}

- (void)textFieldDidBeginEditing:(UITextField *)textField {
    SFPMaterialStyleTextField(textField, nil, YES);
}

- (void)textFieldDidEndEditing:(UITextField *)textField {
    SFPMaterialStyleTextField(textField, nil, NO);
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
    self.view.backgroundColor = [UIColor clearColor];
    [[NSNotificationCenter defaultCenter] addObserver:self
                                             selector:@selector(onKeyboardWillShow:)
                                                 name:UIKeyboardWillShowNotification
                                               object:nil];
    [[NSNotificationCenter defaultCenter] addObserver:self
                                             selector:@selector(onKeyboardWillHide:)
                                                 name:UIKeyboardWillHideNotification
                                               object:nil];

    _blurView = [SFPMaterialAddFrostedBackdrop(self.view, self, @selector(onCancel)) retain];

    _scrollView = [[UIScrollView alloc] initWithFrame:self.view.bounds];
    _scrollView.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    _scrollView.backgroundColor = [UIColor clearColor];
    _scrollView.showsVerticalScrollIndicator = NO;
    [self.view addSubview:_scrollView];

    CGFloat bw = self.view.bounds.size.width;
    CGFloat bh = self.view.bounds.size.height;
    CGFloat w = MIN(MAX(300.0f, bw - 36.0f), 432.0f);
    CGFloat cardH = 384.0f;
    CGFloat x = MAX(12.0f, (bw - w) * 0.5f);
    CGFloat y = MAX(12.0f, (bh - cardH) * 0.5f);

    _shadowHost = [[UIView alloc] initWithFrame:CGRectMake(x, y, w, cardH)];
    _shadowHost.backgroundColor = [UIColor clearColor];
    SFPMaterialApplyShadow(_shadowHost, 20.0f, 0.52f, SFP_M3_RADIUS_SHEET);
    [_scrollView addSubview:_shadowHost];

    _cardView = [SFPMaterialMakeCard(CGRectMake(0.0f, 0.0f, w, cardH), SFP_M3_SURFACE_HEX, SFP_M3_RADIUS_SHEET, 0.14f) retain];
    [_shadowHost addSubview:_cardView];
    UIView *card = _cardView;

    SFPMaterialAddHeaderWash(card, w, 82.0f);

    UILabel *emblem = [[UILabel alloc] initWithFrame:CGRectMake(20.0f, 20.0f, 42.0f, 42.0f)];
    emblem.backgroundColor = SFPColorFromHex(SFP_M3_PRIMARY_HEX, 1.0f);
    emblem.textColor = SFPColorFromHex(SFP_M3_ON_PRIMARY_HEX, 1.0f);
    emblem.font = [UIFont boldSystemFontOfSize:13.5f];
    emblem.textAlignment = NSTextAlignmentCenter;
    emblem.text = @"SFP";
    emblem.layer.cornerRadius = 13.0f;
    emblem.clipsToBounds = YES;
    [card addSubview:emblem];
    [emblem release];

    UILabel *title = [[UILabel alloc] initWithFrame:CGRectMake(74.0f, 18.0f, w - 94.0f, 24.0f)];
    title.backgroundColor = [UIColor clearColor];
    title.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_HEX, 1.0f);
    title.font = [UIFont boldSystemFontOfSize:18.5f];
    title.text = @"Sims FreePlay";
    [card addSubview:title];
    [title release];

    UILabel *sub = [[UILabel alloc] initWithFrame:CGRectMake(74.0f, 42.0f, w - 94.0f, 18.0f)];
    sub.backgroundColor = [UIColor clearColor];
    sub.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_VAR_HEX, 1.0f);
    sub.font = [UIFont systemFontOfSize:12.0f];
    sub.text = @"Private Edition · Cloud, Store & Neighbors";
    [card addSubview:sub];
    [sub release];

    CGFloat pad = 20.0f;
    CGFloat fw = w - pad * 2.0f;
    _userField = [[self makeField:@"Username (2-32 chars)"
                            frame:CGRectMake(pad, 96.0f, fw, 42.0f)
                           secure:NO
                             text:[[SFPPrivateManager shared] username] ?: @""] retain];
    [card addSubview:_userField];

    _passField = [[self makeField:@"Password (4+ chars)"
                            frame:CGRectMake(pad, 146.0f, fw, 42.0f)
                           secure:YES
                             text:@""] retain];
    [card addSubview:_passField];

    _serverField = [[self makeField:@"Server URL (empty = http://fp.idobyte.com)"
                              frame:CGRectMake(pad, 196.0f, fw, 38.0f)
                             secure:NO
                               text:[[SFPPrivateManager shared] serverURL]] retain];
    _serverField.font = [UIFont systemFontOfSize:12.0f];
    [card addSubview:_serverField];

    _statusLabel = [[UILabel alloc] initWithFrame:CGRectMake(pad, 240.0f, fw, 32.0f)];
    _statusLabel.backgroundColor = [UIColor clearColor];
    _statusLabel.textColor = SFPColorFromHex(SFP_M3_ON_TERTIARY_TONAL_HEX, 1.0f);
    _statusLabel.font = [UIFont systemFontOfSize:12.0f];
    _statusLabel.numberOfLines = 2;
    _statusLabel.textAlignment = NSTextAlignmentCenter;
    _statusLabel.text = @"Sign in or create a free private server account.";
    [card addSubview:_statusLabel];

    CGFloat halfW = (fw - 10.0f) * 0.5f;
    _loginBtn = [SFPMaterialMakeButton(@"Sign In",
                                       CGRectMake(pad, 278.0f, halfW, 44.0f),
                                       SFPMaterialRolePrimarySolid,
                                       22.0f,
                                       self,
                                       @selector(onLogin),
                                       0) retain];
    [card addSubview:_loginBtn];

    _regBtn = [SFPMaterialMakeButton(@"Create Account",
                                     CGRectMake(pad + halfW + 10.0f, 278.0f, halfW, 44.0f),
                                     SFPMaterialRoleSecondaryTonal,
                                     22.0f,
                                     self,
                                     @selector(onRegister),
                                     0) retain];
    [card addSubview:_regBtn];

    UIButton *cancelBtn = SFPMaterialMakeButton(@"Continue Offline / Cancel",
                                                CGRectMake(pad, 328.0f, fw, 30.0f),
                                                SFPMaterialRoleTextGhost,
                                                15.0f,
                                                self,
                                                @selector(onCancel),
                                                0);
    cancelBtn.titleLabel.font = [UIFont systemFontOfSize:12.5f];
    [card addSubview:cancelBtn];

    UILabel *foot = [[UILabel alloc] initWithFrame:CGRectMake(pad, 360.0f, fw, 16.0f)];
    foot.backgroundColor = [UIColor clearColor];
    foot.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_MUTED_HEX, 1.0f);
    foot.font = [UIFont systemFontOfSize:10.5f];
    foot.textAlignment = NSTextAlignmentCenter;
    foot.text = [NSString stringWithFormat:@"SFPPrivateCore v%s · Material 3 Dark · iOS 8+", SFP_TWEAK_VERSION];
    [card addSubview:foot];
    [foot release];

    _scrollView.contentSize = CGSizeMake(bw, MAX(bh, cardH + 24.0f));
}

- (void)viewDidLayoutSubviews {
    [super viewDidLayoutSubviews];
    if (_blurView) _blurView.frame = self.view.bounds;
    if (_scrollView && _shadowHost) {
        CGFloat bw = self.view.bounds.size.width;
        CGFloat bh = self.view.bounds.size.height;
        _scrollView.frame = self.view.bounds;
        CGRect f = _shadowHost.frame;
        f.origin.x = MAX(12.0f, (bw - f.size.width) * 0.5f);
        f.origin.y = MAX(12.0f, (bh - f.size.height) * 0.5f);
        _shadowHost.frame = f;
        _scrollView.contentSize = CGSizeMake(bw, f.origin.y + f.size.height + 18.0f);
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

    // An empty field means the default (public) server
    NSString *srv = [_serverField.text stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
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

// hashed=YES sends only the login hash. hashed=NO (the password itself) is used once,
// when the server says the account still has a pre-2.6.4 password record to upgrade.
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
// Server Mod Catalog Browser (v2.4.0 · Material 3 · iOS 8+)
// ============================================================================
@interface SFPModCatalogViewController : UIViewController {
@private
    UIVisualEffectView *_blurView;
    UIView *_shadowHost;
    UIView *_cardView;
    UIScrollView *_scrollView;
    UILabel *_statusLabel;
    NSMutableArray *_downloadURLs;
}
@end

@implementation SFPModCatalogViewController
- (void)dealloc {
    [_blurView release]; _blurView = nil;
    [_shadowHost release]; _shadowHost = nil;
    [_cardView release]; _cardView = nil;
    [_scrollView release]; _scrollView = nil;
    [_statusLabel release]; _statusLabel = nil;
    [_downloadURLs release]; _downloadURLs = nil;
    [super dealloc];
}
- (BOOL)shouldAutorotate { return YES; }
- (UIInterfaceOrientationMask)supportedInterfaceOrientations { return UIInterfaceOrientationMaskLandscape; }
- (void)viewDidLoad {
    [super viewDidLoad];
    _downloadURLs = [[NSMutableArray alloc] init];
    self.view.backgroundColor = [UIColor clearColor];
    _blurView = [SFPMaterialAddFrostedBackdrop(self.view, self, @selector(onDone)) retain];

    CGFloat bw = self.view.bounds.size.width;
    CGFloat bh = self.view.bounds.size.height;
    CGFloat w = MIN(MAX(300.0f, bw - 32.0f), 620.0f);
    CGFloat h = MIN(MAX(280.0f, bh - 26.0f), 492.0f);
    CGFloat x = MAX(10.0f, (bw - w) * 0.5f);
    CGFloat y = MAX(10.0f, (bh - h) * 0.5f);

    _shadowHost = [[UIView alloc] initWithFrame:CGRectMake(x, y, w, h)];
    _shadowHost.backgroundColor = [UIColor clearColor];
    SFPMaterialApplyShadow(_shadowHost, 22.0f, 0.55f, SFP_M3_RADIUS_SHEET);
    [self.view addSubview:_shadowHost];

    _cardView = [SFPMaterialMakeCard(CGRectMake(0.0f, 0.0f, w, h), SFP_M3_SURFACE_HEX, SFP_M3_RADIUS_SHEET, 0.14f) retain];
    [_shadowHost addSubview:_cardView];
    UIView *card = _cardView;
    SFPMaterialAddHeaderWash(card, w, 60.0f);

    UILabel *hdr = [[[UILabel alloc] initWithFrame:CGRectMake(18.0f, 16.0f, w - 76.0f, 26.0f)] autorelease];
    hdr.backgroundColor = [UIColor clearColor];
    hdr.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_HEX, 1.0f);
    hdr.font = [UIFont boldSystemFontOfSize:17.0f];
    hdr.adjustsFontSizeToFitWidth = YES;
    hdr.text = @"Server Mod & Plugin Catalog";
    [card addSubview:hdr];

    [card addSubview:SFPMaterialMakeButton(@"\u2715",
                                           CGRectMake(w - 50.0f, 13.0f, 34.0f, 34.0f),
                                           SFPMaterialRoleNeutralTonal,
                                           17.0f,
                                           self,
                                           @selector(onDone),
                                           0)];

    _scrollView = [[UIScrollView alloc] initWithFrame:CGRectMake(0.0f, 64.0f, w, h - 68.0f)];
    _scrollView.backgroundColor = [UIColor clearColor];
    [card addSubview:_scrollView];

    _statusLabel = [[UILabel alloc] initWithFrame:CGRectMake(16.0f, 14.0f, w - 32.0f, 28.0f)];
    _statusLabel.backgroundColor = [UIColor clearColor];
    _statusLabel.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_VAR_HEX, 1.0f);
    _statusLabel.font = [UIFont systemFontOfSize:12.5f];
    _statusLabel.textAlignment = NSTextAlignmentCenter;
    _statusLabel.text = @"Fetching plugin catalog from Private Server...";
    [_scrollView addSubview:_statusLabel];

    [self loadCatalog];
}
- (void)loadCatalog {
    SFPPrivateManager *pm = [SFPPrivateManager shared];
    NSString *tok = [pm authToken] ?: @"";
    NSString *path = tok.length
        ? [NSString stringWithFormat:@"/private/plugins?platform=ios&token=%@", tok]
        : @"/private/plugins?platform=ios";
    [pm requestPath:path method:@"GET" body:nil completion:^(NSDictionary *json, NSError *err) {
        if (err || !SFPJsonBool(json, @"ok")) {
            _statusLabel.text = @"Could not reach /private/plugins. Check server connection.";
            return;
        }
        NSArray *plugins = [json objectForKey:@"plugins"];
        if (![plugins isKindOfClass:[NSArray class]] || [plugins count] == 0) {
            _statusLabel.text = @"No iOS plugins published on server yet.";
            return;
        }
        [_statusLabel removeFromSuperview];
        [_downloadURLs removeAllObjects];

        NSMutableSet *installedIds = [NSMutableSet set];
        for (NSDictionary *loc in [pm loadedPluginsInfo]) {
            NSString *lid = [loc objectForKey:@"plugin_id"];
            if (lid.length > 0) [installedIds addObject:lid];
        }

        CGFloat w = _scrollView.bounds.size.width;
        CGFloat pad = 16.0f;
        CGFloat innerW = w - pad * 2.0f;
        CGFloat cy = 6.0f;
        for (NSDictionary *p in plugins) {
            if (![p isKindOfClass:[NSDictionary class]]) continue;
            NSString *pid = SFPJsonStr(p, @"plugin_id", @"");
            NSString *name = SFPJsonStr(p, @"name", pid);
            NSString *ver = SFPJsonStr(p, @"version", @SFP_TWEAK_VERSION);
            NSString *reqRole = SFPJsonStr(p, @"required_role", @"player");
            NSString *desc = SFPJsonStr(p, @"description", @"");
            NSString *dlPath = SFPJsonStr(p, @"download_url", @"");
            BOOL allowed = SFPJsonBool(p, @"allowed");
            BOOL installed = [installedIds containsObject:pid];
            NSInteger sizeKB = SFPJsonInt(p, @"size_bytes", 0) / 1024;

            UIView *rowCard = SFPMaterialMakeCard(CGRectMake(pad, cy, innerW, 80.0f), SFP_M3_CONTAINER_HEX, SFP_M3_RADIUS_CARD, 0.08f);
            UILabel *tLbl = [[UILabel alloc] initWithFrame:CGRectMake(12.0f, 8.0f, innerW - 122.0f, 19.0f)];
            tLbl.backgroundColor = [UIColor clearColor];
            tLbl.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_HEX, 1.0f);
            tLbl.font = [UIFont boldSystemFontOfSize:13.0f];
            tLbl.adjustsFontSizeToFitWidth = YES;
            tLbl.text = [NSString stringWithFormat:@"%@ · v%@ (%ld KB)", name, ver, (long)MAX(1, sizeKB)];
            [rowCard addSubview:tLbl];
            [tLbl release];

            UILabel *dLbl = [[UILabel alloc] initWithFrame:CGRectMake(12.0f, 29.0f, innerW - 122.0f, 44.0f)];
            dLbl.backgroundColor = [UIColor clearColor];
            dLbl.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_VAR_HEX, 1.0f);
            dLbl.font = [UIFont systemFontOfSize:11.0f];
            dLbl.numberOfLines = 3;
            dLbl.text = [NSString stringWithFormat:@"Role: %@+ · %@", reqRole, desc];
            [rowCard addSubview:dLbl];
            [dLbl release];

            NSInteger idx = (NSInteger)[_downloadURLs count];
            NSString *fullUrl = (dlPath.length > 0) ? [NSString stringWithFormat:@"%@%@", [pm serverURL], dlPath] : @"";
            [_downloadURLs addObject:fullUrl];

            NSString *btnTitle = installed ? @"Installed" : (allowed ? @"Get .deb" : [NSString stringWithFormat:@"%@+", [reqRole uppercaseString]]);
            SFPMaterialRole btnRole = installed ? SFPMaterialRoleSecondaryTonal : (allowed ? SFPMaterialRolePrimaryTonal : SFPMaterialRoleNeutralTonal);
            [rowCard addSubview:SFPMaterialMakeButton(btnTitle,
                                                      CGRectMake(innerW - 100.0f, 22.0f, 88.0f, 36.0f),
                                                      btnRole,
                                                      18.0f,
                                                      self,
                                                      @selector(onDownloadPlugin:),
                                                      idx)];
            [_scrollView addSubview:rowCard];
            cy += 88.0f;
        }
        _scrollView.contentSize = CGSizeMake(w, cy + 8.0f);
    }];
}
- (void)onDownloadPlugin:(UIButton *)sender {
    NSInteger idx = sender.tag;
    if (idx < 0 || idx >= (NSInteger)[_downloadURLs count]) return;
    NSString *urlStr = [_downloadURLs objectAtIndex:(NSUInteger)idx];
    if (urlStr.length == 0) return;
    NSURL *u = [NSURL URLWithString:urlStr];
    if (u) {
        [[UIApplication sharedApplication] openURL:u];
    }
}
- (void)onDone {
    [self dismissViewControllerAnimated:YES completion:nil];
}
@end

// ============================================================================
// Native In-Game Control Panel (Material 3 · Core + Dynamic Addon Sections)
// ============================================================================
@interface SFPControlPanelViewController : UIViewController {
    UIVisualEffectView *_blurView;
    UIView *_shadowHost;
    UIView *_cardView;
    UIScrollView *_scrollView;
    UIView *_tabTrack;
    NSMutableArray *_tabButtons;
    UIView *_rewardsTabView;
    UIView *_accountTabView;
    UISwitch *_diagSwitch;
    CGFloat _rewardsContentH;
    CGFloat _accountContentH;
    NSInteger _activeTab;

    UILabel *_avatarLabel;
    UILabel *_infoLabel;
    UILabel *_balanceValueLabel;
    UILabel *_rateValueLabel;
    UILabel *_serverValueLabel;
    UILabel *_rewardStatusLabel;
    UILabel *_verFootLabel;
    NSMutableArray *_pluginButtonIds;
    BOOL _redeeming;
}
@end

@implementation SFPControlPanelViewController
- (void)releaseViews {
    [[NSNotificationCenter defaultCenter] removeObserver:self];
    [_pluginButtonIds release]; _pluginButtonIds = nil;
    [_blurView release]; _blurView = nil;
    [_shadowHost release]; _shadowHost = nil;
    [_cardView release]; _cardView = nil;
    [_scrollView release]; _scrollView = nil;
    [_tabTrack release]; _tabTrack = nil;
    [_tabButtons release]; _tabButtons = nil;
    [_rewardsTabView release]; _rewardsTabView = nil;
    [_accountTabView release]; _accountTabView = nil;
    [_diagSwitch release]; _diagSwitch = nil;
    [_avatarLabel release]; _avatarLabel = nil;
    [_infoLabel release]; _infoLabel = nil;
    [_balanceValueLabel release]; _balanceValueLabel = nil;
    [_rateValueLabel release]; _rateValueLabel = nil;
    [_serverValueLabel release]; _serverValueLabel = nil;
    [_rewardStatusLabel release]; _rewardStatusLabel = nil;
    [_verFootLabel release]; _verFootLabel = nil;
}
- (void)dealloc {
    [self releaseViews];
    [super dealloc];
}
- (BOOL)shouldAutorotate { return YES; }
- (UIInterfaceOrientationMask)supportedInterfaceOrientations { return UIInterfaceOrientationMaskLandscape; }
- (UIInterfaceOrientation)preferredInterfaceOrientationForPresentation {
    UIInterfaceOrientation cur = [[UIApplication sharedApplication] statusBarOrientation];
    return UIInterfaceOrientationIsLandscape(cur) ? cur : UIInterfaceOrientationLandscapeRight;
}

- (UIButton *)packCardBtn:(NSString *)title sub:(NSString *)sub frame:(CGRect)f role:(SFPMaterialRole)role action:(SEL)sel {
    UIButton *b = SFPMaterialMakeButton(@"", f, role, SFP_M3_RADIUS_TILE, self, sel, 0);
    UILabel *t = [[UILabel alloc] initWithFrame:CGRectMake(6.0f, 9.0f, f.size.width - 12.0f, 20.0f)];
    t.backgroundColor = [UIColor clearColor];
    t.textColor = [b titleColorForState:UIControlStateNormal];
    t.font = [UIFont boldSystemFontOfSize:13.5f];
    t.adjustsFontSizeToFitWidth = YES;
    t.minimumScaleFactor = 0.72f;
    t.textAlignment = NSTextAlignmentCenter;
    t.userInteractionEnabled = NO;
    t.text = title;
    [b addSubview:t];
    [t release];

    UILabel *s = [[UILabel alloc] initWithFrame:CGRectMake(6.0f, 30.0f, f.size.width - 12.0f, 15.0f)];
    s.backgroundColor = [UIColor clearColor];
    s.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_VAR_HEX, 1.0f);
    s.font = [UIFont systemFontOfSize:10.5f];
    s.adjustsFontSizeToFitWidth = YES;
    s.textAlignment = NSTextAlignmentCenter;
    s.userInteractionEnabled = NO;
    s.text = sub;
    [b addSubview:s];
    [s release];
    return b;
}

- (void)onSelectTab:(UIButton *)sender {
    [self selectTab:sender.tag];
}

- (void)selectTab:(NSInteger)tabIdx {
    if (tabIdx < 0 || tabIdx > 1) tabIdx = 0;
    _activeTab = tabIdx;
    for (NSUInteger i = 0; i < [_tabButtons count]; i++) {
        UIButton *tb = [_tabButtons objectAtIndex:i];
        BOOL sel = ((NSInteger)i == tabIdx);
        tb.backgroundColor = sel ? SFPColorFromHex(SFP_M3_CONTAINER_HIGHEST_HEX, 1.0f) : [UIColor clearColor];
        [tb setTitleColor:(sel ? SFPColorFromHex(SFP_M3_ON_PRIMARY_TONAL_HEX, 1.0f)
                               : SFPColorFromHex(SFP_M3_ON_SURFACE_VAR_HEX, 1.0f))
                  forState:UIControlStateNormal];
    }
    _rewardsTabView.hidden = (tabIdx != 0);
    _accountTabView.hidden = (tabIdx != 1);

    CGFloat h = (tabIdx == 0) ? _rewardsContentH : _accountContentH;
    _scrollView.contentSize = CGSizeMake(_scrollView.bounds.size.width, MAX(_scrollView.bounds.size.height, h));
    [_scrollView setContentOffset:CGPointZero animated:NO];
}

- (void)updateInfoText {
    SFPPrivateManager *m = [SFPPrivateManager shared];
    if ([m isLoggedIn]) {
        NSString *dn = [m displayName] ?: @"Player";
        NSString *initial = (dn.length > 0) ? [[dn substringToIndex:1] uppercaseString] : @"P";
        _avatarLabel.text = initial;
        _avatarLabel.backgroundColor = SFPColorFromHex(SFP_M3_PRIMARY_HEX, 1.0f);
        _avatarLabel.textColor = SFPColorFromHex(SFP_M3_ON_PRIMARY_HEX, 1.0f);
        NSString *roleUp = [[m userRole] uppercaseString];
        _infoLabel.text = [NSString stringWithFormat:@"%@\n@%@ · %@ · %@", dn, [m username] ?: @"-", roleUp, [m gcPlayerID] ?: @"-"];

        NSInteger mins = [m playtimeSeconds] / 60;
        NSInteger hrs = mins / 60;
        NSInteger rem = mins % 60;
        NSString *tStr = hrs > 0
            ? [NSString stringWithFormat:@"%ldh %ldm", (long)hrs, (long)rem]
            : [NSString stringWithFormat:@"%ldm", (long)mins];
        _balanceValueLabel.text = [NSString stringWithFormat:@"%ld PT", (long)[m playtimePoints]];
        _rateValueLabel.text = [NSString stringWithFormat:@"%@ · +%ld/m", tStr, (long)[m pointsPerMinute]];
    } else {
        _avatarLabel.text = @"?";
        _avatarLabel.backgroundColor = SFPColorFromHex(SFP_M3_CONTAINER_HIGHEST_HEX, 1.0f);
        _avatarLabel.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_HEX, 1.0f);
        _infoLabel.text = @"Guest Session\nOpen Account tab to sign in & sync";
        _balanceValueLabel.text = @"-- PT";
        _rateValueLabel.text = @"Sign in required";
    }
    _serverValueLabel.text = [NSString stringWithFormat:@"Endpoint: %@", [m serverURL]];
    _diagSwitch.on = [m diagnosticsEnabled];
    [self refreshAddonFooterAndDelegates];
}

- (void)refreshAddonFooterAndDelegates {
    NSArray *delegates = [[SFPPrivateManager shared] panelDelegatesSnapshot];
    NSMutableArray *addonTags = [NSMutableArray array];
    for (id<SFPAddonPanelDelegate> del in delegates) {
        if ([del respondsToSelector:@selector(refreshAddonUI)]) {
            [del refreshAddonUI];
        }
        if ([del respondsToSelector:@selector(addonStatusLine)]) {
            NSString *st = [del addonStatusLine];
            if (st.length > 0) [addonTags addObject:st];
        } else if ([del respondsToSelector:@selector(addonDisplayName)]) {
            NSString *dn = [del addonDisplayName];
            if (dn.length > 0) [addonTags addObject:dn];
        }
    }
    NSString *addonSummary = ([addonTags count] > 0)
        ? [addonTags componentsJoinedByString:@" · "]
        : @"Core-Only";
    if (_verFootLabel) {
        _verFootLabel.text = [NSString stringWithFormat:@"Core v%s · iOS %@ · DLC: %@ · %@",
                              SFP_TWEAK_VERSION,
                              [[UIDevice currentDevice] systemVersion] ?: @"",
                              (SFPHasDownloadedDataPushDLC() ? @"Ready" : @"Pending"),
                              addonSummary];
    }
}

- (void)viewDidLoad {
    [super viewDidLoad];
    [self releaseViews];
    self.view.backgroundColor = [UIColor clearColor];

    _blurView = [SFPMaterialAddFrostedBackdrop(self.view, self, @selector(onClose)) retain];

    CGFloat bw = self.view.bounds.size.width;
    CGFloat bh = self.view.bounds.size.height;
    CGFloat w = MIN(MAX(300.0f, bw - 32.0f), 640.0f);
    CGFloat h = MIN(MAX(280.0f, bh - 26.0f), 506.0f);
    CGFloat x = MAX(12.0f, (bw - w) * 0.5f);
    CGFloat y = MAX(10.0f, (bh - h) * 0.5f);

    _shadowHost = [[UIView alloc] initWithFrame:CGRectMake(x, y, w, h)];
    _shadowHost.backgroundColor = [UIColor clearColor];
    SFPMaterialApplyShadow(_shadowHost, 22.0f, 0.55f, SFP_M3_RADIUS_SHEET);
    [self.view addSubview:_shadowHost];

    _cardView = [SFPMaterialMakeCard(CGRectMake(0.0f, 0.0f, w, h), SFP_M3_SURFACE_HEX, SFP_M3_RADIUS_SHEET, 0.14f) retain];
    [_shadowHost addSubview:_cardView];
    UIView *card = _cardView;

    SFPMaterialAddHeaderWash(card, w, 78.0f);

    // Hero Top Header
    _avatarLabel = [[UILabel alloc] initWithFrame:CGRectMake(18.0f, 17.0f, 44.0f, 44.0f)];
    _avatarLabel.layer.cornerRadius = 22.0f;
    _avatarLabel.clipsToBounds = YES;
    _avatarLabel.font = [UIFont boldSystemFontOfSize:18.0f];
    _avatarLabel.textAlignment = NSTextAlignmentCenter;
    [card addSubview:_avatarLabel];

    CGFloat closeSize = 34.0f;
    CGFloat closeX = w - 16.0f - closeSize;

    // Compact metric chips in header on wide layouts
    BOOL showHeaderChips = (w >= 460.0f);
    CGFloat infoRight = closeX - 10.0f;
    if (showHeaderChips) {
        CGFloat chipW = (w >= 560.0f) ? 108.0f : 92.0f;
        CGFloat rateX = closeX - 10.0f - chipW;
        CGFloat balX = rateX - 8.0f - chipW;
        infoRight = balX - 10.0f;

        UIView *balChip = SFPMaterialMakeCard(CGRectMake(balX, 16.0f, chipW, 46.0f), SFP_M3_PRIMARY_TONAL_HEX, 13.0f, 0.0f);
        balChip.layer.borderWidth = 1.0f;
        balChip.layer.borderColor = SFPColorFromHex(SFP_M3_PRIMARY_HEX, 0.25f).CGColor;
        UILabel *balK = SFPMaterialMakeEyebrow(@"BALANCE", CGRectMake(8.0f, 6.0f, chipW - 16.0f, 12.0f), SFP_M3_ON_PRIMARY_TONAL_HEX);
        balK.font = [UIFont boldSystemFontOfSize:9.0f];
        [balChip addSubview:balK];
        _balanceValueLabel = [[UILabel alloc] initWithFrame:CGRectMake(8.0f, 19.0f, chipW - 16.0f, 20.0f)];
        _balanceValueLabel.backgroundColor = [UIColor clearColor];
        _balanceValueLabel.textColor = SFPColorFromHex(SFP_M3_ON_PRIMARY_TONAL_HEX, 1.0f);
        _balanceValueLabel.font = [UIFont boldSystemFontOfSize:14.0f];
        _balanceValueLabel.adjustsFontSizeToFitWidth = YES;
        [balChip addSubview:_balanceValueLabel];
        [card addSubview:balChip];

        UIView *rateChip = SFPMaterialMakeCard(CGRectMake(rateX, 16.0f, chipW, 46.0f), SFP_M3_SECONDARY_TONAL_HEX, 13.0f, 0.0f);
        rateChip.layer.borderWidth = 1.0f;
        rateChip.layer.borderColor = SFPColorFromHex(SFP_M3_ON_SECONDARY_TONAL_HEX, 0.22f).CGColor;
        UILabel *rateK = SFPMaterialMakeEyebrow(@"PLAYTIME", CGRectMake(8.0f, 6.0f, chipW - 16.0f, 12.0f), SFP_M3_ON_SECONDARY_TONAL_HEX);
        rateK.font = [UIFont boldSystemFontOfSize:9.0f];
        [rateChip addSubview:rateK];
        _rateValueLabel = [[UILabel alloc] initWithFrame:CGRectMake(8.0f, 19.0f, chipW - 16.0f, 20.0f)];
        _rateValueLabel.backgroundColor = [UIColor clearColor];
        _rateValueLabel.textColor = SFPColorFromHex(SFP_M3_ON_SECONDARY_TONAL_HEX, 1.0f);
        _rateValueLabel.font = [UIFont boldSystemFontOfSize:12.0f];
        _rateValueLabel.adjustsFontSizeToFitWidth = YES;
        [rateChip addSubview:_rateValueLabel];
        [card addSubview:rateChip];
    }

    _infoLabel = [[UILabel alloc] initWithFrame:CGRectMake(72.0f, 17.0f, MAX(120.0f, infoRight - 72.0f), 44.0f)];
    _infoLabel.backgroundColor = [UIColor clearColor];
    _infoLabel.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_HEX, 1.0f);
    _infoLabel.font = [UIFont boldSystemFontOfSize:13.0f];
    _infoLabel.numberOfLines = 2;
    _infoLabel.adjustsFontSizeToFitWidth = YES;
    [card addSubview:_infoLabel];

    UIButton *closeBtn = SFPMaterialMakeButton(@"X",
                                               CGRectMake(closeX, 22.0f, closeSize, closeSize),
                                               SFPMaterialRoleNeutralTonal,
                                               closeSize * 0.5f,
                                               self,
                                               @selector(onClose),
                                               0);
    [closeBtn setTitle:@"\u2715" forState:UIControlStateNormal];
    closeBtn.titleLabel.font = [UIFont boldSystemFontOfSize:14.0f];
    [card addSubview:closeBtn];

    // Material 3 Pill Segmented Tab Bar
    CGFloat pad = 16.0f;
    CGFloat innerW = w - pad * 2.0f;
    _tabTrack = [SFPMaterialMakeCard(CGRectMake(pad, 86.0f, innerW, 38.0f), SFP_M3_CONTAINER_HEX, 19.0f, 0.08f) retain];
    [card addSubview:_tabTrack];

    _tabButtons = [[NSMutableArray alloc] init];
    NSArray *tabTitles = [NSArray arrayWithObjects:@"Rewards", @"Account", nil];
    CGFloat tabSegW = (innerW - 8.0f) / (CGFloat)[tabTitles count];
    for (NSInteger t = 0; t < (NSInteger)[tabTitles count]; t++) {
        UIButton *tb = [UIButton buttonWithType:UIButtonTypeCustom];
        tb.frame = CGRectMake(4.0f + tabSegW * (CGFloat)t, 4.0f, tabSegW, 30.0f);
        tb.tag = t;
        tb.layer.cornerRadius = 15.0f;  // backgroundColor honours this without clipping
        tb.titleLabel.font = [UIFont boldSystemFontOfSize:12.5f];
        tb.titleLabel.adjustsFontSizeToFitWidth = YES;
        [tb setTitle:[tabTitles objectAtIndex:(NSUInteger)t] forState:UIControlStateNormal];
        [tb addTarget:self action:@selector(onSelectTab:) forControlEvents:UIControlEventTouchUpInside];
        [_tabTrack addSubview:tb];
        [_tabButtons addObject:tb];
    }

    // Body ScrollView between tabs and fixed footer
    CGFloat bodyY = 132.0f;
    CGFloat footH = 28.0f;
    CGFloat bodyH = MAX(110.0f, h - bodyY - footH);
    _scrollView = [[UIScrollView alloc] initWithFrame:CGRectMake(0.0f, bodyY, w, bodyH)];
    _scrollView.backgroundColor = [UIColor clearColor];
    _scrollView.showsVerticalScrollIndicator = YES;
    [card addSubview:_scrollView];

    // ------------------------------------------------------------------
    // TAB 0: REWARDS (Daily Login Hero + Clean 2-Row Playtime Pack Grid)
    // ------------------------------------------------------------------
    _rewardsTabView = [[UIView alloc] initWithFrame:CGRectMake(0.0f, 0.0f, w, 340.0f)];
    _rewardsTabView.backgroundColor = [UIColor clearColor];
    [_scrollView addSubview:_rewardsTabView];

    CGFloat ry = 4.0f;
    if (!showHeaderChips) {
        // Fallback compact balance chips on narrow screens
        CGFloat halfW = (innerW - 8.0f) * 0.5f;
        UIView *bChip = SFPMaterialMakeCard(CGRectMake(pad, ry, halfW, 44.0f), SFP_M3_PRIMARY_TONAL_HEX, 12.0f, 0.08f);
        _balanceValueLabel = [[UILabel alloc] initWithFrame:CGRectMake(10.0f, 8.0f, halfW - 20.0f, 28.0f)];
        _balanceValueLabel.backgroundColor = [UIColor clearColor];
        _balanceValueLabel.textColor = SFPColorFromHex(SFP_M3_ON_PRIMARY_TONAL_HEX, 1.0f);
        _balanceValueLabel.font = [UIFont boldSystemFontOfSize:15.0f];
        [bChip addSubview:_balanceValueLabel];
        [_rewardsTabView addSubview:bChip];

        UIView *rChip = SFPMaterialMakeCard(CGRectMake(pad + halfW + 8.0f, ry, halfW, 44.0f), SFP_M3_SECONDARY_TONAL_HEX, 12.0f, 0.08f);
        _rateValueLabel = [[UILabel alloc] initWithFrame:CGRectMake(10.0f, 8.0f, halfW - 20.0f, 28.0f)];
        _rateValueLabel.backgroundColor = [UIColor clearColor];
        _rateValueLabel.textColor = SFPColorFromHex(SFP_M3_ON_SECONDARY_TONAL_HEX, 1.0f);
        _rateValueLabel.font = [UIFont boldSystemFontOfSize:13.0f];
        [rChip addSubview:_rateValueLabel];
        [_rewardsTabView addSubview:rChip];
        ry += 52.0f;
    }

    UIView *dailyCard = SFPMaterialMakeCard(CGRectMake(pad, ry, innerW, 64.0f), SFP_M3_PRIMARY_TONAL_HEX, SFP_M3_RADIUS_CARD, 0.0f);
    dailyCard.layer.borderWidth = 1.0f;
    dailyCard.layer.borderColor = SFPColorFromHex(SFP_M3_PRIMARY_HEX, 0.30f).CGColor;
    CGFloat claimW = MIN(152.0f, innerW * 0.42f);
    UILabel *dTitle = [[UILabel alloc] initWithFrame:CGRectMake(14.0f, 11.0f, innerW - claimW - 28.0f, 20.0f)];
    dTitle.backgroundColor = [UIColor clearColor];
    dTitle.textColor = SFPColorFromHex(SFP_M3_ON_PRIMARY_TONAL_HEX, 1.0f);
    dTitle.font = [UIFont boldSystemFontOfSize:13.5f];
    dTitle.text = @"Daily Login Streak Bonus";
    [dailyCard addSubview:dTitle];
    [dTitle release];
    UILabel *dSub = [[UILabel alloc] initWithFrame:CGRectMake(14.0f, 32.0f, innerW - claimW - 28.0f, 18.0f)];
    dSub.backgroundColor = [UIColor clearColor];
    dSub.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_VAR_HEX, 1.0f);
    dSub.font = [UIFont systemFontOfSize:11.0f];
    dSub.adjustsFontSizeToFitWidth = YES;
    dSub.text = @"Up to +1,200 PT + Day 3–7 gifts";
    [dailyCard addSubview:dSub];
    [dSub release];
    [dailyCard addSubview:SFPMaterialMakeButton(@"Claim Daily Bonus",
                                                CGRectMake(innerW - claimW - 12.0f, 13.0f, claimW, 38.0f),
                                                SFPMaterialRolePrimarySolid,
                                                19.0f,
                                                self,
                                                @selector(onClaimDailyBonus),
                                                0)];
    [_rewardsTabView addSubview:dailyCard];
    ry += 74.0f;

    [_rewardsTabView addSubview:SFPMaterialMakeEyebrow(@"INSTANT GIFT PACKS · REDEEM PLAYTIME POINTS",
                                                     CGRectMake(pad + 2.0f, ry, innerW - 4.0f, 15.0f),
                                                     SFP_M3_ON_SURFACE_VAR_HEX)];
    ry += 20.0f;

    if (![[SFPPrivateManager shared] isDevUser]) {
        UIView *lockCard = SFPMaterialMakeCard(CGRectMake(pad, ry, innerW, 74.0f), SFP_M3_CONTAINER_HEX, SFP_M3_RADIUS_CARD, 0.08f);
        UILabel *lockLbl = [[UILabel alloc] initWithFrame:CGRectMake(14.0f, 10.0f, innerW - 28.0f, 54.0f)];
        lockLbl.backgroundColor = [UIColor clearColor];
        lockLbl.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_VAR_HEX, 1.0f);
        lockLbl.font = [UIFont systemFontOfSize:12.0f];
        lockLbl.textAlignment = NSTextAlignmentCenter;
        lockLbl.numberOfLines = 3;
        lockLbl.text = @"Dev / Admin Role Required\nInstant Gift Packs are restricted to Dev & Admin accounts.\nYour Playtime Points still work in the in-game Store & Daily Bonus.";
        [lockCard addSubview:lockLbl];
        [lockLbl release];
        [_rewardsTabView addSubview:lockCard];
        ry += 82.0f;
    } else if (w >= 460.0f) {
        CGFloat qW = (innerW - 24.0f) / 4.0f;
        [_rewardsTabView addSubview:[self packCardBtn:@"+250K \u00A7" sub:@"50 PT" frame:CGRectMake(pad, ry, qW, 54.0f) role:SFPMaterialRolePrimaryTonal action:@selector(onRedeemSimoleons)]];
        [_rewardsTabView addSubview:[self packCardBtn:@"+100 LP" sub:@"50 PT" frame:CGRectMake(pad + (qW + 8.0f), ry, qW, 54.0f) role:SFPMaterialRoleTertiaryTonal action:@selector(onRedeemLP)]];
        [_rewardsTabView addSubview:[self packCardBtn:@"+100 SP" sub:@"50 PT" frame:CGRectMake(pad + (qW + 8.0f) * 2.0f, ry, qW, 54.0f) role:SFPMaterialRoleVioletTonal action:@selector(onRedeemSP)]];
        [_rewardsTabView addSubview:[self packCardBtn:@"Mega Pack" sub:@"150 PT" frame:CGRectMake(pad + (qW + 8.0f) * 3.0f, ry, qW, 54.0f) role:SFPMaterialRoleSecondaryTonal action:@selector(onRedeemMega)]];
        ry += 62.0f;

        CGFloat tW = (innerW - 16.0f) / 3.0f;
        [_rewardsTabView addSubview:[self packCardBtn:@"+1M \u00A7" sub:@"120 PT" frame:CGRectMake(pad, ry, tW, 54.0f) role:SFPMaterialRolePrimaryTonal action:@selector(onRedeemSimoleons1M)]];
        [_rewardsTabView addSubview:[self packCardBtn:@"+500 LP" sub:@"150 PT" frame:CGRectMake(pad + (tW + 8.0f), ry, tW, 54.0f) role:SFPMaterialRoleTertiaryTonal action:@selector(onRedeemLP500)]];
        [_rewardsTabView addSubview:[self packCardBtn:@"Builder Vault" sub:@"250 PT" frame:CGRectMake(pad + (tW + 8.0f) * 2.0f, ry, tW, 54.0f) role:SFPMaterialRoleSecondaryTonal action:@selector(onRedeemVault)]];
        ry += 64.0f;
    } else {
        CGFloat cW = (innerW - 8.0f) * 0.5f;
        [_rewardsTabView addSubview:[self packCardBtn:@"+250K \u00A7" sub:@"50 PT" frame:CGRectMake(pad, ry, cW, 50.0f) role:SFPMaterialRolePrimaryTonal action:@selector(onRedeemSimoleons)]];
        [_rewardsTabView addSubview:[self packCardBtn:@"+100 LP" sub:@"50 PT" frame:CGRectMake(pad + cW + 8.0f, ry, cW, 50.0f) role:SFPMaterialRoleTertiaryTonal action:@selector(onRedeemLP)]];
        ry += 56.0f;
        [_rewardsTabView addSubview:[self packCardBtn:@"+100 SP" sub:@"50 PT" frame:CGRectMake(pad, ry, cW, 50.0f) role:SFPMaterialRoleVioletTonal action:@selector(onRedeemSP)]];
        [_rewardsTabView addSubview:[self packCardBtn:@"Mega Pack" sub:@"150 PT" frame:CGRectMake(pad + cW + 8.0f, ry, cW, 50.0f) role:SFPMaterialRoleSecondaryTonal action:@selector(onRedeemMega)]];
        ry += 56.0f;
        [_rewardsTabView addSubview:[self packCardBtn:@"+1M \u00A7" sub:@"120 PT" frame:CGRectMake(pad, ry, cW, 50.0f) role:SFPMaterialRolePrimaryTonal action:@selector(onRedeemSimoleons1M)]];
        [_rewardsTabView addSubview:[self packCardBtn:@"+500 LP" sub:@"150 PT" frame:CGRectMake(pad + cW + 8.0f, ry, cW, 50.0f) role:SFPMaterialRoleTertiaryTonal action:@selector(onRedeemLP500)]];
        ry += 56.0f;
        [_rewardsTabView addSubview:[self packCardBtn:@"Builder Vault" sub:@"250 PT" frame:CGRectMake(pad, ry, innerW, 50.0f) role:SFPMaterialRoleSecondaryTonal action:@selector(onRedeemVault)]];
        ry += 56.0f;
    }

    _rewardStatusLabel = [[UILabel alloc] initWithFrame:CGRectMake(pad, ry, innerW, 32.0f)];
    _rewardStatusLabel.backgroundColor = SFPColorFromHex(SFP_M3_CONTAINER_HEX, 1.0f);
    _rewardStatusLabel.layer.cornerRadius = 10.0f;
    _rewardStatusLabel.clipsToBounds = YES;
    _rewardStatusLabel.textColor = SFPColorFromHex(SFP_M3_ON_SECONDARY_TONAL_HEX, 1.0f);
    _rewardStatusLabel.font = [UIFont systemFontOfSize:11.0f];
    _rewardStatusLabel.numberOfLines = 2;
    _rewardStatusLabel.textAlignment = NSTextAlignmentCenter;
    _rewardStatusLabel.text = @"Drag the SFP capsule anywhere · tap any gift pack above";
    [_rewardsTabView addSubview:_rewardStatusLabel];
    ry += 40.0f;

    _rewardsContentH = ry;
    _rewardsTabView.frame = CGRectMake(0.0f, 0.0f, w, _rewardsContentH);

    // ------------------------------------------------------------------
    // TAB 1: ACCOUNT & SERVER
    // ------------------------------------------------------------------
    _accountTabView = [[UIView alloc] initWithFrame:CGRectMake(0.0f, 0.0f, w, 320.0f)];
    _accountTabView.backgroundColor = [UIColor clearColor];
    [_scrollView addSubview:_accountTabView];

    CGFloat ay = 4.0f;
    UIView *srvCard = SFPMaterialMakeCard(CGRectMake(pad, ay, innerW, 56.0f), SFP_M3_CONTAINER_HEX, SFP_M3_RADIUS_CARD, 0.08f);
    [srvCard addSubview:SFPMaterialMakeEyebrow(@"PRIVATE SERVER CONNECTION", CGRectMake(14.0f, 9.0f, innerW - 28.0f, 14.0f), SFP_M3_ON_SURFACE_VAR_HEX)];
    _serverValueLabel = [[UILabel alloc] initWithFrame:CGRectMake(14.0f, 26.0f, innerW - 28.0f, 20.0f)];
    _serverValueLabel.backgroundColor = [UIColor clearColor];
    _serverValueLabel.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_HEX, 1.0f);
    _serverValueLabel.font = [UIFont fontWithName:@"Menlo" size:11.5f] ?: [UIFont systemFontOfSize:11.5f];
    _serverValueLabel.adjustsFontSizeToFitWidth = YES;
    [srvCard addSubview:_serverValueLabel];
    [_accountTabView addSubview:srvCard];
    ay += 66.0f;

    CGFloat colW = (innerW - 10.0f) * 0.5f;
    [_accountTabView addSubview:SFPMaterialMakeButton(@"Sync Profile Now",
                                                      CGRectMake(pad, ay, colW, 44.0f),
                                                      SFPMaterialRolePrimaryTonal,
                                                      SFP_M3_RADIUS_TILE,
                                                      self,
                                                      @selector(onSyncNow),
                                                      0)];
    [_accountTabView addSubview:SFPMaterialMakeButton(@"Log In / Switch",
                                                      CGRectMake(pad + colW + 10.0f, ay, colW, 44.0f),
                                                      SFPMaterialRoleSecondaryTonal,
                                                      SFP_M3_RADIUS_TILE,
                                                      self,
                                                      @selector(onSwitchAccount),
                                                      0)];
    ay += 52.0f;

    [_accountTabView addSubview:SFPMaterialMakeButton(@"Reset HUD Pill Pos",
                                                      CGRectMake(pad, ay, colW, 42.0f),
                                                      SFPMaterialRoleNeutralTonal,
                                                      SFP_M3_RADIUS_TILE,
                                                      self,
                                                      @selector(onResetPillPos),
                                                      0)];
    [_accountTabView addSubview:SFPMaterialMakeButton(@"Hide HUD Pill",
                                                      CGRectMake(pad + colW + 10.0f, ay, colW, 42.0f),
                                                      SFPMaterialRoleNeutralTonal,
                                                      SFP_M3_RADIUS_TILE,
                                                      self,
                                                      @selector(onHidePill),
                                                      0)];
    ay += 50.0f;

    [_accountTabView addSubview:SFPMaterialMakeButton(@"Fix Stuck Update",
                                                      CGRectMake(pad, ay, colW, 42.0f),
                                                      SFPMaterialRoleTertiaryTonal,
                                                      SFP_M3_RADIUS_TILE,
                                                      self,
                                                      @selector(onFixStuckUpdate),
                                                      0)];
    [_accountTabView addSubview:SFPMaterialMakeButton(@"Log Out",
                                                      CGRectMake(pad + colW + 10.0f, ay, colW, 42.0f),
                                                      SFPMaterialRoleDestructiveTonal,
                                                      SFP_M3_RADIUS_TILE,
                                                      self,
                                                      @selector(onLogout),
                                                      0)];
    ay += 52.0f;

    [_accountTabView addSubview:SFPMaterialMakeButton(@"Update via Cydia",
                                                      CGRectMake(pad, ay, innerW, 42.0f),
                                                      SFPMaterialRolePrimaryTonal,
                                                      SFP_M3_RADIUS_TILE,
                                                      self,
                                                      @selector(onUpdateViaCydia),
                                                      0)];
    ay += 52.0f;

    // Diagnostics consent (crash + performance reports)
    UIView *diagCard = SFPMaterialMakeCard(CGRectMake(pad, ay, innerW, 74.0f), SFP_M3_CONTAINER_HEX, SFP_M3_RADIUS_CARD, 0.08f);
    [diagCard addSubview:SFPMaterialMakeEyebrow(@"DIAGNOSTICS", CGRectMake(14.0f, 9.0f, innerW - 90.0f, 14.0f), SFP_M3_ON_SURFACE_VAR_HEX)];
    UILabel *diagTitle = [[UILabel alloc] initWithFrame:CGRectMake(14.0f, 25.0f, innerW - 90.0f, 18.0f)];
    diagTitle.backgroundColor = [UIColor clearColor];
    diagTitle.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_HEX, 1.0f);
    diagTitle.font = [UIFont boldSystemFontOfSize:13.0f];
    diagTitle.text = @"Send crash & lag reports";
    [diagCard addSubview:diagTitle];
    [diagTitle release];
    UILabel *diagSub = [[UILabel alloc] initWithFrame:CGRectMake(14.0f, 43.0f, innerW - 90.0f, 26.0f)];
    diagSub.backgroundColor = [UIColor clearColor];
    diagSub.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_MUTED_HEX, 1.0f);
    diagSub.font = [UIFont systemFontOfSize:10.0f];
    diagSub.numberOfLines = 2;
    diagSub.text = @"Linked to your account, kept up to 30 days. Turning it off deletes what was sent.";
    [diagCard addSubview:diagSub];
    [diagSub release];
    _diagSwitch = [[UISwitch alloc] init];
    CGSize swSz = _diagSwitch.frame.size;
    _diagSwitch.frame = CGRectMake(innerW - swSz.width - 14.0f, (74.0f - swSz.height) * 0.5f, swSz.width, swSz.height);
    _diagSwitch.on = [[SFPPrivateManager shared] diagnosticsEnabled];
    [_diagSwitch addTarget:self action:@selector(onDiagSwitch:) forControlEvents:UIControlEventValueChanged];
    [diagCard addSubview:_diagSwitch];
    [_accountTabView addSubview:diagCard];
    ay += 84.0f;

    _accountContentH = ay + 6.0f;
    _accountTabView.frame = CGRectMake(0.0f, 0.0f, w, _accountContentH);

    // Fixed bottom metadata strip
    UIView *footDiv = [[UIView alloc] initWithFrame:CGRectMake(0.0f, h - footH, w, 1.0f)];
    footDiv.backgroundColor = [UIColor colorWithWhite:1.0f alpha:0.07f];
    [card addSubview:footDiv];
    [footDiv release];

    _verFootLabel = [[UILabel alloc] initWithFrame:CGRectMake(16.0f, h - footH + 4.0f, w - 32.0f, 20.0f)];
    _verFootLabel.backgroundColor = [UIColor clearColor];
    _verFootLabel.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_MUTED_HEX, 1.0f);
    _verFootLabel.font = [UIFont systemFontOfSize:10.5f];
    _verFootLabel.adjustsFontSizeToFitWidth = YES;
    _verFootLabel.textAlignment = NSTextAlignmentCenter;
    [card addSubview:_verFootLabel];

    [self updateInfoText];
    [self selectTab:0];
}

- (void)viewDidAppear:(BOOL)animated {
    [super viewDidAppear:animated];
    [[SFPPrivateManager shared] setValue:[NSNumber numberWithBool:NO] forKey:@"_panelVisible"];
}

- (void)viewDidLayoutSubviews {
    [super viewDidLayoutSubviews];
    if (_blurView) _blurView.frame = self.view.bounds;
    if (_shadowHost) {
        CGFloat bw = self.view.bounds.size.width;
        CGFloat bh = self.view.bounds.size.height;
        CGRect f = _shadowHost.frame;
        f.origin.x = MAX(10.0f, (bw - f.size.width) * 0.5f);
        f.origin.y = MAX(10.0f, (bh - f.size.height) * 0.5f);
        _shadowHost.frame = f;
    }
}

- (void)redeemPack:(NSString *)key {
    if (![[SFPPrivateManager shared] isLoggedIn]) {
        _rewardStatusLabel.text = @"Sign in first to redeem Playtime Points!";
        return;
    }
    if (_redeeming) {
        return;
    }
    _redeeming = YES;
    _rewardStatusLabel.text = @"Redeeming Playtime reward...";
    [[SFPPrivateManager shared] redeemRewardKey:key completion:^(BOOL ok, NSString *msg) {
        _redeeming = NO;
        [self updateInfoText];
        _rewardStatusLabel.text = msg ?: (ok ? @"Gift queued! Reopen game to collect." : @"Redemption failed.");
    }];
}
- (void)onRedeemSimoleons { [self redeemPack:@"simoleons_250k"]; }
- (void)onRedeemLP { [self redeemPack:@"lp_100"]; }
- (void)onRedeemSP { [self redeemPack:@"sp_100"]; }
- (void)onRedeemMega { [self redeemPack:@"mega_pack"]; }
- (void)onRedeemSimoleons1M { [self redeemPack:@"simoleons_1m"]; }
- (void)onRedeemLP500 { [self redeemPack:@"lp_500"]; }
- (void)onRedeemVault { [self redeemPack:@"builder_vault"]; }

- (void)onDiagSwitch:(UISwitch *)sw {
    SFPPrivateManager *m = [SFPPrivateManager shared];
    [m setDiagnosticsEnabled:sw.on];
    [m setHUDStatus:(sw.on ? @"Diagnostics on: thank you!" : @"Diagnostics off: server copies deleted")
           duration:3.0
            isError:NO];
}

- (void)onSwitchAccount {
    [self dismissViewControllerAnimated:YES completion:^{
        [[SFPPrivateManager shared] presentLoginFrom:SFPTopViewController() completion:nil];
    }];
}
- (void)onSyncNow {
    [[SFPPrivateManager shared] refreshProfileWithCompletion:^(BOOL ok) {
        [self updateInfoText];
        if (ok) {
            [[SFPPrivateManager shared] sendHeartbeat];
        }
    }];
}
- (void)onOpenModCatalog {
    SFPModCatalogViewController *cat = [[SFPModCatalogViewController alloc] init];
    cat.modalPresentationStyle = UIModalPresentationOverFullScreen;
    cat.modalTransitionStyle = UIModalTransitionStyleCrossDissolve;
    [self presentViewController:cat animated:YES completion:nil];
    [cat release];
}

- (void)onTogglePluginButton:(UIButton *)sender {
    NSInteger idx = sender.tag;
    if (idx < 0 || idx >= (NSInteger)[_pluginButtonIds count]) return;
    NSString *pid = [_pluginButtonIds objectAtIndex:(NSUInteger)idx];
    SFPPrivateManager *m = [SFPPrivateManager shared];
    BOOL next = ![m isPluginEnabled:pid];
    [m setPluginId:pid enabled:next];
    [sender setTitle:(next ? @"Enabled" : @"Disabled") forState:UIControlStateNormal];
    SFPMaterialStyleButton(sender, next ? SFPMaterialRolePrimaryTonal : SFPMaterialRoleNeutralTonal, 17.0f);
    if (_rewardStatusLabel) {
        _rewardStatusLabel.text = [NSString stringWithFormat:@"Plugin %@ %@ (relaunch applies dylib changes).", pid, next ? @"enabled" : @"disabled"];
    }
}

- (void)onResetPluginButton:(UIButton *)sender {
    NSInteger idx = sender.tag;
    if (idx < 0 || idx >= (NSInteger)[_pluginButtonIds count]) return;
    NSString *pid = [_pluginButtonIds objectAtIndex:(NSUInteger)idx];
    [[SFPPrivateManager shared] resetPluginCrashStrike:pid];
    SFPShowAlert(@"Plugin Quarantine Reset", [NSString stringWithFormat:@"%@ strikes cleared. Force-close and relaunch the game to load it.", pid]);
}

- (void)onLogout {
    [[SFPPrivateManager shared] logout];
    [self updateInfoText];
}
- (void)onResetPillPos {
    [[SFPPrivateManager shared] resetHUDPillPosition];
    _rewardStatusLabel.text = @"HUD pill position reset to top-right.";
}
- (void)onHidePill {
    [[SFPPrivateManager shared] hideHUDPill];
    [self dismissViewControllerAnimated:YES completion:nil];
}
- (void)onClaimDailyBonus {
    SFPPrivateManager *m = [SFPPrivateManager shared];
    if (![m isLoggedIn]) {
        _rewardStatusLabel.text = @"Sign in first to claim your Daily Login Bonus!";
        return;
    }
    if (_redeeming) return;
    _redeeming = YES;
    _rewardStatusLabel.text = @"Claiming Daily Login Bonus...";
    NSDictionary *body = [NSDictionary dictionaryWithObject:([m authToken] ?: @"") forKey:@"token"];
    [m requestPath:@"/private/daily-claim" method:@"POST" body:body completion:^(NSDictionary *json, NSError *err) {
        _redeeming = NO;
        if (!err && SFPJsonBool(json, @"ok")) {
            NSInteger newBal = SFPJsonInt(json, @"balance", [m playtimePoints]);
            NSDictionary *acctPatch = [NSDictionary dictionaryWithObject:[NSNumber numberWithInteger:newBal]
                                                                  forKey:@"playtime_points"];
            [m saveAccountDict:acctPatch pointsPerMin:0];
            [self updateInfoText];
            NSString *msg = SFPJsonStr(json, @"message", @"Daily Bonus claimed!");
            _rewardStatusLabel.text = msg;
            SFPShowAlert(@"Daily Login Bonus", msg);
        } else {
            NSString *msg = SFPJsonStr(json, @"message", nil)
                ?: (err ? [err localizedDescription] : @"Already claimed today — come back tomorrow UTC!");
            _rewardStatusLabel.text = msg;
        }
    }];
}
- (void)onUpdateViaCydia {
    SFPOpenUpdateInCydia([[SFPPrivateManager shared] serverURL]);
}
- (void)onFixStuckUpdate {
    int cleared = SFPClearStaleDLCStateFiles();
    BOOL ready = SFPHasDownloadedDataPushDLC();
    _rewardStatusLabel.text = [NSString stringWithFormat:@"Cleared %d dlc_state file(s) · DLC %@",
                               cleared, (ready ? @"Ready" : @"Pending")];
    NSString *msg = [NSString stringWithFormat:
                     @"DataPush DLC status: %@\nCleared %d stale dlc_state.sb file(s).\n\n%@",
                     (ready ? @"Ready (manifest_400 on disk)" : @"Pending download"),
                     cleared,
                     (ready
                      ? @"Force-close and relaunch The Sims FreePlay to load straight into town."
                      : @"Force-close and relaunch The Sims FreePlay so it can download DataPush manifest_400 cleanly.")];
    SFPShowAlert(@"Update Lock Reset", msg);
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
        _panelDelegates = [[NSMutableArray alloc] init];
        _worldHandlers = [[NSMutableArray alloc] init];
        _telemetryProviders = [[NSMutableArray alloc] init];
        _networkTapHandlers = [[NSMutableArray alloc] init];
        _devCommandHandlers = [[NSMutableArray alloc] init];
        _pendingOverlaySubviews = [[NSMutableArray alloc] init];
        _dynamicPluginEntries = [[NSMutableArray alloc] init];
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
    [_worldSyncTimer invalidate];
    [_worldSyncTimer release];
    _worldSyncTimer = nil;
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
    [_panelDelegates release];
    [_worldHandlers release];
    [_telemetryProviders release];
    [_networkTapHandlers release];
    [_devCommandHandlers release];
    [_pendingOverlaySubviews release];
    [_dynamicPluginEntries release];
    [_engVarSetter release]; _engVarSetter = nil;
    [_engVarResetter release]; _engVarResetter = nil;
    [_engActionTrigger release]; _engActionTrigger = nil;
    [_engVarReader release]; _engVarReader = nil;
    [_netQueue release];
    [_lastReceiptFileURL release];
    [_hudOverlay release];
    [_hudPill release];
    [_hudDotHalo release];
    [_hudStatusDot release];
    [_snackbarView release];
    [_hudStatusText release];
    [_storedGCAuthHandler release];
    [super dealloc];
}

- (void)loadPrefs {
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    NSString *savedURL = [ud stringForKey:kSFPPrefServerURL];
    _serverURL = [(savedURL.length ? savedURL : kSFPDefaultServerURL) copy];
    SFPUpdateServerRedirect(_serverURL);
    _authToken = [[ud stringForKey:kSFPPrefAuthToken] copy];
    _accountID = [ud integerForKey:kSFPPrefAccountID];
    _gcPlayerID = [[ud stringForKey:kSFPPrefGCPlayerID] copy];
    _username = [[ud stringForKey:kSFPPrefUsername] copy];
    _displayName = [[ud stringForKey:kSFPPrefDisplayName] copy];
    NSString *savedRole = [[ud stringForKey:kSFPPrefUserRole] lowercaseString];
    _userRole = [(savedRole.length ? savedRole : @"player") copy];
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
- (NSString *)userRole {
    @synchronized (self) {
        return [[(_userRole ?: @"player") retain] autorelease];
    }
}
- (BOOL)isDevUser {
    return SFPRoleRank([self userRole]) >= 2;
}
- (BOOL)isAdminUser {
    return SFPRoleRank([self userRole]) >= 3;
}
- (BOOL)isPluginEnabled:(NSString *)pluginId {
    if (pluginId.length == 0) return YES;
    NSString *key = [kSFPPrefPluginDisPfx stringByAppendingString:pluginId];
    return ![[NSUserDefaults standardUserDefaults] boolForKey:key];
}
- (void)setPluginId:(NSString *)pluginId enabled:(BOOL)enabled {
    if (pluginId.length == 0) return;
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    NSString *key = [kSFPPrefPluginDisPfx stringByAppendingString:pluginId];
    [ud setBool:!enabled forKey:key];
    // Also store by matching dynamic filename slug if present
    @synchronized (_dynamicPluginEntries) {
        for (NSDictionary *entry in _dynamicPluginEntries) {
            NSString *eid = [entry objectForKey:@"plugin_id"];
            NSString *efn = [entry objectForKey:@"filename_key"];
            if ([eid isEqualToString:pluginId] && efn.length > 0) {
                [ud setBool:!enabled forKey:[kSFPPrefPluginDisPfx stringByAppendingString:efn]];
            }
        }
    }
    [ud synchronize];
}
- (void)resetPluginCrashStrike:(NSString *)pluginId {
    if (pluginId.length == 0) return;
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    [ud removeObjectForKey:[kSFPPrefPluginStrPfx stringByAppendingString:pluginId]];
    [ud removeObjectForKey:[kSFPPrefPluginBootPfx stringByAppendingString:pluginId]];
    @synchronized (_dynamicPluginEntries) {
        for (NSMutableDictionary *entry in _dynamicPluginEntries) {
            NSString *eid = [entry objectForKey:@"plugin_id"];
            NSString *efn = [entry objectForKey:@"filename_key"];
            if ([eid isEqualToString:pluginId] && efn.length > 0) {
                [ud removeObjectForKey:[kSFPPrefPluginStrPfx stringByAppendingString:efn]];
                [ud removeObjectForKey:[kSFPPrefPluginBootPfx stringByAppendingString:efn]];
            }
            if ([eid isEqualToString:pluginId] || [efn isEqualToString:pluginId]) {
                [entry setObject:[NSNumber numberWithBool:NO] forKey:@"quarantined"];
                [entry setObject:[NSNumber numberWithInteger:0] forKey:@"strikes"];
                [entry setObject:@"Quarantine reset (relaunch loads)" forKey:@"status"];
            }
        }
    }
    [ud synchronize];
}
- (NSArray *)loadedPluginsInfo {
    NSMutableArray *out = [NSMutableArray array];
    NSMutableSet *seenIds = [NSMutableSet set];
    @synchronized (_dynamicPluginEntries) {
        for (NSDictionary *entry in _dynamicPluginEntries) {
            NSMutableDictionary *copyDict = [[entry mutableCopy] autorelease];
            NSString *pid = [copyDict objectForKey:@"plugin_id"] ?: @"";
            if (pid.length > 0) [seenIds addObject:pid];
            [copyDict setObject:[NSNumber numberWithBool:[self isPluginEnabled:pid]] forKey:@"enabled"];
            [out addObject:copyDict];
        }
    }
    NSArray *delegates = [self panelDelegatesSnapshot];
    for (id<SFPAddonPanelDelegate> del in delegates) {
        NSString *pid = [del respondsToSelector:@selector(sfpPluginIdentifier)] ? [del sfpPluginIdentifier] : nil;
        if (pid.length == 0) pid = [del respondsToSelector:@selector(addonDisplayName)] ? [del addonDisplayName] : @"addon";
        if ([seenIds containsObject:pid]) continue;
        [seenIds addObject:pid];
        NSString *dname = [del respondsToSelector:@selector(sfpPluginDisplayName)] ? [del sfpPluginDisplayName] :
                          ([del respondsToSelector:@selector(addonDisplayName)] ? [del addonDisplayName] : pid);
        NSString *ver = [del respondsToSelector:@selector(sfpPluginVersion)] ? [del sfpPluginVersion] : @SFP_TWEAK_VERSION;
        NSString *mrole = [del respondsToSelector:@selector(sfpPluginMinRole)] ? [del sfpPluginMinRole] : @"player";
        NSString *stLine = [del respondsToSelector:@selector(addonStatusLine)] ? [del addonStatusLine] : @"Loaded";
        [out addObject:[NSDictionary dictionaryWithObjectsAndKeys:
                        pid, @"plugin_id",
                        (dname ?: pid), @"display_name",
                        (ver ?: @SFP_TWEAK_VERSION), @"version",
                        (mrole ?: @"player"), @"min_role",
                        [NSString stringWithFormat:@"Active · Role: %@ · %@", (mrole ?: @"player"), (stLine ?: @"Ready")], @"status",
                        [NSNumber numberWithBool:[self isPluginEnabled:pid]], @"enabled",
                        [NSNumber numberWithBool:NO], @"quarantined",
                        nil]];
    }
    return out;
}
- (void)loadExternalPlugins {
    NSArray *rawContents = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:kSFPPluginsDirPath error:nil];
    if (!rawContents || [rawContents count] == 0) return;
    NSMutableArray *filenames = [NSMutableArray array];
    for (NSString *name in rawContents) {
        if ([name hasPrefix:@"."]) continue;
        if ([[name lowercaseString] hasSuffix:@".dylib"]) {
            [filenames addObject:name];
        }
    }
    [filenames sortUsingSelector:@selector(compare:)];

    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    NSMutableArray *clearBootKeys = [NSMutableArray array];
    for (NSString *fn in filenames) {
        NSString *fnKey = [fn stringByDeletingPathExtension];
        NSString *bootKey = [kSFPPrefPluginBootPfx stringByAppendingString:fnKey];
        NSString *strikeKey = [kSFPPrefPluginStrPfx stringByAppendingString:fnKey];
        if ([ud boolForKey:bootKey]) {
            NSInteger prevStrikes = [ud integerForKey:strikeKey];
            [ud setInteger:(prevStrikes + 1) forKey:strikeKey];
            [ud removeObjectForKey:bootKey];
            [ud synchronize];
        }
        NSInteger strikes = [ud integerForKey:strikeKey];
        BOOL quarantined = (strikes >= 2);
        BOOL disabled = [ud boolForKey:[kSFPPrefPluginDisPfx stringByAppendingString:fnKey]];
        NSString *pluginId = fnKey;
        NSString *dispName = fnKey;
        NSString *ver = @"1.0.0";
        NSString *minRole = @"player";
        NSString *statusStr = @"";

        if (quarantined) {
            statusStr = [NSString stringWithFormat:@"Quarantined after %ld boot strikes", (long)strikes];
        } else if (disabled) {
            statusStr = @"Disabled by user (relaunch to load)";
        } else {
            NSString *fullPath = [kSFPPluginsDirPath stringByAppendingPathComponent:fn];
            [ud setBool:YES forKey:bootKey];
            [ud synchronize];
            NSUInteger beforeCount = [[self panelDelegatesSnapshot] count];
            void *handle = dlopen([fullPath UTF8String], RTLD_NOW | RTLD_LOCAL);
            if (handle != NULL) {
                [clearBootKeys addObject:bootKey];
                NSArray *after = [self panelDelegatesSnapshot];
                if ([after count] > beforeCount) {
                    id<SFPAddonPanelDelegate> del = [after lastObject];
                    if ([del respondsToSelector:@selector(sfpPluginIdentifier)]) {
                        NSString *cand = [del sfpPluginIdentifier];
                        if (cand.length > 0) pluginId = cand;
                    }
                    if ([del respondsToSelector:@selector(sfpPluginDisplayName)]) {
                        dispName = [del sfpPluginDisplayName] ?: dispName;
                    }
                    if ([del respondsToSelector:@selector(sfpPluginVersion)]) {
                        ver = [del sfpPluginVersion] ?: ver;
                    }
                    if ([del respondsToSelector:@selector(sfpPluginMinRole)]) {
                        minRole = [del sfpPluginMinRole] ?: minRole;
                    }
                }
                if ([ud boolForKey:[kSFPPrefPluginDisPfx stringByAppendingString:pluginId]]) {
                    disabled = YES;
                    [ud setBool:YES forKey:[kSFPPrefPluginDisPfx stringByAppendingString:fnKey]];
                    [ud synchronize];
                    statusStr = @"Disabled by user";
                } else {
                    statusStr = [NSString stringWithFormat:@"Loaded · Role: %@+", minRole];
                }
            } else {
                const char *dlerr = dlerror();
                [ud removeObjectForKey:bootKey];
                [ud synchronize];
                statusStr = [NSString stringWithFormat:@"dlopen failed: %s", dlerr ? dlerr : "unknown"];
                NSLog(@"[SFPPrivateCore] Plugin %@ failed to load: %s", fn, dlerr ? dlerr : "unknown");
            }
        }

        NSMutableDictionary *entry = [NSMutableDictionary dictionaryWithObjectsAndKeys:
                                      pluginId, @"plugin_id",
                                      fnKey, @"filename_key",
                                      fn, @"filename",
                                      dispName, @"display_name",
                                      ver, @"version",
                                      minRole, @"min_role",
                                      statusStr, @"status",
                                      [NSNumber numberWithBool:quarantined], @"quarantined",
                                      [NSNumber numberWithInteger:strikes], @"strikes",
                                      nil];
        @synchronized (_dynamicPluginEntries) {
            [_dynamicPluginEntries addObject:entry];
        }
    }

    if ([clearBootKeys count] > 0) {
        NSArray *keysCopy = [[clearBootKeys copy] autorelease];
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(12.0 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            NSUserDefaults *d = [NSUserDefaults standardUserDefaults];
            for (NSString *bk in keysCopy) {
                [d removeObjectForKey:bk];
            }
            [d synchronize];
        });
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
- (SFPHUDOverlayView *)hudOverlayView {
    return _hudOverlay;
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
        NSString *r = [rObj isKindOfClass:[NSString class]] ? [[(NSString *)rObj lowercaseString] stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]] : nil;
        if (r.length > 0) {
            [_userRole release];
            _userRole = [r copy];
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
        [_userRole release]; _userRole = [@"player" copy];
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

- (void)emitNetworkTapDir:(NSString *)dir method:(NSString *)method url:(NSString *)url
                   status:(NSInteger)status bytes:(NSInteger)bytes preview:(NSString *)preview {
    NSArray *taps = nil;
    @synchronized (_networkTapHandlers) {
        if ([_networkTapHandlers count] == 0) return;
        taps = [[NSArray alloc] initWithArray:_networkTapHandlers];
    }
    for (SFPAddonNetworkTapHandler h in taps) {
        h(dir, method, url, status, bytes, preview);
    }
    [taps release];
}

- (void)requestPath:(NSString *)path
             method:(NSString *)method
               body:(NSDictionary *)body
         completion:(SFPAddonJSONCallback)completion {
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

    NSMutableURLRequest *req = [NSMutableURLRequest requestWithURL:url
                                                       cachePolicy:NSURLRequestReloadIgnoringLocalCacheData
                                                   timeoutInterval:12.0];
    [req setHTTPMethod:method];
    [req setValue:@"application/json" forHTTPHeaderField:@"Accept"];
    if (tok.length > 0) {
        [req setValue:[NSString stringWithFormat:@"Bearer %@", tok] forHTTPHeaderField:@"Authorization"];
    }
    NSString *reqTokCopy = [tok copy];
    NSString *pathCopy = [path copy];
    NSString *methodCopy = [method copy];
    NSString *reqPreviewStr = nil;
    NSData *reqJsonData = nil;
    if (body) {
        // NSJSONSerialization throws (uncaught -> SIGABRT) on NaN/Inf or non-JSON types,
        // e.g. an uninitialised engine float in dev telemetry. Sanitise, then guard.
        @try {
            reqJsonData = [NSJSONSerialization dataWithJSONObject:SFPJSONSafeObject(body) options:0 error:nil];
        } @catch (NSException *ex) {
            reqJsonData = nil;
            SFPRecordBreadcrumbC("json_drop", [[NSString stringWithFormat:@"%@ %@", path, [ex reason]] UTF8String]);
        }
        [req setHTTPBody:reqJsonData];
        [req setValue:@"application/json" forHTTPHeaderField:@"Content-Type"];
        if (reqJsonData && ![path hasPrefix:@"/private/dev/telemetry"] && ![path hasPrefix:@"/private/perf-log"]) {
            reqPreviewStr = [[[NSString alloc] initWithData:reqJsonData encoding:NSUTF8StringEncoding] autorelease];
        }
    }
    if (![path hasPrefix:@"/private/dev/telemetry"] && ![path hasPrefix:@"/private/perf-log"]) {
        [self emitNetworkTapDir:@"OUT"
                         method:(method ?: @"GET")
                            url:(path ?: @"/")
                         status:0
                          bytes:(NSInteger)[reqJsonData length]
                        preview:(reqPreviewStr ?: @"")];
    }

    SFPAddonJSONCallback cbCopy = [[completion copy] autorelease];
    NSString *tokAuto = [[reqTokCopy autorelease] copy];
    NSString *pathAuto = [[pathCopy autorelease] copy];
    NSString *methodAuto = [[methodCopy autorelease] copy];
    [self sendRequest:req
                 path:[pathAuto autorelease]
               method:[methodAuto autorelease]
                token:[tokAuto autorelease]
         attemptsLeft:1
           completion:cbCopy];
}

- (void)sendRequest:(NSURLRequest *)req
               path:(NSString *)pathCopy
             method:(NSString *)methodCopy
              token:(NSString *)reqTokCopy
       attemptsLeft:(int)attemptsLeft
         completion:(SFPAddonJSONCallback)cbCopy {
    BOOL canClearAuth = (reqTokCopy.length > 0 && ![pathCopy hasPrefix:@"/private/login"] && ![pathCopy hasPrefix:@"/private/register"]);
    [NSURLConnection sendAsynchronousRequest:req queue:_netQueue completionHandler:^(NSURLResponse *resp, NSData *data, NSError *err) {
        if (err && attemptsLeft > 0 && [[err domain] isEqualToString:NSURLErrorDomain]) {
            NSInteger code = [err code];
            if (code == NSURLErrorTimedOut || code == NSURLErrorNetworkConnectionLost || code == NSURLErrorCannotConnectToHost) {
                dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.6 * NSEC_PER_SEC)),
                               dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_DEFAULT, 0), ^{
                    [self sendRequest:req path:pathCopy method:methodCopy token:reqTokCopy attemptsLeft:(attemptsLeft - 1) completion:cbCopy];
                });
                return;
            }
        }
        NSDictionary *parsed = nil;
        NSError *parseErr = err;
        BOOL isUnauthorized = NO;
        NSInteger status = 0;
        if ([resp isKindOfClass:[NSHTTPURLResponse class]]) {
            status = [(NSHTTPURLResponse *)resp statusCode];
            if (status == 401 && canClearAuth) {
                isUnauthorized = YES;
            }
        }
        if (![pathCopy hasPrefix:@"/private/dev/telemetry"] && ![pathCopy hasPrefix:@"/private/perf-log"]) {
            NSString *respPreview = @"";
            if (data.length > 0) {
                NSUInteger len = MIN(data.length, (NSUInteger)255);
                NSString *utf = [[[NSString alloc] initWithBytes:[data bytes] length:len encoding:NSUTF8StringEncoding] autorelease];
                if (utf) respPreview = utf;
            }
            [self emitNetworkTapDir:@"IN"
                             method:(methodCopy ?: @"GET")
                                url:(pathCopy ?: @"/")
                             status:status
                              bytes:(NSInteger)[data length]
                            preview:respPreview];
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
    NSString *openURL = [ann objectForKey:@"open_url"];
    if ([openURL isKindOfClass:[NSString class]] &&
        ([openURL hasPrefix:@"cydia://"] || [openURL hasPrefix:@"http://"] || [openURL hasPrefix:@"https://"])) {
        NSString *label = [ann objectForKey:@"open_label"];
        SFPShowAlertWithURL(title, body, [label isKindOfClass:[NSString class]] ? label : nil, openURL);
        return;
    }
    SFPShowAlert(title, body);
}

- (void)handleWorldPayloadFromJSON:(NSDictionary *)json {
    if (![json isKindOfClass:[NSDictionary class]]) return;

    NSArray *whCopy = nil;
    @synchronized (_worldHandlers) {
        if ([_worldHandlers count] > 0) {
            whCopy = [[NSArray alloc] initWithArray:_worldHandlers];
        }
    }
    for (SFPAddonWorldPayloadHandler h in whCopy) {
        h(json);
    }
    [whCopy release];

    NSArray *cmds = [json objectForKey:@"dev_commands"];
    if ([cmds isKindOfClass:[NSArray class]] && [cmds count] > 0) {
        NSArray *chCopy = nil;
        @synchronized (_devCommandHandlers) {
            if ([_devCommandHandlers count] > 0) {
                chCopy = [[NSArray alloc] initWithArray:_devCommandHandlers];
            }
        }
        for (SFPAddonCommandHandler ch in chCopy) {
            ch(cmds);
        }
        [chCopy release];
    }

    dispatch_async(dispatch_get_main_queue(), ^{
        [[NSNotificationCenter defaultCenter] postNotificationName:kSFPWorldWeatherChangedNotification object:nil];
    });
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
            [self handleWorldPayloadFromJSON:json];
        }
        [tokCopy release];
        if (cbCopy) {
            cbCopy(ok);
        }
    }];
}

- (NSString *)devDeviceIdentifier {
    UIDevice *dev = [UIDevice currentDevice];
    if ([dev respondsToSelector:@selector(identifierForVendor)]) {
        NSUUID *u = [dev identifierForVendor];
        if (u) {
            NSString *idfv = [u UUIDString];
            if (idfv.length > 0) return idfv;
        }
    }
    NSString *m = [NSString stringWithUTF8String:(sDeviceModel[0] ? sDeviceModel : "iPad")];
    return [NSString stringWithFormat:@"%@-%@", m, ([self username].length > 0 ? [self username] : @"anon")];
}

- (void)pollWorldSyncTimer {
    if ([[UIApplication sharedApplication] applicationState] != UIApplicationStateActive) return;
    [self fetchWorldSync];
}

- (void)fetchWorldSync {
    NSString *devId = SFPEncodeQueryParam([self devDeviceIdentifier]);
    NSString *rawModel = [NSString stringWithUTF8String:(sDeviceModel[0] ? sDeviceModel : "iPad")];
    NSString *model = SFPEncodeQueryParam(rawModel);
    NSString *path = [NSString stringWithFormat:@"/private/world?device_id=%@&model=%@&tweak_ver=%s",
                      devId, model, SFP_TWEAK_VERSION];
    [self requestPath:path method:@"GET" body:nil completion:^(NSDictionary *json, NSError *err) {
        if (!err && SFPJsonBool(json, @"ok")) {
            [self handleWorldPayloadFromJSON:json];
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
        [self fetchWorldSync];
        return;
    }
    NSString *tokCopy = [tok copy];
    NSMutableDictionary *body = [NSMutableDictionary dictionaryWithObjectsAndKeys:
                                 tokCopy, @"token",
                                 [NSNumber numberWithInteger:60], @"elapsed_sec",
                                 nil];
    NSArray *providers = nil;
    @synchronized (_telemetryProviders) {
        if ([_telemetryProviders count] > 0) {
            providers = [[NSArray alloc] initWithArray:_telemetryProviders];
        }
    }
    for (SFPAddonTelemetryProvider p in providers) {
        NSDictionary *extra = p();
        if ([extra isKindOfClass:[NSDictionary class]] && [extra count] > 0) {
            [body addEntriesFromDictionary:extra];
        }
    }
    [providers release];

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
            [self handleWorldPayloadFromJSON:json];
        }
        [tokCopy release];
    }];
}

- (void)redeemRewardKey:(NSString *)key completion:(void (^)(BOOL ok, NSString *msg))completion {
    void (^cbCopy)(BOOL, NSString *) = [[completion copy] autorelease];
    NSString *tok = [self authToken];
    if (tok.length == 0 || ![self isLoggedIn]) {
        if (cbCopy) cbCopy(NO, @"Please sign in first.");
        return;
    }
    NSString *tokCopy = [tok copy];
    NSDictionary *body = [NSDictionary dictionaryWithObjectsAndKeys:
                          tokCopy, @"token",
                          key ?: @"", @"reward_key",
                          nil];
    [self requestPath:@"/private/redeem-reward" method:@"POST" body:body completion:^(NSDictionary *json, NSError *err) {
        if (!err && SFPJsonBool(json, @"ok")) {
            if ([[self authToken] isEqualToString:tokCopy]) {
                @synchronized (self) {
                    _playtimePoints = SFPJsonInt(json, @"balance", _playtimePoints);
                    [self persistPrefs];
                }
                [self updateHUDPill];
            }
            NSString *title = SFPJsonStr(json, @"title", @"Reward");
            NSString *msg = [NSString stringWithFormat:@"%@ queued! Reopen game to collect.", title];
            if (cbCopy) cbCopy(YES, msg);
        } else {
            NSString *errCode = SFPJsonStr(json, @"error", @"");
            NSString *msg = nil;
            if ([errCode isEqualToString:@"insufficient_points"]) {
                NSInteger reqPts = SFPJsonInt(json, @"required", 0);
                NSInteger bal = SFPJsonInt(json, @"balance", 0);
                msg = [NSString stringWithFormat:@"Need %ld PT (you have %ld PT).", (long)reqPts, (long)bal];
            } else if ([errCode isEqualToString:@"dev_role_required"]) {
                msg = @"Dev or Admin role is required to redeem Playtime Gift Packs.";
            } else {
                msg = SFPJsonStr(json, @"message", nil) ?: (err ? [err localizedDescription] : @"Could not redeem reward.");
            }
            if (cbCopy) cbCopy(NO, msg);
        }
        [tokCopy release];
    }];
}

// ============================================================================
// Diagnostics consent + performance reports
// ============================================================================
// Nothing is sent until the player agrees (asked once after signing in; Account tab switch).
// Turning it off stops collection and asks the server to delete what it has stored.
static volatile BOOL sSFPCrashUploadInFlight = NO;
static volatile BOOL sSFPCrashUploadDone = NO;
static NSString *const kSFPPrefDiagnosticsConsent = @"sfp_diagnostics_consent";
static NSTimer *sSFPPerfTimer = nil;
static double sSFPPerfLastUpload = 0.0;
static BOOL sSFPPerfUploadInFlight = NO;
static BOOL sSFPDiagAskShowing = NO;

- (BOOL)diagnosticsConsentAsked {
    return [[NSUserDefaults standardUserDefaults] objectForKey:kSFPPrefDiagnosticsConsent] != nil;
}

- (BOOL)diagnosticsEnabled {
    return [[NSUserDefaults standardUserDefaults] boolForKey:kSFPPrefDiagnosticsConsent];
}

- (void)applyDiagnosticsState {
    BOOL on = [self diagnosticsEnabled];
    SFPProfilerSetEnabled(on, (SFPProfHookFn)SFPResolveMSHookFunction());
    if (on && !sSFPPerfTimer) {
        sSFPPerfLastUpload = CACurrentMediaTime();
        sSFPPerfTimer = [[NSTimer timerWithTimeInterval:5.0 target:self selector:@selector(onPerfTick)
                                               userInfo:nil repeats:YES] retain];
        [[NSRunLoop mainRunLoop] addTimer:sSFPPerfTimer forMode:NSRunLoopCommonModes];
    } else if (!on && sSFPPerfTimer) {
        [sSFPPerfTimer invalidate];
        [sSFPPerfTimer release];
        sSFPPerfTimer = nil;
    }
}

- (void)setDiagnosticsEnabled:(BOOL)enabled {
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    [ud setBool:enabled forKey:kSFPPrefDiagnosticsConsent];
    [ud synchronize];
    [self applyDiagnosticsState];
    if ([self isLoggedIn]) {
        NSDictionary *body = [NSDictionary dictionaryWithObjectsAndKeys:
                              [NSNumber numberWithBool:enabled], @"enabled",
                              @SFP_CORE_BUILD_VERSION, @"tweak_version", nil];
        [self requestPath:@"/private/diagnostics/consent" method:@"POST" body:body completion:nil];
    }
    if (enabled) {
        sSFPCrashUploadDone = NO;
        [self uploadPendingCrashReports];
    }
}

- (void)askDiagnosticsConsentIfNeeded {
    if ([self diagnosticsConsentAsked] || sSFPDiagAskShowing || ![self isLoggedIn]) return;
    UIViewController *top = SFPTopViewController();
    Class acCls = NSClassFromString(@"UIAlertController");
    if (!top || !acCls) return;
    sSFPDiagAskShowing = YES;
    UIAlertController *ac = [UIAlertController
        alertControllerWithTitle:@"Help fix crashes and lag?"
                         message:@"Send crash reports and performance data (frame times, memory, and where the game "
                                 @"is busy) to this server, linked to your account. It is used only to fix bugs, kept "
                                 @"up to 30 days, and you can turn it off any time in SFP > Account, which also "
                                 @"deletes what was sent."
                  preferredStyle:UIAlertControllerStyleAlert];
    [ac addAction:[UIAlertAction actionWithTitle:@"No Thanks" style:UIAlertActionStyleCancel handler:^(UIAlertAction *a) {
        sSFPDiagAskShowing = NO;
        [self setDiagnosticsEnabled:NO];
    }]];
    [ac addAction:[UIAlertAction actionWithTitle:@"Send Reports" style:UIAlertActionStyleDefault handler:^(UIAlertAction *a) {
        sSFPDiagAskShowing = NO;
        [self setDiagnosticsEnabled:YES];
    }]];
    [top presentViewController:ac animated:YES completion:nil];
}

- (void)onPerfTick {
    if (![self diagnosticsEnabled] || [[UIApplication sharedApplication] applicationState] != UIApplicationStateActive) return;
    double since = CACurrentMediaTime() - sSFPPerfLastUpload;
    if (since >= 15.0 && SFPProfilerTakeSpikeFlag()) {
        [self uploadPerfLogWithTrigger:@"spike"];
    } else if (since >= 60.0) {
        [self uploadPerfLogWithTrigger:@"periodic"];
    }
}

- (void)uploadPerfLogWithTrigger:(NSString *)trigger {
    if (sSFPPerfUploadInFlight || ![self diagnosticsEnabled]) return;
    if ([trigger isEqualToString:@"mem_warning"] && CACurrentMediaTime() - sSFPPerfLastUpload < 12.0) return;
    sSFPPerfUploadInFlight = YES;
    sSFPPerfLastUpload = CACurrentMediaTime();
    NSString *trig = [[trigger copy] autorelease];
    dispatch_async(dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_LOW, 0), ^{
        NSDictionary *window = SFPProfilerTakeWindow(NO);
        if (!window) {
            dispatch_async(dispatch_get_main_queue(), ^{ sSFPPerfUploadInFlight = NO; });
            return;
        }
        NSMutableDictionary *payload = [NSMutableDictionary dictionaryWithDictionary:window];
        [payload setObject:trig forKey:@"trigger"];
        [payload setObject:[NSString stringWithUTF8String:sDeviceModel] forKey:@"device_model"];
        [payload setObject:[NSString stringWithUTF8String:sIOSVersion] forKey:@"ios_version"];
        [payload setObject:@SFP_CORE_BUILD_VERSION forKey:@"tweak_version"];
        [payload setObject:[NSString stringWithUTF8String:(sAppVersion[0] ? sAppVersion : "5.26.1")] forKey:@"app_version"];
        [payload setObject:[NSNumber numberWithBool:YES] forKey:@"consent"];
        [payload retain];
        dispatch_async(dispatch_get_main_queue(), ^{
            [self requestPath:@"/private/perf-log" method:@"POST" body:payload completion:^(NSDictionary *json, NSError *err) {
                sSFPPerfUploadInFlight = NO;
            }];
            [payload release];
        });
    });
}


- (void)uploadNextCrashItemAtIndex:(NSUInteger)idx items:(NSArray *)items uploadedCount:(NSInteger)uploadedCount hadFailure:(BOOL)hadFailure {
    if (idx >= items.count) {
        sSFPCrashUploadInFlight = NO;
        if (!hadFailure) {
            sSFPCrashUploadDone = YES;
        }
        if (uploadedCount > 0) {
            [self setHUDStatus:[NSString stringWithFormat:@"Sent %ld crash log%s",
                                (long)uploadedCount, uploadedCount == 1 ? "" : "s"]
                      duration:3.0
                       isError:NO];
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
            source, @"source",
            filename, @"filename",
            [NSString stringWithUTF8String:sDeviceModel], @"device_model",
            [NSString stringWithUTF8String:sIOSVersion], @"ios_version",
            reportTweakVer, @"tweak_version",
            [NSString stringWithUTF8String:sAppVersion], @"app_version",
            sigStr, @"signal",
            crashedAt, @"crashed_at",
            reportText, @"report",
            [NSNumber numberWithBool:YES], @"consent",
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

- (void)uploadPendingCrashReports {
    if (sSFPCrashUploadInFlight || sSFPCrashUploadDone) return;
    if (![self diagnosticsEnabled]) return; // reports stay on the device until the player opts in
    sSFPCrashUploadInFlight = YES;
    NSArray *sentSnapshot = [[NSUserDefaults standardUserDefaults] arrayForKey:@"sfp_uploaded_apple_crashes"] ?: [NSArray array];
    NSArray *alreadySent = [[NSArray alloc] initWithArray:sentSnapshot];

    dispatch_async(dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_LOW, 0), ^{
        NSFileManager *fm = [[[NSFileManager alloc] init] autorelease];
        NSMutableArray *queue = [NSMutableArray array];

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
    SFPProfilerSetAppActive(YES);
    [self applyDiagnosticsState];
    if ([self isLoggedIn] && ![self diagnosticsConsentAsked]) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(8.0 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            [self askDiagnosticsConsentIfNeeded];
        });
    }
    SFPVerifyCrashSignalHandlers();
    if (!_heartbeatTimer) {
        _heartbeatTimer = [[NSTimer scheduledTimerWithTimeInterval:60.0
                                                            target:self
                                                          selector:@selector(sendHeartbeat)
                                                          userInfo:nil
                                                           repeats:YES] retain];
    }
    if (!_worldSyncTimer) {
        _worldSyncTimer = [[NSTimer scheduledTimerWithTimeInterval:30.0
                                                            target:self
                                                          selector:@selector(pollWorldSyncTimer)
                                                          userInfo:nil
                                                           repeats:YES] retain];
    }
    [self fetchWorldSync];
    if ([self isLoggedIn]) {
        [self refreshProfileWithCompletion:nil];
    }
    if (!sSFPLeanCacheConfigured) {
        sSFPLeanCacheConfigured = YES;
        NSURLCache *leanCache = [NSURLCache sharedURLCache];
        [leanCache setMemoryCapacity:(4U * 1024U * 1024U)];
        [leanCache setDiskCapacity:(16U * 1024U * 1024U)];
    }
    if (!sSFPCrashUploadDone && !sSFPCrashUploadInFlight) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(4.0 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            [self uploadPendingCrashReports];
        });
    }
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(2.0 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        [self ensureHUDPill];
    });
}

- (void)onAppDidEnterBackground {
    SFPRecordBreadcrumbC("life", "didEnterBackground");
    SFPProfilerSetAppActive(NO);
    [_heartbeatTimer invalidate];
    [_heartbeatTimer release];
    _heartbeatTimer = nil;
    [_worldSyncTimer invalidate];
    [_worldSyncTimer release];
    _worldSyncTimer = nil;
}

- (void)onMemoryWarning {
    SFPRecordBreadcrumbC("mem", "warning_purge");
    OSAtomicIncrement32(&sSFPProfMemWarnings);
    if ([self diagnosticsEnabled]) {
        [self uploadPerfLogWithTrigger:@"mem_warning"];
    }
    [[NSURLCache sharedURLCache] removeAllCachedResponses];
    NSLog(@"[SFPPrivateCore] Low-memory warning: purged NSURLCache.");
}

- (void)onOrientationChanged {
    dispatch_async(dispatch_get_main_queue(), ^{
        if (!_isDraggingPill) {
            [self syncHUDOverlayLayout];
        }
    });
}

- (CGPoint)basePillCenterInSize:(CGSize)os {
    CGFloat pillW = 132.0f;
    CGFloat pillH = 30.0f;
    CGFloat cx = MAX(pillW * 0.5f + 8.0f, os.width - pillW * 0.5f - 10.0f);
    CGFloat cy = ((os.height <= 400.0f) ? 10.0f : 22.0f) + pillH * 0.5f;
    if (_hasSavedPillPos && os.width > 0.0f && os.height > 0.0f) {
        cx = (CGFloat)(os.width * _pillNormX);
        cy = (CGFloat)(os.height * _pillNormY);
    }
    return CGPointMake(cx, cy);
}

- (void)flushPendingOverlaySubviews {
    if (!_hudOverlay) return;
    NSArray *pending = nil;
    @synchronized (_pendingOverlaySubviews) {
        if ([_pendingOverlaySubviews count] > 0) {
            pending = [[NSArray alloc] initWithArray:_pendingOverlaySubviews];
            [_pendingOverlaySubviews removeAllObjects];
        }
    }
    for (UIView *v in pending) {
        if ([v superview] != _hudOverlay) {
            [_hudOverlay addSubview:v];
        }
    }
    [pending release];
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

    // iOS 8+: UIWindow rotates natively into landscape bounds
    _hudOverlay.transform = CGAffineTransformIdentity;
    _hudOverlay.frame = win.bounds;
    _hudOverlay.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;

    [self flushPendingOverlaySubviews];

    if (_hudPill && !_isDraggingPill) {
        CGSize os = _hudOverlay.bounds.size;
        CGFloat curW = _hudPill.bounds.size.width;
        CGFloat curH = _hudPill.bounds.size.height;
        CGFloat halfW = curW * 0.5f + 4.0f;
        CGFloat halfH = curH * 0.5f + 4.0f;
        CGPoint baseC = [self basePillCenterInSize:os];
        BOOL onLeftHalf = (os.width > 0.0f && baseC.x < os.width * 0.5f);
        CGFloat shiftX = (curW - 140.0f) * 0.5f;
        CGFloat cx = onLeftHalf ? (baseC.x + shiftX) : (baseC.x - shiftX);
        CGFloat cy = baseC.y;
        cx = MAX(halfW, MIN(os.width - halfW, cx));
        cy = MAX(halfH, MIN(os.height - halfH, cy));
        _hudPill.center = CGPointMake(cx, cy);
    }
}

- (void)ensureHUDPill {
    if (_pillHidden) {
        return;
    }
    UIWindow *win = SFPMainAppWindow();
    if (!win) return;

    if (!_hudOverlay) {
        _hudOverlay = [[SFPHUDOverlayView alloc] initWithFrame:win.bounds];
        _hudOverlay.backgroundColor = [UIColor clearColor];
        _hudOverlay.opaque = NO;
        _hudOverlay.userInteractionEnabled = YES;
    }
    if ([_hudOverlay superview] != win) {
        [win addSubview:_hudOverlay];
    }
    [self syncHUDOverlayLayout];

    if (!_hudPill) {
        CGSize os = _hudOverlay.bounds.size;
        CGFloat pillW = 140.0f;
        CGFloat pillH = 34.0f;
        CGPoint baseC = [self basePillCenterInSize:os];
        CGFloat cx = MAX(pillW * 0.5f + 4.0f, MIN(os.width - pillW * 0.5f - 4.0f, baseC.x));
        CGFloat cy = MAX(pillH * 0.5f + 4.0f, MIN(os.height - pillH * 0.5f - 4.0f, baseC.y));

        _hudPill = [[UIButton buttonWithType:UIButtonTypeCustom] retain];
        _hudPill.bounds = CGRectMake(0.0f, 0.0f, pillW, pillH);
        _hudPill.center = CGPointMake(cx, cy);
        _hudPill.backgroundColor = [UIColor clearColor];
        _hudPill.adjustsImageWhenHighlighted = NO;
        // Border stays on the layer (its colour tracks status); a layer border with
        // cornerRadius needs no mask, so it composites in the same pass.
        _hudPill.layer.cornerRadius = SFP_HUD_PILL_RADIUS;
        _hudPill.layer.borderWidth = 1.0f;
        _hudPill.layer.borderColor = SFPColorFromHex(SFP_M3_PRIMARY_HEX, 0.72f).CGColor;
        _hudPill.layer.shadowColor = [UIColor blackColor].CGColor;
        _hudPill.layer.shadowOffset = CGSizeMake(0.0f, 4.0f);
        _hudPill.layer.shadowRadius = 10.0f;
        _hudPill.layer.shadowOpacity = 0.45f;
        SFPHUDPillApplyBackground(_hudPill);

        _hudDotHalo = [[UIView alloc] initWithFrame:CGRectMake(9.0f, 9.0f, 16.0f, 16.0f)];
        _hudDotHalo.layer.cornerRadius = 8.0f;
        _hudDotHalo.userInteractionEnabled = NO;
        _hudDotHalo.backgroundColor = SFPColorFromHex(SFP_M3_PRIMARY_HEX, 0.22f);
        [_hudPill addSubview:_hudDotHalo];

        _hudStatusDot = [[UIView alloc] initWithFrame:CGRectMake(4.0f, 4.0f, 8.0f, 8.0f)];
        _hudStatusDot.layer.cornerRadius = 4.0f;
        _hudStatusDot.userInteractionEnabled = NO;
        _hudStatusDot.backgroundColor = SFPColorFromHex(SFP_M3_PRIMARY_HEX, 1.0f);
        [_hudDotHalo addSubview:_hudStatusDot];

        _hudPill.contentEdgeInsets = UIEdgeInsetsMake(0.0f, 22.0f, 0.0f, 10.0f);
        _hudPill.titleLabel.font = [UIFont boldSystemFontOfSize:11.5f];
        _hudPill.titleLabel.adjustsFontSizeToFitWidth = YES;
        _hudPill.titleLabel.minimumScaleFactor = 0.75f;
        [_hudPill setTitleColor:SFPColorFromHex(SFP_M3_ON_SURFACE_HEX, 1.0f) forState:UIControlStateNormal];
        [_hudPill addTarget:self action:@selector(presentControlPanel) forControlEvents:UIControlEventTouchUpInside];
        [_hudPill addTarget:self action:@selector(onPillTouchDown) forControlEvents:UIControlEventTouchDown];
        [_hudPill addTarget:self action:@selector(onPillTouchReset) forControlEvents:UIControlEventTouchUpInside | UIControlEventTouchUpOutside | UIControlEventTouchCancel];

        UIPanGestureRecognizer *pan = [[UIPanGestureRecognizer alloc] initWithTarget:self action:@selector(onPillDragged:)];
        [_hudPill addGestureRecognizer:pan];
        [pan release];
    }
    if ([_hudPill superview] != _hudOverlay) {
        [_hudOverlay addSubview:_hudPill];
    }
    _hudPill.hidden = NO;
    UIViewController *topVC = SFPTopViewController();
    BOOL modalOpen = (topVC && ([topVC isKindOfClass:[SFPControlPanelViewController class]] ||
                                [topVC isKindOfClass:[SFPLoginViewController class]]));
    if (!modalOpen) {
        [win bringSubviewToFront:_hudOverlay];
    }
    [_hudOverlay bringSubviewToFront:_hudPill];
    [self updateHUDPill];
}

- (void)attachHUDOverlaySubview:(UIView *)view {
    if (!view) return;
    dispatch_async(dispatch_get_main_queue(), ^{
        if (!_hudOverlay) {
            UIWindow *win = SFPMainAppWindow();
            if (win) {
                _hudOverlay = [[SFPHUDOverlayView alloc] initWithFrame:win.bounds];
                _hudOverlay.backgroundColor = [UIColor clearColor];
                _hudOverlay.opaque = NO;
                _hudOverlay.userInteractionEnabled = YES;
                [win addSubview:_hudOverlay];
            }
        }
        if (_hudOverlay) {
            if ([view superview] != _hudOverlay) {
                [_hudOverlay addSubview:view];
            }
            if (_hudPill && !_pillHidden) {
                [_hudOverlay bringSubviewToFront:_hudPill];
            }
            [self syncHUDOverlayLayout];
        } else {
            @synchronized (_pendingOverlaySubviews) {
                if (![_pendingOverlaySubviews containsObject:view]) {
                    [_pendingOverlaySubviews addObject:view];
                }
            }
        }
    });
}

- (void)onPillTouchDown {
    if (!_hudPill) return;
    _hudDimSeq += 1;
    _hudPill.alpha = 1.0f;
    [UIView animateWithDuration:0.10 animations:^{
        _hudPill.transform = CGAffineTransformMakeScale(0.95f, 0.95f);
    }];
}

- (void)onPillTouchReset {
    if (!_hudPill) return;
    [UIView animateWithDuration:0.15 animations:^{
        _hudPill.transform = CGAffineTransformIdentity;
    }];
}

- (void)savePillNormalizedPosition {
    if (!_hudPill || !_hudOverlay) return;
    CGSize os = _hudOverlay.bounds.size;
    if (os.width <= 0.0f || os.height <= 0.0f) return;
    CGFloat curW = _hudPill.bounds.size.width;
    CGFloat shiftX = (curW - 140.0f) * 0.5f;
    BOOL onLeftHalf = (_hudPill.center.x < os.width * 0.5f);
    CGFloat baseX = onLeftHalf ? (_hudPill.center.x - shiftX) : (_hudPill.center.x + shiftX);
    double nx = (double)baseX / (double)os.width;
    double ny = (double)_hudPill.center.y / (double)os.height;
    if (nx < 0.0) nx = 0.0;
    if (nx > 1.0) nx = 1.0;
    if (ny < 0.0) ny = 0.0;
    if (ny > 1.0) ny = 1.0;
    _hasSavedPillPos = YES;
    _pillNormX = nx;
    _pillNormY = ny;
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    [ud setDouble:nx forKey:kSFPPrefPillNormX];
    [ud setDouble:ny forKey:kSFPPrefPillNormY];
    [ud synchronize];
}

- (void)resetHUDPillPosition {
    dispatch_async(dispatch_get_main_queue(), ^{
        _hasSavedPillPos = NO;
        _pillNormX = 0.0;
        _pillNormY = 0.0;
        NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
        [ud removeObjectForKey:kSFPPrefPillNormX];
        [ud removeObjectForKey:kSFPPrefPillNormY];
        [ud synchronize];
        if (_hudPill && _hudOverlay) {
            CGSize os = _hudOverlay.bounds.size;
            CGFloat pillW = _hudPill.bounds.size.width;
            CGFloat pillH = _hudPill.bounds.size.height;
            CGPoint baseC = [self basePillCenterInSize:os];
            CGFloat shiftX = (pillW - 140.0f) * 0.5f;
            CGFloat cx = MAX(pillW * 0.5f + 4.0f, MIN(os.width - pillW * 0.5f - 4.0f, baseC.x - shiftX));
            CGFloat cy = MAX(pillH * 0.5f + 4.0f, MIN(os.height - pillH * 0.5f - 4.0f, baseC.y));
            [UIView animateWithDuration:0.25 animations:^{
                _hudPill.center = CGPointMake(cx, cy);
                _hudPill.alpha = 1.0f;
            }];
            [self syncHUDOverlayLayout];
        }
    });
}

- (void)onPillDragged:(UIPanGestureRecognizer *)pan {
    UIView *superv = [_hudPill superview];
    if (!superv) return;
    UIGestureRecognizerState st = [pan state];
    if (st == UIGestureRecognizerStateBegan) {
        _isDraggingPill = YES;
        _hudDimSeq += 1;
        _hudPill.alpha = 1.0f;
        [UIView animateWithDuration:0.10 animations:^{
            _hudPill.transform = CGAffineTransformMakeScale(0.95f, 0.95f);
        }];
    }
    CGPoint delta = [pan translationInView:superv];
    CGPoint c = _hudPill.center;
    CGFloat halfW = _hudPill.bounds.size.width * 0.5f + 4.0f;
    CGFloat halfH = _hudPill.bounds.size.height * 0.5f + 4.0f;
    c.x = MAX(halfW, MIN(superv.bounds.size.width - halfW, c.x + delta.x));
    c.y = MAX(halfH, MIN(superv.bounds.size.height - halfH, c.y + delta.y));
    _hudPill.center = c;
    [pan setTranslation:CGPointZero inView:superv];
    if (st == UIGestureRecognizerStateEnded || st == UIGestureRecognizerStateCancelled) {
        _isDraggingPill = NO;
        [UIView animateWithDuration:0.15 animations:^{
            _hudPill.transform = CGAffineTransformIdentity;
        }];
        [self savePillNormalizedPosition];
        [self syncHUDOverlayLayout];
        [self updateHUDPill];
    }
}

- (void)dismissSnackbarAnimated:(BOOL)animated {
    UIView *sb = [_snackbarView retain];
    [_snackbarView release];
    _snackbarView = nil;
    if (!sb) return;
    if (!animated) {
        [sb removeFromSuperview];
        [sb release];
        return;
    }
    [UIView animateWithDuration:0.22 animations:^{
        sb.alpha = 0.0f;
        sb.transform = CGAffineTransformMakeTranslation(0.0f, -14.0f);
    } completion:^(BOOL finished) {
        (void)finished;
        [sb removeFromSuperview];
        [sb release];
    }];
}

- (void)onDismissSnackbar:(id)sender {
    (void)sender;
    _snackbarSeq += 1;
    [self dismissSnackbarAnimated:YES];
}

- (void)showSnackbarTitle:(NSString *)title message:(NSString *)message isError:(BOOL)isError {
    NSString *tCopy = title ? [[NSString alloc] initWithString:title] : nil;
    NSString *mCopy = message ? [[NSString alloc] initWithString:message] : nil;
    dispatch_async(dispatch_get_main_queue(), ^{
        [self ensureHUDPill];
        UIView *host = _hudOverlay ?: (UIView *)SFPMainAppWindow();
        if (!host) {
            [tCopy release];
            [mCopy release];
            return;
        }
        [self dismissSnackbarAnimated:NO];
        _snackbarSeq += 1;
        NSUInteger seq = _snackbarSeq;

        CGFloat sbW = MIN(MAX(260.0f, host.bounds.size.width - 36.0f), 372.0f);
        CGFloat sbH = (mCopy.length > 0) ? 54.0f : 40.0f;
        CGFloat sbX = (host.bounds.size.width - sbW) * 0.5f;
        CGFloat sbY = 16.0f;

        UIView *sb = SFPMaterialMakeCard(CGRectMake(sbX, sbY, sbW, sbH), SFP_M3_SNACKBAR_HEX, 16.0f, 0.14f);
        sb.layer.borderColor = SFPColorFromHex(isError ? SFP_M3_ON_ERROR_TONAL_HEX : SFP_M3_PRIMARY_HEX, 0.45f).CGColor;
        // No shadow: the snackbar clips to its rounded bounds, which hid any shadow
        // anyway while still paying for an offscreen shadow pass.
        sb.clipsToBounds = YES;

        UIView *bar = [[UIView alloc] initWithFrame:CGRectMake(10.0f, 10.0f, 4.0f, sbH - 20.0f)];
        bar.backgroundColor = SFPColorFromHex(isError ? SFP_M3_ON_ERROR_TONAL_HEX : SFP_M3_PRIMARY_HEX, 1.0f);
        bar.layer.cornerRadius = 2.0f;
        [sb addSubview:bar];
        [bar release];

        UILabel *tl = [[UILabel alloc] initWithFrame:CGRectMake(22.0f, (mCopy.length > 0 ? 8.0f : 10.0f), sbW - 56.0f, 18.0f)];
        tl.backgroundColor = [UIColor clearColor];
        tl.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_HEX, 1.0f);
        tl.font = [UIFont boldSystemFontOfSize:13.0f];
        tl.adjustsFontSizeToFitWidth = YES;
        tl.text = tCopy ?: @"Private Server";
        [sb addSubview:tl];
        [tl release];

        if (mCopy.length > 0) {
            UILabel *ml = [[UILabel alloc] initWithFrame:CGRectMake(22.0f, 27.0f, sbW - 56.0f, 18.0f)];
            ml.backgroundColor = [UIColor clearColor];
            ml.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_VAR_HEX, 1.0f);
            ml.font = [UIFont systemFontOfSize:11.5f];
            ml.adjustsFontSizeToFitWidth = YES;
            ml.text = mCopy;
            [sb addSubview:ml];
            [ml release];
        }

        UIButton *tapOverlay = [UIButton buttonWithType:UIButtonTypeCustom];
        tapOverlay.frame = sb.bounds;
        tapOverlay.backgroundColor = [UIColor clearColor];
        [tapOverlay addTarget:self action:@selector(onDismissSnackbar:) forControlEvents:UIControlEventTouchUpInside];
        [sb addSubview:tapOverlay];

        UILabel *xLbl = [[UILabel alloc] initWithFrame:CGRectMake(sbW - 28.0f, (sbH - 18.0f) * 0.5f, 18.0f, 18.0f)];
        xLbl.backgroundColor = [UIColor clearColor];
        xLbl.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_MUTED_HEX, 1.0f);
        xLbl.font = [UIFont boldSystemFontOfSize:12.0f];
        xLbl.textAlignment = NSTextAlignmentCenter;
        xLbl.text = @"\u2715";
        xLbl.userInteractionEnabled = NO;
        [sb addSubview:xLbl];
        [xLbl release];

        _snackbarView = [sb retain];
        sb.alpha = 0.0f;
        sb.transform = CGAffineTransformMakeTranslation(0.0f, -18.0f);
        [host addSubview:sb];
        [host bringSubviewToFront:sb];

        [UIView animateWithDuration:0.28 delay:0.0 options:UIViewAnimationOptionCurveEaseOut animations:^{
            sb.alpha = 1.0f;
            sb.transform = CGAffineTransformIdentity;
        } completion:nil];

        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(3.2 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            if (_snackbarSeq == seq) {
                [self dismissSnackbarAnimated:YES];
            }
        });
        [tCopy release];
        [mCopy release];
    });
}

- (void)setHUDStatus:(NSString *)text duration:(NSTimeInterval)duration isError:(BOOL)isError {
    NSString *textCopy = text ? [[NSString alloc] initWithString:text] : nil;
    dispatch_async(dispatch_get_main_queue(), ^{
        if (_pillHidden) {
            [textCopy release];
            return;
        }
        [_hudStatusText release];
        _hudStatusText = textCopy;
        _hudStatusExpiry = CFAbsoluteTimeGetCurrent() + duration;
        _hudStatusIsError = isError;
        _hudStatusSeq += 1;
        NSUInteger seq = _hudStatusSeq;

        [self updateHUDPill];

        long delayMs = (long)((duration + 0.15) * 1000.0);
        if (delayMs < 10) delayMs = 10;
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)delayMs * (int64_t)NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
            if (_hudStatusSeq == seq) {
                [_hudStatusText release];
                _hudStatusText = nil;
                _hudStatusExpiry = 0.0;
                _hudStatusIsError = NO;
                [self updateHUDPill];
            }
        });
    });
}

- (void)updateHUDPill {
    dispatch_async(dispatch_get_main_queue(), ^{
        if (!_hudPill) return;
        BOOL hasStatus = (_hudStatusText.length > 0 && CFAbsoluteTimeGetCurrent() < _hudStatusExpiry);
        BOOL loggedIn = [self isLoggedIn];
        NSString *txt = hasStatus
            ? _hudStatusText
            : (loggedIn
                ? [NSString stringWithFormat:@"SFP · %ld PT", (long)_playtimePoints]
                : @"SFP · Sign In");
        [_hudPill setTitle:txt forState:UIControlStateNormal];

        UIColor *dotCol = nil;
        if (hasStatus && _hudStatusIsError) {
            _hudPill.layer.borderColor = SFPColorFromHex(SFP_M3_ON_ERROR_TONAL_HEX, 0.85f).CGColor;
            dotCol = SFPColorFromHex(SFP_M3_ON_ERROR_TONAL_HEX, 1.0f);
        } else if (hasStatus) {
            _hudPill.layer.borderColor = SFPColorFromHex(SFP_M3_ON_TERTIARY_TONAL_HEX, 0.85f).CGColor;
            dotCol = SFPColorFromHex(SFP_M3_ON_TERTIARY_TONAL_HEX, 1.0f);
        } else if (loggedIn) {
            _hudPill.layer.borderColor = SFPColorFromHex(SFP_M3_PRIMARY_HEX, 0.72f).CGColor;
            dotCol = SFPColorFromHex(SFP_M3_PRIMARY_HEX, 1.0f);
        } else {
            _hudPill.layer.borderColor = SFPColorFromHex(SFP_M3_ON_ERROR_TONAL_HEX, 0.75f).CGColor;
            dotCol = SFPColorFromHex(SFP_M3_ON_ERROR_TONAL_HEX, 1.0f);
        }
        if (_hudStatusDot && dotCol) {
            _hudStatusDot.backgroundColor = dotCol;
        }
        if (_hudDotHalo && dotCol) {
            _hudDotHalo.backgroundColor = [dotCol colorWithAlphaComponent:0.22f];
        }

        CGFloat targetW = hasStatus ? 198.0f : 140.0f;
        CGRect b = _hudPill.bounds;
        if (fabs((double)(b.size.width - targetW)) > 0.5 && _hudOverlay && !_isDraggingPill) {
            CGSize os = _hudOverlay.bounds.size;
            CGPoint baseC = [self basePillCenterInSize:os];
            BOOL onLeftHalf = (os.width > 0.0f && baseC.x < os.width * 0.5f);
            CGFloat shiftX = (targetW - 140.0f) * 0.5f;
            CGFloat newCenterX = onLeftHalf ? (baseC.x + shiftX) : (baseC.x - shiftX);
            CGFloat halfW = targetW * 0.5f + 6.0f;
            CGFloat halfH = b.size.height * 0.5f + 4.0f;
            CGFloat newCenterY = baseC.y;
            if (os.width > 0.0f) {
                newCenterX = MAX(halfW, MIN(os.width - halfW, newCenterX));
            }
            if (os.height > 0.0f) {
                newCenterY = MAX(halfH, MIN(os.height - halfH, newCenterY));
            }
            _hudPill.bounds = CGRectMake(0.0f, 0.0f, targetW, b.size.height);
            _hudPill.center = CGPointMake(newCenterX, newCenterY);
        }
        if (_hudPill.currentBackgroundImage == nil ||
            !CGSizeEqualToSize(_hudPill.currentBackgroundImage.size, _hudPill.bounds.size)) {
            SFPHUDPillApplyBackground(_hudPill);
        }

        _hudDimSeq += 1;
        NSUInteger dimSeq = _hudDimSeq;
        if (!hasStatus && loggedIn) {
            _hudPill.alpha = 1.0f;
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(6.0 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
                if (_hudDimSeq == dimSeq && _hudPill && !_pillHidden) {
                    BOOL stillHasStatus = (_hudStatusText.length > 0 && CFAbsoluteTimeGetCurrent() < _hudStatusExpiry);
                    if (!stillHasStatus && [self isLoggedIn]) {
                        [UIView animateWithDuration:0.35 animations:^{
                            _hudPill.alpha = 0.78f;
                        }];
                    }
                }
            });
        } else {
            [UIView animateWithDuration:0.15 animations:^{
                _hudPill.alpha = 1.0f;
            }];
        }
    });
}

- (void)hideHUDPill {
    _pillHidden = YES;
    _hudPill.hidden = YES;
    [_hudPill removeFromSuperview];
    [self syncHUDOverlayLayout];
}

- (void)setHUDPillHidden:(BOOL)hidden {
    dispatch_async(dispatch_get_main_queue(), ^{
        if (hidden) {
            [self hideHUDPill];
        } else {
            _pillHidden = NO;
            [self ensureHUDPill];
        }
    });
}

- (void)presentLoginFrom:(UIViewController *)presenter completion:(SFPLoginDoneBlock)done {
    dispatch_async(dispatch_get_main_queue(), ^{
        UIViewController *host = presenter ?: SFPTopViewController();
        if (!host) {
            if (done) done(NO);
            return;
        }
        SFPLoginViewController *vc = [[SFPLoginViewController alloc] initWithCompletion:done];
        vc.modalPresentationStyle = UIModalPresentationOverFullScreen;
        vc.modalTransitionStyle = UIModalTransitionStyleCrossDissolve;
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
        vc.modalPresentationStyle = UIModalPresentationOverFullScreen;
        vc.modalTransitionStyle = UIModalTransitionStyleCrossDissolve;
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

// Addon host extension registries
- (void)registerAddonPanelDelegate:(id<SFPAddonPanelDelegate>)delegate {
    if (!delegate) return;
    @synchronized (_panelDelegates) {
        if (![_panelDelegates containsObject:delegate]) {
            [_panelDelegates addObject:delegate];
        }
    }
}
- (NSArray *)panelDelegatesSnapshot {
    @synchronized (_panelDelegates) {
        return [NSArray arrayWithArray:_panelDelegates];
    }
}
- (void)registerWorldPayloadHandler:(SFPAddonWorldPayloadHandler)handler {
    if (!handler) return;
    SFPAddonWorldPayloadHandler cp = [handler copy];
    @synchronized (_worldHandlers) {
        [_worldHandlers addObject:cp];
    }
    [cp release];
}
- (void)registerHeartbeatTelemetryProvider:(SFPAddonTelemetryProvider)provider {
    if (!provider) return;
    SFPAddonTelemetryProvider cp = [provider copy];
    @synchronized (_telemetryProviders) {
        [_telemetryProviders addObject:cp];
    }
    [cp release];
}
- (void)registerNetworkTapHandler:(SFPAddonNetworkTapHandler)handler {
    if (!handler) return;
    SFPAddonNetworkTapHandler cp = [handler copy];
    @synchronized (_networkTapHandlers) {
        [_networkTapHandlers addObject:cp];
    }
    [cp release];
}
- (void)registerDevCommandHandler:(SFPAddonCommandHandler)handler {
    if (!handler) return;
    SFPAddonCommandHandler cp = [handler copy];
    @synchronized (_devCommandHandlers) {
        [_devCommandHandlers addObject:cp];
    }
    [cp release];
}
- (void)registerEngineBridgeWithSetter:(SFPAddonEngineVarSetter)setter
                              resetter:(SFPAddonEngineVarResetter)resetter
                               trigger:(SFPAddonEngineActionTrigger)trigger
                                reader:(SFPAddonEngineVarReader)reader {
    @synchronized (self) {
        [_engVarSetter release];
        _engVarSetter = setter ? [setter copy] : nil;
        [_engVarResetter release];
        _engVarResetter = resetter ? [resetter copy] : nil;
        [_engActionTrigger release];
        _engActionTrigger = trigger ? [trigger copy] : nil;
        [_engVarReader release];
        _engVarReader = reader ? [reader copy] : nil;
    }
}
- (BOOL)isEngineBridgeReady {
    @synchronized (self) {
        return (_engVarSetter != nil && _engActionTrigger != nil);
    }
}
- (BOOL)setEngineVar:(NSString *)name value:(double)value {
    SFPAddonEngineVarSetter fn = nil;
    @synchronized (self) { fn = [[_engVarSetter copy] autorelease]; }
    return fn ? fn(name, value) : NO;
}
- (BOOL)resetEngineVar:(NSString *)name {
    SFPAddonEngineVarResetter fn = nil;
    @synchronized (self) { fn = [[_engVarResetter copy] autorelease]; }
    return fn ? fn(name) : NO;
}
- (BOOL)triggerEngineAction:(NSString *)name {
    SFPAddonEngineActionTrigger fn = nil;
    @synchronized (self) { fn = [[_engActionTrigger copy] autorelease]; }
    return fn ? fn(name) : NO;
}
- (BOOL)readEngineVar:(NSString *)name value:(double *)outVal min:(double *)outMin max:(double *)outMax {
    SFPAddonEngineVarReader fn = nil;
    @synchronized (self) { fn = [[_engVarReader copy] autorelease]; }
    return fn ? fn(name, outVal, outMin, outMax) : NO;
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

            NSLog(@"[SFPPrivateCore] Redeemed %@ for %ld PT (remaining: %ld PT, tx=%@)",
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
                    ?: (err ? [err localizedDescription] : @"Purchase failed.");
                SFPShowAlert(@"Playtime Store", msg);
            }
            NSError *txErr = [NSError errorWithDomain:SKErrorDomain code:SKErrorPaymentCancelled userInfo:nil];
            [tx updateState:SKPaymentTransactionStateFailed txId:@"sfp-tx-failed" receipt:nil error:txErr];
            [self deliverTransaction:tx onQueue:queue];
        }
        [tokCopy release];
    }];
}

- (void)handleStoreAddPayment:(SKPayment *)payment queue:(SKPaymentQueue *)queue {
    if (!payment) return;
    if ([self isLoggedIn]) {
        [self executeStorePurchaseForPayment:payment queue:queue];
        return;
    }
    SKPayment *payCopy = [payment retain];
    SKPaymentQueue *qCopy = [queue retain];
    [self presentLoginFrom:nil completion:^(BOOL loggedIn) {
        if (loggedIn) {
            [self executeStorePurchaseForPayment:payCopy queue:qCopy];
        } else {
            NSError *cancelErr = [NSError errorWithDomain:SKErrorDomain code:SKErrorPaymentCancelled userInfo:nil];
            SFPPlaytimeTransaction *tx = [[[SFPPlaytimeTransaction alloc]
                initWithPayment:payCopy
                          state:SKPaymentTransactionStateFailed
                           txId:@"sfp-tx-cancelled"
                        receipt:nil
                          error:cancelErr] autorelease];
            [self deliverTransaction:tx onQueue:qCopy];
        }
        [payCopy release];
        [qCopy release];
    }];
}

- (void)handleStoreRestoreOnQueue:(SKPaymentQueue *)queue {
    if (![self isLoggedIn]) {
        [self presentLoginFrom:nil completion:^(BOOL loggedIn) {
            NSArray *obsCopy = nil;
            @synchronized (_storeObservers) {
                obsCopy = [[NSArray alloc] initWithArray:_storeObservers];
            }
            for (id<SKPaymentTransactionObserver> obs in obsCopy) {
                if (loggedIn && [obs respondsToSelector:@selector(paymentQueueRestoreCompletedTransactionsFinished:)]) {
                    [obs paymentQueueRestoreCompletedTransactionsFinished:queue];
                } else if (!loggedIn && [obs respondsToSelector:@selector(paymentQueue:restoreCompletedTransactionsFailedWithError:)]) {
                    NSError *err = [NSError errorWithDomain:SKErrorDomain code:SKErrorPaymentCancelled userInfo:nil];
                    [obs paymentQueue:queue restoreCompletedTransactionsFailedWithError:err];
                }
            }
            [obsCopy release];
        }];
        return;
    }
    [self requestPath:@"/private/store/restore"
               method:@"POST"
                 body:[NSDictionary dictionaryWithObject:([self authToken] ?: @"") forKey:@"token"]
           completion:^(NSDictionary *json, NSError *err) {
        (void)json;
        (void)err;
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
    }];
}

@end

// ============================================================================
// SFPAddonHost Public Bridge Implementation
// ============================================================================
@implementation SFPAddonHost
+ (instancetype)shared {
    static SFPAddonHost *host = nil;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        host = [[SFPAddonHost alloc] init];
    });
    return host;
}
+ (NSInteger)addonAPIVersion { return SFP_ADDON_API_VERSION; }

- (NSString *)serverURL { return [[SFPPrivateManager shared] serverURL]; }
- (NSString *)authToken { return [[SFPPrivateManager shared] authToken]; }
- (NSInteger)accountID { return [[SFPPrivateManager shared] accountID]; }
- (NSString *)username { return [[SFPPrivateManager shared] username]; }
- (NSString *)displayName { return [[SFPPrivateManager shared] displayName]; }
- (NSString *)userRole { return [[SFPPrivateManager shared] userRole]; }
- (BOOL)isDevUser { return [[SFPPrivateManager shared] isDevUser]; }
- (BOOL)isAdminUser { return [[SFPPrivateManager shared] isAdminUser]; }
- (NSArray *)loadedPluginsInfo { return [[SFPPrivateManager shared] loadedPluginsInfo]; }
- (BOOL)isPluginEnabled:(NSString *)pluginId { return [[SFPPrivateManager shared] isPluginEnabled:pluginId]; }
- (void)setPluginId:(NSString *)pluginId enabled:(BOOL)enabled { [[SFPPrivateManager shared] setPluginId:pluginId enabled:enabled]; }
- (void)resetPluginCrashStrike:(NSString *)pluginId { [[SFPPrivateManager shared] resetPluginCrashStrike:pluginId]; }
- (NSString *)deviceKey { return [[SFPPrivateManager shared] devDeviceIdentifier]; }
- (BOOL)isLoggedIn { return [[SFPPrivateManager shared] isLoggedIn]; }
- (UIWindow *)mainWindow { return SFPMainAppWindow(); }
- (UIView *)hudOverlayView { return [[SFPPrivateManager shared] hudOverlayView]; }
- (UIViewController *)topViewController { return SFPTopViewController(); }
- (NSUInteger)binarySlide { return (NSUInteger)sSFPBinarySlide; }
- (int)ncpu { return sSFPEngineNCPU; }
- (unsigned long long)physMem { return (unsigned long long)sSFPEnginePhysMem; }
- (NSValue *)msHookFunctionPtr {
    SFPMSHookFunctionFn fn = SFPResolveMSHookFunction();
    return fn ? [NSValue valueWithPointer:(const void *)fn] : nil;
}

- (void)recordBreadcrumbCategory:(NSString *)category detail:(NSString *)detail {
    SFPRecordBreadcrumbC(category ? [category UTF8String] : "addon",
                         detail ? [detail UTF8String] : "");
}
- (void)sendJSONToPath:(NSString *)path
                method:(NSString *)method
                  body:(NSDictionary *)body
            completion:(SFPAddonJSONCallback)completion {
    [[SFPPrivateManager shared] requestPath:path method:method body:body completion:completion];
}
- (void)presentViewController:(UIViewController *)vc {
    if (!vc) return;
    dispatch_async(dispatch_get_main_queue(), ^{
        UIViewController *top = SFPTopViewController();
        if (top) {
            [top presentViewController:vc animated:YES completion:nil];
        }
    });
}
- (void)showToastOrAlertTitle:(NSString *)title message:(NSString *)message {
    [[SFPPrivateManager shared] showSnackbarTitle:title message:message isError:NO];
}
- (void)setHUDStatus:(NSString *)text duration:(NSTimeInterval)duration isError:(BOOL)isError {
    [[SFPPrivateManager shared] setHUDStatus:text duration:duration isError:isError];
}
- (void)setHUDPillHidden:(BOOL)hidden {
    [[SFPPrivateManager shared] setHUDPillHidden:hidden];
}
- (void)requestWorldSyncNow {
    [[SFPPrivateManager shared] fetchWorldSync];
}
- (void)attachHUDOverlaySubview:(UIView *)view {
    [[SFPPrivateManager shared] attachHUDOverlaySubview:view];
}
- (void)syncHUDOverlayLayout {
    dispatch_async(dispatch_get_main_queue(), ^{
        [[SFPPrivateManager shared] syncHUDOverlayLayout];
    });
}

- (void)registerAddonPanelDelegate:(id<SFPAddonPanelDelegate>)delegate {
    [[SFPPrivateManager shared] registerAddonPanelDelegate:delegate];
}
- (void)registerWorldPayloadHandler:(SFPAddonWorldPayloadHandler)handler {
    [[SFPPrivateManager shared] registerWorldPayloadHandler:handler];
}
- (void)registerHeartbeatTelemetryProvider:(SFPAddonTelemetryProvider)provider {
    [[SFPPrivateManager shared] registerHeartbeatTelemetryProvider:provider];
}
- (void)registerNetworkTapHandler:(SFPAddonNetworkTapHandler)handler {
    [[SFPPrivateManager shared] registerNetworkTapHandler:handler];
}
- (void)registerDevCommandHandler:(SFPAddonCommandHandler)handler {
    [[SFPPrivateManager shared] registerDevCommandHandler:handler];
}
- (void)registerEngineBridgeWithSetter:(SFPAddonEngineVarSetter)setter
                              resetter:(SFPAddonEngineVarResetter)resetter
                               trigger:(SFPAddonEngineActionTrigger)trigger
                                reader:(SFPAddonEngineVarReader)reader {
    [[SFPPrivateManager shared] registerEngineBridgeWithSetter:setter
                                                      resetter:resetter
                                                       trigger:trigger
                                                        reader:reader];
}
- (BOOL)isEngineBridgeReady {
    return [[SFPPrivateManager shared] isEngineBridgeReady];
}
- (BOOL)setEngineVar:(NSString *)name value:(double)value {
    return [[SFPPrivateManager shared] setEngineVar:name value:value];
}
- (BOOL)resetEngineVar:(NSString *)name {
    return [[SFPPrivateManager shared] resetEngineVar:name];
}
- (BOOL)triggerEngineAction:(NSString *)name {
    return [[SFPPrivateManager shared] triggerEngineAction:name];
}
- (BOOL)readEngineVar:(NSString *)name value:(double *)outVal min:(double *)outMin max:(double *)outMax {
    return [[SFPPrivateManager shared] readEngineVar:name value:outVal min:outMin max:outMax];
}
@end

// ============================================================================
// Category Swizzles — StoreKit, DataPush DLC & Price Formatter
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
                    NSLog(@"[SFPPrivateCore] Cleared stale %@ to prevent stuck Post-Lv10 404 update loop", full);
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
        if (SFPHasDownloadedDataPushDLC()) {
            NSLog(@"[SFPPrivateCore] EnableDLC -> NO (DataPush DLC mounted on disk)");
            return @"NO";
        }
        NSLog(@"[SFPPrivateCore] EnableDLC -> passthrough YES (waiting for DataPush manifest_400 download)");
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
        (void)err;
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
        (void)friendIDs;
        (void)err;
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
// Dead Ad/Analytics/Crashlytics SDK Neutering & Core Safety Guard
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
    NSLog(@"[SFPPrivateCore] Neutered %d dead ad/analytics/crash SDK classes.", count);
    return count;
}

// 64-byte 16-byte-aligned scratch sink for unmapped v119 animation channels (slotIdx < 0 or out-of-bounds).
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

// ============================================================================
// Direct server mode: send the game's EA traffic to the configured server URL
// ============================================================================
// With a server URL such as http://fp.idobyte.com or http://192.168.1.10 the
// game needs no DNS changes and no CA certificate: every request for an EA
// host is rewritten to <server URL> + <original path and query>, the same way
// the Android client does it. The server answers direct requests with URLs on
// its own host. A server URL that is itself an EA host (the old default
// http://cdn.skum.eamobile.com) keeps the DNS mode: nothing is rewritten.
//
// Covered paths:
//  - the engine's HTTP client (CFHTTPMessageCreateRequest +
//    CFReadStreamCreateForHTTPRequest, Thumb code around 0x00c68fda)
//  - EA Nimble / Synergy (NSURLRequest / NSMutableURLRequest)
//  - gethostbyname for EA hosts
// The engine puts SSL settings on HTTPS streams; a stream redirected to http
// must not get them. Its own trust check (0x00c697a0) skips evaluation when the
// stream has no peer trust, so plain http is accepted. A redirected https
// stream keeps its settings minus the EA peer name, so the certificate is
// checked against the server's own name.
static const char *const kSFPEAHostSuffixes[] = {
    "cloudcell.com", "eamobile.com", "ea.com", "tnt-ea.com", "firemonkeys.com",
    "firemonkeys.com.au", "firemonkeys.akamaized.net", "eamobile-a.akamaihd.net",
    "popcap.com", "glulive.com", "ea-mct-live.com", NULL,
};

static NSString * volatile sSFPRedirectBase = nil;     // "http://fp.idobyte.com" (no trailing /)
static NSString * volatile sSFPRedirectScheme = nil;   // "http" / "https"
static NSString * volatile sSFPRedirectHost = nil;     // lowercased host, no port
static NSString * volatile sSFPRedirectHostHdr = nil;  // host[:port] for the Host header
static char sSFPRedirectHostC[256];
static volatile int32_t sSFPRedirectCount = 0;

static BOOL SFPHostIsEAHostC(const char *host) {
    if (!host || !*host) return NO;
    size_t hl = strlen(host);
    for (int i = 0; kSFPEAHostSuffixes[i]; i++) {
        const char *suf = kSFPEAHostSuffixes[i];
        size_t sl = strlen(suf);
        if (hl < sl || strcasecmp(host + hl - sl, suf) != 0) continue;
        if (hl == sl || host[hl - sl - 1] == '.') return YES;
    }
    return NO;
}

static BOOL SFPHostIsEAHost(NSString *host) {
    return host.length > 0 && SFPHostIsEAHostC([host UTF8String]);
}

// Recomputes the redirect from the server URL. Old values are leaked on
// purpose: hooks on other threads may still hold them, and changes are rare.
static void SFPUpdateServerRedirect(NSString *serverURL) {
    NSURL *u = serverURL.length ? [NSURL URLWithString:serverURL] : nil;
    NSString *scheme = [[u scheme] lowercaseString];
    NSString *host = [[u host] lowercaseString];
    BOOL direct = host.length > 0 && host.length < sizeof(sSFPRedirectHostC) && !SFPHostIsEAHost(host) &&
                  ([scheme isEqualToString:@"http"] || [scheme isEqualToString:@"https"]);
    if (!direct) {
        sSFPRedirectBase = nil;
        OSMemoryBarrier();
        SFPRecordBreadcrumbC("redirect", "off (DNS mode)");
        return;
    }
    NSNumber *port = [u port];
    NSString *hostHdr = port ? [NSString stringWithFormat:@"%@:%@", host, port] : host;
    sSFPRedirectBase = nil;
    OSMemoryBarrier();
    strlcpy(sSFPRedirectHostC, [host UTF8String], sizeof(sSFPRedirectHostC));
    sSFPRedirectScheme = [scheme copy];
    sSFPRedirectHost = [host copy];
    sSFPRedirectHostHdr = [hostHdr copy];
    OSMemoryBarrier();
    sSFPRedirectBase = [[NSString alloc] initWithFormat:@"%@://%@", scheme, hostHdr];
    OSMemoryBarrier();
    SFPRecordBreadcrumbC("redirect", [sSFPRedirectBase UTF8String]);
}

// The redirected URL for `url`, or nil to leave it alone. EA hosts move to the
// server; URLs already on the server host get the server's scheme (the server
// may advertise https:// URLs that old iOS cannot verify).
static NSURL *SFPRedirectedURL(NSURL *url) {
    NSString *base = sSFPRedirectBase;
    if (!base || !url) return nil;
    NSString *scheme = [[url scheme] lowercaseString];
    if (![scheme isEqualToString:@"http"] && ![scheme isEqualToString:@"https"]) return nil;
    NSString *host = [[url host] lowercaseString];
    BOOL ea = SFPHostIsEAHost(host);
    if (!ea && !([host isEqualToString:sSFPRedirectHost] && ![scheme isEqualToString:sSFPRedirectScheme])) return nil;
    NSString *abs = [url absoluteString];
    NSRange sep = [abs rangeOfString:@"://"];
    if (sep.location == NSNotFound) return nil;
    NSUInteger from = sep.location + sep.length;
    NSRange tail = [abs rangeOfCharacterFromSet:[NSCharacterSet characterSetWithCharactersInString:@"/?#"]
                                        options:0
                                          range:NSMakeRange(from, abs.length - from)];
    NSString *rest = (tail.location == NSNotFound) ? @"/" : [abs substringFromIndex:tail.location];
    if (![rest hasPrefix:@"/"]) rest = [@"/" stringByAppendingString:rest];
    NSURL *out = [NSURL URLWithString:[base stringByAppendingString:rest]];
    if (out && ea && OSAtomicIncrement32(&sSFPRedirectCount) <= 3) {
        char msg[160];
        snprintf(msg, sizeof(msg), "%s -> %s", [host UTF8String], [base UTF8String]);
        SFPRecordBreadcrumbC("redirect", msg);
    }
    return out;
}

// --- Engine HTTP client (CFNetwork) ----------------------------------------
typedef CFTypeRef SFPHTTPMsgRef;
typedef SFPHTTPMsgRef (*SFPCFHTTPMessageCreateRequestFn)(CFAllocatorRef, CFStringRef, CFURLRef, CFStringRef);
typedef CFReadStreamRef (*SFPCFReadStreamCreateForHTTPRequestFn)(CFAllocatorRef, SFPHTTPMsgRef);
typedef CFURLRef (*SFPCFHTTPMessageCopyRequestURLFn)(SFPHTTPMsgRef);
typedef void (*SFPCFHTTPMessageSetHeaderFieldValueFn)(SFPHTTPMsgRef, CFStringRef, CFStringRef);
typedef Boolean (*SFPCFReadStreamSetPropertyFn)(CFReadStreamRef, CFStringRef, CFTypeRef);
typedef void (*SFPCFReadStreamCloseFn)(CFReadStreamRef);
typedef struct hostent *(*SFPGetHostByNameFn)(const char *);

static SFPCFHTTPMessageCreateRequestFn sOrigCFHTTPMessageCreateRequest = NULL;
static SFPCFReadStreamCreateForHTTPRequestFn sOrigCFReadStreamCreateForHTTPRequest = NULL;
static SFPCFHTTPMessageCopyRequestURLFn sSFPCopyRequestURL = NULL;
static SFPCFHTTPMessageSetHeaderFieldValueFn sOrigCFHTTPMessageSetHeaderFieldValue = NULL;
static SFPCFReadStreamSetPropertyFn sOrigCFReadStreamSetProperty = NULL;
static SFPCFReadStreamCloseFn sOrigCFReadStreamClose = NULL;
static SFPGetHostByNameFn sOrigGetHostByName = NULL;
static CFStringRef sSFPKeySSLSettings = NULL;
static CFStringRef sSFPKeySocketSecurityLevel = NULL;
static CFStringRef sSFPKeySSLPeerName = NULL;

// Streams created for redirected requests (fixed table; a slot is cleared on close)
#define SFP_REDIRECT_STREAM_SLOTS 64
static CFReadStreamRef sSFPRedirectStreams[SFP_REDIRECT_STREAM_SLOTS];
static pthread_mutex_t sSFPRedirectStreamLock = PTHREAD_MUTEX_INITIALIZER;

static void SFPRedirectStreamMark(CFReadStreamRef s, BOOL redirected) {
    if (!s) return;
    pthread_mutex_lock(&sSFPRedirectStreamLock);
    int freeSlot = -1;
    for (int i = 0; i < SFP_REDIRECT_STREAM_SLOTS; i++) {
        if (sSFPRedirectStreams[i] == s) {
            if (!redirected) sSFPRedirectStreams[i] = NULL;
            pthread_mutex_unlock(&sSFPRedirectStreamLock);
            return;
        }
        if (freeSlot < 0 && sSFPRedirectStreams[i] == NULL) freeSlot = i;
    }
    if (redirected) {
        static int sNext = 0;
        if (freeSlot < 0) freeSlot = (sNext++) % SFP_REDIRECT_STREAM_SLOTS;  // oldest-ish slot
        sSFPRedirectStreams[freeSlot] = s;
    }
    pthread_mutex_unlock(&sSFPRedirectStreamLock);
}

static BOOL SFPRedirectStreamIsMarked(CFReadStreamRef s) {
    BOOL found = NO;
    pthread_mutex_lock(&sSFPRedirectStreamLock);
    for (int i = 0; i < SFP_REDIRECT_STREAM_SLOTS && !found; i++) found = (sSFPRedirectStreams[i] == s);
    pthread_mutex_unlock(&sSFPRedirectStreamLock);
    return found;
}

static SFPHTTPMsgRef sfp_CFHTTPMessageCreateRequest(CFAllocatorRef alloc, CFStringRef method, CFURLRef url,
                                                   CFStringRef version) {
    if (sSFPRedirectBase && url) {
        @autoreleasepool {
            NSURL *r = SFPRedirectedURL((NSURL *)url);
            if (r) return sOrigCFHTTPMessageCreateRequest(alloc, method, (CFURLRef)r, version);
        }
    }
    return sOrigCFHTTPMessageCreateRequest(alloc, method, url, version);
}

static CFReadStreamRef sfp_CFReadStreamCreateForHTTPRequest(CFAllocatorRef alloc, SFPHTTPMsgRef msg) {
    CFReadStreamRef s = sOrigCFReadStreamCreateForHTTPRequest(alloc, msg);
    if (!s) return s;
    BOOL onServer = NO;
    NSString *host = sSFPRedirectHost;
    if (sSFPRedirectBase && host && sSFPCopyRequestURL && msg) {
        CFURLRef u = sSFPCopyRequestURL(msg);
        if (u) {
            CFStringRef h = CFURLCopyHostName(u);
            if (h) {
                onServer = (CFStringCompare(h, (CFStringRef)host, kCFCompareCaseInsensitive) == kCFCompareEqualTo);
                CFRelease(h);
            }
            CFRelease(u);
        }
    }
    SFPRedirectStreamMark(s, onServer);
    return s;
}

static void sfp_CFHTTPMessageSetHeaderFieldValue(SFPHTTPMsgRef msg, CFStringRef field, CFStringRef value) {
    NSString *hdr = sSFPRedirectHostHdr;
    if (sSFPRedirectBase && hdr && field && value &&
        CFStringCompare(field, CFSTR("Host"), kCFCompareCaseInsensitive) == kCFCompareEqualTo) {
        @autoreleasepool {
            NSString *v = (NSString *)value;
            NSRange colon = [v rangeOfString:@":"];
            NSString *bare = colon.location == NSNotFound ? v : [v substringToIndex:colon.location];
            if (SFPHostIsEAHost(bare)) value = (CFStringRef)hdr;
        }
    }
    sOrigCFHTTPMessageSetHeaderFieldValue(msg, field, value);
}

static Boolean sfp_CFReadStreamSetProperty(CFReadStreamRef s, CFStringRef key, CFTypeRef value) {
    if (key && sSFPRedirectBase &&
        ((sSFPKeySSLSettings && CFEqual(key, sSFPKeySSLSettings)) ||
         (sSFPKeySocketSecurityLevel && CFEqual(key, sSFPKeySocketSecurityLevel))) &&
        SFPRedirectStreamIsMarked(s)) {
        if (![sSFPRedirectScheme isEqualToString:@"https"]) return true;  // plain http: no TLS at all
        if (CFEqual(key, sSFPKeySSLSettings) && value && sSFPKeySSLPeerName &&
            CFGetTypeID(value) == CFDictionaryGetTypeID()) {
            CFMutableDictionaryRef d = CFDictionaryCreateMutableCopy(kCFAllocatorDefault, 0, (CFDictionaryRef)value);
            if (d) {
                CFDictionaryRemoveValue(d, sSFPKeySSLPeerName);
                Boolean ok = sOrigCFReadStreamSetProperty(s, key, d);
                CFRelease(d);
                return ok;
            }
        }
    }
    return sOrigCFReadStreamSetProperty(s, key, value);
}

static void sfp_CFReadStreamClose(CFReadStreamRef s) {
    SFPRedirectStreamMark(s, NO);
    sOrigCFReadStreamClose(s);
}

static struct hostent *sfp_gethostbyname(const char *name) {
    if (sSFPRedirectBase && SFPHostIsEAHostC(name)) return sOrigGetHostByName(sSFPRedirectHostC);
    return sOrigGetHostByName(name);
}

static void SFPInstallServerRedirect(void) {
    NSString *saved = [[NSUserDefaults standardUserDefaults] stringForKey:kSFPPrefServerURL];
    SFPUpdateServerRedirect(saved.length ? saved : kSFPDefaultServerURL);

    SFPMSHookFunctionFn hookFn = SFPResolveMSHookFunction();
    if (!hookFn) return;
    CFStringRef *k;
    if ((k = (CFStringRef *)dlsym(RTLD_DEFAULT, "kCFStreamPropertySSLSettings"))) sSFPKeySSLSettings = *k;
    if ((k = (CFStringRef *)dlsym(RTLD_DEFAULT, "kCFStreamPropertySocketSecurityLevel"))) sSFPKeySocketSecurityLevel = *k;
    if ((k = (CFStringRef *)dlsym(RTLD_DEFAULT, "kCFStreamSSLPeerName"))) sSFPKeySSLPeerName = *k;
    sSFPCopyRequestURL = (SFPCFHTTPMessageCopyRequestURLFn)dlsym(RTLD_DEFAULT, "CFHTTPMessageCopyRequestURL");

    struct { const char *sym; void *repl; void **orig; } hooks[] = {
        {"CFHTTPMessageCreateRequest", (void *)sfp_CFHTTPMessageCreateRequest, (void **)&sOrigCFHTTPMessageCreateRequest},
        {"CFReadStreamCreateForHTTPRequest", (void *)sfp_CFReadStreamCreateForHTTPRequest, (void **)&sOrigCFReadStreamCreateForHTTPRequest},
        {"CFHTTPMessageSetHeaderFieldValue", (void *)sfp_CFHTTPMessageSetHeaderFieldValue, (void **)&sOrigCFHTTPMessageSetHeaderFieldValue},
        {"CFReadStreamSetProperty", (void *)sfp_CFReadStreamSetProperty, (void **)&sOrigCFReadStreamSetProperty},
        {"CFReadStreamClose", (void *)sfp_CFReadStreamClose, (void **)&sOrigCFReadStreamClose},
        {"gethostbyname", (void *)sfp_gethostbyname, (void **)&sOrigGetHostByName},
    };
    int n = 0;
    for (size_t i = 0; i < sizeof(hooks) / sizeof(hooks[0]); i++) {
        void *sym = dlsym(RTLD_DEFAULT, hooks[i].sym);
        if (sym) {
            hookFn(sym, hooks[i].repl, hooks[i].orig);
            if (*hooks[i].orig) n++;
        }
    }
    SFPSwizzleInstance([NSURLRequest class], @selector(initWithURL:cachePolicy:timeoutInterval:),
                       @selector(sfp_initWithURL:cachePolicy:timeoutInterval:));
    SFPSwizzleInstance([NSMutableURLRequest class], @selector(setURL:), @selector(sfp_setURL:));
    char msg[48];
    snprintf(msg, sizeof(msg), "hooks=%d/6", n);
    SFPRecordBreadcrumbC("redirect", msg);
}

@implementation NSURLRequest (SFPServerRedirect)
- (id)sfp_initWithURL:(NSURL *)url cachePolicy:(NSURLRequestCachePolicy)policy timeoutInterval:(NSTimeInterval)timeout {
    NSURL *r = SFPRedirectedURL(url);
    return [self sfp_initWithURL:(r ?: url) cachePolicy:policy timeoutInterval:timeout];
}
@end

@implementation NSMutableURLRequest (SFPServerRedirect)
- (void)sfp_setURL:(NSURL *)url {
    NSURL *r = SFPRedirectedURL(url);
    [self sfp_setURL:(r ?: url)];
}
@end

static void SFPInstallCoreAnimGuard(NSString *bundleID) {
    if (!bundleID || ![bundleID hasPrefix:@"com.ea.sims3"]) return;
    const struct mach_header *mh = _dyld_get_image_header(0);
    if (!mh || mh->magic != MH_MAGIC || mh->cputype != CPU_TYPE_ARM) return;

    uintptr_t slide = (uintptr_t)_dyld_get_image_vmaddr_slide(0);
    sSFPBinarySlide = slide;

    SFPMSHookFunctionFn hookFn = SFPResolveMSHookFunction();
    if (!hookFn) return;

    uintptr_t addrAnimSlot = slide + 0x00e61dd0UL;
    const uint32_t *animInsns = (const uint32_t *)addrAnimSlot;
    if (animInsns[0] == 0xe590200cU && animInsns[1] == 0xe5900020U &&
        animInsns[2] == 0xe59220ccU && animInsns[3] == 0xe7921101U &&
        animInsns[4] == 0xe0800001U && animInsns[5] == 0xe12fff1eU) {
        hookFn((void *)addrAnimSlot, (void *)sfp_AnimGetSlotBuffer, (void **)&sOrigAnimGetSlot);
        NSLog(@"[SFPPrivateCore] Animation channel slot bounds guard installed at 0x00e61dd0.");
    }
}

// ============================================================================
// Core Tweak Entry Point
// ============================================================================
__attribute__((constructor))
static void SFPPrivateCoreInitialize(void) {
    NSAutoreleasePool *pool = [[NSAutoreleasePool alloc] init];
    if (getenv("SFP_PRIVATE_CORE_LOADED") != NULL) {
        NSLog(@"[SFPPrivateCore] Already loaded in process; skipping duplicate initialization.");
        [pool drain];
        return;
    }
    setenv("SFP_PRIVATE_CORE_LOADED", "1", 1);
    sSFPLaunchTime = CFAbsoluteTimeGetCurrent();
    SFPInitHardwareCaps();

    NSString *bid = [[NSBundle mainBundle] bundleIdentifier];
    SFPInstallCrashHandlers();
    SFPRecordBreadcrumbC("core_init", [bid UTF8String] ?: "app");
    sSFPClearedDLCStateCount = SFPClearStaleDLCStateFiles();
    BOOL dlcReady = SFPHasDownloadedDataPushDLC();
    NSLog(@"[SFPPrivateCore] Boot DLC check: ready=%d cleared_dlc_state=%d",
          (int)dlcReady, sSFPClearedDLCStateCount);
    NSLog(@"[SFPPrivateCore] Initializing v%s (iOS 8.0+) inside %@ (ncpu=%d mem=%lluMB)",
          SFP_TWEAK_VERSION, bid, sSFPEngineNCPU, (unsigned long long)(sSFPEnginePhysMem >> 20));

    sSFPMainBundle = [[NSBundle mainBundle] retain];

    // 0. Direct server mode (EA hosts -> configured server URL), before the game makes requests
    SFPInstallServerRedirect();

    // 1. Price formatter, EnableDLC unlock, App Store receipt URL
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

    // 4. Dead SDK neutering & v119 animation bounds safety guard
    SFPDisableDeadSDKs();
    SFPInstallCoreAnimGuard(bid);
    SFPRefreshCrashMetadataSnapshot();

    // 5. Initialize core manager + addon host, broadcast availability, and load dynamic plugins
    [SFPPrivateManager shared];
    SFPAddonHost *host = [SFPAddonHost shared];
    [[NSNotificationCenter defaultCenter] postNotificationName:kSFPPrivateCoreDidInitNotification object:host];
    [[SFPPrivateManager shared] loadExternalPlugins];
    NSLog(@"[SFPPrivateCore] Core hooks installed cleanly.");
    [pool drain];
}
