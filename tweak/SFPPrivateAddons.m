/*
 * SFPPrivateAddons.m — Modular Addon Feature Pack for SFPPrivateCore (iOS 8.0+ / armv7).
 *
 * Features (modular & isolated from Core login/saves/store):
 *   1. Adaptive 30/60 FPS (`CADisplayLink` + `EAGLContext presentRenderbuffer:`)
 *   2. Native Live Performance Graph HUD (`SFPPerfGraphView`)
 *   3. Server-Synced Live World Weather (`WeatherSystem::GetLotWeather` / `GetLotTimeOfDay`)
 *      with Town-Map-safe live reload gating (never wipes Town Map revenue collection icons)
 *   4. Retina-safe GL Resolution Scaler (opt-in only, preserves native 2.0x on iPad 4),
 *      Turbo Mode & VRAM Saver
 *   5. Dev Lab (`SFPDevLabViewController`), CFNetwork Live I/O Tap & Universal Engine Manipulator
 *   6. Boot-crash safe-mode guard (`sfp_addons_boot_strikes`) so Core always survives
 */

#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#import <QuartzCore/QuartzCore.h>
#import <objc/runtime.h>
#import <dlfcn.h>
#import <libkern/OSAtomic.h>
#import <mach/mach.h>
#import <mach/mach_time.h>
#import <mach-o/dyld.h>
#import <mach-o/loader.h>
#import <math.h>
#import <pthread.h>
#import <stdio.h>
#import <stdlib.h>
#import <string.h>
#import <sys/sysctl.h>
#import <time.h>
#import <unistd.h>

#import "SFPAddonAPI.h"
#import "SFPTheme.h"

#define SFP_ADDONS_BUILD_VERSION "2.5.4"

static NSString *const kSFPPref60FPS        = @"sfp_pref_60fps";
static NSString *const kSFPPrefVRAMSaver    = @"sfp_pref_vram_saver";
static NSString *const kSFPPrefPerfGraph    = @"sfp_pref_perf_graph";
static NSString *const kSFPPrefTurboMode    = @"sfp_pref_turbo_mode";
static NSString *const kSFPPrefRenderScale  = @"sfp_pref_render_scale";
static NSString *const kSFPPrefBootStrikes  = @"sfp_addons_boot_strikes";
static NSString *const kSFPPrefPerfLogger   = @"sfp_pref_perf_logger";
static NSString *const kSFPPrefUIFastPath   = @"sfp_pref_ui_fastpath";

// ============================================================================
// Pure-C String / Memory Helpers
// ============================================================================
static BOOL SFPCStringEqual(const char *a, const char *b) {
    if (!a || !b) return NO;
    while (*a && (*a == *b)) {
        a++;
        b++;
    }
    return (*a == *b);
}

static BOOL SFPStartsWith(const char *s, const char *prefix) {
    if (!s || !prefix) return NO;
    while (*prefix) {
        if (*s++ != *prefix++) return NO;
    }
    return YES;
}

static void SFPZeroMem(void *ptr, size_t n) {
    volatile uint8_t *p = (volatile uint8_t *)ptr;
    for (size_t i = 0; i < n; i++) p[i] = 0;
}

static void SFPCopyMem(void *dst, const void *src, size_t n) {
    volatile uint8_t *d = (volatile uint8_t *)dst;
    const volatile uint8_t *s = (const volatile uint8_t *)src;
    for (size_t i = 0; i < n; i++) d[i] = s[i];
}

static void SFPSafeStrCopy(char *dst, const char *src, size_t cap) {
    if (!dst || cap == 0) return;
    if (!src) { dst[0] = '\0'; return; }
    size_t i = 0;
    while (i + 1 < cap && src[i] != '\0') {
        dst[i] = src[i];
        i++;
    }
    dst[i] = '\0';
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

// ============================================================================
// Forward Declarations & Global State
// ============================================================================
static BOOL sSFPAddonsSafeMode = NO;
static int sSFPEngineNCPU = 1;
static uint64_t sSFPEnginePhysMem = 0;
static char sDeviceModel[64] = "unknown";
static char sIOSVersion[32] = "";
static CFAbsoluteTime sSFPLaunchTime = 0.0;

static CADisplayLink *sSFPTrackedDisplayLink = nil;
static CADisplayLink *sSFPPerfFallbackLink = nil;
static volatile BOOL sSFP60FPSEnabled = NO;
static volatile int32_t sSFPCachedVramMode = -1;
static volatile int32_t sSFPCachedTurboMode = -1;
static volatile int32_t sSFPCachedRenderScale = -1;
static float sSFPNativeScreenScale = 0.0f;
static Class sSFPEAGLLayerClass = Nil;
static double sSFPFramePaceLastPresent = 0.0;
static pthread_mutex_t sSFPDisplayLinkLock = PTHREAD_MUTEX_INITIALIZER;

@class SFPAddonsManager;
static SFPAddonHost *SFPHost(void);
static BOOL SFPIs60FPSEnabled(void);
static void SFPSet60FPSEnabled(BOOL enabled);
static BOOL SFPIsPerfGraphEnabled(void);
static void SFPSetPerfGraphEnabled(BOOL enabled);
static int  SFPVramSaverMode(void);
static BOOL SFPComputeEffectiveDiscardMips(void);
static void SFPSetVramSaverMode(int mode);
static int  SFPTurboMode(void);
static BOOL SFPComputeEffectiveTurboMode(void);
static void SFPSetTurboMode(int mode);
static int  SFPRenderScaleMode(void);
static float SFPEffectiveContentScaleFloat(void);
static void SFPSetRenderScaleMode(int mode);
static float SFPGetNativeScreenScale(void);
static BOOL SFPEngineHooksActive(void);
static NSString *SFPServerWeatherDisplayText(void);
static void SFPApplyServerWorldWeather(BOOL enabled, NSString *weather, NSString *tod, NSInteger rev);
static void SFPRequestWeatherReapply(void);
static NSDictionary *SFPBuildWeatherDiagDict(void);
static NSArray *SFPCopyEngineVarsArray(void);
static NSArray *SFPCopyEngineActionsArray(void);
static NSArray *SFPCopyIORingArray(NSUInteger limit);
static void SFPClearIORing(void);
static BOOL SFPEnqueueSetVar(NSString *name, double value);
static BOOL SFPEnqueueResetVar(NSString *name);
static void SFPEnqueueResetAllVars(void);
static BOOL SFPEnqueueTriggerAction(NSString *name);
static float SFPCurrentFPS(void);
static uint32_t SFPResidentMemoryMB(void);
static void SFPTuneThumbnailCacheBudgetsIfReady(void);
static void SFPRecordIOEvent(const char *dir, const char *method, const char *url,
                             int status, int bytes, const uint8_t *body, size_t bodyLen);

static void SFPAddonBreadcrumb(const char *tag, const char *detail) {
    SFPAddonHost *h = SFPHost();
    if (h) {
        [h recordBreadcrumbCategory:(tag ? [NSString stringWithUTF8String:tag] : @"addon")
                             detail:(detail ? [NSString stringWithUTF8String:detail] : @"")];
    }
}

static void SFPInitAddonHardwareCaps(void) {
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

    size_t msz = sizeof(sDeviceModel) - 1;
    if (sysctlbyname("hw.machine", sDeviceModel, &msz, NULL, 0) != 0 || msz == 0) {
        strncpy(sDeviceModel, "iPad", sizeof(sDeviceModel) - 1);
    } else {
        sDeviceModel[msz] = '\0';
    }
    NSString *iosVer = [[UIDevice currentDevice] systemVersion] ?: @"8.0";
    SFPSafeStrCopy(sIOSVersion, [iosVer UTF8String] ?: "8.0", sizeof(sIOSVersion));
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

// ============================================================================
// Adaptive 30/60 FPS Pacer (CADisplayLink + EAGLContext::presentRenderbuffer:)
// ============================================================================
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
    if (self == sSFPPerfFallbackLink) {
        [self sfp_setFrameInterval:interval];
        return;
    }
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
    if (self == sSFPPerfFallbackLink) {
        sSFPPerfFallbackLink = nil;
    }
    [self sfp_invalidate];
}
@end

// ============================================================================
// Opt-In GL Resolution Scaler (Bug Fix 2: Never Downgrades Retina 2.0x Unasked)
// ============================================================================
static float SFPGetNativeScreenScale(void) {
    if (sSFPNativeScreenScale > 0.5f) {
        return sSFPNativeScreenScale;
    }
    if ([NSThread isMainThread]) {
        UIScreen *scr = [UIScreen mainScreen];
        if (scr) {
            float s = (float)[scr scale];
            if (s >= 1.0f) {
                sSFPNativeScreenScale = s;
                return s;
            }
        }
    }
    // Unknown (off-main thread or before UIScreen ready): return 0 so callers do NOT override scale!
    return 0.0f;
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
        float native = SFPGetNativeScreenScale();
        float eff = SFPEffectiveContentScaleFloat();
        if (eff > 0.5f && native > 0.5f && (eff + 0.05f < native)) {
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
    if (sSFPEAGLLayerClass && [self isKindOfClass:sSFPEAGLLayerClass]) {
        float native = SFPGetNativeScreenScale();
        float eff = SFPEffectiveContentScaleFloat();
        if (eff > 0.5f && native > 0.5f && (eff + 0.05f < native)) {
            scale = (CGFloat)eff;
        }
    }
    [self sfp_setContentsScale:scale];
}

- (void)sfp_setDrawableProperties:(NSDictionary *)props {
    float native = SFPGetNativeScreenScale();
    float eff = SFPEffectiveContentScaleFloat();
    if (eff > 0.5f && native > 0.5f && (eff + 0.05f < native) && [self respondsToSelector:@selector(setContentsScale:)]) {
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

// ============================================================================
// Native Live Frame-Time & FPS Performance Graph Overlay
// ============================================================================
#define SFP_PERF_HISTORY_LEN 64

static BOOL sSFPRunLoopHooked = NO;
static volatile BOOL sSFPPerfGraphActive = NO;
static volatile BOOL sSFPPerfHasGLSwap = NO;
static volatile int32_t sSFPPerfSource = 0; // 1 = OpenGL Swap, 2 = 3D RunLoop, 3 = VSync
static volatile float sSFPPerfSamplesMs[SFP_PERF_HISTORY_LEN];
static volatile int32_t sSFPPerfWriteIdx = 0;
static double sSFPPerfLastSampleTime = 0.0;
static double sSFPPerfLastUpdateMediaTime = 0.0;
static pthread_mutex_t sSFPPerfLock = PTHREAD_MUTEX_INITIALIZER;

static void SFPResetPerfSamples(void) {
    pthread_mutex_lock(&sSFPPerfLock);
    sSFPPerfLastSampleTime = 0.0;
    sSFPPerfLastUpdateMediaTime = 0.0;
    for (int i = 0; i < SFP_PERF_HISTORY_LEN; i++) {
        sSFPPerfSamplesMs[i] = 0.0f;
    }
    sSFPPerfWriteIdx = 0;
    OSMemoryBarrier();
    pthread_mutex_unlock(&sSFPPerfLock);
}

static void SFPRecordPerfSampleFromSource(int32_t source) {
    double now = CACurrentMediaTime();
    if (pthread_mutex_trylock(&sSFPPerfLock) != 0) {
        return;
    }
    if (sSFPPerfSource != source) {
        sSFPPerfSource = source;
        sSFPPerfLastSampleTime = now;
        sSFPPerfLastUpdateMediaTime = now;
        pthread_mutex_unlock(&sSFPPerfLock);
        return;
    }
    double prev = sSFPPerfLastSampleTime;
    if (prev <= 0.0 || now < prev) {
        sSFPPerfLastSampleTime = now;
        sSFPPerfLastUpdateMediaTime = now;
        pthread_mutex_unlock(&sSFPPerfLock);
        return;
    }
    double dtMs = (now - prev) * 1000.0;
    if (dtMs < 2.0) {
        pthread_mutex_unlock(&sSFPPerfLock);
        return;
    }
    sSFPPerfLastSampleTime = now;
    sSFPPerfLastUpdateMediaTime = now;
    if (dtMs <= 500.0) {
        int32_t w = sSFPPerfWriteIdx;
        uint32_t slot = ((uint32_t)w) & (uint32_t)(SFP_PERF_HISTORY_LEN - 1);
        sSFPPerfSamplesMs[slot] = (float)dtMs;
        OSMemoryBarrier();
        sSFPPerfWriteIdx = w + 1;
    }
    pthread_mutex_unlock(&sSFPPerfLock);
}

typedef BOOL (*SFPPresentRenderbufferFn)(id self, SEL _cmd, NSUInteger target);
static SFPPresentRenderbufferFn sOrigPresentRenderbuffer = NULL;

// ============================================================================
// Always-On Performance Profiler + Atomic GL Counters + Stall Watchdog
// ============================================================================
#define SFP_PROF_RING_LEN     512
#define SFP_PROF_HITCH_MAX    20
#define SFP_PROF_STALL_MAX    16

typedef struct {
    float offsetSec;
    float dtMs;
    float workMs;
    float presentMs;
    float sleepMs;
    uint32_t draws;
    uint32_t texOps;
    uint32_t texKB;
    uint32_t tex2dOps;
    uint32_t tex2dKB;
    uint32_t compTexOps;
    uint32_t compTexKB;
    uint32_t maxTexDim;
    uint32_t ramMB;
} SFPProfHitch;

typedef struct {
    float offsetSec;
    float durationMs;
    char threadName[16];
    char moduleName[36];
    char lrModuleName[36];
    char symbolName[56];
    uint64_t unslidPC;
    uint64_t unslidLR;
} SFPProfStall;

static pthread_mutex_t sSFPProfLock = PTHREAD_MUTEX_INITIALIZER;
static volatile BOOL sSFPProfEnabled = YES;
static volatile BOOL sSFPProfAppActive = YES;
static volatile BOOL sSFPProfSevereSpikeFlag = NO;
static volatile int32_t sSFPWatchdogAck = 1;
static volatile int32_t sSFPProfMemWarnings = 0;

static mach_port_t sSFPMainMachThread = MACH_PORT_NULL;
static pthread_t sSFPMainPthread = NULL;
static mach_port_t sSFPRunLoopMachThread = MACH_PORT_NULL;
static double sSFPProfMonoBase = 0.0;
static volatile int32_t sSFPRunLoopBeatMs = 0;
static BOOL sSFPWatchdogStarted = NO;
static uintptr_t sSFPProfMainSlide = 0;
static uintptr_t sSFPProfMainStart = 0;
static uintptr_t sSFPProfMainEnd = 0;

static double sSFPProfWindowStart = 0.0;
static double sSFPProfPrevFrameEnd = 0.0;
static double sSFPProfLastUploadTime = 0.0;

static float sSFPProfFramesMs[SFP_PROF_RING_LEN];
static uint32_t sSFPProfRingWriteIdx = 0;
static uint32_t sSFPProfFrameCount = 0;
static double sSFPProfSumDtMs = 0.0;
static double sSFPProfSumWorkMs = 0.0;
static double sSFPProfSumPresentMs = 0.0;
static double sSFPProfSumSleepMs = 0.0;
static float sSFPProfMinMs = 0.0f;
static float sSFPProfMaxMs = 0.0f;
static uint32_t sSFPProfHitchCount = 0;
static uint32_t sSFPProfBuckets[7];

static volatile int32_t sSFPProfCurFrameDraws = 0;
static volatile int32_t sSFPProfCurFrameTexOps = 0;
static volatile int32_t sSFPProfCurFrameTexBytes = 0;
static volatile int32_t sSFPProfCurFrameTex2DOps = 0;
static volatile int32_t sSFPProfCurFrameTex2DBytes = 0;
static volatile int32_t sSFPProfCurFrameTex2DNullOps = 0;
static volatile int32_t sSFPProfCurFrameCompTexOps = 0;
static volatile int32_t sSFPProfCurFrameCompTexBytes = 0;
static volatile int32_t sSFPProfCurFrameMaxTexDim = 0;
static uint64_t sSFPProfTotalDraws = 0;
static uint32_t sSFPProfPeakDraws = 0;
static uint64_t sSFPProfTotalTexOps = 0;
static uint32_t sSFPProfPeakTexOps = 0;
static uint64_t sSFPProfTotalTexBytes = 0;
static uint64_t sSFPProfTotalTex2DOps = 0;
static uint64_t sSFPProfTotalTex2DBytes = 0;
static uint64_t sSFPProfTotalTex2DNullOps = 0;
static uint64_t sSFPProfTotalCompTexOps = 0;
static uint64_t sSFPProfTotalCompTexBytes = 0;

static volatile int32_t sSFPOptSbinCacheHits = 0;
static volatile int32_t sSFPOptSbinCacheMisses = 0;
static volatile int32_t sSFPOptWidgetFastSkips = 0;
static volatile int32_t sSFPOptThumbFlushDeferred = 0;

static SFPProfHitch sSFPProfHitches[SFP_PROF_HITCH_MAX];
static uint32_t sSFPProfHitchWriteIdx = 0;
static uint32_t sSFPProfHitchStored = 0;

static SFPProfStall sSFPProfStalls[SFP_PROF_STALL_MAX];
static uint32_t sSFPProfStallCount = 0;

static inline int32_t SFPProfNowMonoMs(void) {
    if (sSFPProfMonoBase <= 0.0) return 0;
    double d = (CACurrentMediaTime() - sSFPProfMonoBase) * 1000.0;
    return (d > 0.0) ? (int32_t)d : 1;
}

static inline void SFPRecordRunLoopHeartbeat(void) {
    if (sSFPRunLoopMachThread == MACH_PORT_NULL) {
        mach_port_t selfPort = mach_thread_self();
        pthread_mutex_lock(&sSFPProfLock);
        if (sSFPRunLoopMachThread == MACH_PORT_NULL) {
            sSFPRunLoopMachThread = selfPort;
            selfPort = MACH_PORT_NULL;
        }
        pthread_mutex_unlock(&sSFPProfLock);
        if (selfPort != MACH_PORT_NULL) {
            mach_port_deallocate(mach_task_self(), selfPort);
        }
    }
    int32_t nowMs = SFPProfNowMonoMs();
    if (nowMs <= 0) nowMs = 1;
    sSFPRunLoopBeatMs = nowMs;
    OSMemoryBarrier();
}

static void SFPUpdateAtomicMax32(volatile int32_t *ptr, int32_t candidate) {
    if (candidate <= 0) return;
    for (;;) {
        int32_t cur = *ptr;
        if (cur >= candidate) return;
        if (OSAtomicCompareAndSwap32Barrier(cur, candidate, ptr)) return;
    }
}

typedef void (*SFPGLDrawElementsFn)(uint32_t mode, int32_t count, uint32_t type, const void *indices);
typedef void (*SFPGLDrawArraysFn)(uint32_t mode, int32_t first, int32_t count);
typedef void (*SFPGLTexImage2DFn)(uint32_t target, int32_t level, int32_t internalformat, int32_t width, int32_t height, int32_t border, uint32_t format, uint32_t type, const void *pixels);
typedef void (*SFPGLCompressedTexImage2DFn)(uint32_t target, int32_t level, uint32_t internalformat, int32_t width, int32_t height, int32_t border, int32_t imageSize, const void *data);

static SFPGLDrawElementsFn sOrigGLDrawElements = NULL;
static SFPGLDrawArraysFn sOrigGLDrawArrays = NULL;
static SFPGLTexImage2DFn sOrigGLTexImage2D = NULL;
static SFPGLCompressedTexImage2DFn sOrigGLCompressedTexImage2D = NULL;

static void sfp_glDrawElements(uint32_t mode, int32_t count, uint32_t type, const void *indices) {
    if (sSFPProfEnabled) {
        OSAtomicIncrement32Barrier(&sSFPProfCurFrameDraws);
    }
    if (sOrigGLDrawElements) sOrigGLDrawElements(mode, count, type, indices);
}

static void sfp_glDrawArrays(uint32_t mode, int32_t first, int32_t count) {
    if (sSFPProfEnabled) {
        OSAtomicIncrement32Barrier(&sSFPProfCurFrameDraws);
    }
    if (sOrigGLDrawArrays) sOrigGLDrawArrays(mode, first, count);
}

static void sfp_glTexImage2D(uint32_t target, int32_t level, int32_t internalformat,
                             int32_t width, int32_t height, int32_t border,
                             uint32_t format, uint32_t type, const void *pixels) {
    if (sSFPProfEnabled && width > 0 && height > 0) {
        OSAtomicIncrement32Barrier(&sSFPProfCurFrameTexOps);
        OSAtomicIncrement32Barrier(&sSFPProfCurFrameTex2DOps);
        if (pixels == NULL) {
            OSAtomicIncrement32Barrier(&sSFPProfCurFrameTex2DNullOps);
        }
        int32_t est = (width * height <= 16777216) ? (width * height * 4) : 16777216;
        OSAtomicAdd32Barrier(est, &sSFPProfCurFrameTexBytes);
        OSAtomicAdd32Barrier(est, &sSFPProfCurFrameTex2DBytes);
        SFPUpdateAtomicMax32(&sSFPProfCurFrameMaxTexDim, (width > height) ? width : height);
    }
    if (sOrigGLTexImage2D) {
        sOrigGLTexImage2D(target, level, internalformat, width, height, border, format, type, pixels);
    }
}

static void sfp_glCompressedTexImage2D(uint32_t target, int32_t level, uint32_t internalformat,
                                       int32_t width, int32_t height, int32_t border,
                                       int32_t imageSize, const void *data) {
    if (sSFPProfEnabled) {
        OSAtomicIncrement32Barrier(&sSFPProfCurFrameTexOps);
        OSAtomicIncrement32Barrier(&sSFPProfCurFrameCompTexOps);
        if (imageSize > 0) {
            OSAtomicAdd32Barrier(imageSize, &sSFPProfCurFrameTexBytes);
            OSAtomicAdd32Barrier(imageSize, &sSFPProfCurFrameCompTexBytes);
        }
        if (width > 0 || height > 0) {
            SFPUpdateAtomicMax32(&sSFPProfCurFrameMaxTexDim, (width > height) ? width : height);
        }
    }
    if (sOrigGLCompressedTexImage2D) {
        sOrigGLCompressedTexImage2D(target, level, internalformat, width, height, border, imageSize, data);
    }
}

static BOOL SFPIsPerfLoggerEnabled(void) {
    id obj = [[NSUserDefaults standardUserDefaults] objectForKey:kSFPPrefPerfLogger];
    if (obj != nil && [obj respondsToSelector:@selector(boolValue)]) {
        return [obj boolValue];
    }
    return YES;
}

static uint32_t SFPAtomicTakeZero32(volatile int32_t *ptr) {
    for (;;) {
        int32_t cur = *ptr;
        if (cur == 0) return 0U;
        if (OSAtomicCompareAndSwap32Barrier(cur, 0, ptr)) {
            return (cur > 0) ? (uint32_t)cur : 0U;
        }
    }
}

static void SFPInitProfilerImageBounds(void) {
    if (sSFPProfMainEnd != 0) return;
    const struct mach_header *mh = _dyld_get_image_header(0);
    if (!mh || mh->magic != MH_MAGIC) return;
    sSFPProfMainSlide = (uintptr_t)_dyld_get_image_vmaddr_slide(0);
    uintptr_t lo = UINTPTR_MAX;
    uintptr_t hi = 0;
    const uint8_t *cmdPtr = (const uint8_t *)(mh + 1);
    for (uint32_t i = 0; i < mh->ncmds; i++) {
        const struct load_command *lc = (const struct load_command *)cmdPtr;
        if (lc->cmd == LC_SEGMENT) {
            const struct segment_command *seg = (const struct segment_command *)lc;
            if (SFPCStringEqual(seg->segname, "__TEXT")) {
                lo = (uintptr_t)seg->vmaddr + sSFPProfMainSlide;
                hi = lo + (uintptr_t)seg->vmsize;
                break;
            }
        }
        cmdPtr += lc->cmdsize;
    }
    if (lo < hi) {
        sSFPProfMainStart = lo;
        sSFPProfMainEnd = hi;
    }
}

static void SFPRecordProfilerFrame(double tEnter, double tBefore, double tAfter) {
    if (!sSFPProfEnabled) return;
    uint32_t draws = SFPAtomicTakeZero32(&sSFPProfCurFrameDraws);
    uint32_t texOps = SFPAtomicTakeZero32(&sSFPProfCurFrameTexOps);
    uint32_t texBytes = SFPAtomicTakeZero32(&sSFPProfCurFrameTexBytes);
    uint32_t tex2dOps = SFPAtomicTakeZero32(&sSFPProfCurFrameTex2DOps);
    uint32_t tex2dBytes = SFPAtomicTakeZero32(&sSFPProfCurFrameTex2DBytes);
    uint32_t tex2dNullOps = SFPAtomicTakeZero32(&sSFPProfCurFrameTex2DNullOps);
    uint32_t compTexOps = SFPAtomicTakeZero32(&sSFPProfCurFrameCompTexOps);
    uint32_t compTexBytes = SFPAtomicTakeZero32(&sSFPProfCurFrameCompTexBytes);
    uint32_t maxTexDim = SFPAtomicTakeZero32(&sSFPProfCurFrameMaxTexDim);

    if (pthread_mutex_trylock(&sSFPProfLock) != 0) {
        return;
    }
    if (sSFPProfWindowStart <= 0.0) {
        sSFPProfWindowStart = tAfter;
    }
    double prevEnd = sSFPProfPrevFrameEnd;
    sSFPProfPrevFrameEnd = tAfter;
    if (prevEnd <= 0.0 || tAfter < prevEnd) {
        pthread_mutex_unlock(&sSFPProfLock);
        return;
    }

    double dtMs = (tAfter - prevEnd) * 1000.0;
    if (dtMs < 1.0 || dtMs > 30000.0) {
        pthread_mutex_unlock(&sSFPProfLock);
        return;
    }
    double sleepMs = (tBefore > tEnter) ? ((tBefore - tEnter) * 1000.0) : 0.0;
    if (sleepMs > dtMs) sleepMs = dtMs;
    double presentMs = (tAfter >= tBefore) ? ((tAfter - tBefore) * 1000.0) : 0.0;
    if (presentMs > (dtMs - sleepMs)) presentMs = dtMs - sleepMs;
    double workMs = dtMs - presentMs - sleepMs;
    if (workMs < 0.0) workMs = 0.0;

    uint32_t slot = sSFPProfRingWriteIdx & (uint32_t)(SFP_PROF_RING_LEN - 1);
    sSFPProfFramesMs[slot] = (float)dtMs;
    sSFPProfRingWriteIdx++;
    sSFPProfFrameCount++;
    sSFPProfSumDtMs += dtMs;
    sSFPProfSumWorkMs += workMs;
    sSFPProfSumPresentMs += presentMs;
    sSFPProfSumSleepMs += sleepMs;
    if (sSFPProfMinMs <= 0.0f || (float)dtMs < sSFPProfMinMs) sSFPProfMinMs = (float)dtMs;
    if ((float)dtMs > sSFPProfMaxMs) sSFPProfMaxMs = (float)dtMs;

    if (dtMs < 17.0) sSFPProfBuckets[0]++;
    else if (dtMs < 34.0) sSFPProfBuckets[1]++;
    else if (dtMs < 50.0) sSFPProfBuckets[2]++;
    else if (dtMs < 100.0) sSFPProfBuckets[3]++;
    else if (dtMs < 250.0) sSFPProfBuckets[4]++;
    else if (dtMs < 500.0) sSFPProfBuckets[5]++;
    else sSFPProfBuckets[6]++;

    sSFPProfTotalDraws += draws;
    if (draws > sSFPProfPeakDraws) sSFPProfPeakDraws = draws;
    sSFPProfTotalTexOps += texOps;
    if (texOps > sSFPProfPeakTexOps) sSFPProfPeakTexOps = texOps;
    sSFPProfTotalTexBytes += texBytes;
    sSFPProfTotalTex2DOps += tex2dOps;
    sSFPProfTotalTex2DBytes += tex2dBytes;
    sSFPProfTotalTex2DNullOps += tex2dNullOps;
    sSFPProfTotalCompTexOps += compTexOps;
    sSFPProfTotalCompTexBytes += compTexBytes;

    if (dtMs >= 100.0) {
        sSFPProfHitchCount++;
        uint32_t hSlot = sSFPProfHitchWriteIdx % SFP_PROF_HITCH_MAX;
        SFPProfHitch *h = &sSFPProfHitches[hSlot];
        h->offsetSec = (float)(tAfter - sSFPProfWindowStart);
        h->dtMs = (float)dtMs;
        h->workMs = (float)workMs;
        h->presentMs = (float)presentMs;
        h->sleepMs = (float)sleepMs;
        h->draws = draws;
        h->texOps = texOps;
        h->texKB = texBytes >> 10;
        h->tex2dOps = tex2dOps;
        h->tex2dKB = tex2dBytes >> 10;
        h->compTexOps = compTexOps;
        h->compTexKB = compTexBytes >> 10;
        h->maxTexDim = maxTexDim;
        h->ramMB = 0U;
        sSFPProfHitchWriteIdx++;
        if (sSFPProfHitchStored < SFP_PROF_HITCH_MAX) sSFPProfHitchStored++;
        if (dtMs >= 1000.0) {
            sSFPProfSevereSpikeFlag = YES;
        }
    }
    pthread_mutex_unlock(&sSFPProfLock);
}

static void SFPResolveAddrInfo(uintptr_t addr, char *modOut, size_t modCap,
                               char *symOut, size_t symCap, uint64_t *unslidOut) {
    SFPSafeStrCopy(modOut, "?", modCap);
    SFPSafeStrCopy(symOut, "", symCap);
    *unslidOut = (uint64_t)addr;
    if (addr == 0) return;
    if (sSFPProfMainEnd > sSFPProfMainStart && addr >= sSFPProfMainStart && addr < sSFPProfMainEnd) {
        *unslidOut = (uint64_t)(addr - sSFPProfMainSlide);
    }
    Dl_info dl;
    if (dladdr((const void *)addr, &dl) != 0) {
        if (dl.dli_fname) {
            const char *slash = strrchr(dl.dli_fname, '/');
            SFPSafeStrCopy(modOut, slash ? (slash + 1) : dl.dli_fname, modCap);
        }
        if (dl.dli_sname) {
            SFPSafeStrCopy(symOut, dl.dli_sname, symCap);
        }
        if (dl.dli_fbase && *unslidOut == (uint64_t)addr) {
            *unslidOut = (uint64_t)(addr - (uintptr_t)dl.dli_fbase);
        }
    }
}

static void SFPRecordStallSample(const char *threadLabel, double stallStart, double totalStallMs, const arm_thread_state_t *st) {
    if (!st || totalStallMs < 350.0) return;
    char modBuf[36];
    char symBuf[56];
    uint64_t uPC = 0, uLR = 0;
    SFPResolveAddrInfo((uintptr_t)st->__pc, modBuf, sizeof(modBuf), symBuf, sizeof(symBuf), &uPC);
    uint64_t dummySym = 0;
    char lrMod[36], lrSym[16];
    SFPResolveAddrInfo((uintptr_t)st->__lr, lrMod, sizeof(lrMod), lrSym, sizeof(lrSym), &dummySym);
    uLR = dummySym;

    pthread_mutex_lock(&sSFPProfLock);
    if (sSFPProfStallCount < SFP_PROF_STALL_MAX) {
        SFPProfStall *sp = &sSFPProfStalls[sSFPProfStallCount++];
        double winStart = (sSFPProfWindowStart > 0.0) ? sSFPProfWindowStart : stallStart;
        sp->offsetSec = (float)fmax(0.0, stallStart - winStart);
        sp->durationMs = (float)totalStallMs;
        SFPSafeStrCopy(sp->threadName, threadLabel ? threadLabel : "main", sizeof(sp->threadName));
        SFPSafeStrCopy(sp->moduleName, modBuf, sizeof(sp->moduleName));
        SFPSafeStrCopy(sp->lrModuleName, lrMod, sizeof(sp->lrModuleName));
        SFPSafeStrCopy(sp->symbolName, symBuf, sizeof(sp->symbolName));
        sp->unslidPC = uPC;
        sp->unslidLR = uLR;
    }
    if (totalStallMs >= 1000.0) {
        sSFPProfSevereSpikeFlag = YES;
    }
    pthread_mutex_unlock(&sSFPProfLock);
}

static void *SFPMainThreadWatchdogLoop(void *unused) {
    (void)unused;
    uint32_t tickCount = 0;
    while (1) {
        usleep(150000);
        tickCount++;
        if (!sSFPProfEnabled || !sSFPProfAppActive) {
            continue;
        }
        if ((CFAbsoluteTimeGetCurrent() - sSFPLaunchTime) < 8.0) {
            continue;
        }

        // 1. Primary Game Engine / GL Run Loop stall watchdog (worker thread "Run Loop")
        int32_t lastBeat = sSFPRunLoopBeatMs;
        mach_port_t rlPort = sSFPRunLoopMachThread;
        if (rlPort != MACH_PORT_NULL && lastBeat > 0) {
            int32_t nowMs = SFPProfNowMonoMs();
            int32_t elapsedMs = nowMs - lastBeat;
            if (elapsedMs >= 350) {
                double stallStart = CACurrentMediaTime() - ((double)elapsedMs / 1000.0);
                arm_thread_state_t st;
                SFPZeroMem(&st, sizeof(st));
                mach_msg_type_number_t cnt = ARM_THREAD_STATE_COUNT;
                kern_return_t kr = KERN_FAILURE;
                if (thread_suspend(rlPort) == KERN_SUCCESS) {
                    kr = thread_get_state(rlPort, ARM_THREAD_STATE, (thread_state_t)&st, &cnt);
                    thread_resume(rlPort);
                }
                int waitSteps = 0;
                while (sSFPRunLoopBeatMs == lastBeat && sSFPProfAppActive && sSFPProfEnabled && waitSteps < 200) {
                    usleep(50000);
                    waitSteps++;
                }
                if (sSFPProfAppActive && sSFPRunLoopBeatMs != 0 && kr == KERN_SUCCESS) {
                    int32_t endMs = SFPProfNowMonoMs();
                    double totalStallMs = (double)(endMs - lastBeat);
                    if (totalStallMs < (double)elapsedMs) totalStallMs = (double)elapsedMs;
                    if (totalStallMs >= 350.0) {
                        SFPRecordStallSample("run_loop", stallStart, totalStallMs, &st);
                    }
                }
                continue;
            }
        }

        // 2. UIKit com.apple.main-thread stall check (~every 450ms)
        if ((tickCount % 3U) != 0U || sSFPMainMachThread == MACH_PORT_NULL) {
            continue;
        }
        sSFPWatchdogAck = 0;
        OSMemoryBarrier();
        dispatch_async(dispatch_get_main_queue(), ^{
            sSFPWatchdogAck = 1;
            OSMemoryBarrier();
        });

        usleep(350000);
        if (sSFPWatchdogAck != 0 || !sSFPProfAppActive || !sSFPProfEnabled) {
            continue;
        }

        double stallStart = CACurrentMediaTime();
        arm_thread_state_t st;
        SFPZeroMem(&st, sizeof(st));
        mach_msg_type_number_t cnt = ARM_THREAD_STATE_COUNT;
        kern_return_t kr = KERN_FAILURE;
        if (thread_suspend(sSFPMainMachThread) == KERN_SUCCESS) {
            kr = thread_get_state(sSFPMainMachThread, ARM_THREAD_STATE, (thread_state_t)&st, &cnt);
            thread_resume(sSFPMainMachThread);
        }

        int waitSteps = 0;
        while (sSFPWatchdogAck == 0 && sSFPProfAppActive && waitSteps < 200) {
            usleep(50000);
            waitSteps++;
        }
        double totalStallMs = 350.0 + (CACurrentMediaTime() - stallStart) * 1000.0;
        if (kr == KERN_SUCCESS && totalStallMs >= 350.0) {
            SFPRecordStallSample("main", stallStart, totalStallMs, &st);
        }
    }
    return NULL;
}

static void SFPStartMainThreadWatchdogOnMain(void) {
    if (sSFPProfMonoBase <= 0.0) {
        sSFPProfMonoBase = CACurrentMediaTime();
    }
    if (sSFPMainMachThread == MACH_PORT_NULL) {
        sSFPMainMachThread = mach_thread_self();
        sSFPMainPthread = pthread_self();
    }
    SFPInitProfilerImageBounds();
    if (!sSFPWatchdogStarted) {
        sSFPWatchdogStarted = YES;
        pthread_t th;
        pthread_attr_t attr;
        pthread_attr_init(&attr);
        pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
        if (pthread_create(&th, &attr, SFPMainThreadWatchdogLoop, NULL) != 0) {
            sSFPWatchdogStarted = NO;
        }
        pthread_attr_destroy(&attr);
    }
}

static int SFPCmpFloatAsc(const void *a, const void *b) {
    float fa = *(const float *)a;
    float fb = *(const float *)b;
    return (fa < fb) ? -1 : ((fa > fb) ? 1 : 0);
}

typedef struct {
    char name[48];
    BOOL isMain;
    float cpuPct;
} SFPThreadSample;

static int SFPCmpThreadCpuDesc(const void *a, const void *b) {
    const SFPThreadSample *ta = (const SFPThreadSample *)a;
    const SFPThreadSample *tb = (const SFPThreadSample *)b;
    return (ta->cpuPct > tb->cpuPct) ? -1 : ((ta->cpuPct < tb->cpuPct) ? 1 : 0);
}

static NSDictionary *SFPBuildCPUAndMemSnapshot(uint32_t *outRamMB) {
    struct task_basic_info tbi;
    mach_msg_type_number_t tCount = TASK_BASIC_INFO_COUNT;
    uint32_t ramMB = 0, virtMB = 0;
    if (task_info(mach_task_self(), TASK_BASIC_INFO, (task_info_t)&tbi, &tCount) == KERN_SUCCESS) {
        ramMB = ((uint32_t)tbi.resident_size) >> 20;
        virtMB = ((uint32_t)tbi.virtual_size) >> 20;
    }
    if (outRamMB) *outRamMB = ramMB;

    static uint32_t sPeakRamMB = 0;
    if (ramMB > sPeakRamMB) sPeakRamMB = ramMB;

    vm_statistics_data_t vmStat;
    mach_msg_type_number_t vmCnt = HOST_VM_INFO_COUNT;
    uint32_t hostFreeMB = 0;
    if (host_statistics(mach_host_self(), HOST_VM_INFO, (host_info_t)&vmStat, &vmCnt) == KERN_SUCCESS) {
        hostFreeMB = (uint32_t)(((uint64_t)vmStat.free_count * (uint64_t)vm_page_size) >> 20);
    }

    thread_act_array_t thList = NULL;
    mach_msg_type_number_t thCount = 0;
    float totalCpu = 0.0f;
    float mainCpu = 0.0f;
    NSMutableArray *topThreads = [NSMutableArray array];
    if (task_threads(mach_task_self(), &thList, &thCount) == KERN_SUCCESS && thList != NULL) {
        SFPThreadSample samples[64];
        uint32_t nSamp = 0;
        for (mach_msg_type_number_t i = 0; i < thCount; i++) {
            thread_basic_info_data_t tb;
            mach_msg_type_number_t tbCnt = THREAD_BASIC_INFO_COUNT;
            if (thread_info(thList[i], THREAD_BASIC_INFO, (thread_info_t)&tb, &tbCnt) == KERN_SUCCESS) {
                if (!(tb.flags & TH_FLAGS_IDLE)) {
                    float pct = ((float)tb.cpu_usage / (float)TH_USAGE_SCALE) * 100.0f;
                    totalCpu += pct;
                    BOOL isM = (sSFPMainMachThread != MACH_PORT_NULL && thList[i] == sSFPMainMachThread);
                    if (isM) mainCpu = pct;
                    if (nSamp < 64) {
                        SFPThreadSample *s = &samples[nSamp++];
                        s->isMain = isM;
                        s->cpuPct = pct;
                        pthread_t pt = pthread_from_mach_thread_np(thList[i]);
                        char tname[48] = "";
                        if (pt) {
                            pthread_getname_np(pt, tname, sizeof(tname));
                        }
                        if (tname[0] != '\0') {
                            SFPSafeStrCopy(s->name, tname, sizeof(s->name));
                        } else if (isM) {
                            SFPSafeStrCopy(s->name, "com.apple.main-thread", sizeof(s->name));
                        } else {
                            snprintf(s->name, sizeof(s->name), "thread_%u", (unsigned int)thList[i]);
                        }
                    }
                }
            }
            mach_port_deallocate(mach_task_self(), thList[i]);
        }
        vm_deallocate(mach_task_self(), (vm_address_t)thList, thCount * sizeof(thread_act_t));
        if (nSamp > 1) {
            qsort(samples, nSamp, sizeof(SFPThreadSample), SFPCmpThreadCpuDesc);
        }
        for (uint32_t j = 0; j < nSamp && j < 6; j++) {
            [topThreads addObject:[NSDictionary dictionaryWithObjectsAndKeys:
                                   [NSString stringWithUTF8String:samples[j].name], @"name",
                                   [NSNumber numberWithBool:samples[j].isMain], @"is_main",
                                   [NSNumber numberWithFloat:roundf(samples[j].cpuPct * 10.0f) / 10.0f], @"cpu_pct",
                                   nil]];
        }
    }

    NSDictionary *memDict = [NSDictionary dictionaryWithObjectsAndKeys:
                             [NSNumber numberWithUnsignedInt:ramMB], @"ram_mb",
                             [NSNumber numberWithUnsignedInt:sPeakRamMB], @"peak_ram_mb",
                             [NSNumber numberWithUnsignedInt:virtMB], @"virtual_mb",
                             [NSNumber numberWithUnsignedInt:hostFreeMB], @"host_free_mb",
                             [NSNumber numberWithUnsignedLongLong:(unsigned long long)(sSFPEnginePhysMem >> 20)], @"phys_mem_mb",
                             [NSNumber numberWithInt:(int)sSFPProfMemWarnings], @"memory_warnings",
                             nil];
    NSDictionary *cpuDict = [NSDictionary dictionaryWithObjectsAndKeys:
                             [NSNumber numberWithFloat:roundf(totalCpu * 10.0f) / 10.0f], @"total_cpu_pct",
                             [NSNumber numberWithFloat:roundf(mainCpu * 10.0f) / 10.0f], @"main_thread_cpu_pct",
                             [NSNumber numberWithUnsignedInt:(unsigned int)thCount], @"thread_count",
                             topThreads, @"threads",
                             nil];
    return [NSDictionary dictionaryWithObjectsAndKeys:memDict, @"memory", cpuDict, @"cpu", nil];
}

static void SFPMachWaitSeconds(double seconds) {
    if (seconds < 0.0005) seconds = 0.0005;
    if (seconds > 0.032) seconds = 0.032;
    static mach_timebase_info_data_t sTimebase = { 0, 0 };
    if (sTimebase.denom == 0) {
        mach_timebase_info(&sTimebase);
    }
    if (sTimebase.numer == 0) {
        usleep((useconds_t)(seconds * 1000000.0));
        return;
    }
    double ticksPerSec = 1000000000.0 * ((double)sTimebase.denom / (double)sTimebase.numer);
    uint64_t deltaTicks = (uint64_t)(seconds * ticksPerSec);
    if (deltaTicks > 0ULL) {
        mach_wait_until(mach_absolute_time() + deltaTicks);
    }
}

static BOOL sfp_presentRenderbuffer(id self, SEL _cmd, NSUInteger target) {
    SFPRecordRunLoopHeartbeat();
    double tEnter = CACurrentMediaTime();
    if (!sSFP60FPSEnabled && sSFPTrackedDisplayLink == nil && sSFPFramePaceLastPresent > 0.0) {
        double rem = (sSFPFramePaceLastPresent + 0.0320) - tEnter;
        if (rem > 0.0005 && rem < 0.032) {
            SFPMachWaitSeconds(rem);
        }
    }
    double tBefore = CACurrentMediaTime();
    BOOL ok = sOrigPresentRenderbuffer ? sOrigPresentRenderbuffer(self, _cmd, target) : NO;
    double tAfter = CACurrentMediaTime();
    SFPRecordRunLoopHeartbeat();
    sSFPFramePaceLastPresent = tAfter;
    SFPRecordProfilerFrame(tEnter, tBefore, tAfter);
    if (sSFPPerfGraphActive) {
        sSFPPerfHasGLSwap = YES;
        SFPRecordPerfSampleFromSource(1);
    }
    return ok;
}

static uint32_t SFPResidentMemoryMB(void) {
    struct task_basic_info info;
    mach_msg_type_number_t count = TASK_BASIC_INFO_COUNT;
    kern_return_t kr = task_info(mach_task_self(), TASK_BASIC_INFO, (task_info_t)&info, &count);
    if (kr != KERN_SUCCESS) {
        return 0U;
    }
    return ((uint32_t)info.resident_size) >> 20;
}

static float SFPCurrentFPS(void) {
    float sumMs = 0.0f;
    int count = 0;
    double lastUpd = 0.0;
    pthread_mutex_lock(&sSFPPerfLock);
    int32_t wIdx = sSFPPerfWriteIdx;
    lastUpd = sSFPPerfLastUpdateMediaTime;
    OSMemoryBarrier();
    for (int i = 0; i < SFP_PERF_HISTORY_LEN; i++) {
        uint32_t slot = ((uint32_t)(wIdx - SFP_PERF_HISTORY_LEN + i)) & (uint32_t)(SFP_PERF_HISTORY_LEN - 1);
        float v = sSFPPerfSamplesMs[slot];
        if (v > 0.1f) {
            sumMs += v;
            count++;
        }
    }
    pthread_mutex_unlock(&sSFPPerfLock);
    if (count == 0 || (lastUpd > 0.0 && (CACurrentMediaTime() - lastUpd) > 2.0)) {
        return 0.0f;
    }
    float avgMs = sumMs / (float)count;
    return (avgMs > 0.1f) ? (1000.0f / avgMs) : 0.0f;
}

@interface SFPPerfGraphView : UIView {
@private
    UILabel *_primaryLabel;
    UILabel *_secondaryLabel;
    float _plotMs[SFP_PERF_HISTORY_LEN];
    int _validSamples;
    BOOL _target60Hz;
}
- (void)refreshMetrics;
@end

@implementation SFPPerfGraphView
- (id)initWithFrame:(CGRect)frame {
    self = [super initWithFrame:frame];
    if (self) {
        self.backgroundColor = [UIColor clearColor];
        self.opaque = NO;
        self.userInteractionEnabled = NO;
        self.clipsToBounds = YES;
        self.contentScaleFactor = [[UIScreen mainScreen] scale];
        self.layer.cornerRadius = 14.0f;
        self.layer.borderWidth = 1.0f;
        self.layer.borderColor = [UIColor colorWithWhite:1.0f alpha:0.14f].CGColor;

        _primaryLabel = [[UILabel alloc] initWithFrame:CGRectMake(9.0f, 5.0f, frame.size.width - 18.0f, 14.0f)];
        _primaryLabel.backgroundColor = [UIColor clearColor];
        _primaryLabel.textColor = SFPColorFromHex(SFP_M3_PRIMARY_HEX, 1.0f);
        _primaryLabel.font = [UIFont boldSystemFontOfSize:11.0f];
        _primaryLabel.adjustsFontSizeToFitWidth = YES;
        _primaryLabel.userInteractionEnabled = NO;
        _primaryLabel.text = @"-- FPS · -- ms · -- MB";
        [self addSubview:_primaryLabel];

        _secondaryLabel = [[UILabel alloc] initWithFrame:CGRectMake(9.0f, 19.0f, frame.size.width - 18.0f, 12.0f)];
        _secondaryLabel.backgroundColor = [UIColor clearColor];
        _secondaryLabel.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_VAR_HEX, 0.95f);
        _secondaryLabel.font = [UIFont systemFontOfSize:9.0f];
        _secondaryLabel.adjustsFontSizeToFitWidth = YES;
        _secondaryLabel.userInteractionEnabled = NO;
        _secondaryLabel.text = @"Sampling OpenGL frames...";
        [self addSubview:_secondaryLabel];
    }
    return self;
}

- (void)dealloc {
    [_primaryLabel release];
    [_secondaryLabel release];
    [super dealloc];
}

- (void)refreshMetrics {
    float sumMs = 0.0f;
    float peakMs = 0.0f;
    int count = 0;
    double lastUpd = 0.0;
    int32_t src = 0;

    pthread_mutex_lock(&sSFPPerfLock);
    int32_t wIdx = sSFPPerfWriteIdx;
    lastUpd = sSFPPerfLastUpdateMediaTime;
    src = sSFPPerfSource;
    OSMemoryBarrier();
    for (int i = 0; i < SFP_PERF_HISTORY_LEN; i++) {
        uint32_t slot = ((uint32_t)(wIdx - SFP_PERF_HISTORY_LEN + i)) & (uint32_t)(SFP_PERF_HISTORY_LEN - 1);
        float v = sSFPPerfSamplesMs[slot];
        _plotMs[i] = v;
        if (v > 0.1f) {
            sumMs += v;
            if (v > peakMs) peakMs = v;
            count++;
        }
    }
    pthread_mutex_unlock(&sSFPPerfLock);

    _validSamples = count;
    BOOL fps60 = sSFP60FPSEnabled;
    _target60Hz = fps60;
    uint32_t ramMB = SFPResidentMemoryMB();
    int32_t vMode = sSFPCachedVramMode;
    BOOL mipSaver = (vMode == 1) ? YES : ((vMode == 0) ? NO : (sSFPEngineNCPU <= 1 || (sSFPEnginePhysMem > 0 && sSFPEnginePhysMem < 402653184ULL)));
    BOOL turboOn = SFPComputeEffectiveTurboMode();
    NSString *turboTag = turboOn ? @" · TURBO" : @"";
    NSString *srcTag = (src == 1) ? @"GL" : ((src == 2) ? @"3D" : @"VSync");
    BOOL stalled = (lastUpd > 0.0 && (CACurrentMediaTime() - lastUpd) > 1.5);

    if (stalled) {
        _primaryLabel.text = (ramMB > 0U)
            ? [NSString stringWithFormat:@"0 FPS · stalled · %u MB", (unsigned int)ramMB]
            : @"0 FPS · stalled";
        _primaryLabel.textColor = [UIColor colorWithRed:0.97f green:0.38f blue:0.38f alpha:1.0f];
        _secondaryLabel.text = [NSString stringWithFormat:@"%@ · %@%@ · paused",
                                (fps60 ? @"60Hz" : @"30Hz"),
                                (mipSaver ? @"Mip-1" : @"Full"),
                                turboTag];
    } else if (count > 0) {
        float avgMs = sumMs / (float)count;
        float fps = (avgMs > 0.1f) ? (1000.0f / avgMs) : 0.0f;
        if (fps > 120.0f) fps = 120.0f;

        if (ramMB > 0U) {
            _primaryLabel.text = [NSString stringWithFormat:@"%.0f FPS · %.1f ms · %u MB",
                                  (double)fps, (double)avgMs, (unsigned int)ramMB];
        } else {
            _primaryLabel.text = [NSString stringWithFormat:@"%.0f FPS · %.1f ms",
                                  (double)fps, (double)avgMs];
        }

        float goodFloor = fps60 ? 50.0f : 26.5f;
        float warnFloor = fps60 ? 32.0f : 19.0f;
        if (fps >= goodFloor) {
            _primaryLabel.textColor = [UIColor colorWithRed:0.29f green:0.89f blue:0.50f alpha:1.0f];
        } else if (fps >= warnFloor) {
            _primaryLabel.textColor = [UIColor colorWithRed:0.98f green:0.76f blue:0.22f alpha:1.0f];
        } else {
            _primaryLabel.textColor = [UIColor colorWithRed:0.97f green:0.38f blue:0.38f alpha:1.0f];
        }

        _secondaryLabel.text = [NSString stringWithFormat:@"peak %.1f ms · %@ · %@%@ · %@",
                                (double)peakMs,
                                (fps60 ? @"60Hz" : @"30Hz"),
                                (mipSaver ? @"Mip-1" : @"Full"),
                                turboTag,
                                srcTag];
    } else {
        _primaryLabel.text = (ramMB > 0U)
            ? [NSString stringWithFormat:@"-- FPS · -- ms · %u MB", (unsigned int)ramMB]
            : @"-- FPS · -- ms";
        _primaryLabel.textColor = [UIColor colorWithRed:0.49f green:0.83f blue:0.99f alpha:1.0f];
        _secondaryLabel.text = [NSString stringWithFormat:@"%@ · %@%@ · warming up...",
                                (fps60 ? @"60Hz" : @"30Hz"),
                                (mipSaver ? @"Mip-1" : @"Full"),
                                turboTag];
    }
    [self setNeedsDisplay];
}

- (void)drawRect:(CGRect)rect {
    (void)rect;
    CGContextRef ctx = UIGraphicsGetCurrentContext();
    if (!ctx) return;

    CGRect b = self.bounds;
    CGContextSetRGBFillColor(ctx, 0.067f, 0.078f, 0.098f, 0.90f);
    CGContextFillRect(ctx, b);

    CGFloat gx = 9.0f;
    CGFloat gy = 35.0f;
    CGFloat gw = b.size.width - 18.0f;
    CGFloat gh = b.size.height - 42.0f;
    if (gw <= 4.0f || gh <= 4.0f) return;

    CGRect graphRect = CGRectMake(gx, gy, gw, gh);
    UIBezierPath *plotPath = [UIBezierPath bezierPathWithRoundedRect:graphRect cornerRadius:8.0f];
    CGContextSaveGState(ctx);
    [plotPath addClip];
    CGContextSetRGBFillColor(ctx, 0.047f, 0.059f, 0.078f, 0.88f);
    CGContextFillRect(ctx, graphRect);

    const CGFloat maxScaleMs = 50.0f;
    CGFloat y60 = gy + gh * (1.0f - (16.67f / maxScaleMs));
    CGFloat y30 = gy + gh * (1.0f - (33.33f / maxScaleMs));
    CGFloat dashLengths[2] = { 3.0f, 3.0f };
    CGContextSaveGState(ctx);
    CGContextSetLineWidth(ctx, 0.75f);
    CGContextSetLineDash(ctx, 0.0f, dashLengths, 2);

    CGContextSetRGBStrokeColor(ctx, 0.20f, 0.83f, 0.60f, _target60Hz ? 0.48f : 0.22f);
    CGContextMoveToPoint(ctx, gx, y60);
    CGContextAddLineToPoint(ctx, gx + gw, y60);
    CGContextStrokePath(ctx);

    CGContextSetRGBStrokeColor(ctx, 0.99f, 0.88f, 0.55f, _target60Hz ? 0.24f : 0.46f);
    CGContextMoveToPoint(ctx, gx, y30);
    CGContextAddLineToPoint(ctx, gx + gw, y30);
    CGContextStrokePath(ctx);
    CGContextRestoreGState(ctx);

    if (_validSamples > 0) {
        CGFloat stepX = gw / (CGFloat)(SFP_PERF_HISTORY_LEN - 1);
        CGFloat baseY = gy + gh;

        CGContextSaveGState(ctx);
        BOOL started = NO;
        CGFloat firstX = gx;
        CGFloat lastX = gx;
        for (int i = 0; i < SFP_PERF_HISTORY_LEN; i++) {
            float ms = _plotMs[i];
            if (ms <= 0.1f) continue;
            if (ms > maxScaleMs) ms = maxScaleMs;
            CGFloat px = gx + (CGFloat)i * stepX;
            CGFloat py = baseY - (ms / maxScaleMs) * gh;
            if (!started) {
                CGContextMoveToPoint(ctx, px, baseY);
                CGContextAddLineToPoint(ctx, px, py);
                firstX = px;
                started = YES;
            } else {
                CGContextAddLineToPoint(ctx, px, py);
            }
            lastX = px;
        }
        if (started) {
            CGContextAddLineToPoint(ctx, lastX, baseY);
            CGContextAddLineToPoint(ctx, firstX, baseY);
            CGContextClosePath(ctx);
            CGContextClip(ctx);
            CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
            if (cs) {
                NSArray *gradColors = [NSArray arrayWithObjects:
                    (id)SFPColorFromHex(SFP_M3_PRIMARY_HEX, 0.34f).CGColor,
                    (id)SFPColorFromHex(SFP_M3_PRIMARY_HEX, 0.02f).CGColor,
                    nil];
                CGFloat locs[2] = { 0.0f, 1.0f };
                CGGradientRef grad = CGGradientCreateWithColors(cs, (CFArrayRef)gradColors, locs);
                if (grad) {
                    CGContextDrawLinearGradient(ctx, grad, CGPointMake(gx, gy), CGPointMake(gx, baseY), 0);
                    CGGradientRelease(grad);
                }
                CGColorSpaceRelease(cs);
            }
        }
        CGContextRestoreGState(ctx);

        started = NO;
        for (int i = 0; i < SFP_PERF_HISTORY_LEN; i++) {
            float ms = _plotMs[i];
            if (ms <= 0.1f) continue;
            if (ms > maxScaleMs) ms = maxScaleMs;
            CGFloat px = gx + (CGFloat)i * stepX;
            CGFloat py = baseY - (ms / maxScaleMs) * gh;
            if (!started) {
                CGContextMoveToPoint(ctx, px, py);
                started = YES;
            } else {
                CGContextAddLineToPoint(ctx, px, py);
            }
        }
        if (started) {
            CGContextSetLineWidth(ctx, 1.6f);
            CGContextSetLineJoin(ctx, kCGLineJoinRound);
            CGContextSetLineCap(ctx, kCGLineCapRound);
            CGContextSetRGBStrokeColor(ctx, 0.20f, 0.83f, 0.60f, 0.98f);
            CGContextStrokePath(ctx);
        }

        CGContextSetRGBFillColor(ctx, 0.99f, 0.65f, 0.65f, 0.92f);
        for (int i = 0; i < SFP_PERF_HISTORY_LEN; i++) {
            float ms = _plotMs[i];
            if (ms > 36.0f) {
                float clamped = (ms > maxScaleMs) ? maxScaleMs : ms;
                CGFloat px = gx + (CGFloat)i * stepX;
                CGFloat py = baseY - (clamped / maxScaleMs) * gh;
                CGContextFillEllipseInRect(ctx, CGRectMake(px - 1.5f, py - 1.5f, 3.0f, 3.0f));
            }
        }
    }
    CGContextRestoreGState(ctx);

    CGContextSetRGBStrokeColor(ctx, 1.0f, 1.0f, 1.0f, 0.08f);
    CGContextSetLineWidth(ctx, 1.0f);
    [plotPath stroke];
}
@end

// ============================================================================
// CFNetwork Live I/O Ring & DLC Download Progress HUD (512MB+ Expanded Capacity)
// ============================================================================
#define SFP_IO_RING_CAP 128
#define SFP_MAX_ENG_VARS 384
#define SFP_MAX_ENG_ACTS 256
#define SFP_CMD_Q_CAP 32

typedef enum {
    SFP_VAR_BOOL = 0,
    SFP_VAR_INT = 1,
    SFP_VAR_FLOAT = 2
} SFPEngVarType;

typedef enum {
    SFP_CMD_SET_VAR = 1,
    SFP_CMD_RESET_VAR = 2,
    SFP_CMD_RESET_ALL = 3,
    SFP_CMD_TRIGGER_ACTION = 4
} SFPEngCmdType;

typedef CFTypeRef SFPHTTPMessageRef;
typedef CFReadStreamRef (*SFPCFReadStreamCreateForHTTPRequestFn)(CFAllocatorRef alloc, SFPHTTPMessageRef request);
typedef CFIndex (*SFPCFHTTPMessageGetResponseStatusCodeFn)(SFPHTTPMessageRef response);
typedef CFURLRef (*SFPCFHTTPMessageCopyRequestURLFn)(SFPHTTPMessageRef request);
typedef CFStringRef (*SFPCFHTTPMessageCopyRequestMethodFn)(SFPHTTPMessageRef request);
typedef CFDataRef (*SFPCFHTTPMessageCopyBodyFn)(SFPHTTPMessageRef msg);
typedef CFStringRef (*SFPCFURLCopyPathFn)(CFURLRef url);
typedef CFStringRef (*SFPCFURLGetStringFn)(CFURLRef url);
typedef CFStringRef (*SFPCFHTTPMessageCopyHeaderFieldValueFn)(SFPHTTPMessageRef response, CFStringRef headerField);

typedef struct {
    double ts;
    char dir[4];
    char method[8];
    int status;
    int bytes;
    char url[192];
    char preview[256];
} SFPIORingEntry;

static pthread_mutex_t sSFPIOMutex = PTHREAD_MUTEX_INITIALIZER;
static SFPIORingEntry sSFPIORing[SFP_IO_RING_CAP];
static int sSFPIOWriteIdx = 0;
static int sSFPIOCount = 0;
static const void *sSFPSeenRespPtrs[8];
static int sSFPSeenRespIdx = 0;

static void SFPRecordIOEvent(const char *dir, const char *method, const char *url,
                             int status, int bytes, const uint8_t *body, size_t bodyLen) {
    SFPIORingEntry e;
    SFPZeroMem(&e, sizeof(e));
    e.ts = (double)time(NULL);
    SFPSafeStrCopy(e.dir, dir ? dir : "?", sizeof(e.dir));
    SFPSafeStrCopy(e.method, method ? method : "?", sizeof(e.method));
    e.status = status;
    e.bytes = bytes;
    if (url) {
        SFPSafeStrCopy(e.url, url, sizeof(e.url));
    }
    if (body && bodyLen > 0) {
        BOOL mostlyText = YES;
        size_t checkLen = bodyLen < 64 ? bodyLen : 64;
        for (size_t i = 0; i < checkLen; i++) {
            uint8_t c = body[i];
            if (c < 0x09 || (c > 0x0d && c < 0x20) || c >= 0x7f) {
                mostlyText = NO;
                break;
            }
        }
        if (mostlyText) {
            size_t out = 0;
            for (size_t i = 0; i < bodyLen && out < sizeof(e.preview) - 1; i++) {
                uint8_t c = body[i];
                e.preview[out++] = (c >= 0x20 && c < 0x7f) ? (char)c : ' ';
            }
            e.preview[out] = '\0';
        } else {
            static const char hex[] = "0123456789abcdef";
            size_t maxB = bodyLen < 48 ? bodyLen : 48;
            size_t out = 0;
            e.preview[0] = 'h'; e.preview[1] = 'e'; e.preview[2] = 'x'; e.preview[3] = ':';
            out = 4;
            for (size_t i = 0; i < maxB && out + 2 < sizeof(e.preview); i++) {
                e.preview[out++] = hex[(body[i] >> 4) & 0xf];
                e.preview[out++] = hex[body[i] & 0xf];
            }
            e.preview[out] = '\0';
        }
    }
    pthread_mutex_lock(&sSFPIOMutex);
    SFPCopyMem(&sSFPIORing[sSFPIOWriteIdx], &e, sizeof(e));
    sSFPIOWriteIdx = (sSFPIOWriteIdx + 1) % SFP_IO_RING_CAP;
    if (sSFPIOCount < SFP_IO_RING_CAP) sSFPIOCount++;
    pthread_mutex_unlock(&sSFPIOMutex);
}

static void SFPClearIORing(void) {
    pthread_mutex_lock(&sSFPIOMutex);
    sSFPIOCount = 0;
    sSFPIOWriteIdx = 0;
    pthread_mutex_unlock(&sSFPIOMutex);
}

static NSArray *SFPCopyIORingArray(NSUInteger limit) {
    NSMutableArray *out = [NSMutableArray array];
    pthread_mutex_lock(&sSFPIOMutex);
    int n = sSFPIOCount;
    if ((int)limit < n) n = (int)limit;
    for (int i = 0; i < n; i++) {
        int idx = (sSFPIOWriteIdx - 1 - i + SFP_IO_RING_CAP) % SFP_IO_RING_CAP;
        SFPIORingEntry e;
        SFPCopyMem(&e, &sSFPIORing[idx], sizeof(e));
        NSDictionary *d = [NSDictionary dictionaryWithObjectsAndKeys:
                           [NSNumber numberWithDouble:e.ts], @"ts",
                           [NSString stringWithUTF8String:e.dir], @"dir",
                           [NSString stringWithUTF8String:e.method], @"method",
                           [NSNumber numberWithInt:e.status], @"status",
                           [NSNumber numberWithInt:e.bytes], @"bytes",
                           [NSString stringWithUTF8String:e.url], @"url",
                           [NSString stringWithUTF8String:e.preview], @"preview",
                           nil];
        [out addObject:d];
    }
    pthread_mutex_unlock(&sSFPIOMutex);
    return out;
}

static SFPCFReadStreamCreateForHTTPRequestFn sOrigCFReadStreamCreateForHTTPRequest = NULL;
static SFPCFHTTPMessageGetResponseStatusCodeFn sOrigCFHTTPMessageGetResponseStatusCode = NULL;
static pthread_mutex_t sSFPDLMutex = PTHREAD_MUTEX_INITIALIZER;
static CFAbsoluteTime sLastDLCHitTime = 0.0;
static CFAbsoluteTime sLastProgressUpdate = 0.0;
static unsigned long sCurrentDLTotal = 0;
static unsigned long sCurrentDLHighWater = 0;

static void SFPPostHUDStatusC(const char *cstr, double duration, BOOL isError) {
    if (!cstr || !cstr[0]) return;
    SFPAddonBreadcrumb("hud", cstr);
    char *copy = strdup(cstr);
    if (!copy) return;
    dispatch_async(dispatch_get_main_queue(), ^{
        NSString *msg = [[NSString alloc] initWithUTF8String:copy];
        free(copy);
        if (msg) {
            SFPAddonHost *h = SFPHost();
            if (h) {
                [h setHUDStatus:msg duration:duration isError:isError];
            }
            [msg release];
        }
    });
}

static CFReadStreamRef sfp_CFReadStreamCreateForHTTPRequest(CFAllocatorRef alloc, SFPHTTPMessageRef request) {
    CFReadStreamRef stream = sOrigCFReadStreamCreateForHTTPRequest
        ? sOrigCFReadStreamCreateForHTTPRequest(alloc, request)
        : NULL;
    static SFPCFHTTPMessageCopyRequestURLFn sCopyReqURL = NULL;
    static SFPCFHTTPMessageCopyRequestMethodFn sCopyReqMethod = NULL;
    static SFPCFHTTPMessageCopyBodyFn sCopyMsgBody = NULL;
    static SFPCFURLCopyPathFn sCopyURLPath = NULL;
    static SFPCFURLGetStringFn sGetURLStr = NULL;
    if (!sCopyReqURL) sCopyReqURL = (SFPCFHTTPMessageCopyRequestURLFn)dlsym(RTLD_DEFAULT, "CFHTTPMessageCopyRequestURL");
    if (!sCopyReqMethod) sCopyReqMethod = (SFPCFHTTPMessageCopyRequestMethodFn)dlsym(RTLD_DEFAULT, "CFHTTPMessageCopyRequestMethod");
    if (!sCopyMsgBody) sCopyMsgBody = (SFPCFHTTPMessageCopyBodyFn)dlsym(RTLD_DEFAULT, "CFHTTPMessageCopyBody");
    if (!sCopyURLPath) sCopyURLPath = (SFPCFURLCopyPathFn)dlsym(RTLD_DEFAULT, "CFURLCopyPath");
    if (!sGetURLStr) sGetURLStr = (SFPCFURLGetStringFn)dlsym(RTLD_DEFAULT, "CFURLGetString");
    if (request && sCopyReqURL && sCopyURLPath) {
        CFURLRef url = sCopyReqURL(request);
        if (url) {
            char methodBuf[8];
            SFPSafeStrCopy(methodBuf, "GET", sizeof(methodBuf));
            if (sCopyReqMethod) {
                CFStringRef mCF = sCopyReqMethod(request);
                if (mCF) {
                    CFStringGetCString(mCF, methodBuf, sizeof(methodBuf), kCFStringEncodingUTF8);
                    CFRelease(mCF);
                }
            }
            char fullUrlBuf[192];
            fullUrlBuf[0] = '\0';
            if (sGetURLStr) {
                CFStringRef fullCF = sGetURLStr(url);
                if (fullCF) {
                    CFStringGetCString(fullCF, fullUrlBuf, sizeof(fullUrlBuf), kCFStringEncodingUTF8);
                }
            }
            if (fullUrlBuf[0] && strstr(fullUrlBuf, "/private/") == NULL) {
                CFDataRef reqBody = sCopyMsgBody ? sCopyMsgBody(request) : NULL;
                const uint8_t *bPtr = reqBody ? CFDataGetBytePtr(reqBody) : NULL;
                size_t bLen = reqBody ? (size_t)CFDataGetLength(reqBody) : 0;
                SFPRecordIOEvent("OUT", methodBuf, fullUrlBuf, 0, (int)bLen, bPtr, bLen);
                if (reqBody) CFRelease(reqBody);
            }
            CFStringRef pathCF = sCopyURLPath(url);
            if (pathCF) {
                char pathBuf[512];
                if (CFStringGetCString(pathCF, pathBuf, sizeof(pathBuf), kCFStringEncodingUTF8)) {
                    SFPAddonBreadcrumb("http", pathBuf);
                    CFAbsoluteTime now = CFAbsoluteTimeGetCurrent();
                    size_t plen = strlen(pathBuf);
                    if (strstr(pathBuf, "/fm-0036/manifest") != NULL) {
                        pthread_mutex_lock(&sSFPDLMutex);
                        sLastDLCHitTime = now;
                        sCurrentDLTotal = 0;
                        sCurrentDLHighWater = 0;
                        pthread_mutex_unlock(&sSFPDLMutex);
                        SFPPostHUDStatusC("DLC Check...", 4.0, NO);
                    } else if (strstr(pathBuf, "/fm-0036/") != NULL &&
                               plen >= 4 &&
                               pathBuf[plen - 4] == '.' &&
                               pathBuf[plen - 3] == 'b' &&
                               pathBuf[plen - 2] == 'i' &&
                               pathBuf[plen - 1] == 'n') {
                        pthread_mutex_lock(&sSFPDLMutex);
                        sLastDLCHitTime = now;
                        BOOL showFetch = ((now - sLastProgressUpdate) > 0.6 && sCurrentDLHighWater == 0);
                        pthread_mutex_unlock(&sSFPDLMutex);
                        if (showFetch) {
                            SFPPostHUDStatusC("DLC Fetching...", 4.0, NO);
                        }
                    } else if (strstr(pathBuf, "/cloudsave/upload/") != NULL) {
                        SFPPostHUDStatusC("Cloud Saving...", 4.0, NO);
                    } else if (strstr(pathBuf, "/cloudsave/download/") != NULL &&
                               strstr(pathBuf, "legacy_p") == NULL) {
                        SFPPostHUDStatusC("Cloud Loading...", 3.0, NO);
                    } else if (strstr(pathBuf, "/CC_Sync.php") != NULL) {
                        pthread_mutex_lock(&sSFPDLMutex);
                        BOOL recentDL = ((now - sLastDLCHitTime) <= 3.0);
                        pthread_mutex_unlock(&sSFPDLMutex);
                        if ((now - sSFPLaunchTime) < 20.0 && !recentDL) {
                            SFPPostHUDStatusC("Syncing...", 3.0, NO);
                        }
                    }
                }
                CFRelease(pathCF);
            }
            CFRelease(url);
        }
    }
    return stream;
}

static CFIndex sfp_CFHTTPMessageGetResponseStatusCode(SFPHTTPMessageRef response) {
    CFIndex code = sOrigCFHTTPMessageGetResponseStatusCode
        ? sOrigCFHTTPMessageGetResponseStatusCode(response)
        : 0;
    static SFPCFHTTPMessageCopyHeaderFieldValueFn sCopyHeader = NULL;
    static SFPCFHTTPMessageCopyBodyFn sCopyRespBody = NULL;
    if (!sCopyHeader) sCopyHeader = (SFPCFHTTPMessageCopyHeaderFieldValueFn)dlsym(RTLD_DEFAULT, "CFHTTPMessageCopyHeaderFieldValue");
    if (!sCopyRespBody) sCopyRespBody = (SFPCFHTTPMessageCopyBodyFn)dlsym(RTLD_DEFAULT, "CFHTTPMessageCopyBody");
    if (response && code > 0) {
        BOOL alreadySeen = NO;
        pthread_mutex_lock(&sSFPIOMutex);
        for (int i = 0; i < 8; i++) {
            if (sSFPSeenRespPtrs[i] == (const void *)response) {
                alreadySeen = YES;
                break;
            }
        }
        if (!alreadySeen) {
            sSFPSeenRespPtrs[sSFPSeenRespIdx] = (const void *)response;
            sSFPSeenRespIdx = (sSFPSeenRespIdx + 1) % 8;
        }
        pthread_mutex_unlock(&sSFPIOMutex);
        if (!alreadySeen) {
            CFDataRef respBody = sCopyRespBody ? sCopyRespBody(response) : NULL;
            const uint8_t *bPtr = respBody ? CFDataGetBytePtr(respBody) : NULL;
            size_t bLen = respBody ? (size_t)CFDataGetLength(respBody) : 0;
            SFPRecordIOEvent("IN", "HTTP", "cfnetwork-response", (int)code, (int)bLen, bPtr, bLen);
            if (respBody) CFRelease(respBody);
        }
    }
    if (response && sCopyHeader) {
        CFAbsoluteTime now = CFAbsoluteTimeGetCurrent();
        pthread_mutex_lock(&sSFPDLMutex);
        CFAbsoluteTime lastHit = sLastDLCHitTime;
        pthread_mutex_unlock(&sSFPDLMutex);

        if ((now - lastHit) < 15.0) {
            CFStringRef cr = sCopyHeader(response, CFSTR("Content-Range"));
            if (cr) {
                char buf[128];
                if (CFStringGetCString(cr, buf, sizeof(buf), kCFStringEncodingUTF8)) {
                    unsigned long start = 0, end = 0, total = 0;
                    if (sscanf(buf, "bytes %lu-%lu/%lu", &start, &end, &total) == 3 && total > 0) {
                        unsigned long done = end + 1UL;
                        if (done > total) done = total;

                        BOOL shouldEmit = NO;
                        unsigned long emitDone = 0;
                        pthread_mutex_lock(&sSFPDLMutex);
                        if (total != sCurrentDLTotal || (now - sLastProgressUpdate) > 10.0) {
                            sCurrentDLTotal = total;
                            sCurrentDLHighWater = 0;
                        }
                        if (done >= sCurrentDLHighWater) {
                            sCurrentDLHighWater = done;
                        }
                        emitDone = sCurrentDLHighWater;
                        int pct = (int)(((double)emitDone * 100.0) / (double)total);
                        if (pct < 0) pct = 0;
                        if (pct > 100) pct = 100;
                        if (pct >= 100 || (now - sLastProgressUpdate) >= 0.25) {
                            sLastProgressUpdate = now;
                            shouldEmit = YES;
                        }
                        pthread_mutex_unlock(&sSFPDLMutex);

                        if (shouldEmit) {
                            double doneMB = (double)emitDone / 1048576.0;
                            double totalMB = (double)total / 1048576.0;
                            char msgBuf[96];
                            if (totalMB >= 2.0) {
                                snprintf(msgBuf, sizeof(msgBuf), "DL %d%% (%.0f/%.0fM) %ld", pct, doneMB, totalMB, (long)code);
                            } else {
                                snprintf(msgBuf, sizeof(msgBuf), "DL %d%% (%.1fM) %ld", pct, totalMB, (long)code);
                            }
                            SFPPostHUDStatusC(msgBuf, 3.0, NO);
                        }
                    }
                }
                CFRelease(cr);
            } else if (code >= 400 && code != 404 && (now - lastHit) < 5.0) {
                char msgBuf[64];
                snprintf(msgBuf, sizeof(msgBuf), "DLC HTTP %ld", (long)code);
                SFPPostHUDStatusC(msgBuf, 4.0, YES);
            }
        }
    }
    return code;
}

// ============================================================================
// Home Store ThumbnailCache Optimizer
// ============================================================================
typedef void *(*SFPThumbProviderCtorFn)(void *self, uint32_t flags);
static SFPThumbProviderCtorFn sOrigThumbProviderCtor = NULL;
static BOOL sSFPHomeStoreSigVerified = NO;
static BOOL sSFPThumbCacheTuned = NO;
static uintptr_t sSFPBinarySlide = 0;
static int sSFPThumbDim = 128;

static void * __attribute__((unused)) sfp_ThumbnailProviderCtor(void *self, uint32_t flags) {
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
    if (*maxBg == 1 &&
        ((*maxRender == 1 && *maxEvict == 4) ||
         (*maxRender == 2 && *maxEvict == 12) ||
         (*maxRender == 3 && *maxEvict == 16) ||
         (*maxRender == 4 && *maxEvict == 20) ||
         (*maxRender == 2 && *maxEvict == 4))) {
        int newRender = 1;
        int newEvict  = 4;
        *maxRender = newRender;
        *maxEvict  = newEvict;
        sSFPThumbCacheTuned = YES;
        char bbuf[64];
        snprintf(bbuf, sizeof(bbuf), "render=%d evict=%d dim=%d", newRender, newEvict, sSFPThumbDim);
        SFPAddonBreadcrumb("thumb_opt", bbuf);
    }
}

static void SFPInstallHomeStoreEngineOptimizations(NSString *bundleID) {
    if (!bundleID || ![bundleID hasPrefix:@"com.ea.sims3"]) return;
    const struct mach_header *mh = _dyld_get_image_header(0);
    if (!mh || mh->magic != MH_MAGIC || mh->cputype != CPU_TYPE_ARM) return;

    uintptr_t slide = (uintptr_t)_dyld_get_image_vmaddr_slide(0);
    const uint32_t *consts = (const uint32_t *)(slide + 0x00762150);
    const uint32_t *ctorInsns = (const uint32_t *)(slide + 0x007635b0);
    BOOL stockConsts = (consts[0] == 1 && consts[1] == 0 && consts[2] == 1 && consts[3] == 4);
    BOOL patchedConsts = (consts[0] == 1 && consts[1] == 0 && consts[2] == 2 && consts[3] == 12);
    if ((!stockConsts && !patchedConsts) ||
        ctorInsns[0] != 0xe30228b4 || ctorInsns[1] != 0xe3a03000 ||
        *(const uint32_t *)(slide + 0x007635f4) != 0xe3a01080) {
        return;
    }

    sSFPBinarySlide = slide;
    sSFPHomeStoreSigVerified = YES;

    // 512MB+ floor (iPad 2, iPad 4): keep full 128x128 native sharpness everywhere
    sSFPThumbDim = 128;

    SFPTuneThumbnailCacheBudgetsIfReady();
}

// ============================================================================
// Engine Lag Optimizers (4-Way SBIN Cache + UI Event Fast-Paths + Async Thumbs)
// ============================================================================
#define SFP_SBIN_CACHE_SETS 4096
#define SFP_SBIN_CACHE_WAYS 4
#define SFP_SBIN_CACHE_KEY_MAX 56   // incl. NUL; keys >= 55 chars bypass the cache
_Static_assert((SFP_SBIN_CACHE_SETS & (SFP_SBIN_CACHE_SETS - 1)) == 0, "SBIN cache sets must be a power of two");
_Static_assert((SFP_SBIN_CACHE_WAYS & (SFP_SBIN_CACHE_WAYS - 1)) == 0, "SBIN cache ways must be a power of two");
_Static_assert(SFP_SBIN_CACHE_WAYS <= 256, "round-robin index is a uint8_t");

typedef struct {
    void *sbin;
    void *baseEntries;
    void *baseStrBuf;
    uint32_t totalCnt;
    uint32_t hash;
    int32_t result;
    uint8_t len;
    uint8_t valid;
    char str[SFP_SBIN_CACHE_KEY_MAX];
} SFPSbinCacheEntry;

static SFPSbinCacheEntry sSFPSbinCache[SFP_SBIN_CACHE_SETS][SFP_SBIN_CACHE_WAYS];
static uint8_t sSFPSbinCacheRR[SFP_SBIN_CACHE_SETS];
static pthread_mutex_t sSFPSbinCacheLock = PTHREAD_MUTEX_INITIALIZER;
typedef int32_t (*SFPSbinFindStringFn)(void *sbin, const char *str);
static SFPSbinFindStringFn sOrigSbinFindString = NULL;

static int32_t sfp_SbinFindString(void *sbin, const char *str) {
    if (!sbin || !str || str[0] == '\0') {
        return sOrigSbinFindString ? sOrigSbinFindString(sbin, str) : -1;
    }
    uint32_t hash = 0x811c9dc5U;
    uint32_t len = 0;
    const uint8_t *p = (const uint8_t *)str;
    while (p[len] != '\0') {
        if (len >= (uint32_t)(SFP_SBIN_CACHE_KEY_MAX - 1)) {
            return sOrigSbinFindString ? sOrigSbinFindString(sbin, str) : -1;
        }
        hash ^= (uint32_t)p[len];
        hash *= 0x01000193U;
        len++;
    }

    void *baseEntries = *(void **)((uint8_t *)sbin + 212);
    int32_t baseCnt = *(int32_t *)((uint8_t *)sbin + 216);
    int32_t deltaCnt = *(int32_t *)((uint8_t *)sbin + 236);
    void *baseStrBuf = *(void **)((uint8_t *)sbin + 240);
    uint32_t totalCnt = (uint32_t)(baseCnt + deltaCnt);
    uint32_t setIdx = (hash ^ (((uintptr_t)sbin) >> 4)) & (uint32_t)(SFP_SBIN_CACHE_SETS - 1);

    if (pthread_mutex_trylock(&sSFPSbinCacheLock) == 0) {
        for (int w = 0; w < SFP_SBIN_CACHE_WAYS; w++) {
            SFPSbinCacheEntry *e = &sSFPSbinCache[setIdx][w];
            if (e->valid &&
                e->sbin == sbin &&
                e->baseEntries == baseEntries &&
                e->baseStrBuf == baseStrBuf &&
                e->totalCnt == totalCnt &&
                e->hash == hash &&
                e->len == (uint8_t)len &&
                SFPCStringEqual(e->str, str)) {
                int32_t hitRes = e->result;
                pthread_mutex_unlock(&sSFPSbinCacheLock);
                OSAtomicIncrement32Barrier(&sSFPOptSbinCacheHits);
                return hitRes;
            }
        }
        pthread_mutex_unlock(&sSFPSbinCacheLock);
    }

    int32_t res = sOrigSbinFindString ? sOrigSbinFindString(sbin, str) : -1;
    OSAtomicIncrement32Barrier(&sSFPOptSbinCacheMisses);

    if (pthread_mutex_trylock(&sSFPSbinCacheLock) == 0) {
        int slot = -1;
        for (int w = 0; w < SFP_SBIN_CACHE_WAYS; w++) {
            if (!sSFPSbinCache[setIdx][w].valid) {
                slot = w;
                break;
            }
        }
        if (slot < 0) {
            uint8_t rr = (uint8_t)((sSFPSbinCacheRR[setIdx] + 1U) & (uint8_t)(SFP_SBIN_CACHE_WAYS - 1));
            sSFPSbinCacheRR[setIdx] = rr;
            slot = (int)rr;
        }
        SFPSbinCacheEntry *dst = &sSFPSbinCache[setIdx][slot];
        dst->sbin = sbin;
        dst->baseEntries = baseEntries;
        dst->baseStrBuf = baseStrBuf;
        dst->totalCnt = totalCnt;
        dst->hash = hash;
        dst->result = res;
        dst->len = (uint8_t)len;
        SFPSafeStrCopy(dst->str, str, sizeof(dst->str));
        dst->valid = 1;
        pthread_mutex_unlock(&sSFPSbinCacheLock);
    }
    return res;
}

typedef uint32_t (*SFPEventTypeIdFn)(void);
typedef uint32_t (*SFPWidgetOnEventFn)(void *widget, void *event);

// Raw engine event type ids (stable constants in the v5.26.1 binary, unlike the
// press/release/move/4 ids, which are registered at runtime and fetched via getters).
#define SFP_EVT_BTN_PTR_A        1U
#define SFP_EVT_BTN_PTR_B        3U
#define SFP_EVT_BTN_PTR_C        5U
#define SFP_EVT_BTN_PTR_LONG     1011U
// Lifecycle/visibility events every widget must always receive (never fast-skipped).
#define SFP_EVT_LIFECYCLE_31     31U
#define SFP_EVT_LIFECYCLE_33     33U
#define SFP_EVT_LIFECYCLE_34     34U
#define SFP_EVT_LIFECYCLE_35     35U
// Widget::DispatchEvent always broadcasts 28..35 and 1003/1006/1007/1014/1018 to children.
#define SFP_EVT_FORCE_BCAST_LO   28U
#define SFP_EVT_FORCE_BCAST_EXT  1003U
#define SFP_EVT_FORCE_BCAST_MASK 0x8819U

// Widget object layout offsets (v5.26.1 armv7)
#define SFP_W_OFF_VISIBLE        0x70U   // u8 visible/enabled
#define SFP_W_OFF_ALPHA          0x54U   // u32 packed colour, alpha in top byte
#define SFP_W_OFF_WIDTH          52U     // float width (sign-masked)
#define SFP_W_OFF_HEIGHT         56U     // float height (sign-masked)
#define SFP_W_OFF_HIT_ENABLED    112U    // u8 hit-testing enabled
#define SFP_W_OFF_HOVER          121U    // u8 hover/pressed latch cleared on skip
#define SFP_W_OFF_CHILD_BEGIN    0x84U
#define SFP_W_OFF_CHILD_END      0x88U
#define SFP_W_OFF_LISTENER_A     0x98U
#define SFP_W_OFF_LISTENER_B     0xb8U
#define SFP_W_OFF_BTN_STATE      0xc4U
#define SFP_VT_SLOT_BROADCAST    (0x30U / 4U)
#define SFP_VT_SLOT_ONEVENT      (0xb4U / 4U)

static SFPEventTypeIdFn sSFPEvtGetPress = NULL;
static SFPEventTypeIdFn sSFPEvtGetRelease = NULL;
static SFPEventTypeIdFn sSFPEvtGetMove = NULL;
static SFPEventTypeIdFn sSFPEvtGet4 = NULL;
// Getter at 0x00e1c640: an engine event id that, like the lifecycle ids, is always delivered.
static SFPEventTypeIdFn sSFPEvtGetAlwaysDeliver = NULL;
static volatile BOOL sSFPEvtIdsReady = NO;
static uint32_t sSFPEvtIdPress = 0;
static uint32_t sSFPEvtIdRelease = 0;
static uint32_t sSFPEvtIdMove = 0;
static uint32_t sSFPEvtId4 = 0;
static uint32_t sSFPEvtIdAlwaysDeliver = 0xFFFFFFFFU;
static SFPWidgetOnEventFn sOrigWidgetOnEvent = NULL;
static SFPWidgetOnEventFn sOrigButtonWidgetOnEvent = NULL;
static SFPWidgetOnEventFn sOrigWidgetDispatchEvent = NULL;
static void *sSFPAddrWidgetOnEvent = NULL;
static void *sSFPAddrButtonOnEvent = NULL;
static void *sSFPAddrBaseOnEvent = NULL;
static void *sSFPAddrBaseOnEvent2 = NULL;
static void *sSFPAddrBroadcastEvent = NULL;
// Live kill-switch for the UI event fast-paths (Dev Lab "UI Fast-Path"); hooks pass
// straight through to the originals when NO, so no reinstall is needed to rule them out.
static volatile BOOL sSFPUIFastPathEnabled = YES;

static BOOL SFPIsUIFastPathEnabled(void) {
    id obj = [[NSUserDefaults standardUserDefaults] objectForKey:kSFPPrefUIFastPath];
    if (obj != nil && [obj respondsToSelector:@selector(boolValue)]) {
        return [obj boolValue];
    }
    return YES;
}

static void SFPSetUIFastPathEnabled(BOOL enabled) {
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    [ud setBool:enabled forKey:kSFPPrefUIFastPath];
    [ud synchronize];
    sSFPUIFastPathEnabled = enabled;
    OSMemoryBarrier();
}

static inline void SFPEnsureEventIdsReady(void) {
    if (!sSFPEvtIdsReady && sSFPEvtGetPress && sSFPEvtGetRelease && sSFPEvtGetMove && sSFPEvtGet4) {
        sSFPEvtIdPress = sSFPEvtGetPress();
        sSFPEvtIdRelease = sSFPEvtGetRelease();
        sSFPEvtIdMove = sSFPEvtGetMove();
        sSFPEvtId4 = sSFPEvtGet4();
        if (sSFPEvtGetAlwaysDeliver) {
            sSFPEvtIdAlwaysDeliver = sSFPEvtGetAlwaysDeliver();
        }
        OSMemoryBarrier();
        sSFPEvtIdsReady = YES;
    }
}

static inline uint32_t SFPEventTypeId(const void *event) {
    return *(const uint32_t *)((const uint8_t *)event + 4);
}

static inline BOOL SFPEventAlwaysDelivered(uint32_t tid) {
    return tid == SFP_EVT_LIFECYCLE_31 || tid == SFP_EVT_LIFECYCLE_33 ||
           tid == SFP_EVT_LIFECYCLE_34 || tid == SFP_EVT_LIFECYCLE_35 ||
           tid == sSFPEvtIdAlwaysDeliver;
}

static inline BOOL SFPWidgetHasNoListeners(const uint8_t *w) {
    return *(void *const *)(w + SFP_W_OFF_LISTENER_A) == NULL &&
           *(void *const *)(w + SFP_W_OFF_LISTENER_B) == NULL;
}

// --- Pure predicates: YES when the stock OnEvent would return 0 doing nothing ---------
// (Widget::OnEvent additionally clears the hover latch; callers replay that themselves.)

static inline BOOL SFPWidgetOnEventSkippable(const uint8_t *w, uint32_t tid) {
    if (!sSFPEvtIdsReady) return NO;
    if (tid != sSFPEvtIdPress && tid != sSFPEvtIdRelease && tid != sSFPEvtIdMove && tid != sSFPEvtId4) {
        return NO;
    }
    return w[SFP_W_OFF_HIT_ENABLED] == 0 ||
           ((*(const uint32_t *)(w + SFP_W_OFF_WIDTH) & 0x7fffffffU) == 0U) ||
           ((*(const uint32_t *)(w + SFP_W_OFF_HEIGHT) & 0x7fffffffU) == 0U);
}

static inline BOOL SFPButtonOnEventSkippable(const uint8_t *w, uint32_t tid) {
    if (!sSFPEvtIdsReady) return NO;
    BOOL isBtnPtr = (tid == SFP_EVT_BTN_PTR_A || tid == SFP_EVT_BTN_PTR_B ||
                     tid == SFP_EVT_BTN_PTR_C || tid == SFP_EVT_BTN_PTR_LONG);
    BOOL btnActive = ((w[SFP_W_OFF_BTN_STATE] & 1U) != 0U) && (w[SFP_W_OFF_VISIBLE] != 0U) &&
                     (*(const uint32_t *)(w + SFP_W_OFF_ALPHA) >= 0x01000000U);
    if (isBtnPtr && btnActive) return NO;
    return !SFPEventAlwaysDelivered(tid) && SFPWidgetHasNoListeners(w);
}

static inline BOOL SFPBaseOnEventSkippable(const uint8_t *w, uint32_t tid, BOOL needNoListeners) {
    if (!sSFPEvtIdsReady || SFPEventAlwaysDelivered(tid)) return NO;
    return needNoListeners ? SFPWidgetHasNoListeners(w) : YES;
}

// --- Hooks ------------------------------------------------------------------------------

static uint32_t sfp_WidgetOnEvent(void *widget, void *event) {
    if (sSFPUIFastPathEnabled && widget && event) {
        SFPEnsureEventIdsReady();
        if (SFPWidgetOnEventSkippable((const uint8_t *)widget, SFPEventTypeId(event))) {
            ((uint8_t *)widget)[SFP_W_OFF_HOVER] = 0;
            OSAtomicIncrement32Barrier(&sSFPOptWidgetFastSkips);
            return 0U;
        }
    }
    return sOrigWidgetOnEvent ? sOrigWidgetOnEvent(widget, event) : 0U;
}

// ButtonWidget::OnEvent is shared by every button in the game (Home Store cards, dialogs,
// build menu, HUD), so the skip only fires for events that the stock handler provably
// ignores: non-pointer events on buttons with no listeners, minus lifecycle events.
static uint32_t sfp_ButtonWidgetOnEvent(void *widget, void *event) {
    if (sSFPUIFastPathEnabled && widget && event) {
        SFPEnsureEventIdsReady();
        if (SFPButtonOnEventSkippable((const uint8_t *)widget, SFPEventTypeId(event))) {
            OSAtomicIncrement32Barrier(&sSFPOptWidgetFastSkips);
            return 0U;
        }
    }
    return sOrigButtonWidgetOnEvent ? sOrigButtonWidgetOnEvent(widget, event) : 0U;
}

// Widget::DispatchEvent wrapper. It never re-implements dispatch: it only returns 0 early
// for *leaf* widgets (stock BroadcastEvent + empty child list) whose OnEvent would itself
// fast-skip, i.e. when the original is guaranteed to return 0. Everything else, including
// inactive widgets, forced broadcasts and custom OnEvent/BroadcastEvent overrides, goes
// through the original untouched.
static uint32_t sfp_WidgetDispatchEvent(void *widget, void *event) {
    if (!sSFPUIFastPathEnabled || !widget || !event || !sOrigWidgetDispatchEvent) {
        return sOrigWidgetDispatchEvent ? sOrigWidgetDispatchEvent(widget, event) : 0U;
    }
    SFPEnsureEventIdsReady();
    const uint8_t *w = (const uint8_t *)widget;
    uint32_t tid = SFPEventTypeId(event);

    BOOL forceBroadcast = ((tid - SFP_EVT_FORCE_BCAST_LO) < 8U) ||
                          ((tid - SFP_EVT_FORCE_BCAST_EXT) <= 15U &&
                           (((SFP_EVT_FORCE_BCAST_MASK >> (tid - SFP_EVT_FORCE_BCAST_EXT)) & 1U) != 0U));
    BOOL active = w[SFP_W_OFF_VISIBLE] != 0U && *(const uint32_t *)(w + SFP_W_OFF_ALPHA) >= 0x01000000U;
    if (forceBroadcast || !active) {
        // Forced broadcasts must reach children; inactive widgets are already a cheap
        // early-return inside the original.
        return sOrigWidgetDispatchEvent(widget, event);
    }

    void *const *vtbl = *(void *const *const *)widget;
    if (vtbl[SFP_VT_SLOT_BROADCAST] != sSFPAddrBroadcastEvent ||
        *(void *const *)(w + SFP_W_OFF_CHILD_BEGIN) != *(void *const *)(w + SFP_W_OFF_CHILD_END)) {
        return sOrigWidgetDispatchEvent(widget, event);
    }

    void *onEvtFn = vtbl[SFP_VT_SLOT_ONEVENT];
    BOOL skip = NO;
    BOOL clearHover = NO;
    if (onEvtFn == sSFPAddrButtonOnEvent) {
        skip = SFPButtonOnEventSkippable(w, tid);
    } else if (onEvtFn == sSFPAddrWidgetOnEvent) {
        skip = clearHover = SFPWidgetOnEventSkippable(w, tid);
    } else if (onEvtFn == sSFPAddrBaseOnEvent2) {
        skip = SFPBaseOnEventSkippable(w, tid, NO);
    } else if (onEvtFn == sSFPAddrBaseOnEvent) {
        skip = SFPBaseOnEventSkippable(w, tid, YES);
    }
    if (!skip) {
        return sOrigWidgetDispatchEvent(widget, event);
    }
    if (clearHover) {
        ((uint8_t *)widget)[SFP_W_OFF_HOVER] = 0;
    }
    OSAtomicIncrement32Barrier(&sSFPOptWidgetFastSkips);
    return 0U;
}

typedef void (*SFPThumbnailCacheUpdateFn)(void *cache, void *renderCtx);
static SFPThumbnailCacheUpdateFn sOrigThumbnailCacheUpdate = NULL;

static void sfp_ThumbnailCacheUpdate(void *cache, void *renderCtx) {
    if (cache) {
        uint8_t *flushFlag = (uint8_t *)cache + 0x78;
        if (*flushFlag != 0) {
            *flushFlag = 0;
            OSAtomicIncrement32Barrier(&sSFPOptThumbFlushDeferred);
        }
        int *maxBg     = (int *)((uint8_t *)cache + 0x14);
        int *maxRender = (int *)((uint8_t *)cache + 0x1c);
        int *maxEvict  = (int *)((uint8_t *)cache + 0x20);
        if (*maxBg == 1) {
            if (*maxRender != 1) *maxRender = 1;
            if (*maxEvict != 4)  *maxEvict  = 4;
        }
    }
    if (sOrigThumbnailCacheUpdate) {
        sOrigThumbnailCacheUpdate(cache, renderCtx);
    }
}

static void SFPInstallEnginePerfOptimizations(NSString *bundleID) {
    if (!bundleID || ![bundleID hasPrefix:@"com.ea.sims3"]) return;
    const struct mach_header *mh = _dyld_get_image_header(0);
    if (!mh || mh->magic != MH_MAGIC || mh->cputype != CPU_TYPE_ARM) return;
    SFPMSHookFunctionFn hookFn = SFPResolveMSHookFunction();
    if (!hookFn) return;

    uintptr_t slide = (uintptr_t)_dyld_get_image_vmaddr_slide(0);
    char bbuf[96];
    int hookedCount = 0;
    sSFPUIFastPathEnabled = SFPIsUIFastPathEnabled();
    OSMemoryBarrier();

    // 1. Hook SBIN::FindString (0x00d9649c) with 4-way 16,384-slot cache (caches misses too!)
    const uint32_t *sbinInsns = (const uint32_t *)(slide + 0x00d9649cUL);
    if (sbinInsns[0] == 0xe92d40f0U && sbinInsns[1] == 0xe28d700cU &&
        sbinInsns[2] == 0xe92d0d00U && sbinInsns[3] == 0xe24dd024U) {
        hookFn((void *)(slide + 0x00d9649cUL), (void *)sfp_SbinFindString, (void **)&sOrigSbinFindString);
        hookedCount++;
    }

    // 2. Hook Widget::OnEvent (0x00e12758) with disabled/zero-size fast-path
    const uint32_t *wgtInsns = (const uint32_t *)(slide + 0x00e12758UL);
    if (wgtInsns[0] == 0xe92d40f0U && wgtInsns[1] == 0xe28d700cU &&
        wgtInsns[2] == 0xe52d8004U && wgtInsns[3] == 0xe24dd01cU) {
        sSFPEvtGetPress   = (SFPEventTypeIdFn)(slide + 0x00ce1388UL);
        sSFPEvtGetRelease = (SFPEventTypeIdFn)(slide + 0x00ce161cUL);
        sSFPEvtGetMove    = (SFPEventTypeIdFn)(slide + 0x00ce18b0UL);
        sSFPEvtGet4       = (SFPEventTypeIdFn)(slide + 0x00ce1b44UL);
        sSFPEvtGetAlwaysDeliver = (SFPEventTypeIdFn)(slide + 0x00e1c640UL);
        sSFPAddrWidgetOnEvent = (void *)(slide + 0x00e12758UL);
        sSFPAddrBaseOnEvent   = (void *)(slide + 0x00e0f4dcUL);
        sSFPAddrBaseOnEvent2  = (void *)(slide + 0x00e132bcUL);
        sSFPAddrBroadcastEvent = (void *)(slide + 0x00df50b4UL);
        hookFn((void *)(slide + 0x00e12758UL), (void *)sfp_WidgetOnEvent, (void **)&sOrigWidgetOnEvent);
        hookedCount++;
    }

    // 3. Hook ThumbnailCache::Update (0x00762574) to keep async thumbnail budget smooth (1/frame)
    const uint32_t *tcInsns = (const uint32_t *)(slide + 0x00762574UL);
    if (tcInsns[0] == 0xe92d40f0U && tcInsns[1] == 0xe28d700cU &&
        tcInsns[2] == 0xe92d0d00U && tcInsns[3] == 0xed2d8b02U) {
        hookFn((void *)(slide + 0x00762574UL), (void *)sfp_ThumbnailCacheUpdate, (void **)&sOrigThumbnailCacheUpdate);
        hookedCount++;
    }

    // 4. Hook ButtonWidget::OnEvent (0x002fde20): fast-skip events every button ignores (all buttons, not only Home Store cards)
    const uint32_t *btnInsns = (const uint32_t *)(slide + 0x002fde20UL);
    if (btnInsns[0] == 0xe92d40f0U && btnInsns[1] == 0xe28d700cU &&
        btnInsns[2] == 0xe52d8004U && btnInsns[3] == 0xe1a05000U) {
        sSFPAddrButtonOnEvent = (void *)(slide + 0x002fde20UL);
        hookFn((void *)(slide + 0x002fde20UL), (void *)sfp_ButtonWidgetOnEvent, (void **)&sOrigButtonWidgetOnEvent);
        hookedCount++;
    }

    // 5. Hook Widget::DispatchEvent (0x002fee70): leaf-widget short-circuit (needs addresses from step 2)
    const uint32_t *dispInsns = (const uint32_t *)(slide + 0x002fee70UL);
    if (sSFPAddrBroadcastEvent != NULL && dispInsns[0] == 0xe92d40f0U && dispInsns[1] == 0xe28d700cU &&
        dispInsns[2] == 0xe1a04001U && dispInsns[3] == 0xe1a05000U) {
        hookFn((void *)(slide + 0x002fee70UL), (void *)sfp_WidgetDispatchEvent, (void **)&sOrigWidgetDispatchEvent);
        hookedCount++;
    }

    snprintf(bbuf, sizeof(bbuf), "hooks=%d", hookedCount);
    SFPAddonBreadcrumb("perf_opt", bbuf);
}

// ============================================================================
// WeatherSystem Overrides + Universal Engine Manipulator
// ============================================================================
typedef void (*SFPBoostInvokerFn)(const void **functorPtr);
typedef struct {
    BOOL ready;
    SFPBoostInvokerFn invoker;
    uint32_t functorWords[4];
} SFPWeatherSlot;

static BOOL sSFPEngineHooksInstalled = NO;
static uintptr_t sSFPEngineSlide = 0;
static uint8_t *sSFPEngineGraphsPtr = NULL;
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
static float sSFPOrigLODBias = 0.0f;
static uint8_t *sSFPEngineMergeDrawPtr = NULL;
static uint8_t sSFPOrigMergeDraw = 0;
static SFPWeatherSlot sSFPWeatherActions[7];
static volatile int32_t sSFPPendingGraphVal = -1;
static volatile int32_t sSFPPendingDiscardMipsVal = -1;
static volatile int32_t sSFPPendingTurboVal = -1;
static volatile BOOL sSFPServerWeatherActive = NO;
static volatile BOOL sSFPServerWeatherWasEnabled = NO;
static volatile BOOL sSFPServerWeatherRestoreOnce = NO;
static volatile BOOL sSFPWeatherNeedsLiveReload = NO;
static volatile BOOL sSFPSceneServedWithServerWeather = NO;
static volatile BOOL sSFPWeatherHasSyncedOnce = NO;
static BOOL sSFPPrevWWEnabled = NO;
static int32_t sSFPPrevWWSym = 0;
static int32_t sSFPPrevWWTod = 0;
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
        sSFPSceneServedWithServerWeather = YES;
        sSFPWeatherNeedsLiveReload = NO;
        sSFPServerWeatherAppliedRev = sSFPServerWeatherDesiredRev;
        return sym;
    }
    sSFPSceneServedWithServerWeather = NO;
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

typedef struct {
    char name[96];
    SFPEngVarType type;
    void *ptr;
    float minVal;
    float maxVal;
    float origVal;
    BOOL overridden;
} SFPEngineVar;

typedef struct {
    char name[96];
    SFPBoostInvokerFn invoker;
    uint32_t functorWords[4];
    BOOL ready;
    BOOL isWeatherAction;
} SFPEngineAction;

typedef struct {
    SFPEngCmdType type;
    char name[96];
    double value;
} SFPEngineCmd;

static pthread_mutex_t sSFPEngineRegMutex = PTHREAD_MUTEX_INITIALIZER;
static SFPEngineVar sSFPEngVars[SFP_MAX_ENG_VARS];
static int sSFPEngVarCount = 0;
static SFPEngineAction sSFPEngActs[SFP_MAX_ENG_ACTS];
static int sSFPEngActCount = 0;
static SFPEngineCmd sSFPCmdQ[SFP_CMD_Q_CAP];
static int sSFPCmdHead = 0;
static int sSFPCmdTail = 0;

static void SFPRegisterEngineVar(const char *cname, SFPEngVarType tp, void *ptr, float mn, float mx) {
    if (!cname || !cname[0] || !ptr) return;
    float curVal = 0.0f;
    if (tp == SFP_VAR_BOOL) curVal = (*(uint8_t *)ptr) ? 1.0f : 0.0f;
    else if (tp == SFP_VAR_INT) curVal = (float)(*(int *)ptr);
    else curVal = *(float *)ptr;

    pthread_mutex_lock(&sSFPEngineRegMutex);
    int idx = -1;
    for (int i = 0; i < sSFPEngVarCount; i++) {
        if (SFPCStringEqual(sSFPEngVars[i].name, cname)) {
            idx = i;
            break;
        }
    }
    if (idx < 0 && sSFPEngVarCount < SFP_MAX_ENG_VARS) {
        idx = sSFPEngVarCount++;
    }
    if (idx >= 0) {
        SFPEngineVar *v = &sSFPEngVars[idx];
        SFPSafeStrCopy(v->name, cname, sizeof(v->name));
        v->type = tp;
        v->ptr = ptr;
        v->minVal = mn;
        v->maxVal = mx;
        v->origVal = curVal;
        v->overridden = NO;
    }
    pthread_mutex_unlock(&sSFPEngineRegMutex);
}

static void SFPRegisterEngineAction(const char *cname, SFPBoostInvokerFn inv, const uint32_t *words, BOOL isWeather) {
    if (!cname || !cname[0] || !inv || !words) return;
    pthread_mutex_lock(&sSFPEngineRegMutex);
    int idx = -1;
    for (int i = 0; i < sSFPEngActCount; i++) {
        if (SFPCStringEqual(sSFPEngActs[i].name, cname)) {
            idx = i;
            break;
        }
    }
    if (idx < 0 && sSFPEngActCount < SFP_MAX_ENG_ACTS) {
        idx = sSFPEngActCount++;
    }
    if (idx >= 0) {
        SFPEngineAction *a = &sSFPEngActs[idx];
        SFPSafeStrCopy(a->name, cname, sizeof(a->name));
        a->invoker = inv;
        a->functorWords[0] = words[0];
        a->functorWords[1] = words[1];
        a->functorWords[2] = words[2];
        a->functorWords[3] = words[3];
        a->ready = YES;
        a->isWeatherAction = isWeather;
    }
    pthread_mutex_unlock(&sSFPEngineRegMutex);
}

static BOOL SFPEnqueueEngineCmd(SFPEngCmdType tp, NSString *name, double val) {
    const char *cn = name ? [name UTF8String] : "";
    pthread_mutex_lock(&sSFPEngineRegMutex);
    int nextTail = (sSFPCmdTail + 1) % SFP_CMD_Q_CAP;
    BOOL ok = (nextTail != sSFPCmdHead);
    if (ok) {
        sSFPCmdQ[sSFPCmdTail].type = tp;
        sSFPCmdQ[sSFPCmdTail].value = val;
        if (cn && cn[0]) {
            strncpy(sSFPCmdQ[sSFPCmdTail].name, cn, sizeof(sSFPCmdQ[sSFPCmdTail].name) - 1);
            sSFPCmdQ[sSFPCmdTail].name[sizeof(sSFPCmdQ[sSFPCmdTail].name) - 1] = '\0';
        } else {
            sSFPCmdQ[sSFPCmdTail].name[0] = '\0';
        }
        sSFPCmdTail = nextTail;
    }
    pthread_mutex_unlock(&sSFPEngineRegMutex);
    return ok;
}

static BOOL SFPEnqueueSetVar(NSString *name, double value) { return SFPEnqueueEngineCmd(SFP_CMD_SET_VAR, name, value); }
static BOOL SFPEnqueueResetVar(NSString *name) { return SFPEnqueueEngineCmd(SFP_CMD_RESET_VAR, name, 0.0); }
static void SFPEnqueueResetAllVars(void) { SFPEnqueueEngineCmd(SFP_CMD_RESET_ALL, nil, 0.0); }
static BOOL SFPEnqueueTriggerAction(NSString *name) { return SFPEnqueueEngineCmd(SFP_CMD_TRIGGER_ACTION, name, 0.0); }

static BOOL SFPReadEngineVar(NSString *name, double *outVal, double *outMin, double *outMax) {
    if (!name || name.length == 0) return NO;
    const char *cn = [name UTF8String];
    if (!cn || !cn[0]) return NO;
    BOOL found = NO;
    pthread_mutex_lock(&sSFPEngineRegMutex);
    for (int i = 0; i < sSFPEngVarCount; i++) {
        SFPEngineVar *v = &sSFPEngVars[i];
        if (SFPCStringEqual(v->name, cn) && v->ptr != NULL) {
            double val = 0.0;
            if (v->type == SFP_VAR_BOOL) val = (*(uint8_t *)v->ptr) ? 1.0 : 0.0;
            else if (v->type == SFP_VAR_INT) val = (double)(*(int *)v->ptr);
            else val = (double)(*(float *)v->ptr);
            if (outVal) *outVal = val;
            if (outMin) *outMin = (double)v->minVal;
            if (outMax) *outMax = (double)v->maxVal;
            found = YES;
            break;
        }
    }
    pthread_mutex_unlock(&sSFPEngineRegMutex);
    return found;
}

static void SFPDrainEngineCmdQueueOnRunLoop(void) {
    for (int iter = 0; iter < SFP_CMD_Q_CAP; iter++) {
        SFPEngineCmd cmd;
        BOOL hasCmd = NO;
        pthread_mutex_lock(&sSFPEngineRegMutex);
        if (sSFPCmdHead != sSFPCmdTail) {
            SFPCopyMem(&cmd, &sSFPCmdQ[sSFPCmdHead], sizeof(cmd));
            sSFPCmdHead = (sSFPCmdHead + 1) % SFP_CMD_Q_CAP;
            hasCmd = YES;
        }
        pthread_mutex_unlock(&sSFPEngineRegMutex);
        if (!hasCmd) break;

        if (cmd.type == SFP_CMD_SET_VAR || cmd.type == SFP_CMD_RESET_VAR) {
            pthread_mutex_lock(&sSFPEngineRegMutex);
            for (int i = 0; i < sSFPEngVarCount; i++) {
                SFPEngineVar *v = &sSFPEngVars[i];
                if (SFPCStringEqual(v->name, cmd.name) && v->ptr != NULL) {
                    double target = (cmd.type == SFP_CMD_RESET_VAR) ? (double)v->origVal : cmd.value;
                    if (v->type == SFP_VAR_BOOL) {
                        *(uint8_t *)v->ptr = (target != 0.0) ? 1 : 0;
                    } else if (v->type == SFP_VAR_INT) {
                        int iv = (int)llround(target);
                        if (v->maxVal > v->minVal) {
                            if (iv < (int)v->minVal) iv = (int)v->minVal;
                            if (iv > (int)v->maxVal) iv = (int)v->maxVal;
                        }
                        *(int *)v->ptr = iv;
                    } else {
                        float fv = (float)target;
                        if (v->maxVal > v->minVal) {
                            if (fv < v->minVal) fv = v->minVal;
                            if (fv > v->maxVal) fv = v->maxVal;
                        }
                        *(float *)v->ptr = fv;
                    }
                    v->overridden = (cmd.type == SFP_CMD_SET_VAR);
                    break;
                }
            }
            pthread_mutex_unlock(&sSFPEngineRegMutex);
        } else if (cmd.type == SFP_CMD_RESET_ALL) {
            pthread_mutex_lock(&sSFPEngineRegMutex);
            for (int i = 0; i < sSFPEngVarCount; i++) {
                SFPEngineVar *v = &sSFPEngVars[i];
                if (!v->overridden || !v->ptr) continue;
                if (v->type == SFP_VAR_BOOL) *(uint8_t *)v->ptr = (v->origVal != 0.0f) ? 1 : 0;
                else if (v->type == SFP_VAR_INT) *(int *)v->ptr = (int)v->origVal;
                else *(float *)v->ptr = v->origVal;
                v->overridden = NO;
            }
            pthread_mutex_unlock(&sSFPEngineRegMutex);
        } else if (cmd.type == SFP_CMD_TRIGGER_ACTION) {
            SFPEngineAction actCopy;
            SFPZeroMem(&actCopy, sizeof(actCopy));
            pthread_mutex_lock(&sSFPEngineRegMutex);
            for (int i = 0; i < sSFPEngActCount; i++) {
                if (sSFPEngActs[i].ready && SFPCStringEqual(sSFPEngActs[i].name, cmd.name)) {
                    SFPCopyMem(&actCopy, &sSFPEngActs[i], sizeof(actCopy));
                    break;
                }
            }
            pthread_mutex_unlock(&sSFPEngineRegMutex);
            if (actCopy.ready && actCopy.invoker) {
                const void *pPtr = actCopy.functorWords;
                actCopy.invoker(&pPtr);
            }
        }
    }
}

static NSArray *SFPCopyEngineVarsArray(void) {
    NSMutableArray *out = [NSMutableArray array];
    pthread_mutex_lock(&sSFPEngineRegMutex);
    for (int i = 0; i < sSFPEngVarCount; i++) {
        SFPEngineVar *v = &sSFPEngVars[i];
        if (!v->ptr) continue;
        NSString *tp = @"bool";
        NSNumber *valNum = nil;
        if (v->type == SFP_VAR_BOOL) {
            tp = @"bool";
            valNum = [NSNumber numberWithBool:((*(uint8_t *)v->ptr) != 0)];
        } else if (v->type == SFP_VAR_INT) {
            tp = @"int";
            valNum = [NSNumber numberWithInt:(*(int *)v->ptr)];
        } else {
            tp = @"float";
            valNum = [NSNumber numberWithFloat:(*(float *)v->ptr)];
        }
        [out addObject:[NSDictionary dictionaryWithObjectsAndKeys:
                        [NSString stringWithUTF8String:v->name], @"name",
                        tp, @"type",
                        valNum, @"value",
                        [NSNumber numberWithFloat:v->minVal], @"min",
                        [NSNumber numberWithFloat:v->maxVal], @"max",
                        [NSNumber numberWithFloat:v->origVal], @"default",
                        [NSNumber numberWithBool:v->overridden], @"overridden",
                        nil]];
    }
    pthread_mutex_unlock(&sSFPEngineRegMutex);
    return out;
}

static NSArray *SFPCopyEngineActionsArray(void) {
    NSMutableArray *out = [NSMutableArray array];
    pthread_mutex_lock(&sSFPEngineRegMutex);
    for (int i = 0; i < sSFPEngActCount; i++) {
        if (sSFPEngActs[i].ready) {
            [out addObject:[NSString stringWithUTF8String:sSFPEngActs[i].name]];
        }
    }
    pthread_mutex_unlock(&sSFPEngineRegMutex);
    return out;
}

static NSDictionary *SFPBuildWeatherDiagDict(void) {
    void *ws = sSFPActiveWeatherSystem;
    uint32_t liveSym = sSFPLastKnownWeatherSym;
    if (ws) {
        liveSym = *(uint32_t *)((uint8_t *)ws + 0x2c);
    }
    return [NSDictionary dictionaryWithObjectsAndKeys:
            [NSNumber numberWithBool:sSFPEngineHooksInstalled], @"hooks_ok",
            [NSNumber numberWithBool:sSFPRunLoopHooked], @"runloop_ok",
            [NSNumber numberWithBool:sSFPWeatherGettersHooked], @"get_weather_hooked",
            [NSNumber numberWithBool:(ws != NULL)], @"ws_active",
            [NSString stringWithFormat:@"0x%08x", (unsigned int)liveSym], @"cur_sym",
            [NSNumber numberWithInt:sSFPDesiredWeatherSymIdx], @"desired_weather_sym",
            [NSNumber numberWithInt:sSFPDesiredTodSymIdx], @"desired_tod_sym",
            [NSNumber numberWithBool:sSFPServerWeatherActive], @"server_active",
            [NSNumber numberWithBool:sSFPWeatherNeedsLiveReload], @"needs_reload",
            [NSNumber numberWithBool:sSFPAddonsSafeMode], @"safe_mode",
            [NSNumber numberWithInt:sSFPServerWeatherAppliedRev], @"applied_rev",
            [NSNumber numberWithInt:sSFPServerWeatherDesiredRev], @"desired_rev",
            nil];
}

static void SFPRequestWeatherReapply(void) {
    sSFPServerWeatherAppliedRev = -1;
    sSFPWeatherNeedsLiveReload = YES;
    OSMemoryBarrier();
}

typedef void (*SFPGameTickFn)(void *appEngine);
static SFPGameTickFn sOrigGameTick = NULL;

typedef void *(*SFPWeatherTeardownFn)(void *self);
static SFPWeatherTeardownFn sOrigWeatherTeardown = NULL;

// Bug Fix 1: Do NOT clear sSFPServerWeatherAppliedRev or request scene reload on scene unload.
// Only genuine server weather transitions trigger ReloadCurrentScene; entering Town Map keeps
// TownMapIconLayer revenue collection icons intact!
static void *sfp_WeatherTeardown(void *self) {
    if (self == sSFPActiveWeatherSystem) {
        sSFPActiveWeatherSystem = NULL;
    }
    for (int i = 0; i < 7; i++) {
        sSFPWeatherActions[i].ready = NO;
    }
    pthread_mutex_lock(&sSFPEngineRegMutex);
    for (int j = 0; j < sSFPEngActCount; j++) {
        if (sSFPEngActs[j].isWeatherAction) {
            sSFPEngActs[j].ready = NO;
        }
    }
    pthread_mutex_unlock(&sSFPEngineRegMutex);
    sSFPWeatherReapplyTicks = 0;
    OSMemoryBarrier();
    return sOrigWeatherTeardown ? sOrigWeatherTeardown(self) : self;
}

static BOOL SFPEngineHooksActive(void) {
    return sSFPEngineHooksInstalled;
}

static BOOL SFPIsPerfGraphEnabled(void) {
    return [[NSUserDefaults standardUserDefaults] boolForKey:kSFPPrefPerfGraph];
}

static int SFPVramSaverMode(void) {
    id obj = [[NSUserDefaults standardUserDefaults] objectForKey:kSFPPrefVRAMSaver];
    if (obj != nil && [obj respondsToSelector:@selector(intValue)]) {
        int v = [obj intValue];
        if (v == 0 || v == 1 || v == -1) return v;
    }
    return -1;
}

static BOOL SFPComputeEffectiveDiscardMips(void) {
    int mode = SFPVramSaverMode();
    if (mode == 1) return YES;
    if (mode == 0) return NO;
    return (sSFPEngineNCPU <= 1 || (sSFPEnginePhysMem > 0 && sSFPEnginePhysMem < 402653184ULL));
}

static int SFPTurboMode(void) {
    id obj = [[NSUserDefaults standardUserDefaults] objectForKey:kSFPPrefTurboMode];
    if (obj != nil && [obj respondsToSelector:@selector(intValue)]) {
        int v = [obj intValue];
        if (v == 0 || v == 1 || v == -1) return v;
    }
    return -1;
}

static BOOL SFPComputeEffectiveTurboMode(void) {
    int32_t cached = sSFPCachedTurboMode;
    int mode = (cached == 0 || cached == 1 || cached == -1) ? (int)cached : SFPTurboMode();
    if (mode == 1) return YES;
    if (mode == 0) return NO;
    return (sSFPEngineNCPU <= 1 || (sSFPEnginePhysMem > 0 && sSFPEnginePhysMem < 805306368ULL));
}

// Bug Fix 2: Keep stock LOD Bias (0.0) when Turbo is OFF on 1GB+ Retina devices!
static float SFPComputeTargetLODBias(BOOL turbo) {
    if (turbo) {
        return 0.75f;
    }
    return sSFPOrigLODBias;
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
    if (sSFPEngineMergeDrawPtr != NULL) {
        *sSFPEngineMergeDrawPtr = turbo ? 1 : sSFPOrigMergeDraw;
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

static int SFPRenderScaleMode(void) {
    id obj = [[NSUserDefaults standardUserDefaults] objectForKey:kSFPPrefRenderScale];
    if (obj != nil && [obj respondsToSelector:@selector(intValue)]) {
        int v = [obj intValue];
        if (v == 0 || v == 1 || v == 2 || v == -1) return v;
    }
    return -1;
}

static int32_t SFPResolveEffectiveRenderScale(int prefMode) {
    float nativeScale = SFPGetNativeScreenScale();
    if (nativeScale <= 0.5f) {
        return -1; // Unknown yet — keep unresolved so we never downgrade Retina!
    }
    if (nativeScale <= 1.25f) {
        return 0; // Native 1.0x already
    }
    if (prefMode == 1 || prefMode == 2 || prefMode == 0) {
        return (int32_t)prefMode;
    }
    if (sSFPEngineNCPU <= 1 || (sSFPEnginePhysMem > 0 && sSFPEnginePhysMem < 402653184ULL)) {
        return 2; // 1.0x
    }
    if (sSFPEnginePhysMem > 0 && sSFPEnginePhysMem < 805306368ULL) {
        return 1; // 1.5x
    }
    return 0; // Native 2.0x on 1GB+ Retina
}

static float SFPEffectiveContentScaleFloat(void) {
    float nativeScale = SFPGetNativeScreenScale();
    if (nativeScale <= 0.5f) {
        return 0.0f;
    }
    int32_t resolved = sSFPCachedRenderScale;
    if (resolved < 0) {
        resolved = SFPResolveEffectiveRenderScale(SFPRenderScaleMode());
        if (resolved >= 0) {
            sSFPCachedRenderScale = resolved;
            OSMemoryBarrier();
        }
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
        BOOL changed = sSFPWeatherHasSyncedOnce ? (sSFPPrevWWEnabled != NO) : NO;
        sSFPWeatherHasSyncedOnce = YES;
        sSFPPrevWWEnabled = NO;
        sSFPPrevWWSym = 0;
        sSFPPrevWWTod = 0;

        sSFPServerWeatherActive = NO;
        sSFPDesiredWeatherSymIdx = 0;
        sSFPDesiredTodSymIdx = 0;
        if (sSFPServerWeatherWasEnabled && changed) {
            sSFPServerWeatherRestoreOnce = YES;
        }
        sSFPServerWeatherWasEnabled = NO;
        sSFPServerWeatherDesiredRev = (int32_t)rev;
        if (changed) {
            sSFPWeatherNeedsLiveReload = YES;
        }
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

    BOOL shouldReload = NO;
    if (!sSFPWeatherHasSyncedOnce) {
        sSFPWeatherHasSyncedOnce = YES;
        if (sSFPActiveWeatherSystem != NULL && !sSFPSceneServedWithServerWeather) {
            shouldReload = YES;
        }
    } else {
        if (!sSFPPrevWWEnabled || sSFPPrevWWSym != wSymIdx || sSFPPrevWWTod != tSymIdx) {
            shouldReload = YES;
        }
    }
    sSFPPrevWWEnabled = YES;
    sSFPPrevWWSym = wSymIdx;
    sSFPPrevWWTod = tSymIdx;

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
    if (shouldReload) {
        sSFPWeatherNeedsLiveReload = YES;
    }
    OSMemoryBarrier();
}

static void sfp_InvokeWeatherSlot(int32_t idx) {
    if (idx < 0 || idx >= 7) return;
    if (sSFPWeatherActions[idx].ready && sSFPWeatherActions[idx].invoker) {
        SFPWeatherSlot slot = sSFPWeatherActions[idx];
        const void *pPtr = slot.functorWords;
        SFPAddonBreadcrumb("weather", "runloop");
        slot.invoker(&pPtr);
    }
}

static void SFPTriggerWeatherReloadIfNeeded(void) {
    if (!sSFPWeatherNeedsLiveReload && !sSFPServerWeatherRestoreOnce) return;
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
        sSFPWeatherNeedsLiveReload = NO;
        sSFPServerWeatherAppliedRev = dRev;
        OSMemoryBarrier();
        if ((targetSym != 0 && curSym != targetSym) || todChanged) {
            SFPAddonBreadcrumb("weather", "scene_reload");
            sSFPReloadCurrentScene(sm);
        }
    } else if (sSFPServerWeatherRestoreOnce) {
        sSFPWeatherNeedsLiveReload = NO;
        sSFPServerWeatherRestoreOnce = NO;
        sSFPLastAppliedTodSymIdx = 0;
        OSMemoryBarrier();
        SFPAddonBreadcrumb("weather", "scene_restore");
        sSFPReloadCurrentScene(sm);
    }
}

static void sfp_GameRunLoopTick(void *appEngine) {
    SFPRecordRunLoopHeartbeat();
    SFPDrainEngineCmdQueueOnRunLoop();
    int32_t gVal = sSFPPendingGraphVal;
    if (gVal >= 0 && OSAtomicCompareAndSwap32Barrier(gVal, -1, &sSFPPendingGraphVal)) {
        if (sSFPEngineGraphsPtr != NULL) {
            *sSFPEngineGraphsPtr = (uint8_t)gVal;
        }
    }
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
            if (sSFPWeatherNeedsLiveReload && sSFPActiveWeatherSystem != NULL) {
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
    if (sOrigGameTick) {
        sOrigGameTick(appEngine);
    }
    if (sSFPPerfGraphActive && !sSFPPerfHasGLSwap) {
        SFPRecordPerfSampleFromSource(2);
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
            sSFPEngineMergeDrawPtr = varPtr;
            sSFPOrigMergeDraw = *varPtr;
            if (SFPComputeEffectiveTurboMode()) {
                *varPtr = 1;
            }
        } else if (SFPCStringEqual(cname, "Core/Renderer/Disable Fog")) {
            sSFPEngineDisableFogPtr = varPtr;
            *varPtr = SFPComputeEffectiveTurboMode() ? 1 : 0;
        } else if (SFPCStringEqual(cname, "Core/Graphs/Enabled")) {
            sSFPEngineGraphsPtr = varPtr;
            *varPtr = SFPIsPerfGraphEnabled() ? 1 : 0;
        }
        SFPRegisterEngineVar(cname, SFP_VAR_BOOL, (void *)varPtr, 0.0f, 1.0f);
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
            SFPAddonBreadcrumb("eng", *varPtr ? "discard_mips_1" : "discard_mips_0");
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
        SFPRegisterEngineVar(cname, SFP_VAR_INT, (void *)varPtr, (float)mn, (float)mx);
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
            sSFPOrigLODBias = *varPtr;
            if (SFPComputeEffectiveTurboMode()) {
                *varPtr = SFPComputeTargetLODBias(YES);
            }
        }
        SFPRegisterEngineVar(cname, SFP_VAR_FLOAT, (void *)varPtr, mn, mx);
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

    if ((((uintptr_t)bfn[0] & 1UL) == 0)) {
        const void * const *vtable = (const void * const *)bfn[0];
        SFPBoostInvokerFn inv = (SFPBoostInvokerFn)vtable[1];
        uintptr_t invAddr = (uintptr_t)inv;
        if (invAddr > sSFPEngineSlide && invAddr < sSFPEngineSlide + 0x01208000UL) {
            const uint32_t *words = (const uint32_t *)bfn[1];
            BOOL isW = (idx >= 0) || SFPStartsWith(cname, "Game/Cheats/Weather/");
            SFPRegisterEngineAction(cname, inv, words, isW);
            if (idx >= 0) {
                sSFPWeatherActions[idx].invoker = inv;
                sSFPWeatherActions[idx].functorWords[0] = words[0];
                sSFPWeatherActions[idx].functorWords[1] = words[1];
                sSFPWeatherActions[idx].functorWords[2] = words[2];
                sSFPWeatherActions[idx].functorWords[3] = words[3];
                OSMemoryBarrier();
                sSFPWeatherActions[idx].ready = YES;
                OSMemoryBarrier();
            }
        }
    }
    return outPtr;
}

static BOOL SFPVerifyDebugStubSig(uintptr_t addr) {
    const uint32_t *insns = (const uint32_t *)addr;
    return (insns[0] == 0xf2c00010U && insns[1] == 0xedc00b00U && insns[2] == 0xe12fff1eU);
}

static BOOL SFPVerifyWords4(uintptr_t addr, uint32_t w0, uint32_t w1, uint32_t w2, uint32_t w3) {
    const uint32_t *insns = (const uint32_t *)addr;
    return (insns[0] == w0 && insns[1] == w1 && insns[2] == w2 && insns[3] == w3);
}

static void SFPInstallEngineRegistryHooks(NSString *bundleID) {
    if (!bundleID || ![bundleID hasPrefix:@"com.ea.sims3"]) return;
    const struct mach_header *mh = _dyld_get_image_header(0);
    if (!mh || mh->magic != MH_MAGIC || mh->cputype != CPU_TYPE_ARM) return;

    uintptr_t slide = (uintptr_t)_dyld_get_image_vmaddr_slide(0);
    uintptr_t addrBool   = slide + 0x00ced0c4UL;
    uintptr_t addrFloat  = slide + 0x00ced124UL;
    uintptr_t addrInt    = slide + 0x00ced130UL;
    uintptr_t addrAction = slide + 0x00ced148UL;

    if (!SFPVerifyDebugStubSig(addrBool) || !SFPVerifyDebugStubSig(addrFloat) ||
        !SFPVerifyDebugStubSig(addrInt)  || !SFPVerifyDebugStubSig(addrAction)) {
        NSLog(@"[SFPPrivateAddons] Engine registry stub signature mismatch; skipping bridge.");
        return;
    }

    SFPMSHookFunctionFn hookFn = SFPResolveMSHookFunction();
    if (!hookFn) return;

    sSFPEngineSlide = slide;

    hookFn((void *)addrBool,   (void *)sfp_DebugAddBool,   (void **)&sOrigDebugAddBool);
    hookFn((void *)addrFloat,  (void *)sfp_DebugAddFloat,  (void **)&sOrigDebugAddFloat);
    hookFn((void *)addrInt,    (void *)sfp_DebugAddInt,    (void **)&sOrigDebugAddInt);
    hookFn((void *)addrAction, (void *)sfp_DebugAddAction, (void **)&sOrigDebugAddAction);
    sSFPEngineHooksInstalled = YES;
    SFPAddonBreadcrumb("eng", "hooks_ok");

    uintptr_t addrTick = slide + 0x000237f0UL;
    const uint32_t *tickInsns = (const uint32_t *)addrTick;
    if (tickInsns[0] == 0xe92d40f0U && tickInsns[1] == 0xe28d700cU &&
        tickInsns[2] == 0xe52d8004U && tickInsns[3] == 0xe24dd030U) {
        hookFn((void *)addrTick, (void *)sfp_GameRunLoopTick, (void **)&sOrigGameTick);
        sSFPRunLoopHooked = YES;
    }

    uintptr_t addrWeatherDtor = slide + 0x005d4d68UL;
    const uint32_t *wdtorInsns = (const uint32_t *)addrWeatherDtor;
    if (wdtorInsns[0] == 0xe92d40f0U && wdtorInsns[1] == 0xe28d700cU &&
        wdtorInsns[2] == 0xe92d0500U && wdtorInsns[3] == 0xe24dd008U &&
        wdtorInsns[4] == 0xe1a04000U) {
        hookFn((void *)addrWeatherDtor, (void *)sfp_WeatherTeardown, (void **)&sOrigWeatherTeardown);
    }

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
        NSLog(@"[SFPPrivateAddons] WeatherSystem GetLotWeather/GetLotTimeOfDay direct hooks installed!");
    }
    NSLog(@"[SFPPrivateAddons] Engine Debug/Renderer/Weather hooks installed cleanly.");
}

// ============================================================================
// Dev Lab View Controller (I/O Inspector & Engine Mods)
// ============================================================================
@interface SFPDevLabViewController : UIViewController <UIAlertViewDelegate> {
@private
    UIVisualEffectView *_blurView;
    UIView *_shadowHost;
    UIView *_cardView;
    UIView *_tabTrack;
    NSMutableArray *_tabButtons;
    NSInteger _selectedTab;
    UIScrollView *_bodyScroll;
    UILabel *_diagLabel;
    NSString *_editingVarName;
    NSMutableArray *_renderedVarNames;
    NSMutableArray *_renderedActionNames;
}
@end

// ============================================================================
// Modular Addons Manager & Core Panel Delegate
// ============================================================================
@interface SFPAddonsManager : NSObject <SFPAddonPanelDelegate> {
    SFPAddonHost *_host;
    BOOL _attached;
    SFPPerfGraphView *_perfGraphView;
    NSTimer *_perfRefreshTimer;
    NSTimer *_perfUploadTimer;
    CADisplayLink *_perfFallbackLink;

    UILabel *_weatherStatusLabel;
    UIButton *_fpsButton;
    UIButton *_graphButton;
    UIButton *_vramButton;
    UIButton *_turboButton;
    UIButton *_scaleButton;
    UIButton *_uiFastBtn;
    UIButton *_perfLogToggleBtn;
    UIButton *_sendPerfLogBtn;
    UIButton *_safeModeButton;
    UIButton *_photoHotspot;
    BOOL _photoModeRestoreGraph;
    BOOL _perfUploadInFlight;
    UILabel *_hintLabel;
    UIViewController *_panelController;
}
+ (instancetype)shared;
- (void)attachToHostIfReady:(SFPAddonHost *)candidateHost;
- (void)pushDevTelemetrySnapshot;
- (void)uploadPerfLogWithTrigger:(NSString *)trigger manual:(BOOL)manual;
- (void)syncPerfGraphState;
- (void)enterPhotoModeFromController:(UIViewController *)panelVC;
- (void)exitPhotoMode;
@end

// ============================================================================
// Sandbox, Visual Presets, Photo Mode & Quick Friend Gift Controller (Material 3)
// ============================================================================
@interface SFPSandboxViewController : UIViewController <UITextFieldDelegate> {
@private
    UIVisualEffectView *_blurView;
    UIView *_shadowHost;
    UIView *_cardView;
    UIScrollView *_scrollView;
    UITextField *_giftTargetField;
    UILabel *_statusLabel;
    NSMutableArray *_presetButtons;
    NSInteger _activePresetTag;
    BOOL _sendingGift;
}
@end

@implementation SFPSandboxViewController
- (void)dealloc {
    _giftTargetField.delegate = nil;
    [_blurView release]; _blurView = nil;
    [_shadowHost release]; _shadowHost = nil;
    [_cardView release]; _cardView = nil;
    [_scrollView release]; _scrollView = nil;
    [_giftTargetField release]; _giftTargetField = nil;
    [_statusLabel release]; _statusLabel = nil;
    [_presetButtons release]; _presetButtons = nil;
    [super dealloc];
}
- (BOOL)shouldAutorotate { return YES; }
- (UIInterfaceOrientationMask)supportedInterfaceOrientations { return UIInterfaceOrientationMaskLandscape; }
- (BOOL)textFieldShouldReturn:(UITextField *)textField {
    [textField resignFirstResponder];
    return YES;
}
- (void)textFieldDidBeginEditing:(UITextField *)textField {
    SFPMaterialStyleTextField(textField, nil, YES);
}
- (void)textFieldDidEndEditing:(UITextField *)textField {
    SFPMaterialStyleTextField(textField, nil, NO);
}
- (UIButton *)sbBtn:(NSString *)title frame:(CGRect)f role:(SFPMaterialRole)role radius:(CGFloat)r action:(SEL)sel tag:(NSInteger)tag {
    return SFPMaterialMakeButton(title, f, role, r, self, sel, tag);
}
- (void)refreshPresetHighlights {
    for (UIButton *b in _presetButtons) {
        BOOL sel = (b.tag == _activePresetTag);
        SFPMaterialStyleButton(b, sel ? SFPMaterialRolePrimaryTonal : SFPMaterialRoleNeutralTonal, SFP_M3_RADIUS_TILE);
    }
}
- (void)viewDidLoad {
    [super viewDidLoad];
    _presetButtons = [[NSMutableArray alloc] init];
    _activePresetTag = 0;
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
    hdr.text = @"Sandbox & Photo Mode";
    [card addSubview:hdr];

    UIButton *doneBtn = [self sbBtn:@"\u2715"
                              frame:CGRectMake(w - 50.0f, 13.0f, 34.0f, 34.0f)
                               role:SFPMaterialRoleNeutralTonal
                             radius:17.0f
                             action:@selector(onDone)
                                tag:0];
    [card addSubview:doneBtn];

    _scrollView = [[UIScrollView alloc] initWithFrame:CGRectMake(0.0f, 64.0f, w, h - 68.0f)];
    _scrollView.backgroundColor = [UIColor clearColor];
    [card addSubview:_scrollView];

    CGFloat pad = 16.0f;
    CGFloat innerW = w - pad * 2.0f;
    CGFloat sy = 4.0f;

    _statusLabel = [[UILabel alloc] initWithFrame:CGRectMake(pad, sy, innerW, 28.0f)];
    _statusLabel.backgroundColor = SFPColorFromHex(SFP_M3_CONTAINER_HEX, 1.0f);
    _statusLabel.layer.cornerRadius = 10.0f;
    _statusLabel.clipsToBounds = YES;
    _statusLabel.textColor = SFPColorFromHex(SFP_M3_ON_SECONDARY_TONAL_HEX, 1.0f);
    _statusLabel.font = [UIFont systemFontOfSize:11.5f];
    _statusLabel.textAlignment = NSTextAlignmentCenter;
    _statusLabel.adjustsFontSizeToFitWidth = YES;
    _statusLabel.text = @"Live visual presets, sandbox cheats, Photo Mode & neighbor gifts";
    [_scrollView addSubview:_statusLabel];
    sy += 36.0f;

    // Photo Mode Hero Card
    UIView *pmCard = SFPMaterialMakeCard(CGRectMake(pad, sy, innerW, 60.0f), SFP_M3_TEAL_TONAL_HEX, SFP_M3_RADIUS_CARD, 0.0f);
    pmCard.layer.borderWidth = 1.0f;
    pmCard.layer.borderColor = SFPColorFromHex(SFP_M3_ON_TEAL_TONAL_HEX, 0.25f).CGColor;
    CGFloat pmBtnW = MIN(156.0f, innerW * 0.42f);
    UILabel *pmT = [[[UILabel alloc] initWithFrame:CGRectMake(14.0f, 10.0f, innerW - pmBtnW - 28.0f, 18.0f)] autorelease];
    pmT.backgroundColor = [UIColor clearColor];
    pmT.textColor = SFPColorFromHex(SFP_M3_ON_TEAL_TONAL_HEX, 1.0f);
    pmT.font = [UIFont boldSystemFontOfSize:13.5f];
    pmT.text = @"Cinematic Photo Mode";
    [pmCard addSubview:pmT];
    UILabel *pmS = [[[UILabel alloc] initWithFrame:CGRectMake(14.0f, 30.0f, innerW - pmBtnW - 28.0f, 16.0f)] autorelease];
    pmS.backgroundColor = [UIColor clearColor];
    pmS.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_VAR_HEX, 1.0f);
    pmS.font = [UIFont systemFontOfSize:11.0f];
    pmS.adjustsFontSizeToFitWidth = YES;
    pmS.text = @"Hides HUD · tap top-right corner to return";
    [pmCard addSubview:pmS];
    [pmCard addSubview:[self sbBtn:@"Enter Photo Mode"
                             frame:CGRectMake(innerW - pmBtnW - 12.0f, 11.0f, pmBtnW, 38.0f)
                              role:SFPMaterialRolePrimarySolid
                            radius:19.0f
                            action:@selector(onPhotoMode)
                               tag:0]];
    [_scrollView addSubview:pmCard];
    sy += 70.0f;

    BOOL twoCol = (w >= 460.0f);
    CGFloat leftX = pad;
    CGFloat leftW = twoCol ? (innerW - 12.0f) * 0.54f : innerW;
    CGFloat rightX = twoCol ? (pad + leftW + 12.0f) : pad;
    CGFloat rightW = twoCol ? (innerW - 12.0f - leftW) : innerW;
    CGFloat ly = sy;
    CGFloat ry = twoCol ? sy : 0.0f;

    // Visual Shader Presets Section
    [_scrollView addSubview:SFPMaterialMakeEyebrow(@"VISUAL SHADER PRESETS (LIVE)", CGRectMake(leftX + 2.0f, ly, leftW - 4.0f, 15.0f), SFP_M3_ON_SURFACE_VAR_HEX)];
    ly += 20.0f;

    CGFloat halfL = (leftW - 8.0f) * 0.5f;
    UIButton *p0 = [self sbBtn:@"Stock Crisp" frame:CGRectMake(leftX, ly, halfL, 38.0f) role:SFPMaterialRolePrimaryTonal radius:SFP_M3_RADIUS_TILE action:@selector(onPreset:) tag:0];
    UIButton *p1 = [self sbBtn:@"Bright Studio" frame:CGRectMake(leftX + halfL + 8.0f, ly, halfL, 38.0f) role:SFPMaterialRoleNeutralTonal radius:SFP_M3_RADIUS_TILE action:@selector(onPreset:) tag:1];
    ly += 44.0f;
    UIButton *p2 = [self sbBtn:@"Glossy Metal" frame:CGRectMake(leftX, ly, halfL, 38.0f) role:SFPMaterialRoleNeutralTonal radius:SFP_M3_RADIUS_TILE action:@selector(onPreset:) tag:2];
    UIButton *p3 = [self sbBtn:@"Wireframe" frame:CGRectMake(leftX + halfL + 8.0f, ly, halfL, 38.0f) role:SFPMaterialRoleNeutralTonal radius:SFP_M3_RADIUS_TILE action:@selector(onPreset:) tag:3];
    ly += 48.0f;
    [_presetButtons addObject:p0];
    [_presetButtons addObject:p1];
    [_presetButtons addObject:p2];
    [_presetButtons addObject:p3];
    [_scrollView addSubview:p0];
    [_scrollView addSubview:p1];
    [_scrollView addSubview:p2];
    [_scrollView addSubview:p3];

    // Sandbox Toggles Section
    [_scrollView addSubview:SFPMaterialMakeEyebrow(@"SANDBOX TOGGLES", CGRectMake(leftX + 2.0f, ly, leftW - 4.0f, 15.0f), SFP_M3_ON_SURFACE_VAR_HEX)];
    ly += 20.0f;
    [_scrollView addSubview:[self sbBtn:@"Unlock All CAS" frame:CGRectMake(leftX, ly, halfL, 38.0f) role:SFPMaterialRolePrimaryTonal radius:SFP_M3_RADIUS_TILE action:@selector(onPreset:) tag:10]];
    [_scrollView addSubview:[self sbBtn:@"Auto Lucky Spin" frame:CGRectMake(leftX + halfL + 8.0f, ly, halfL, 38.0f) role:SFPMaterialRoleTertiaryTonal radius:SFP_M3_RADIUS_TILE action:@selector(onPreset:) tag:11]];
    ly += 44.0f;
    [_scrollView addSubview:[self sbBtn:@"Disable Fog" frame:CGRectMake(leftX, ly, halfL, 36.0f) role:SFPMaterialRoleNeutralTonal radius:SFP_M3_RADIUS_TILE action:@selector(onPreset:) tag:12]];
    [_scrollView addSubview:[self sbBtn:@"Restore Fog" frame:CGRectMake(leftX + halfL + 8.0f, ly, halfL, 36.0f) role:SFPMaterialRoleNeutralTonal radius:SFP_M3_RADIUS_TILE action:@selector(onPreset:) tag:13]];
    ly += 46.0f;

    if (!twoCol) {
        ry = ly;
    }

    // Friend Gift Card (Right column on wide / stacked on compact)
    UIView *giftCard = SFPMaterialMakeCard(CGRectMake(rightX, ry, rightW, 198.0f), SFP_M3_CONTAINER_HEX, SFP_M3_RADIUS_CARD, 0.08f);
    [giftCard addSubview:SFPMaterialMakeEyebrow(@"NEIGHBOR GIFT · 40 PT", CGRectMake(12.0f, 12.0f, rightW - 24.0f, 15.0f), SFP_M3_ON_TERTIARY_TONAL_HEX)];

    _giftTargetField = [[UITextField alloc] initWithFrame:CGRectMake(12.0f, 34.0f, rightW - 24.0f, 38.0f)];
    _giftTargetField.autocapitalizationType = UITextAutocapitalizationTypeNone;
    _giftTargetField.autocorrectionType = UITextAutocorrectionTypeNo;
    SFPMaterialStyleTextField(_giftTargetField, @"Neighbor username (e.g. jeff)", NO);
    _giftTargetField.font = [UIFont systemFontOfSize:12.5f];
    _giftTargetField.delegate = self;
    [giftCard addSubview:_giftTargetField];

    [giftCard addSubview:[self sbBtn:@"Send +100K \u00A7 Gift" frame:CGRectMake(12.0f, 82.0f, rightW - 24.0f, 32.0f) role:SFPMaterialRolePrimaryTonal radius:10.0f action:@selector(onSendGift:) tag:1]];
    [giftCard addSubview:[self sbBtn:@"Send +50 LP Gift" frame:CGRectMake(12.0f, 118.0f, rightW - 24.0f, 32.0f) role:SFPMaterialRoleTertiaryTonal radius:10.0f action:@selector(onSendGift:) tag:2]];
    [giftCard addSubview:[self sbBtn:@"Send +50 SP Gift" frame:CGRectMake(12.0f, 154.0f, rightW - 24.0f, 32.0f) role:SFPMaterialRoleVioletTonal radius:10.0f action:@selector(onSendGift:) tag:3]];
    [_scrollView addSubview:giftCard];

    CGFloat totalH = MAX(ly, ry + 208.0f);
    _scrollView.contentSize = CGSizeMake(w, totalH + 10.0f);
    [self refreshPresetHighlights];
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

- (void)onPhotoMode {
    [self dismissViewControllerAnimated:YES completion:^{
        [[SFPAddonsManager shared] enterPhotoModeFromController:nil];
    }];
}

- (void)onPreset:(UIButton *)sender {
    NSInteger t = sender.tag;
    if (t >= 0 && t <= 3) {
        _activePresetTag = t;
        [self refreshPresetHighlights];
    }
    if (t == 0) {
        SFPEnqueueResetAllVars();
        _statusLabel.text = @"Restored stock shader & renderer defaults.";
    } else if (t == 1) {
        SFPEnqueueSetVar(@"Shaders/Car/Ambient", 1.6);
        SFPEnqueueSetVar(@"Shaders/Car/Specular Bias", 0.70);
        SFPEnqueueSetVar(@"Core/Renderer/Disable Fog", 0.0);
        _statusLabel.text = @"Applied Bright Studio lighting preset.";
    } else if (t == 2) {
        SFPEnqueueSetVar(@"Shaders/Glass/Reflection Scale", 14.0);
        SFPEnqueueSetVar(@"Shaders/Glass/Fresnel Bias", 0.85);
        SFPEnqueueSetVar(@"Shaders/Car/Specular Power 1", 18.0);
        _statusLabel.text = @"Applied Glossy Metal shader preset.";
    } else if (t == 3) {
        SFPEnqueueSetVar(@"Core/Renderer/Force Wireframe", 1.0);
        _statusLabel.text = @"Wireframe X-Ray enabled.";
    } else if (t == 10) {
        SFPEnqueueSetVar(@"Game/CAS/Ownership override", 1.0);
        _statusLabel.text = @"Unlocked all CAS items cleanly!";
    } else if (t == 11) {
        SFPEnqueueSetVar(@"Game/UI/Lucky Spin/Auto Spin", 1.0);
        _statusLabel.text = @"Auto Lucky Spin enabled.";
    } else if (t == 12) {
        SFPEnqueueSetVar(@"Core/Renderer/Disable Fog", 1.0);
        _statusLabel.text = @"Scene fog disabled.";
    } else if (t == 13) {
        SFPEnqueueSetVar(@"Core/Renderer/Disable Fog", 0.0);
        _statusLabel.text = @"Scene fog restored.";
    }
}

- (void)onSendGift:(UIButton *)sender {
    [_giftTargetField resignFirstResponder];
    SFPAddonHost *h = SFPHost();
    if (!h || ![h isLoggedIn]) {
        _statusLabel.text = @"Sign in first via SFP Hub!";
        return;
    }
    NSString *target = [_giftTargetField.text stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
    if (target.length == 0) {
        _statusLabel.text = @"Enter your neighbor's username first.";
        return;
    }
    if (_sendingGift) return;
    _sendingGift = YES;
    _statusLabel.text = @"Sending friend gift...";

    NSString *pack = @"gift_simoleons_100k";
    if (sender.tag == 2) pack = @"gift_lp_50";
    else if (sender.tag == 3) pack = @"gift_sp_50";

    NSDictionary *body = [NSDictionary dictionaryWithObjectsAndKeys:
                          ([h authToken] ?: @""), @"token",
                          target, @"target_username",
                          pack, @"pack_key",
                          nil];
    [h sendJSONToPath:@"/private/gifts/send" method:@"POST" body:body completion:^(NSDictionary *json, NSError *err) {
        _sendingGift = NO;
        if (!err && SFPJsonBool(json, @"ok")) {
            NSInteger newBal = SFPJsonInt(json, @"balance", 0);
            _statusLabel.text = [NSString stringWithFormat:@"Gift sent to %@! (%ld PT left)", target, (long)newBal];
        } else {
            _statusLabel.text = SFPJsonStr(json, @"message", nil)
                ?: (err ? [err localizedDescription] : @"Could not send gift.");
        }
    }];
}

- (void)onDone {
    [self dismissViewControllerAnimated:YES completion:nil];
}
@end

static SFPAddonHost *SFPHost(void) {
    Class cls = NSClassFromString(@"SFPAddonHost");
    if (cls && [cls respondsToSelector:@selector(shared)]) {
        return (SFPAddonHost *)[cls performSelector:@selector(shared)];
    }
    return nil;
}

static void SFPNotifyPerfGraphSettingsChanged(void) {
    if (sSFPPerfGraphActive) {
        [[SFPAddonsManager shared] syncPerfGraphState];
    }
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
    SFPNotifyPerfGraphSettingsChanged();
}

static void SFPSetPerfGraphEnabled(BOOL enabled) {
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    [ud setBool:enabled forKey:kSFPPrefPerfGraph];
    [ud synchronize];
    if (enabled && !sSFPPerfGraphActive) {
        SFPResetPerfSamples();
    }
    sSFPPerfGraphActive = enabled;
    OSMemoryBarrier();
    int32_t val = enabled ? 1 : 0;
    if (sSFPRunLoopHooked) {
        sSFPPendingGraphVal = val;
        OSMemoryBarrier();
    } else if (sSFPEngineGraphsPtr != NULL) {
        *sSFPEngineGraphsPtr = (uint8_t)val;
    }
    [[SFPAddonsManager shared] syncPerfGraphState];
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
    SFPNotifyPerfGraphSettingsChanged();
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
    SFPNotifyPerfGraphSettingsChanged();
}

@implementation SFPDevLabViewController
- (void)releaseViews {
    [_blurView release]; _blurView = nil;
    [_shadowHost release]; _shadowHost = nil;
    [_cardView release]; _cardView = nil;
    [_tabTrack release]; _tabTrack = nil;
    [_tabButtons release]; _tabButtons = nil;
    [_bodyScroll release]; _bodyScroll = nil;
    [_diagLabel release]; _diagLabel = nil;
    [_editingVarName release]; _editingVarName = nil;
    [_renderedVarNames release]; _renderedVarNames = nil;
    [_renderedActionNames release]; _renderedActionNames = nil;
}
- (void)dealloc {
    [self releaseViews];
    [super dealloc];
}
- (BOOL)shouldAutorotate { return YES; }
- (UIInterfaceOrientationMask)supportedInterfaceOrientations { return UIInterfaceOrientationMaskLandscape; }

- (UIButton *)labBtn:(NSString *)title frame:(CGRect)f role:(SFPMaterialRole)role radius:(CGFloat)r target:(id)tgt action:(SEL)sel tag:(NSInteger)tag {
    return SFPMaterialMakeButton(title, f, role, r, tgt, sel, tag);
}

- (void)onSelectDevTab:(UIButton *)sender {
    _selectedTab = sender.tag;
    for (NSUInteger i = 0; i < [_tabButtons count]; i++) {
        UIButton *tb = [_tabButtons objectAtIndex:i];
        BOOL sel = ((NSInteger)i == _selectedTab);
        tb.backgroundColor = sel ? SFPColorFromHex(SFP_M3_CONTAINER_HIGHEST_HEX, 1.0f) : [UIColor clearColor];
        [tb setTitleColor:(sel ? SFPColorFromHex(SFP_M3_ON_VIOLET_TONAL_HEX, 1.0f)
                               : SFPColorFromHex(SFP_M3_ON_SURFACE_VAR_HEX, 1.0f))
                  forState:UIControlStateNormal];
    }
    [self reloadTab];
}

- (void)viewDidLoad {
    [super viewDidLoad];
    _renderedVarNames = [[NSMutableArray alloc] init];
    _renderedActionNames = [[NSMutableArray alloc] init];
    _tabButtons = [[NSMutableArray alloc] init];
    _selectedTab = 0;
    self.view.backgroundColor = [UIColor clearColor];

    _blurView = [SFPMaterialAddFrostedBackdrop(self.view, self, @selector(onClose)) retain];

    CGFloat bw = self.view.bounds.size.width;
    CGFloat bh = self.view.bounds.size.height;
    CGFloat w = MIN(MAX(300.0f, bw - 32.0f), 680.0f);
    CGFloat h = MIN(MAX(280.0f, bh - 26.0f), 520.0f);
    CGFloat x = MAX(10.0f, (bw - w) * 0.5f);
    CGFloat y = MAX(10.0f, (bh - h) * 0.5f);

    _shadowHost = [[UIView alloc] initWithFrame:CGRectMake(x, y, w, h)];
    _shadowHost.backgroundColor = [UIColor clearColor];
    SFPMaterialApplyShadow(_shadowHost, 22.0f, 0.55f, SFP_M3_RADIUS_SHEET);
    [self.view addSubview:_shadowHost];

    _cardView = [SFPMaterialMakeCard(CGRectMake(0.0f, 0.0f, w, h), SFP_M3_SURFACE_HEX, SFP_M3_RADIUS_SHEET, 0.14f) retain];
    [_shadowHost addSubview:_cardView];
    UIView *card = _cardView;

    SFPMaterialAddHeaderWash(card, w, 58.0f);

    UILabel *hdr = [[[UILabel alloc] initWithFrame:CGRectMake(18.0f, 15.0f, w - 74.0f, 26.0f)] autorelease];
    hdr.backgroundColor = [UIColor clearColor];
    hdr.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_HEX, 1.0f);
    hdr.font = [UIFont boldSystemFontOfSize:17.0f];
    hdr.adjustsFontSizeToFitWidth = YES;
    hdr.text = @"SFP Dev Lab · Engine & I/O Inspector";
    [card addSubview:hdr];

    UIButton *closeBtn = [self labBtn:@"\u2715"
                                frame:CGRectMake(w - 50.0f, 12.0f, 34.0f, 34.0f)
                                 role:SFPMaterialRoleNeutralTonal
                               radius:17.0f
                               target:self
                               action:@selector(onClose)
                                  tag:0];
    [card addSubview:closeBtn];

    CGFloat pad = 16.0f;
    CGFloat innerW = w - pad * 2.0f;
    UIView *diagWrap = SFPMaterialMakeCard(CGRectMake(pad, 62.0f, innerW, 26.0f), SFP_M3_CONTAINER_HEX, 9.0f, 0.08f);
    _diagLabel = [[UILabel alloc] initWithFrame:CGRectMake(10.0f, 3.0f, innerW - 20.0f, 20.0f)];
    _diagLabel.backgroundColor = [UIColor clearColor];
    _diagLabel.textColor = SFPColorFromHex(SFP_M3_ON_SECONDARY_TONAL_HEX, 1.0f);
    _diagLabel.font = [UIFont fontWithName:@"Menlo" size:10.5f] ?: [UIFont systemFontOfSize:10.5f];
    _diagLabel.adjustsFontSizeToFitWidth = YES;
    [diagWrap addSubview:_diagLabel];
    [card addSubview:diagWrap];

    _tabTrack = [SFPMaterialMakeCard(CGRectMake(pad, 94.0f, innerW, 38.0f), SFP_M3_CONTAINER_HEX, 19.0f, 0.08f) retain];
    [card addSubview:_tabTrack];
    NSArray *titles = [NSArray arrayWithObjects:@"Quick Mods", @"Vars & Actions", @"Live I/O", nil];
    CGFloat segW = (innerW - 8.0f) / 3.0f;
    for (NSInteger t = 0; t < 3; t++) {
        UIButton *tb = [UIButton buttonWithType:UIButtonTypeCustom];
        tb.frame = CGRectMake(4.0f + segW * (CGFloat)t, 4.0f, segW, 30.0f);
        tb.tag = t;
        tb.layer.cornerRadius = 15.0f;  // backgroundColor honours this without clipping
        tb.titleLabel.font = [UIFont boldSystemFontOfSize:12.0f];
        tb.titleLabel.adjustsFontSizeToFitWidth = YES;
        [tb setTitle:[titles objectAtIndex:(NSUInteger)t] forState:UIControlStateNormal];
        [tb addTarget:self action:@selector(onSelectDevTab:) forControlEvents:UIControlEventTouchUpInside];
        [_tabTrack addSubview:tb];
        [_tabButtons addObject:tb];
    }

    _bodyScroll = [[UIScrollView alloc] initWithFrame:CGRectMake(0.0f, 138.0f, w, h - 146.0f)];
    _bodyScroll.backgroundColor = [UIColor clearColor];
    [card addSubview:_bodyScroll];

    [self onSelectDevTab:[_tabButtons objectAtIndex:0]];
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

- (void)refreshDiagHeader {
    NSDictionary *d = SFPBuildWeatherDiagDict();
    NSArray *vars = SFPCopyEngineVarsArray();
    NSArray *acts = SFPCopyEngineActionsArray();
    NSArray *io = SFPCopyIORingArray(64);
    _diagLabel.text = [NSString stringWithFormat:@"Hooks:%@ GetW:%@ WS:%@ Sym:%@ · %.0f FPS · %u MB · Vars:%lu · IO:%lu",
                       SFPJsonBool(d, @"hooks_ok") ? @"OK" : @"NO",
                       SFPJsonBool(d, @"get_weather_hooked") ? @"OK" : @"NO",
                       SFPJsonBool(d, @"ws_active") ? @"ON" : @"NIL",
                       SFPJsonStr(d, @"cur_sym", @"0x0"),
                       (double)SFPCurrentFPS(),
                       (unsigned int)SFPResidentMemoryMB(),
                       (unsigned long)[vars count],
                       (unsigned long)[io count]];
    (void)acts;
}

- (void)clearBody {
    NSArray *subs = [[_bodyScroll.subviews copy] autorelease];
    for (UIView *v in subs) {
        [v removeFromSuperview];
    }
}

- (void)reloadTab {
    [self refreshDiagHeader];
    [self clearBody];
    CGFloat w = MAX(300.0f, _bodyScroll.bounds.size.width);
    CGFloat pad = 16.0f;
    CGFloat colW = (w - pad * 3.0f) * 0.5f;
    CGFloat y = 6.0f;
    NSInteger idx = _selectedTab;

    if (idx == 0) {
        [_bodyScroll addSubview:SFPMaterialMakeEyebrow(@"ENGINE & GAMEPLAY PRESETS (LIVE ON DEVICE)", CGRectMake(pad + 2.0f, y, w - pad * 2.0f, 16.0f), SFP_M3_ON_SURFACE_VAR_HEX)];
        y += 22.0f;

        struct { NSString *title; NSString *varName; double val; NSInteger tag; SFPMaterialRole role; } presets[] = {
            { @"Wireframe ON",    @"Core/Renderer/Force Wireframe", 1.0, 100, SFPMaterialRoleVioletTonal },
            { @"Wireframe OFF",   @"Core/Renderer/Force Wireframe", 0.0, 101, SFPMaterialRoleNeutralTonal },
            { @"Normals Debug",   @"Core/Renderer/Show Normals", 1.0, 102, SFPMaterialRoleSecondaryTonal },
            { @"Depth Buffer",    @"Core/Renderer/Show Depth", 1.0, 103, SFPMaterialRoleSecondaryTonal },
            { @"Disable Fog",     @"Core/Renderer/Disable Fog", 1.0, 104, SFPMaterialRoleNeutralTonal },
            { @"Restore Fog",     @"Core/Renderer/Disable Fog", 0.0, 105, SFPMaterialRoleNeutralTonal },
            { @"Unlock All CAS",  @"Game/CAS/Ownership override", 1.0, 106, SFPMaterialRolePrimaryTonal },
            { @"Auto Lucky Spin", @"Game/UI/Lucky Spin/Auto Spin", 1.0, 107, SFPMaterialRoleTertiaryTonal }
        };
        for (int i = 0; i < 8; i++) {
            CGFloat bx = (i % 2 == 0) ? pad : (pad * 2.0f + colW);
            [_bodyScroll addSubview:[self labBtn:presets[i].title frame:CGRectMake(bx, y, colW, 38.0f) role:presets[i].role radius:SFP_M3_RADIUS_TILE target:self action:@selector(onModPreset:) tag:presets[i].tag]];
            if (i % 2 == 1) y += 44.0f;
        }
        y += 6.0f;
        [_bodyScroll addSubview:SFPMaterialMakeEyebrow(@"LIVE WEATHER OVERRIDE TEST", CGRectMake(pad + 2.0f, y, w - pad * 2.0f, 16.0f), SFP_M3_ON_SURFACE_VAR_HEX)];
        y += 20.0f;
        [_bodyScroll addSubview:[self labBtn:@"Test Xmas Snow" frame:CGRectMake(pad, y, colW, 38.0f)
                                        role:SFPMaterialRoleSecondaryTonal radius:SFP_M3_RADIUS_TILE
                                      target:self action:@selector(onForceWeather:) tag:1]];
        [_bodyScroll addSubview:[self labBtn:@"Test Stormy" frame:CGRectMake(pad * 2 + colW, y, colW, 38.0f)
                                        role:SFPMaterialRoleVioletTonal radius:SFP_M3_RADIUS_TILE
                                      target:self action:@selector(onForceWeather:) tag:2]];
        y += 44.0f;
        [_bodyScroll addSubview:[self labBtn:@"Test Sunny" frame:CGRectMake(pad, y, colW, 38.0f)
                                        role:SFPMaterialRoleTertiaryTonal radius:SFP_M3_RADIUS_TILE
                                      target:self action:@selector(onForceWeather:) tag:3]];
        [_bodyScroll addSubview:[self labBtn:@"Sync Server Weather" frame:CGRectMake(pad * 2 + colW, y, colW, 38.0f)
                                        role:SFPMaterialRolePrimaryTonal radius:SFP_M3_RADIUS_TILE
                                      target:self action:@selector(onForceWeather:) tag:4]];
        y += 48.0f;
        [_bodyScroll addSubview:[self labBtn:@"Push Snapshot to Admin" frame:CGRectMake(pad, y, colW, 40.0f)
                                        role:SFPMaterialRolePrimarySolid radius:20.0f
                                      target:self action:@selector(onPushSnapshot) tag:0]];
        [_bodyScroll addSubview:[self labBtn:@"Reset All Mods" frame:CGRectMake(pad * 2 + colW, y, colW, 40.0f)
                                        role:SFPMaterialRoleDestructiveTonal radius:20.0f
                                      target:self action:@selector(onResetAll) tag:0]];
        y += 48.0f;
    } else if (idx == 1) {
        [_renderedVarNames removeAllObjects];
        [_renderedActionNames removeAllObjects];
        NSArray *vars = SFPCopyEngineVarsArray();
        [_bodyScroll addSubview:SFPMaterialMakeEyebrow([NSString stringWithFormat:@"CAPTURED ENGINE VARIABLES (%lu) · TAP TO EDIT", (unsigned long)[vars count]],
                                                       CGRectMake(pad + 2.0f, y, w - pad * 2.0f, 16.0f),
                                                       SFP_M3_ON_SECONDARY_TONAL_HEX)];
        y += 22.0f;
        if ([vars count] == 0) {
            UILabel *el = [[[UILabel alloc] initWithFrame:CGRectMake(pad, y, w - pad * 2, 26)] autorelease];
            el.backgroundColor = [UIColor clearColor];
            el.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_VAR_HEX, 1.0f);
            el.font = [UIFont systemFontOfSize:12.0f];
            el.text = @"Waiting for game engine initialization...";
            [_bodyScroll addSubview:el];
            y += 30.0f;
        }
        for (NSUInteger i = 0; i < [vars count]; i++) {
            NSDictionary *v = [vars objectAtIndex:i];
            NSString *nm = SFPJsonStr(v, @"name", @"");
            NSString *tp = SFPJsonStr(v, @"type", @"bool");
            NSString *valStr = @"";
            if ([tp isEqualToString:@"bool"]) {
                valStr = SFPJsonBool(v, @"value") ? @"ON" : @"OFF";
            } else if ([tp isEqualToString:@"int"]) {
                valStr = [NSString stringWithFormat:@"%ld", (long)SFPJsonInt(v, @"value", 0)];
            } else {
                valStr = [NSString stringWithFormat:@"%.2f", [[v objectForKey:@"value"] floatValue]];
            }
            [_renderedVarNames addObject:nm];
            SFPMaterialRole role = SFPJsonBool(v, @"overridden") ? SFPMaterialRolePrimaryTonal : SFPMaterialRoleNeutralTonal;
            NSString *cap = [NSString stringWithFormat:@"%@  [%@ = %@]", nm, tp, valStr];
            [_bodyScroll addSubview:[self labBtn:cap frame:CGRectMake(pad, y, w - pad * 2, 34.0f) role:role radius:11.0f target:self action:@selector(onTapVar:) tag:(NSInteger)i]];
            y += 38.0f;
        }

        NSArray *acts = SFPCopyEngineActionsArray();
        y += 8.0f;
        [_bodyScroll addSubview:SFPMaterialMakeEyebrow([NSString stringWithFormat:@"CAPTURED ENGINE ACTIONS (%lu) · TAP TO RUN", (unsigned long)[acts count]],
                                                       CGRectMake(pad + 2.0f, y, w - pad * 2.0f, 16.0f),
                                                       SFP_M3_ON_PRIMARY_TONAL_HEX)];
        y += 22.0f;
        for (NSUInteger j = 0; j < [acts count]; j++) {
            NSString *an = [acts objectAtIndex:j];
            [_renderedActionNames addObject:an];
            [_bodyScroll addSubview:[self labBtn:[NSString stringWithFormat:@"RUN: %@", an]
                                           frame:CGRectMake(pad, y, w - pad * 2, 32.0f)
                                            role:SFPMaterialRoleTealTonal
                                          radius:11.0f
                                          target:self
                                          action:@selector(onTapAction:)
                                             tag:(NSInteger)j]];
            y += 36.0f;
        }
    } else {
        CGFloat third = (w - pad * 4.0f) / 3.0f;
        [_bodyScroll addSubview:[self labBtn:@"Refresh" frame:CGRectMake(pad, y, third, 34.0f)
                                        role:SFPMaterialRoleSecondaryTonal radius:17.0f
                                      target:self action:@selector(reloadTab) tag:0]];
        [_bodyScroll addSubview:[self labBtn:@"Clear Ring" frame:CGRectMake(pad * 2 + third, y, third, 34.0f)
                                        role:SFPMaterialRoleDestructiveTonal radius:17.0f
                                      target:self action:@selector(onClearIO) tag:0]];
        [_bodyScroll addSubview:[self labBtn:@"Sync Admin" frame:CGRectMake(pad * 3 + third * 2, y, third, 34.0f)
                                        role:SFPMaterialRolePrimaryTonal radius:17.0f
                                      target:self action:@selector(onPushSnapshot) tag:0]];
        y += 42.0f;

        NSArray *io = SFPCopyIORingArray(50);
        NSMutableString *txt = [NSMutableString string];
        if ([io count] == 0) {
            [txt appendString:@"No network I/O captured yet.\nPlay or sync to watch incoming & outgoing traffic live."];
        } else {
            for (NSUInteger k = 0; k < [io count]; k++) {
                NSDictionary *r = [io objectAtIndex:k];
                [txt appendFormat:@"[%@] %@ %ld (%ldB) %@\n  %@\n\n",
                 SFPJsonStr(r, @"dir", @"?"),
                 SFPJsonStr(r, @"method", @""),
                 (long)SFPJsonInt(r, @"status", 0),
                 (long)SFPJsonInt(r, @"bytes", 0),
                 SFPJsonStr(r, @"url", @""),
                 SFPJsonStr(r, @"preview", @"")];
            }
        }
        UITextView *tv = [[[UITextView alloc] initWithFrame:CGRectMake(pad, y, w - pad * 2, MAX(200.0f, _bodyScroll.bounds.size.height - y - 10.0f))] autorelease];
        tv.backgroundColor = SFPColorFromHex(SFP_M3_CONSOLE_HEX, 1.0f);
        tv.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_HEX, 1.0f);
        tv.font = [UIFont fontWithName:@"Menlo" size:10.5f] ?: [UIFont systemFontOfSize:10.5f];
        tv.editable = NO;
        tv.layer.cornerRadius = SFP_M3_RADIUS_TILE;
        tv.layer.borderWidth = 1.0f;
        tv.layer.borderColor = [UIColor colorWithWhite:1.0f alpha:0.08f].CGColor;
        tv.text = txt;
        [_bodyScroll addSubview:tv];
        y = tv.frame.origin.y + tv.frame.size.height + 12.0f;
    }

    _bodyScroll.contentSize = CGSizeMake(w, y + 14.0f);
}

- (void)onModPreset:(UIButton *)sender {
    NSInteger t = sender.tag;
    if (t == 100)      SFPEnqueueSetVar(@"Core/Renderer/Force Wireframe", 1.0);
    else if (t == 101) SFPEnqueueSetVar(@"Core/Renderer/Force Wireframe", 0.0);
    else if (t == 102) SFPEnqueueSetVar(@"Core/Renderer/Show Normals", 1.0);
    else if (t == 103) SFPEnqueueSetVar(@"Core/Renderer/Show Depth", 1.0);
    else if (t == 104) SFPEnqueueSetVar(@"Core/Renderer/Disable Fog", 1.0);
    else if (t == 105) SFPEnqueueSetVar(@"Core/Renderer/Disable Fog", 0.0);
    else if (t == 106) SFPEnqueueSetVar(@"Game/CAS/Ownership override", 1.0);
    else if (t == 107) SFPEnqueueSetVar(@"Game/UI/Lucky Spin/Auto Spin", 1.0);
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.15 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        [self reloadTab];
    });
}

- (void)onForceWeather:(UIButton *)sender {
    NSInteger t = sender.tag;
    if (t == 1)      SFPApplyServerWorldWeather(YES, @"snow_xmas", @"daynight", 9001);
    else if (t == 2) SFPApplyServerWorldWeather(YES, @"stormy", @"daynight", 9002);
    else if (t == 3) SFPApplyServerWorldWeather(YES, @"sunny", @"day", 9003);
    else             [SFPHost() requestWorldSyncNow];
    if (t >= 1 && t <= 3) SFPRequestWeatherReapply();
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.25 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        [self refreshDiagHeader];
    });
}

- (void)onPushSnapshot {
    [[SFPAddonsManager shared] pushDevTelemetrySnapshot];
    _diagLabel.text = @"Snapshot pushed to Admin Dev Lab!";
}

- (void)onResetAll {
    SFPEnqueueResetAllVars();
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.15 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        [self reloadTab];
    });
}

- (void)onClearIO {
    SFPClearIORing();
    [self reloadTab];
}

- (void)onTapVar:(UIButton *)sender {
    NSInteger idx = sender.tag;
    if (idx < 0 || (NSUInteger)idx >= [_renderedVarNames count]) return;
    NSString *nm = [_renderedVarNames objectAtIndex:(NSUInteger)idx];
    NSArray *vars = SFPCopyEngineVarsArray();
    NSDictionary *found = nil;
    for (NSDictionary *v in vars) {
        if ([SFPJsonStr(v, @"name", @"") isEqualToString:nm]) { found = v; break; }
    }
    if (!found) return;
    NSString *tp = SFPJsonStr(found, @"type", @"bool");
    if ([tp isEqualToString:@"bool"]) {
        SFPEnqueueSetVar(nm, SFPJsonBool(found, @"value") ? 0.0 : 1.0);
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.15 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            [self reloadTab];
        });
        return;
    }
    [_editingVarName release];
    _editingVarName = [nm copy];
    UIAlertView *av = [[UIAlertView alloc] initWithTitle:nm
                                                 message:[NSString stringWithFormat:@"Type: %@ (range %.2f..%.2f)\nLeave blank to reset default",
                                                          tp,
                                                          [[found objectForKey:@"min"] floatValue],
                                                          [[found objectForKey:@"max"] floatValue]]
                                                delegate:self
                                       cancelButtonTitle:@"Cancel"
                                       otherButtonTitles:@"Apply", nil];
    av.alertViewStyle = UIAlertViewStylePlainTextInput;
    [av textFieldAtIndex:0].text = [NSString stringWithFormat:@"%@", [found objectForKey:@"value"]];
    [av show];
    [av release];
}

- (void)alertView:(UIAlertView *)alertView clickedButtonAtIndex:(NSInteger)buttonIndex {
    if (buttonIndex == 1 && _editingVarName.length > 0) {
        NSString *raw = [[alertView textFieldAtIndex:0].text stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
        if (raw.length == 0) {
            SFPEnqueueResetVar(_editingVarName);
        } else {
            SFPEnqueueSetVar(_editingVarName, [raw doubleValue]);
        }
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.15 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            [self reloadTab];
        });
    }
    [_editingVarName release];
    _editingVarName = nil;
}

- (void)onTapAction:(UIButton *)sender {
    NSInteger idx = sender.tag;
    if (idx < 0 || (NSUInteger)idx >= [_renderedActionNames count]) return;
    NSString *nm = [_renderedActionNames objectAtIndex:(NSUInteger)idx];
    SFPEnqueueTriggerAction(nm);
    _diagLabel.text = [NSString stringWithFormat:@"Triggered action: %@", nm];
}

- (void)onClose {
    [self dismissViewControllerAnimated:YES completion:nil];
}
@end

// ============================================================================
// SFPAddonsManager Implementation
// ============================================================================
@implementation SFPAddonsManager

+ (instancetype)shared {
    static SFPAddonsManager *inst = nil;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        inst = [[SFPAddonsManager alloc] init];
    });
    return inst;
}

- (id)init {
    self = [super init];
    if (self) {
        [[NSNotificationCenter defaultCenter] addObserver:self
                                                 selector:@selector(onCoreDidInit:)
                                                     name:kSFPPrivateCoreDidInitNotification
                                                   object:nil];
        [[NSNotificationCenter defaultCenter] addObserver:self
                                                 selector:@selector(onAppDidBecomeActive)
                                                     name:UIApplicationDidBecomeActiveNotification
                                                   object:nil];
        [[NSNotificationCenter defaultCenter] addObserver:self
                                                 selector:@selector(onAppDidEnterBackground)
                                                     name:UIApplicationDidEnterBackgroundNotification
                                                   object:nil];
        [[NSNotificationCenter defaultCenter] addObserver:self
                                                 selector:@selector(onDidReceiveMemoryWarning)
                                                     name:UIApplicationDidReceiveMemoryWarningNotification
                                                   object:nil];
        [[NSNotificationCenter defaultCenter] addObserver:self
                                                 selector:@selector(onWorldWeatherChanged)
                                                     name:kSFPWorldWeatherChangedNotification
                                                   object:nil];
    }
    return self;
}

- (void)dealloc {
    [[NSNotificationCenter defaultCenter] removeObserver:self];
    [_perfRefreshTimer invalidate]; [_perfRefreshTimer release];
    [_perfUploadTimer invalidate]; [_perfUploadTimer release];
    [_perfFallbackLink invalidate]; [_perfFallbackLink release];
    [_perfGraphView release];
    [_weatherStatusLabel release];
    [_fpsButton release];
    [_graphButton release];
    [_vramButton release];
    [_turboButton release];
    [_scaleButton release];
    [_uiFastBtn release];
    [_perfLogToggleBtn release];
    [_sendPerfLogBtn release];
    [_safeModeButton release];
    [_photoHotspot removeFromSuperview];
    [_photoHotspot release];
    [_hintLabel release];
    [_host release];
    [super dealloc];
}

- (void)onCoreDidInit:(NSNotification *)note {
    [self attachToHostIfReady:[note object]];
}

- (void)attachToHostIfReady:(SFPAddonHost *)candidateHost {
    @synchronized (self) {
        if (_attached) return;
        SFPAddonHost *h = candidateHost ?: SFPHost();
        if (!h) return;
        _attached = YES;
        _host = [h retain];
    }

    [_host registerAddonPanelDelegate:self];

    __block SFPAddonsManager *weakSelf = self;
    [_host registerWorldPayloadHandler:^(NSDictionary *json) {
        NSDictionary *ww = [json objectForKey:@"world_weather"];
        if ([ww isKindOfClass:[NSDictionary class]]) {
            BOOL enabled = SFPJsonBool(ww, @"enabled");
            NSString *weather = SFPJsonStr(ww, @"weather", @"");
            NSString *tod = SFPJsonStr(ww, @"time_of_day", @"");
            NSInteger rev = SFPJsonInt(ww, @"revision", 0);
            SFPApplyServerWorldWeather(enabled, weather, tod, rev);
        }
    }];

    [_host registerDevCommandHandler:^BOOL(NSArray *cmds) {
        return [weakSelf executeDevCommands:cmds];
    }];

    if ([_host respondsToSelector:@selector(registerEngineBridgeWithSetter:resetter:trigger:reader:)]) {
        [_host registerEngineBridgeWithSetter:^BOOL(NSString *nm, double val) {
            return SFPEnqueueSetVar(nm, val);
        } resetter:^BOOL(NSString *nm) {
            return SFPEnqueueResetVar(nm);
        } trigger:^BOOL(NSString *nm) {
            return SFPEnqueueTriggerAction(nm);
        } reader:^BOOL(NSString *nm, double *outV, double *outMn, double *outMx) {
            return SFPReadEngineVar(nm, outV, outMn, outMx);
        }];
    }

    [_host registerNetworkTapHandler:^(NSString *dir, NSString *method, NSString *url,
                                       NSInteger status, NSInteger bytes, NSString *preview) {
        if (url && ([url hasPrefix:@"/private/dev/telemetry"] || [url hasPrefix:@"/private/perf-log"])) return;
        const uint8_t *bPtr = preview.length ? (const uint8_t *)[preview UTF8String] : NULL;
        size_t bLen = preview.length ? (size_t)[preview lengthOfBytesUsingEncoding:NSUTF8StringEncoding] : 0;
        SFPRecordIOEvent(dir ? [dir UTF8String] : "?",
                         method ? [method UTF8String] : "GET",
                         url ? [url UTF8String] : "/",
                         (int)status,
                         (int)bytes,
                         bPtr,
                         bLen);
    }];

    sSFPProfEnabled = SFPIsPerfLoggerEnabled();
    OSMemoryBarrier();
    dispatch_async(dispatch_get_main_queue(), ^{
        SFPStartMainThreadWatchdogOnMain();
        [self startPerfUploadTimer];
    });
    if (SFPIsPerfGraphEnabled()) {
        [self syncPerfGraphState];
    }
    NSLog(@"[SFPPrivateAddons] Attached to SFPAddonHost (SafeMode=%d).", (int)sSFPAddonsSafeMode);
}

- (BOOL)executeDevCommands:(NSArray *)cmds {
    SFPAddonHost *h = _host ?: SFPHost();
    if (!h || ![h isDevUser]) return NO;
    if (![cmds isKindOfClass:[NSArray class]] || [cmds count] == 0) return NO;
    BOOL needSnapshot = NO;
    for (NSDictionary *cmd in cmds) {
        if (![cmd isKindOfClass:[NSDictionary class]]) continue;
        NSString *ctype = SFPJsonStr(cmd, @"type", @"");
        NSDictionary *p = [cmd objectForKey:@"payload"];
        if (![p isKindOfClass:[NSDictionary class]]) p = nil;
        if ([ctype isEqualToString:@"set_var"]) {
            NSString *nm = SFPJsonStr(p, @"name", @"");
            id valObj = [p objectForKey:@"value"];
            if (nm.length > 0 && valObj != nil) {
                SFPEnqueueSetVar(nm, [valObj doubleValue]);
                needSnapshot = YES;
            }
        } else if ([ctype isEqualToString:@"reset_var"]) {
            NSString *nm = SFPJsonStr(p, @"name", @"");
            if (nm.length > 0) {
                SFPEnqueueResetVar(nm);
                needSnapshot = YES;
            }
        } else if ([ctype isEqualToString:@"reset_all_vars"]) {
            SFPEnqueueResetAllVars();
            needSnapshot = YES;
        } else if ([ctype isEqualToString:@"trigger_action"]) {
            NSString *nm = SFPJsonStr(p, @"name", @"");
            if (nm.length > 0) {
                SFPEnqueueTriggerAction(nm);
                needSnapshot = YES;
            }
        } else if ([ctype isEqualToString:@"refresh_snapshot"]) {
            needSnapshot = YES;
        } else if ([ctype isEqualToString:@"clear_io"]) {
            SFPClearIORing();
            needSnapshot = YES;
        } else if ([ctype isEqualToString:@"set_weather"]) {
            BOOL en = ([p objectForKey:@"enabled"] != nil) ? SFPJsonBool(p, @"enabled") : YES;
            NSString *w = SFPJsonStr(p, @"weather", @"snow_xmas");
            NSString *t = SFPJsonStr(p, @"time_of_day", @"daynight");
            NSInteger rv = SFPJsonInt(p, @"revision", 999);
            SFPApplyServerWorldWeather(en, w, t, rv);
            SFPRequestWeatherReapply();
            needSnapshot = YES;
        }
    }
    if (needSnapshot) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.35 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            [self pushDevTelemetrySnapshot];
        });
    }
    return needSnapshot;
}

- (void)pushDevTelemetrySnapshot {
    SFPAddonHost *h = _host ?: SFPHost();
    if (!h || ![h isDevUser]) return;
    NSString *tok = [h authToken] ?: @"";
    NSString *devId = [h deviceKey] ?: @"iPad";
    NSString *uname = [h username] ?: @"";
    NSString *model = [NSString stringWithUTF8String:(sDeviceModel[0] ? sDeviceModel : "iPad")];
    NSString *osVer = [NSString stringWithUTF8String:(sIOSVersion[0] ? sIOSVersion : "8.4.1")];
    NSArray *vars = SFPCopyEngineVarsArray();
    NSArray *acts = SFPCopyEngineActionsArray();
    NSArray *io = SFPCopyIORingArray(40);
    NSDictionary *diag = SFPBuildWeatherDiagDict();
    NSDictionary *body = [NSDictionary dictionaryWithObjectsAndKeys:
                          tok, @"token",
                          devId, @"device_id",
                          [NSNumber numberWithInteger:[h accountID]], @"account_id",
                          uname, @"username",
                          @"iOS", @"platform",
                          model, @"model",
                          osVer, @"os_version",
                          [NSString stringWithUTF8String:SFP_TWEAK_VERSION], @"tweak_version",
                          [NSNumber numberWithFloat:SFPCurrentFPS()], @"fps",
                          [NSNumber numberWithUnsignedInt:SFPResidentMemoryMB()], @"ram_mb",
                          diag, @"weather_diag",
                          vars, @"engine_vars",
                          acts, @"engine_actions",
                          io, @"recent_io",
                          nil];
    [h sendJSONToPath:@"/private/dev/telemetry" method:@"POST" body:body completion:^(NSDictionary *json, NSError *err) {
        if (!err && json) {
            NSArray *cmds = [json objectForKey:@"dev_commands"];
            if ([cmds isKindOfClass:[NSArray class]] && [cmds count] > 0) {
                [self executeDevCommands:cmds];
            }
        }
    }];
}

- (void)startPerfUploadTimer {
    if (![NSThread isMainThread]) {
        dispatch_async(dispatch_get_main_queue(), ^{
            [self startPerfUploadTimer];
        });
        return;
    }
    if (_perfUploadTimer) return;
    _perfUploadTimer = [[NSTimer timerWithTimeInterval:5.0
                                                target:self
                                              selector:@selector(onPerfUploadTick)
                                              userInfo:nil
                                               repeats:YES] retain];
    [[NSRunLoop mainRunLoop] addTimer:_perfUploadTimer forMode:NSRunLoopCommonModes];
}

- (void)onPerfUploadTick {
    if (!sSFPProfEnabled || !sSFPProfAppActive) return;
    double now = CACurrentMediaTime();
    if (sSFPProfLastUploadTime <= 0.0) {
        sSFPProfLastUploadTime = now;
        return;
    }
    double sinceLast = now - sSFPProfLastUploadTime;
    if (sSFPProfSevereSpikeFlag && sinceLast >= 15.0) {
        sSFPProfSevereSpikeFlag = NO;
        [self uploadPerfLogWithTrigger:@"spike" manual:NO];
        return;
    }
    if (sinceLast >= 45.0) {
        [self uploadPerfLogWithTrigger:@"periodic" manual:NO];
    }
}

- (void)onDidReceiveMemoryWarning {
    OSAtomicIncrement32Barrier(&sSFPProfMemWarnings);
    if (sSFPProfEnabled) {
        double now = CACurrentMediaTime();
        if (sSFPProfLastUploadTime <= 0.0 || (now - sSFPProfLastUploadTime) >= 12.0) {
            [self uploadPerfLogWithTrigger:@"mem_warning" manual:NO];
        }
    }
}

- (void)uploadPerfLogWithTrigger:(NSString *)trigger manual:(BOOL)manual {
    SFPAddonHost *h = _host ?: SFPHost();
    if (!h || _perfUploadInFlight) return;
    _perfUploadInFlight = YES;

    dispatch_async(dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_LOW, 0), ^{
        double now = CACurrentMediaTime();
        float ringCopy[SFP_PROF_RING_LEN];
        uint32_t ringLen = 0;
        uint32_t fCount = 0;
        double sumDt = 0.0, sumWork = 0.0, sumPres = 0.0, sumSleep = 0.0;
        float minMs = 0.0f, maxMs = 0.0f;
        uint32_t hitches100 = 0;
        uint32_t bkt[7];
        uint64_t totDraws = 0, totTexOps = 0, totTexBytes = 0;
        uint64_t totTex2DOps = 0, totTex2DBytes = 0, totTex2DNullOps = 0, totCompTexOps = 0, totCompTexBytes = 0;
        uint32_t pkDraws = 0, pkTexOps = 0;
        SFPProfHitch hitchCopy[SFP_PROF_HITCH_MAX];
        uint32_t hitchN = 0;
        SFPProfStall stallCopy[SFP_PROF_STALL_MAX];
        uint32_t stallN = 0;
        double winSec = 0.0;

        uint32_t optSbinHits = SFPAtomicTakeZero32(&sSFPOptSbinCacheHits);
        uint32_t optSbinMisses = SFPAtomicTakeZero32(&sSFPOptSbinCacheMisses);
        uint32_t optWidgetSkips = SFPAtomicTakeZero32(&sSFPOptWidgetFastSkips);
        uint32_t optThumbDeferred = SFPAtomicTakeZero32(&sSFPOptThumbFlushDeferred);

        pthread_mutex_lock(&sSFPProfLock);
        winSec = (sSFPProfWindowStart > 0.0 && now >= sSFPProfWindowStart) ? (now - sSFPProfWindowStart) : 0.0;
        fCount = sSFPProfFrameCount;
        sumDt = sSFPProfSumDtMs;
        sumWork = sSFPProfSumWorkMs;
        sumPres = sSFPProfSumPresentMs;
        sumSleep = sSFPProfSumSleepMs;
        minMs = sSFPProfMinMs;
        maxMs = sSFPProfMaxMs;
        hitches100 = sSFPProfHitchCount;
        for (int i = 0; i < 7; i++) bkt[i] = sSFPProfBuckets[i];

        uint32_t avail = (sSFPProfRingWriteIdx < SFP_PROF_RING_LEN) ? sSFPProfRingWriteIdx : SFP_PROF_RING_LEN;
        ringLen = avail;
        for (uint32_t i = 0; i < avail; i++) {
            uint32_t idx = (sSFPProfRingWriteIdx - avail + i) & (uint32_t)(SFP_PROF_RING_LEN - 1);
            ringCopy[i] = sSFPProfFramesMs[idx];
        }

        totDraws = sSFPProfTotalDraws;
        pkDraws = sSFPProfPeakDraws;
        totTexOps = sSFPProfTotalTexOps;
        pkTexOps = sSFPProfPeakTexOps;
        totTexBytes = sSFPProfTotalTexBytes;
        totTex2DOps = sSFPProfTotalTex2DOps;
        totTex2DBytes = sSFPProfTotalTex2DBytes;
        totTex2DNullOps = sSFPProfTotalTex2DNullOps;
        totCompTexOps = sSFPProfTotalCompTexOps;
        totCompTexBytes = sSFPProfTotalCompTexBytes;

        hitchN = sSFPProfHitchStored;
        for (uint32_t i = 0; i < hitchN; i++) {
            uint32_t hIdx = (sSFPProfHitchWriteIdx - hitchN + i) % SFP_PROF_HITCH_MAX;
            SFPCopyMem(&hitchCopy[i], &sSFPProfHitches[hIdx], sizeof(SFPProfHitch));
        }
        stallN = sSFPProfStallCount;
        for (uint32_t i = 0; i < stallN; i++) {
            SFPCopyMem(&stallCopy[i], &sSFPProfStalls[i], sizeof(SFPProfStall));
        }

        // Reset counters for next measurement window
        sSFPProfWindowStart = now;
        sSFPProfRingWriteIdx = 0;
        sSFPProfFrameCount = 0;
        sSFPProfSumDtMs = 0.0;
        sSFPProfSumWorkMs = 0.0;
        sSFPProfSumPresentMs = 0.0;
        sSFPProfSumSleepMs = 0.0;
        sSFPProfMinMs = 0.0f;
        sSFPProfMaxMs = 0.0f;
        sSFPProfHitchCount = 0;
        for (int i = 0; i < 7; i++) sSFPProfBuckets[i] = 0;
        sSFPProfTotalDraws = 0;
        sSFPProfPeakDraws = 0;
        sSFPProfTotalTexOps = 0;
        sSFPProfPeakTexOps = 0;
        sSFPProfTotalTexBytes = 0;
        sSFPProfTotalTex2DOps = 0;
        sSFPProfTotalTex2DBytes = 0;
        sSFPProfTotalTex2DNullOps = 0;
        sSFPProfTotalCompTexOps = 0;
        sSFPProfTotalCompTexBytes = 0;
        sSFPProfHitchWriteIdx = 0;
        sSFPProfHitchStored = 0;
        sSFPProfStallCount = 0;
        sSFPProfLastUploadTime = now;
        sSFPProfSevereSpikeFlag = NO;
        pthread_mutex_unlock(&sSFPProfLock);

        if (!manual && fCount < 15 && stallN == 0 && hitches100 == 0) {
            dispatch_async(dispatch_get_main_queue(), ^{
                _perfUploadInFlight = NO;
            });
            return;
        }

        float p50 = 0.0f, p95 = 0.0f, p99 = 0.0f;
        if (ringLen > 0) {
            qsort(ringCopy, ringLen, sizeof(float), SFPCmpFloatAsc);
            p50 = ringCopy[(uint32_t)((ringLen - 1) * 50 / 100)];
            p95 = ringCopy[(uint32_t)((ringLen - 1) * 95 / 100)];
            p99 = ringCopy[(uint32_t)((ringLen - 1) * 99 / 100)];
        }
        double avgDt = (fCount > 0) ? (sumDt / (double)fCount) : 0.0;
        double avgWork = (fCount > 0) ? (sumWork / (double)fCount) : 0.0;
        double avgPres = (fCount > 0) ? (sumPres / (double)fCount) : 0.0;
        double avgSleep = (fCount > 0) ? (sumSleep / (double)fCount) : 0.0;
        double avgFps = (avgDt > 0.1) ? (1000.0 / avgDt) : 0.0;

        uint32_t ramMB = 0;
        NSDictionary *sysSnap = SFPBuildCPUAndMemSnapshot(&ramMB);

        NSDictionary *bktDict = [NSDictionary dictionaryWithObjectsAndKeys:
                                 [NSNumber numberWithUnsignedInt:bkt[0]], @"<17",
                                 [NSNumber numberWithUnsignedInt:bkt[1]], @"17-34",
                                 [NSNumber numberWithUnsignedInt:bkt[2]], @"34-50",
                                 [NSNumber numberWithUnsignedInt:bkt[3]], @"50-100",
                                 [NSNumber numberWithUnsignedInt:bkt[4]], @"100-250",
                                 [NSNumber numberWithUnsignedInt:bkt[5]], @"250-500",
                                 [NSNumber numberWithUnsignedInt:bkt[6]], @">500",
                                 nil];
        NSDictionary *framesDict = [NSDictionary dictionaryWithObjectsAndKeys:
                                    [NSNumber numberWithUnsignedInt:fCount], @"count",
                                    [NSNumber numberWithDouble:round(avgFps * 10.0) / 10.0], @"avg_fps",
                                    [NSNumber numberWithDouble:round((double)minMs * 10.0) / 10.0], @"min_ms",
                                    [NSNumber numberWithDouble:round((double)p50 * 10.0) / 10.0], @"p50_ms",
                                    [NSNumber numberWithDouble:round((double)p95 * 10.0) / 10.0], @"p95_ms",
                                    [NSNumber numberWithDouble:round((double)p99 * 10.0) / 10.0], @"p99_ms",
                                    [NSNumber numberWithDouble:round((double)maxMs * 10.0) / 10.0], @"max_ms",
                                    [NSNumber numberWithDouble:round(avgWork * 10.0) / 10.0], @"avg_work_ms",
                                    [NSNumber numberWithDouble:round(avgPres * 10.0) / 10.0], @"avg_present_ms",
                                    [NSNumber numberWithDouble:round(avgSleep * 10.0) / 10.0], @"avg_sleep_ms",
                                    [NSNumber numberWithUnsignedInt:hitches100], @"hitches_100ms",
                                    bktDict, @"buckets",
                                    nil];

        double avgDraws = (fCount > 0) ? ((double)totDraws / (double)fCount) : 0.0;
        double texKB = (double)totTexBytes / 1024.0;
        double texKBs = (winSec > 0.1) ? (texKB / winSec) : 0.0;
        double tex2dKB = (double)totTex2DBytes / 1024.0;
        double compTexKB = (double)totCompTexBytes / 1024.0;
        NSDictionary *glDict = [NSDictionary dictionaryWithObjectsAndKeys:
                                [NSNumber numberWithDouble:round(avgDraws * 10.0) / 10.0], @"avg_draw_calls",
                                [NSNumber numberWithUnsignedInt:pkDraws], @"peak_draw_calls_per_frame",
                                [NSNumber numberWithUnsignedLongLong:totDraws], @"total_draw_calls",
                                [NSNumber numberWithUnsignedLongLong:totTexOps], @"total_tex_uploads",
                                [NSNumber numberWithUnsignedInt:pkTexOps], @"peak_tex_uploads_per_frame",
                                [NSNumber numberWithUnsignedLongLong:(unsigned long long)texKB], @"total_tex_upload_kb",
                                [NSNumber numberWithDouble:round(texKBs * 10.0) / 10.0], @"tex_upload_kb_per_sec",
                                [NSNumber numberWithUnsignedLongLong:totTex2DOps], @"tex2d_uploads",
                                [NSNumber numberWithUnsignedLongLong:(unsigned long long)tex2dKB], @"tex2d_kb",
                                [NSNumber numberWithUnsignedLongLong:totTex2DNullOps], @"tex2d_null_allocs",
                                [NSNumber numberWithUnsignedLongLong:totCompTexOps], @"comp_tex_uploads",
                                [NSNumber numberWithUnsignedLongLong:(unsigned long long)compTexKB], @"comp_tex_kb",
                                nil];

        NSMutableArray *hitchArr = [NSMutableArray array];
        for (uint32_t i = 0; i < hitchN; i++) {
            SFPProfHitch *hp = &hitchCopy[i];
            [hitchArr addObject:[NSDictionary dictionaryWithObjectsAndKeys:
                                 [NSNumber numberWithDouble:round((double)hp->offsetSec * 10.0) / 10.0], @"offset_sec",
                                 [NSNumber numberWithDouble:round((double)hp->dtMs * 10.0) / 10.0], @"dt_ms",
                                 [NSNumber numberWithDouble:round((double)hp->workMs * 10.0) / 10.0], @"work_ms",
                                 [NSNumber numberWithDouble:round((double)hp->presentMs * 10.0) / 10.0], @"present_ms",
                                 [NSNumber numberWithDouble:round((double)hp->sleepMs * 10.0) / 10.0], @"sleep_ms",
                                 [NSNumber numberWithUnsignedInt:hp->draws], @"draws",
                                 [NSNumber numberWithUnsignedInt:hp->texOps], @"tex_ops",
                                 [NSNumber numberWithUnsignedInt:hp->texKB], @"tex_kb",
                                 [NSNumber numberWithUnsignedInt:hp->tex2dOps], @"tex2d_ops",
                                 [NSNumber numberWithUnsignedInt:hp->tex2dKB], @"tex2d_kb",
                                 [NSNumber numberWithUnsignedInt:hp->compTexOps], @"comp_tex_ops",
                                 [NSNumber numberWithUnsignedInt:hp->compTexKB], @"comp_tex_kb",
                                 [NSNumber numberWithUnsignedInt:hp->maxTexDim], @"max_tex_dim",
                                 [NSNumber numberWithUnsignedInt:ramMB], @"ram_mb",
                                 nil]];
        }

        NSMutableArray *stallArr = [NSMutableArray array];
        for (uint32_t i = 0; i < stallN; i++) {
            SFPProfStall *sp = &stallCopy[i];
            NSString *tLbl = sp->threadName[0] ? [NSString stringWithUTF8String:sp->threadName] : @"main";
            NSString *lrModStr = sp->lrModuleName[0] ? [NSString stringWithUTF8String:sp->lrModuleName] : @"?";
            [stallArr addObject:[NSDictionary dictionaryWithObjectsAndKeys:
                                 tLbl, @"thread",
                                 [NSNumber numberWithDouble:round((double)sp->offsetSec * 10.0) / 10.0], @"offset_sec",
                                 [NSNumber numberWithDouble:round((double)sp->durationMs)], @"duration_ms",
                                 [NSString stringWithUTF8String:sp->moduleName], @"module",
                                 lrModStr, @"lr_module",
                                 [NSString stringWithUTF8String:sp->symbolName], @"symbol",
                                 [NSString stringWithFormat:@"0x%08llx", (unsigned long long)sp->unslidPC], @"unslid_pc",
                                 [NSString stringWithFormat:@"0x%08llx", (unsigned long long)sp->unslidLR], @"unslid_lr",
                                 nil]];
        }

        NSDictionary *optDict = [NSDictionary dictionaryWithObjectsAndKeys:
                                 [NSNumber numberWithUnsignedInt:optSbinHits], @"sbin_cache_hits",
                                 [NSNumber numberWithUnsignedInt:optSbinMisses], @"sbin_cache_misses",
                                 [NSNumber numberWithUnsignedInt:optWidgetSkips], @"widget_fast_skips",
                                 [NSNumber numberWithUnsignedInt:optThumbDeferred], @"thumb_flush_deferred",
                                 nil];

        float effScale = SFPEffectiveContentScaleFloat();
        int rsMode = SFPRenderScaleMode();
        NSDictionary *cfgDict = [NSDictionary dictionaryWithObjectsAndKeys:
                                 [NSNumber numberWithBool:SFPIs60FPSEnabled()], @"fps_60",
                                 [NSNumber numberWithInt:rsMode], @"render_scale",
                                 [NSNumber numberWithBool:(effScale > 0.5f && effScale < 1.9f)], @"render_scale_downscaled",
                                 [NSNumber numberWithBool:SFPComputeEffectiveTurboMode()], @"turbo_mode",
                                 [NSNumber numberWithBool:SFPComputeEffectiveDiscardMips()], @"vram_saver",
                                 [NSNumber numberWithBool:SFPIsPerfGraphEnabled()], @"perf_graph",
                                 [NSNumber numberWithBool:SFPEngineHooksActive()], @"engine_bridge",
                                 nil];

        NSMutableArray *pluginIds = [NSMutableArray array];
        if ([h respondsToSelector:@selector(loadedPluginsInfo)]) {
            for (id item in ([h loadedPluginsInfo] ?: [NSArray array])) {
                if ([item isKindOfClass:[NSDictionary class]]) {
                    NSString *pid = [item objectForKey:@"id"] ?: [item objectForKey:@"name"];
                    if (pid) [pluginIds addObject:pid];
                }
            }
        }

        NSString *model = [NSString stringWithUTF8String:(sDeviceModel[0] ? sDeviceModel : "iPad")];
        NSString *osVer = [NSString stringWithUTF8String:(sIOSVersion[0] ? sIOSVersion : "8.0")];
        NSDictionary *payload = [NSDictionary dictionaryWithObjectsAndKeys:
                                 (trigger ?: @"periodic"), @"trigger",
                                 model, @"device_model",
                                 osVer, @"ios_version",
                                 @SFP_ADDONS_BUILD_VERSION, @"tweak_version",
                                 @"5.26.1", @"app_version",
                                 [NSNumber numberWithDouble:round(winSec * 10.0) / 10.0], @"window_sec",
                                 framesDict, @"frames",
                                 glDict, @"gl",
                                 ([sysSnap objectForKey:@"memory"] ?: [NSDictionary dictionary]), @"memory",
                                 ([sysSnap objectForKey:@"cpu"] ?: [NSDictionary dictionary]), @"cpu",
                                 cfgDict, @"config",
                                 optDict, @"optimizer",
                                 hitchArr, @"hitches",
                                 stallArr, @"stalls",
                                 pluginIds, @"plugins",
                                 nil];

        dispatch_async(dispatch_get_main_queue(), ^{
            [h sendJSONToPath:@"/private/perf-log" method:@"POST" body:payload completion:^(NSDictionary *json, NSError *err) {
                _perfUploadInFlight = NO;
                if (manual) {
                    if (!err && SFPJsonBool(json, @"ok")) {
                        NSDictionary *diag = [json objectForKey:@"diagnosis"];
                        NSString *bot = [diag isKindOfClass:[NSDictionary class]] ? ([diag objectForKey:@"primary_bottleneck"] ?: @"OK") : @"OK";
                        NSString *sum = [diag isKindOfClass:[NSDictionary class]] ? ([diag objectForKey:@"summary"] ?: @"Uploaded") : @"Uploaded";
                        [h setHUDStatus:[NSString stringWithFormat:@"Perf Log: %@ (%.0f FPS)", bot, avgFps] duration:3.5 isError:NO];
                        [h showToastOrAlertTitle:[NSString stringWithFormat:@"Perf Log Sent · %@", bot]
                                         message:[NSString stringWithFormat:@"%.1f FPS (p95 %.1fms, max %.1fms)\n%@", avgFps, p95, maxMs, sum]];
                    } else {
                        [h showToastOrAlertTitle:@"Perf Log Failed"
                                         message:(err ? [err localizedDescription] : @"Could not reach server /private/perf-log.")];
                    }
                }
            }];
        });
    });
}

- (void)onAppDidBecomeActive {
    sSFPProfAppActive = YES;
    OSMemoryBarrier();
    SFPStartMainThreadWatchdogOnMain();
    [self attachToHostIfReady:nil];
    [self startPerfUploadTimer];
    SFPTuneThumbnailCacheBudgetsIfReady();
    if (SFPIsPerfGraphEnabled()) {
        [self syncPerfGraphState];
    }
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(2.5 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        SFPTuneThumbnailCacheBudgetsIfReady();
    });
    static BOOL sSFPDidInitialTelemetry = NO;
    if (!sSFPDidInitialTelemetry) {
        sSFPDidInitialTelemetry = YES;
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(5.0 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            [self pushDevTelemetrySnapshot];
        });
    }
}

- (void)onAppDidEnterBackground {
    if (sSFPProfEnabled && sSFPProfFrameCount >= 15) {
        [self uploadPerfLogWithTrigger:@"background" manual:NO];
    }
    sSFPProfAppActive = NO;
    sSFPPerfGraphActive = NO;
    sSFPRunLoopBeatMs = 0;
    OSMemoryBarrier();
    if (_perfRefreshTimer) {
        [_perfRefreshTimer invalidate];
        [_perfRefreshTimer release];
        _perfRefreshTimer = nil;
    }
    if (_perfFallbackLink) {
        [_perfFallbackLink invalidate];
        [_perfFallbackLink release];
        _perfFallbackLink = nil;
        sSFPPerfFallbackLink = nil;
    }
    SFPResetPerfSamples();
    sSFPFramePaceLastPresent = 0.0;
}

- (void)onWorldWeatherChanged {
    if (_weatherStatusLabel) {
        _weatherStatusLabel.text = SFPServerWeatherDisplayText();
    }
}

- (void)onPerfFallbackDisplayTick:(CADisplayLink *)dl {
    (void)dl;
    if (!sSFPPerfGraphActive || sSFPPerfHasGLSwap || sSFPRunLoopHooked) {
        if (_perfFallbackLink) {
            [_perfFallbackLink invalidate];
            [_perfFallbackLink release];
            _perfFallbackLink = nil;
            sSFPPerfFallbackLink = nil;
        }
        return;
    }
    SFPRecordPerfSampleFromSource(3);
}

- (void)onPerfRefreshTimer {
    if (!_perfGraphView || _perfGraphView.hidden) return;
    [_perfGraphView refreshMetrics];
}

- (void)syncPerfGraphState {
    if (![NSThread isMainThread]) {
        dispatch_async(dispatch_get_main_queue(), ^{
            [self syncPerfGraphState];
        });
        return;
    }
    BOOL enabled = SFPIsPerfGraphEnabled();
    sSFPPerfGraphActive = enabled;
    OSMemoryBarrier();

    if (!enabled) {
        if (_perfRefreshTimer) {
            [_perfRefreshTimer invalidate];
            [_perfRefreshTimer release];
            _perfRefreshTimer = nil;
        }
        if (_perfFallbackLink) {
            [_perfFallbackLink invalidate];
            [_perfFallbackLink release];
            _perfFallbackLink = nil;
            sSFPPerfFallbackLink = nil;
        }
        if (_perfGraphView) {
            _perfGraphView.hidden = YES;
        }
        return;
    }

    if (!_perfGraphView) {
        _perfGraphView = [[SFPPerfGraphView alloc] initWithFrame:CGRectMake(10.0f, 44.0f, 176.0f, 64.0f)];
    }
    SFPAddonHost *h = _host ?: SFPHost();
    if (h) {
        [h attachHUDOverlaySubview:_perfGraphView];
    }
    _perfGraphView.hidden = NO;

    if (!sSFPPerfHasGLSwap && !sSFPRunLoopHooked) {
        if (!_perfFallbackLink) {
            CADisplayLink *dl = [CADisplayLink displayLinkWithTarget:self selector:@selector(onPerfFallbackDisplayTick:)];
            if (dl) {
                _perfFallbackLink = [dl retain];
                sSFPPerfFallbackLink = dl;
                [dl setFrameInterval:(SFPIs60FPSEnabled() ? 1 : 2)];
                [dl addToRunLoop:[NSRunLoop mainRunLoop] forMode:NSRunLoopCommonModes];
            }
        } else {
            [_perfFallbackLink setFrameInterval:(SFPIs60FPSEnabled() ? 1 : 2)];
        }
    } else if (_perfFallbackLink) {
        [_perfFallbackLink invalidate];
        [_perfFallbackLink release];
        _perfFallbackLink = nil;
        sSFPPerfFallbackLink = nil;
    }

    if (!_perfRefreshTimer) {
        _perfRefreshTimer = [[NSTimer timerWithTimeInterval:0.25
                                                     target:self
                                                   selector:@selector(onPerfRefreshTimer)
                                                   userInfo:nil
                                                    repeats:YES] retain];
        [[NSRunLoop mainRunLoop] addTimer:_perfRefreshTimer forMode:NSRunLoopCommonModes];
    }
    [_perfGraphView refreshMetrics];
}

// ============================================================================
// SFPAddonPanelDelegate — Renders Addons Controls Inside Core Control Panel
// ============================================================================
- (NSString *)addonDisplayName {
    return @"Addons";
}

- (NSString *)sfpPluginIdentifier {
    return @"com.sfp.plugin.addons";
}

- (NSString *)sfpPluginDisplayName {
    return @"Private Edition Addons";
}

- (NSString *)sfpPluginVersion {
    return @SFP_TWEAK_VERSION;
}

- (NSString *)sfpPluginMinRole {
    return @"player";
}

- (NSString *)sfpPluginDescription {
    return @"World Weather Sync, 60 FPS, Perf Graph, GL Scale & Dev Lab (Dev/Admin).";
}

- (NSString *)addonStatusLine {
    if (sSFPAddonsSafeMode) return @"Safe Mode";
    BOOL fpsOn = SFPIs60FPSEnabled();
    BOOL turboEff = SFPComputeEffectiveTurboMode();
    return [NSString stringWithFormat:@"%@ · %@",
            (fpsOn ? @"60FPS" : @"30FPS"),
            (turboEff ? @"Turbo" : (SFPEngineHooksActive() ? @"Bridge" : @"Ready"))];
}

- (UIButton *)mkRoleBtn:(NSString *)title frame:(CGRect)f role:(SFPMaterialRole)role radius:(CGFloat)r action:(SEL)sel {
    return SFPMaterialMakeButton(title, f, role, r, self, sel, 0);
}

- (CGFloat)buildAddonUIInContainer:(UIView *)card
                            startY:(CGFloat)startY
                             width:(CGFloat)w
                        controller:(UIViewController *)controller {
    _panelController = controller;
    CGFloat pad = 16.0f;
    CGFloat innerW = w - pad * 2.0f;
    CGFloat halfW = (innerW - 8.0f) * 0.5f;
    CGFloat y = startY;

    [_weatherStatusLabel release]; _weatherStatusLabel = nil;
    [_fpsButton release]; _fpsButton = nil;
    [_graphButton release]; _graphButton = nil;
    [_vramButton release]; _vramButton = nil;
    [_turboButton release]; _turboButton = nil;
    [_scaleButton release]; _scaleButton = nil;
    [_uiFastBtn release]; _uiFastBtn = nil;
    [_perfLogToggleBtn release]; _perfLogToggleBtn = nil;
    [_sendPerfLogBtn release]; _sendPerfLogBtn = nil;
    [_safeModeButton release]; _safeModeButton = nil;
    [_hintLabel release]; _hintLabel = nil;

    if (sSFPAddonsSafeMode) {
        _safeModeButton = [[self mkRoleBtn:@"Addons in Safe Mode — Tap to Re-enable"
                                     frame:CGRectMake(pad, y, innerW, 42.0f)
                                      role:SFPMaterialRoleTertiaryTonal
                                    radius:SFP_M3_RADIUS_CARD
                                    action:@selector(onClearSafeMode)] retain];
        [card addSubview:_safeModeButton];
        return y + 50.0f;
    }

    UIView *wwHero = SFPMaterialMakeCard(CGRectMake(pad, y, innerW, 54.0f), SFP_M3_SECONDARY_TONAL_HEX, SFP_M3_RADIUS_CARD, 0.0f);
    wwHero.layer.borderWidth = 1.0f;
    wwHero.layer.borderColor = SFPColorFromHex(SFP_M3_ON_SECONDARY_TONAL_HEX, 0.24f).CGColor;
    [wwHero addSubview:SFPMaterialMakeEyebrow(@"WORLD WEATHER SYNC", CGRectMake(14.0f, 8.0f, innerW - 28.0f, 13.0f), SFP_M3_ON_SECONDARY_TONAL_HEX)];
    _weatherStatusLabel = [[UILabel alloc] initWithFrame:CGRectMake(14.0f, 24.0f, innerW - 28.0f, 22.0f)];
    _weatherStatusLabel.backgroundColor = [UIColor clearColor];
    _weatherStatusLabel.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_HEX, 1.0f);
    _weatherStatusLabel.font = [UIFont boldSystemFontOfSize:13.0f];
    _weatherStatusLabel.adjustsFontSizeToFitWidth = YES;
    _weatherStatusLabel.text = SFPServerWeatherDisplayText();
    [wwHero addSubview:_weatherStatusLabel];
    [card addSubview:wwHero];
    y += 62.0f;

    [card addSubview:SFPMaterialMakeEyebrow(@"PERFORMANCE & GRAPHICS", CGRectMake(pad + 2.0f, y, innerW - 4.0f, 15.0f), SFP_M3_ON_SURFACE_VAR_HEX)];
    y += 19.0f;

    _fpsButton = [[self mkRoleBtn:@"60 FPS: OFF"
                            frame:CGRectMake(pad, y, halfW, 42.0f)
                             role:SFPMaterialRoleNeutralTonal
                           radius:SFP_M3_RADIUS_TILE
                           action:@selector(onToggle60FPS)] retain];
    [card addSubview:_fpsButton];

    _graphButton = [[self mkRoleBtn:@"Perf Graph: OFF"
                              frame:CGRectMake(pad + halfW + 8.0f, y, halfW, 42.0f)
                               role:SFPMaterialRoleNeutralTonal
                             radius:SFP_M3_RADIUS_TILE
                             action:@selector(onTogglePerfGraph)] retain];
    [card addSubview:_graphButton];
    y += 48.0f;

    _vramButton = [[self mkRoleBtn:@"VRAM: AUTO"
                             frame:CGRectMake(pad, y, halfW, 42.0f)
                              role:SFPMaterialRoleNeutralTonal
                            radius:SFP_M3_RADIUS_TILE
                            action:@selector(onCycleVRAMSaver)] retain];
    [card addSubview:_vramButton];

    _turboButton = [[self mkRoleBtn:@"Turbo: AUTO"
                              frame:CGRectMake(pad + halfW + 8.0f, y, halfW, 42.0f)
                               role:SFPMaterialRoleNeutralTonal
                             radius:SFP_M3_RADIUS_TILE
                             action:@selector(onToggleTurbo)] retain];
    [card addSubview:_turboButton];
    y += 48.0f;

    _scaleButton = [[self mkRoleBtn:@"Scale: AUTO"
                              frame:CGRectMake(pad, y, halfW, 42.0f)
                               role:SFPMaterialRoleNeutralTonal
                             radius:SFP_M3_RADIUS_TILE
                             action:@selector(onCycleRenderScale)] retain];
    [card addSubview:_scaleButton];

    _uiFastBtn = [[self mkRoleBtn:@"UI Fast-Path: ON"
                            frame:CGRectMake(pad + halfW + 8.0f, y, halfW, 42.0f)
                             role:SFPMaterialRoleNeutralTonal
                           radius:SFP_M3_RADIUS_TILE
                           action:@selector(onToggleUIFastPath)] retain];
    [card addSubview:_uiFastBtn];
    y += 48.0f;

    _perfLogToggleBtn = [[self mkRoleBtn:@"Perf Log: AUTO"
                                   frame:CGRectMake(pad, y, halfW, 42.0f)
                                    role:SFPMaterialRoleNeutralTonal
                                  radius:SFP_M3_RADIUS_TILE
                                  action:@selector(onTogglePerfLogger)] retain];
    [card addSubview:_perfLogToggleBtn];

    _sendPerfLogBtn = [[self mkRoleBtn:@"Send Perf Log"
                                 frame:CGRectMake(pad + halfW + 8.0f, y, halfW, 42.0f)
                                  role:SFPMaterialRolePrimaryTonal
                                radius:SFP_M3_RADIUS_TILE
                                action:@selector(onSendPerfLogNow)] retain];
    [card addSubview:_sendPerfLogBtn];
    y += 48.0f;

    [card addSubview:SFPMaterialMakeEyebrow(@"CREATIVE & DEVELOPER TOOLS", CGRectMake(pad + 2.0f, y, innerW - 4.0f, 15.0f), SFP_M3_ON_SURFACE_VAR_HEX)];
    y += 19.0f;

    BOOL showDevLab = [SFPHost() isDevUser];
    [card addSubview:[self mkRoleBtn:@"Sandbox & Photo Mode"
                               frame:CGRectMake(pad, y, showDevLab ? halfW : innerW, 48.0f)
                                role:SFPMaterialRoleTealTonal
                              radius:SFP_M3_RADIUS_CARD
                              action:@selector(onOpenSandbox)]];

    if (showDevLab) {
        [card addSubview:[self mkRoleBtn:@"Dev Lab (I/O)"
                                   frame:CGRectMake(pad + halfW + 8.0f, y, halfW, 48.0f)
                                    role:SFPMaterialRoleVioletTonal
                                  radius:SFP_M3_RADIUS_CARD
                                  action:@selector(onOpenDevLab)]];
    }
    y += 54.0f;

    _hintLabel = [[UILabel alloc] initWithFrame:CGRectMake(pad, y, innerW, 18.0f)];
    _hintLabel.backgroundColor = [UIColor clearColor];
    _hintLabel.textColor = SFPColorFromHex(SFP_M3_ON_SURFACE_MUTED_HEX, 1.0f);
    _hintLabel.font = [UIFont systemFontOfSize:10.5f];
    _hintLabel.textAlignment = NSTextAlignmentCenter;
    _hintLabel.adjustsFontSizeToFitWidth = YES;
    [card addSubview:_hintLabel];
    y += 22.0f;

    [self refreshAddonUI];
    return y;
}

- (void)refreshAddonUI {
    BOOL fpsOn = SFPIs60FPSEnabled();
    if (_fpsButton) {
        [_fpsButton setTitle:(fpsOn ? @"60 FPS: ON" : @"60 FPS: OFF") forState:UIControlStateNormal];
        SFPMaterialStyleButton(_fpsButton, fpsOn ? SFPMaterialRolePrimaryTonal : SFPMaterialRoleNeutralTonal, SFP_M3_RADIUS_TILE);
    }
    BOOL graphOn = SFPIsPerfGraphEnabled();
    if (_graphButton) {
        [_graphButton setTitle:(graphOn ? @"Perf Graph: ON" : @"Perf Graph: OFF") forState:UIControlStateNormal];
        SFPMaterialStyleButton(_graphButton, graphOn ? SFPMaterialRoleSecondaryTonal : SFPMaterialRoleNeutralTonal, SFP_M3_RADIUS_TILE);
    }
    int vramMode = SFPVramSaverMode();
    if (_vramButton) {
        NSString *vTitle = (vramMode == 1) ? @"VRAM Saver: ON" : ((vramMode == 0) ? @"VRAM Saver: OFF" : @"VRAM: AUTO");
        [_vramButton setTitle:vTitle forState:UIControlStateNormal];
        SFPMaterialStyleButton(_vramButton, SFPComputeEffectiveDiscardMips() ? SFPMaterialRoleVioletTonal : SFPMaterialRoleNeutralTonal, SFP_M3_RADIUS_TILE);
    }
    int turboMode = SFPTurboMode();
    BOOL turboEff = SFPComputeEffectiveTurboMode();
    if (_turboButton) {
        NSString *tTitle = (turboMode == 1) ? @"Turbo: ON" : ((turboMode == 0) ? @"Turbo: OFF" : (turboEff ? @"Turbo: AUTO (ON)" : @"Turbo: AUTO"));
        [_turboButton setTitle:tTitle forState:UIControlStateNormal];
        SFPMaterialStyleButton(_turboButton, turboEff ? SFPMaterialRoleTealTonal : SFPMaterialRoleNeutralTonal, SFP_M3_RADIUS_TILE);
    }
    int scaleMode = SFPRenderScaleMode();
    if (_scaleButton) {
        NSString *sTitle = (scaleMode == 2) ? @"Scale: 1.0x" :
                           ((scaleMode == 1) ? @"Scale: 1.5x" :
                           ((scaleMode == 0) ? @"Scale: Native" : @"Scale: AUTO"));
        [_scaleButton setTitle:sTitle forState:UIControlStateNormal];
        float native = SFPGetNativeScreenScale();
        float eff = SFPEffectiveContentScaleFloat();
        BOOL downscaled = (native > 0.5f && eff > 0.5f && (eff + 0.05f < native));
        SFPMaterialStyleButton(_scaleButton, downscaled ? SFPMaterialRoleSecondaryTonal : SFPMaterialRoleNeutralTonal, SFP_M3_RADIUS_TILE);
    }
    if (_uiFastBtn) {
        BOOL uiOn = SFPIsUIFastPathEnabled();
        [_uiFastBtn setTitle:(uiOn ? @"UI Fast-Path: ON" : @"UI Fast-Path: OFF") forState:UIControlStateNormal];
        SFPMaterialStyleButton(_uiFastBtn, uiOn ? SFPMaterialRoleTealTonal : SFPMaterialRoleNeutralTonal, SFP_M3_RADIUS_TILE);
    }
    if (_perfLogToggleBtn) {
        BOOL plOn = SFPIsPerfLoggerEnabled();
        [_perfLogToggleBtn setTitle:(plOn ? @"Perf Log: AUTO" : @"Perf Log: OFF") forState:UIControlStateNormal];
        SFPMaterialStyleButton(_perfLogToggleBtn, plOn ? SFPMaterialRoleTealTonal : SFPMaterialRoleNeutralTonal, SFP_M3_RADIUS_TILE);
    }
    if (_weatherStatusLabel) {
        _weatherStatusLabel.text = SFPServerWeatherDisplayText();
    }
}

- (void)onClearSafeMode {
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    [ud setInteger:0 forKey:kSFPPrefBootStrikes];
    [ud synchronize];
    [_host showToastOrAlertTitle:@"Addons Re-enabled"
                         message:@"Boot safe-mode counter reset. Relaunch The Sims FreePlay to activate Addons."];
}

- (void)onToggle60FPS {
    BOOL next = !SFPIs60FPSEnabled();
    SFPSet60FPSEnabled(next);
    [self refreshAddonUI];
    if (_hintLabel) _hintLabel.text = next ? @"60 FPS unlocked!" : @"30 FPS battery mode active.";
}

- (void)onTogglePerfGraph {
    BOOL next = !SFPIsPerfGraphEnabled();
    SFPSetPerfGraphEnabled(next);
    [self refreshAddonUI];
    if (_hintLabel) _hintLabel.text = next ? @"Live FPS + frame-time graph active." : @"Perf graph hidden.";
}

- (void)onCycleVRAMSaver {
    int cur = SFPVramSaverMode();
    int next = (cur == -1) ? 1 : ((cur == 1) ? 0 : -1);
    SFPSetVramSaverMode(next);
    [self refreshAddonUI];
    if (_hintLabel) {
        _hintLabel.text = (next == 1) ? @"VRAM Saver ON." : ((next == 0) ? @"VRAM Saver OFF." : @"VRAM Saver AUTO.");
    }
}

- (void)onToggleTurbo {
    int cur = SFPTurboMode();
    int next = (cur == -1) ? 1 : ((cur == 1) ? 0 : -1);
    SFPSetTurboMode(next);
    [self refreshAddonUI];
    if (_hintLabel) {
        _hintLabel.text = (next == 1) ? @"Turbo ON (RGB565 on relaunch)." :
                          ((next == 0) ? @"Turbo OFF (stock sharp visuals)." : @"Turbo AUTO (<=512MB devices).");
    }
}

- (void)onTogglePerfLogger {
    BOOL next = !SFPIsPerfLoggerEnabled();
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    [ud setBool:next forKey:kSFPPrefPerfLogger];
    [ud synchronize];
    sSFPProfEnabled = next;
    OSMemoryBarrier();
    [self refreshAddonUI];
    if (_hintLabel) {
        _hintLabel.text = next ? @"Auto perf logs enabled (every 45s & lag spikes)." : @"Auto perf logs paused (manual Send still works).";
    }
}

- (void)onToggleUIFastPath {
    BOOL next = !SFPIsUIFastPathEnabled();
    SFPSetUIFastPathEnabled(next);
    [self refreshAddonUI];
    if (_hintLabel) {
        _hintLabel.text = next ? @"UI event fast-paths ON (live, no relaunch)." :
                                 @"UI fast-paths OFF: stock widget dispatch (live).";
    }
}

- (void)onSendPerfLogNow {
    [self uploadPerfLogWithTrigger:@"manual" manual:YES];
    if (_hintLabel) _hintLabel.text = @"Analyzing frame/GL/CPU/stall data & uploading...";
}

- (void)onCycleRenderScale {
    int cur = SFPRenderScaleMode();
    int next = (cur == -1) ? 2 : ((cur == 2) ? 1 : ((cur == 1) ? 0 : -1));
    SFPSetRenderScaleMode(next);
    [self refreshAddonUI];
    if (_hintLabel) {
        _hintLabel.text = (next == 2) ? @"Scale 1.0x saved (relaunch applies)." :
                          ((next == 1) ? @"Scale 1.5x saved (relaunch applies)." :
                          ((next == 0) ? @"Scale Native Retina saved (relaunch applies)." : @"Scale AUTO (Native 2.0x on 1GB+)."));
    }
}

- (void)enterPhotoModeFromController:(UIViewController *)panelVC {
    (void)panelVC;
    SFPAddonHost *h = _host ?: SFPHost();
    if (h) {
        [h setHUDPillHidden:YES];
    }
    _photoModeRestoreGraph = (_perfGraphView && !_perfGraphView.hidden);
    if (_perfGraphView) {
        _perfGraphView.hidden = YES;
    }
    dispatch_async(dispatch_get_main_queue(), ^{
        UIWindow *win = h ? [h mainWindow] : nil;
        if (win) {
            if (!_photoHotspot) {
                _photoHotspot = [[UIButton buttonWithType:UIButtonTypeCustom] retain];
                _photoHotspot.backgroundColor = [UIColor clearColor];
                [_photoHotspot addTarget:self action:@selector(exitPhotoMode) forControlEvents:UIControlEventTouchUpInside];
            }
            _photoHotspot.frame = CGRectMake(MAX(0.0f, win.bounds.size.width - 54.0f), 0.0f, 54.0f, 54.0f);
            _photoHotspot.autoresizingMask = UIViewAutoresizingFlexibleLeftMargin | UIViewAutoresizingFlexibleBottomMargin;
            if ([_photoHotspot superview] != win) {
                [win addSubview:_photoHotspot];
            }
            [win bringSubviewToFront:_photoHotspot];
        }
        if (h) {
            [h showToastOrAlertTitle:@"Photo Mode Active"
                             message:@"SFP HUD hidden for clean screenshots.\nTap the top-right corner anytime to restore it."];
        }
    });
}

- (void)exitPhotoMode {
    dispatch_async(dispatch_get_main_queue(), ^{
        if (_photoHotspot) {
            [_photoHotspot removeFromSuperview];
        }
        SFPAddonHost *h = _host ?: SFPHost();
        if (h) {
            [h setHUDPillHidden:NO];
        }
        if (_photoModeRestoreGraph && _perfGraphView) {
            _perfGraphView.hidden = NO;
        }
        _photoModeRestoreGraph = NO;
    });
}

- (void)onOpenSandbox {
    if (!_panelController) return;
    SFPSandboxViewController *sb = [[SFPSandboxViewController alloc] init];
    sb.modalPresentationStyle = UIModalPresentationOverFullScreen;
    sb.modalTransitionStyle = UIModalTransitionStyleCrossDissolve;
    [_panelController presentViewController:sb animated:YES completion:nil];
    [sb release];
}

- (void)onOpenDevLab {
    if (![SFPHost() isDevUser]) {
        [SFPHost() showToastOrAlertTitle:@"Dev Role Required"
                                 message:@"Dev Lab (I/O Inspector & Engine Bridge) is restricted to Dev and Admin accounts."];
        return;
    }
    if (!_panelController) return;
    SFPDevLabViewController *lab = [[SFPDevLabViewController alloc] init];
    lab.modalPresentationStyle = UIModalPresentationOverFullScreen;
    lab.modalTransitionStyle = UIModalTransitionStyleCrossDissolve;
    [_panelController presentViewController:lab animated:YES completion:nil];
    [lab release];
}
@end

// ============================================================================
// Addons Entry Point (Independent Constructor + Boot-Crash Safe Guard)
// ============================================================================
__attribute__((constructor))
static void SFPPrivateAddonsInitialize(void) {
    NSAutoreleasePool *pool = [[NSAutoreleasePool alloc] init];
    if (getenv("SFP_PRIVATE_ADDONS_LOADED") != NULL) {
        NSLog(@"[SFPPrivateAddons] Already loaded; skipping duplicate initialization.");
        [pool drain];
        return;
    }
    setenv("SFP_PRIVATE_ADDONS_LOADED", "1", 1);
    sSFPLaunchTime = CFAbsoluteTimeGetCurrent();
    sSFPProfMonoBase = CACurrentMediaTime();
    SFPInitAddonHardwareCaps();

    // Boot-crash safe-mode guard: if two launches in a row crashed within 12s, disable hooks safely
    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    NSInteger strikes = [ud integerForKey:kSFPPrefBootStrikes];
    if (strikes >= 2) {
        sSFPAddonsSafeMode = YES;
        NSLog(@"[SFPPrivateAddons] Boot safe-mode active (strikes=%ld); engine/GL hooks skipped.", (long)strikes);
        SFPAddonsManager *mgr = [SFPAddonsManager shared];
        [mgr attachToHostIfReady:nil];
        [pool drain];
        return;
    }
    [ud setInteger:(strikes + 1) forKey:kSFPPrefBootStrikes];
    [ud synchronize];
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(12.0 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        NSUserDefaults *d = [NSUserDefaults standardUserDefaults];
        if ([d integerForKey:kSFPPrefBootStrikes] != 0) {
            [d setInteger:0 forKey:kSFPPrefBootStrikes];
            [d synchronize];
        }
    });

    NSString *bid = [[NSBundle mainBundle] bundleIdentifier];
    sSFP60FPSEnabled = SFPIs60FPSEnabled();
    sSFPPerfGraphActive = SFPIsPerfGraphEnabled();
    sSFPCachedVramMode = (int32_t)SFPVramSaverMode();
    sSFPCachedTurboMode = (int32_t)SFPTurboMode();
    sSFPEAGLLayerClass = objc_getClass("CAEAGLLayer");
    OSMemoryBarrier();

    int scalePref = SFPRenderScaleMode();
    BOOL turboEff = SFPComputeEffectiveTurboMode();
    // Bug Fix 2: Opt-in GL scale swizzles ONLY when user requested downscaling (1.0x / 1.5x) or Turbo is ON.
    // On native Retina 1GB+ devices (iPad 4), stock CAEAGLLayer / UIView scale paths stay 100% untouched.
    if (scalePref == 1 || scalePref == 2 || turboEff) {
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

    // 1. 30/60 FPS EAGLContext + CADisplayLink hooks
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

    // 2. CFNetwork Live I/O Inspector & DLC Progress HUD
    SFPMSHookFunctionFn hookFn = SFPResolveMSHookFunction();
    if (hookFn) {
        void *createSym = dlsym(RTLD_DEFAULT, "CFReadStreamCreateForHTTPRequest");
        if (createSym) {
            hookFn(createSym, (void *)sfp_CFReadStreamCreateForHTTPRequest, (void **)&sOrigCFReadStreamCreateForHTTPRequest);
        }
        void *statusSym = dlsym(RTLD_DEFAULT, "CFHTTPMessageGetResponseStatusCode");
        if (statusSym) {
            hookFn(statusSym, (void *)sfp_CFHTTPMessageGetResponseStatusCode, (void **)&sOrigCFHTTPMessageGetResponseStatusCode);
        }
        void *glDrawElems = dlsym(RTLD_DEFAULT, "glDrawElements");
        if (glDrawElems) {
            hookFn(glDrawElems, (void *)sfp_glDrawElements, (void **)&sOrigGLDrawElements);
        }
        void *glDrawArr = dlsym(RTLD_DEFAULT, "glDrawArrays");
        if (glDrawArr) {
            hookFn(glDrawArr, (void *)sfp_glDrawArrays, (void **)&sOrigGLDrawArrays);
        }
        void *glTex2D = dlsym(RTLD_DEFAULT, "glTexImage2D");
        if (glTex2D) {
            hookFn(glTex2D, (void *)sfp_glTexImage2D, (void **)&sOrigGLTexImage2D);
        }
        void *glCompTex2D = dlsym(RTLD_DEFAULT, "glCompressedTexImage2D");
        if (glCompTex2D) {
            hookFn(glCompTex2D, (void *)sfp_glCompressedTexImage2D, (void **)&sOrigGLCompressedTexImage2D);
        }
    }

    // 3. Home Store ThumbnailCache, Engine Perf Optimizers, WeatherSystem & Universal Engine Bridge
    SFPInstallHomeStoreEngineOptimizations(bid);
    SFPInstallEnginePerfOptimizations(bid);
    SFPInstallEngineRegistryHooks(bid);

    // 4. Attach to Core's SFPAddonHost (immediately if already loaded, or via kSFPPrivateCoreDidInitNotification)
    [[SFPAddonsManager shared] attachToHostIfReady:nil];
    NSLog(@"[SFPPrivateAddons] v%s (iOS 8.0+) initialized (60FPS=%d turbo=%d scalePref=%d).",
          SFP_TWEAK_VERSION, (int)sSFP60FPSEnabled, (int)turboEff, scalePref);
    [pool drain];
}
