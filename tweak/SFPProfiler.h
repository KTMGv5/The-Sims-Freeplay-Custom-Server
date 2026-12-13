/*
 * SFPProfiler.h — opt-in performance profiler for SFPPrivateCore (iOS 8.0+ / armv7 / MRC).
 *
 * Included once by SFPPrivateCore.m (static functions, one translation unit).
 * Nothing runs until SFPProfilerSetEnabled(YES), which Core only calls when the player
 * has agreed to send diagnostics. Collects, per upload window:
 *   - frame timing from EAGLContext -presentRenderbuffer: (fps, percentiles, hitches)
 *   - GL draw calls and texture uploads per frame (needs Cydia Substrate)
 *   - stalls: render thread or UI thread stuck >= 350 ms, with the code address
 *   - a ~100 Hz sample of where the render thread is executing (unslid game addresses)
 *   - memory and per-thread CPU
 * Hooks can't be removed once installed; when disabled they only check a flag.
 */
#ifndef SFP_PROFILER_H
#define SFP_PROFILER_H

#import <Foundation/Foundation.h>
#import <QuartzCore/QuartzCore.h>
#import <objc/runtime.h>
#import <dlfcn.h>
#import <libkern/OSAtomic.h>
#import <mach/mach.h>
#import <mach-o/dyld.h>
#import <mach-o/loader.h>
#import <pthread.h>
#import <stdlib.h>
#import <string.h>

typedef void (*SFPProfHookFn)(void *symbol, void *replace, void **result);

#define SFP_PROF_RING_LEN   512   /* power of two */
#define SFP_PROF_HITCH_MAX  20
#define SFP_PROF_STALL_MAX  16
#define SFP_PROF_PC_SLOTS   1024  /* power of two */
#define SFP_PROF_TOP_PCS    64
#define SFP_PROF_SAMPLE_US  10000 /* 100 Hz */
#define SFP_PROF_STALL_MS   350

typedef struct {
    float offsetSec, dtMs, workMs, presentMs;
    uint32_t draws, texOps, texKB, maxTexDim;
} SFPProfHitch;

typedef struct {
    float offsetSec, durationMs;
    char thread[12];
    uint32_t pc, lr;      /* unslid when inside the game binary */
    BOOL pcInGame, lrInGame;
} SFPProfStall;

typedef struct {
    uint32_t pc;          /* unslid if inGame, else raw */
    uint32_t count;
    BOOL inGame;
} SFPProfPCSlot;

/* volatile byte loops: this SDK's libSystem stub doesn't export memcpy/memset/strncmp for
   armv7, and clang turns plain loops or large struct copies into calls to them. */
static void SFPProfZero(void *ptr, size_t n) {
    volatile uint8_t *p = (volatile uint8_t *)ptr;
    for (size_t i = 0; i < n; i++) p[i] = 0;
}

static void SFPProfCopy(void *dst, const void *src, size_t n) {
    volatile uint8_t *d = (volatile uint8_t *)dst;
    const volatile uint8_t *sp = (const volatile uint8_t *)src;
    for (size_t i = 0; i < n; i++) d[i] = sp[i];
}

static volatile BOOL sSFPProfEnabled = NO;
static volatile BOOL sSFPProfAppActive = YES;
static volatile BOOL sSFPProfSpikeFlag = NO;
static BOOL sSFPProfInstalled = NO;
static BOOL sSFPProfGLHooked = NO;
static BOOL sSFPProfThreadStarted = NO;

static pthread_mutex_t sSFPProfLock = PTHREAD_MUTEX_INITIALIZER;   /* frame stats */
static pthread_mutex_t sSFPProfSampLock = PTHREAD_MUTEX_INITIALIZER; /* samples + stalls */

static uintptr_t sSFPProfSlide = 0, sSFPProfTextLo = 0, sSFPProfTextHi = 0;
static mach_port_t sSFPProfRenderThread = MACH_PORT_NULL;
static mach_port_t sSFPProfMainThread = MACH_PORT_NULL;
static volatile double sSFPProfRenderBeat = 0.0;

/* Frame stats (sSFPProfLock) */
static double sSFPProfWindowStart = 0.0, sSFPProfPrevFrameEnd = 0.0;
static float sSFPProfRing[SFP_PROF_RING_LEN];
static uint32_t sSFPProfRingIdx = 0, sSFPProfFrames = 0, sSFPProfHitches100 = 0;
static double sSFPProfSumDt = 0.0, sSFPProfSumWork = 0.0, sSFPProfSumPresent = 0.0;
static float sSFPProfMinMs = 0.0f, sSFPProfMaxMs = 0.0f;
static uint32_t sSFPProfBuckets[7];
static uint64_t sSFPProfTotDraws = 0, sSFPProfTotTexOps = 0, sSFPProfTotTexBytes = 0;
static uint32_t sSFPProfPeakDraws = 0, sSFPProfPeakTexOps = 0;
static SFPProfHitch sSFPProfHitchBuf[SFP_PROF_HITCH_MAX];
static uint32_t sSFPProfHitchIdx = 0, sSFPProfHitchStored = 0;

/* Per-frame GL counters (atomics, render thread) */
static volatile int32_t sSFPProfCurDraws = 0, sSFPProfCurTexOps = 0, sSFPProfCurTexBytes = 0, sSFPProfCurMaxTex = 0;

/* Samples and stalls (sSFPProfSampLock) */
static SFPProfPCSlot sSFPProfPCs[SFP_PROF_PC_SLOTS];
static uint32_t sSFPProfSampTotal = 0, sSFPProfSampInGame = 0, sSFPProfSampDropped = 0;
static SFPProfStall sSFPProfStalls[SFP_PROF_STALL_MAX];
static uint32_t sSFPProfStallCount = 0;
static volatile int32_t sSFPProfMemWarnings = 0;

static void SFPProfInitImageBounds(void) {
    if (sSFPProfTextHi != 0) return;
    const struct mach_header *mh = _dyld_get_image_header(0);
    if (!mh || mh->magic != MH_MAGIC) return;
    sSFPProfSlide = (uintptr_t)_dyld_get_image_vmaddr_slide(0);
    const uint8_t *p = (const uint8_t *)(mh + 1);
    for (uint32_t i = 0; i < mh->ncmds; i++) {
        const struct load_command *lc = (const struct load_command *)p;
        if (lc->cmd == LC_SEGMENT) {
            const struct segment_command *seg = (const struct segment_command *)lc;
            if (seg->segname[0] == '_' && seg->segname[1] == '_' && seg->segname[2] == 'T' &&
                seg->segname[3] == 'E' && seg->segname[4] == 'X' && seg->segname[5] == 'T' && seg->segname[6] == '\0') {
                sSFPProfTextLo = (uintptr_t)seg->vmaddr + sSFPProfSlide;
                sSFPProfTextHi = sSFPProfTextLo + (uintptr_t)seg->vmsize;
                return;
            }
        }
        p += lc->cmdsize;
    }
}

static inline BOOL SFPProfInGame(uintptr_t addr) {
    return addr >= sSFPProfTextLo && addr < sSFPProfTextHi;
}

static inline uint32_t SFPProfTake32(volatile int32_t *ptr) {
    for (;;) {
        int32_t cur = *ptr;
        if (cur == 0) return 0U;
        if (OSAtomicCompareAndSwap32Barrier(cur, 0, ptr)) return (cur > 0) ? (uint32_t)cur : 0U;
    }
}

static inline void SFPProfMax32(volatile int32_t *ptr, int32_t v) {
    for (;;) {
        int32_t cur = *ptr;
        if (cur >= v) return;
        if (OSAtomicCompareAndSwap32Barrier(cur, v, ptr)) return;
    }
}

// ---------------------------------------------------------------------------
// GL hooks (counters only)
// ---------------------------------------------------------------------------
typedef void (*SFPProfDrawElementsFn)(uint32_t, int32_t, uint32_t, const void *);
typedef void (*SFPProfDrawArraysFn)(uint32_t, int32_t, int32_t);
typedef void (*SFPProfTexImage2DFn)(uint32_t, int32_t, int32_t, int32_t, int32_t, int32_t, uint32_t, uint32_t, const void *);
typedef void (*SFPProfCompTexImage2DFn)(uint32_t, int32_t, uint32_t, int32_t, int32_t, int32_t, int32_t, const void *);
static SFPProfDrawElementsFn sSFPProfOrigDrawElements = NULL;
static SFPProfDrawArraysFn sSFPProfOrigDrawArrays = NULL;
static SFPProfTexImage2DFn sSFPProfOrigTexImage2D = NULL;
static SFPProfCompTexImage2DFn sSFPProfOrigCompTexImage2D = NULL;

static void sfp_prof_glDrawElements(uint32_t mode, int32_t count, uint32_t type, const void *indices) {
    if (sSFPProfEnabled) OSAtomicIncrement32(&sSFPProfCurDraws);
    if (sSFPProfOrigDrawElements) sSFPProfOrigDrawElements(mode, count, type, indices);
}

static void sfp_prof_glDrawArrays(uint32_t mode, int32_t first, int32_t count) {
    if (sSFPProfEnabled) OSAtomicIncrement32(&sSFPProfCurDraws);
    if (sSFPProfOrigDrawArrays) sSFPProfOrigDrawArrays(mode, first, count);
}

static void sfp_prof_glTexImage2D(uint32_t target, int32_t level, int32_t ifmt, int32_t w, int32_t h,
                                  int32_t border, uint32_t fmt, uint32_t type, const void *pixels) {
    if (sSFPProfEnabled && w > 0 && h > 0) {
        OSAtomicIncrement32(&sSFPProfCurTexOps);
        int32_t est = (w * h <= 4194304) ? (w * h * 4) : 16777216;
        OSAtomicAdd32(est, &sSFPProfCurTexBytes);
        SFPProfMax32(&sSFPProfCurMaxTex, (w > h) ? w : h);
    }
    if (sSFPProfOrigTexImage2D) sSFPProfOrigTexImage2D(target, level, ifmt, w, h, border, fmt, type, pixels);
}

static void sfp_prof_glCompressedTexImage2D(uint32_t target, int32_t level, uint32_t ifmt, int32_t w, int32_t h,
                                            int32_t border, int32_t size, const void *data) {
    if (sSFPProfEnabled) {
        OSAtomicIncrement32(&sSFPProfCurTexOps);
        if (size > 0) OSAtomicAdd32(size, &sSFPProfCurTexBytes);
        SFPProfMax32(&sSFPProfCurMaxTex, (w > h) ? w : h);
    }
    if (sSFPProfOrigCompTexImage2D) sSFPProfOrigCompTexImage2D(target, level, ifmt, w, h, border, size, data);
}

static void SFPProfHookGL(SFPProfHookFn hookFn) {
    if (sSFPProfGLHooked || !hookFn) return;
    sSFPProfGLHooked = YES;
    void *s;
    if ((s = dlsym(RTLD_DEFAULT, "glDrawElements"))) hookFn(s, (void *)sfp_prof_glDrawElements, (void **)&sSFPProfOrigDrawElements);
    if ((s = dlsym(RTLD_DEFAULT, "glDrawArrays"))) hookFn(s, (void *)sfp_prof_glDrawArrays, (void **)&sSFPProfOrigDrawArrays);
    if ((s = dlsym(RTLD_DEFAULT, "glTexImage2D"))) hookFn(s, (void *)sfp_prof_glTexImage2D, (void **)&sSFPProfOrigTexImage2D);
    if ((s = dlsym(RTLD_DEFAULT, "glCompressedTexImage2D"))) hookFn(s, (void *)sfp_prof_glCompressedTexImage2D, (void **)&sSFPProfOrigCompTexImage2D);
}

// ---------------------------------------------------------------------------
// Frame timing (EAGLContext -presentRenderbuffer:)
// ---------------------------------------------------------------------------
typedef BOOL (*SFPProfPresentFn)(id, SEL, NSUInteger);
static SFPProfPresentFn sSFPProfOrigPresent = NULL;

static void SFPProfRecordFrame(double tBefore, double tAfter) {
    uint32_t draws = SFPProfTake32(&sSFPProfCurDraws);
    uint32_t texOps = SFPProfTake32(&sSFPProfCurTexOps);
    uint32_t texBytes = SFPProfTake32(&sSFPProfCurTexBytes);
    uint32_t maxTex = SFPProfTake32(&sSFPProfCurMaxTex);
    if (pthread_mutex_trylock(&sSFPProfLock) != 0) return;
    if (sSFPProfWindowStart <= 0.0) sSFPProfWindowStart = tAfter;
    double prevEnd = sSFPProfPrevFrameEnd;
    sSFPProfPrevFrameEnd = tAfter;
    double dtMs = (prevEnd > 0.0 && tAfter >= prevEnd) ? (tAfter - prevEnd) * 1000.0 : 0.0;
    if (dtMs < 1.0 || dtMs > 30000.0) {
        pthread_mutex_unlock(&sSFPProfLock);
        return;
    }
    double presentMs = (tAfter >= tBefore) ? (tAfter - tBefore) * 1000.0 : 0.0;
    if (presentMs > dtMs) presentMs = dtMs;
    double workMs = dtMs - presentMs;

    sSFPProfRing[sSFPProfRingIdx & (SFP_PROF_RING_LEN - 1)] = (float)dtMs;
    sSFPProfRingIdx++;
    sSFPProfFrames++;
    sSFPProfSumDt += dtMs;
    sSFPProfSumWork += workMs;
    sSFPProfSumPresent += presentMs;
    if (sSFPProfMinMs <= 0.0f || (float)dtMs < sSFPProfMinMs) sSFPProfMinMs = (float)dtMs;
    if ((float)dtMs > sSFPProfMaxMs) sSFPProfMaxMs = (float)dtMs;
    int b = (dtMs < 17.0) ? 0 : (dtMs < 34.0) ? 1 : (dtMs < 50.0) ? 2 : (dtMs < 100.0) ? 3 : (dtMs < 250.0) ? 4 : (dtMs < 500.0) ? 5 : 6;
    sSFPProfBuckets[b]++;
    sSFPProfTotDraws += draws;
    if (draws > sSFPProfPeakDraws) sSFPProfPeakDraws = draws;
    sSFPProfTotTexOps += texOps;
    if (texOps > sSFPProfPeakTexOps) sSFPProfPeakTexOps = texOps;
    sSFPProfTotTexBytes += texBytes;
    if (dtMs >= 100.0) {
        sSFPProfHitches100++;
        SFPProfHitch *h = &sSFPProfHitchBuf[sSFPProfHitchIdx % SFP_PROF_HITCH_MAX];
        h->offsetSec = (float)(tAfter - sSFPProfWindowStart);
        h->dtMs = (float)dtMs;
        h->workMs = (float)workMs;
        h->presentMs = (float)presentMs;
        h->draws = draws;
        h->texOps = texOps;
        h->texKB = texBytes >> 10;
        h->maxTexDim = maxTex;
        sSFPProfHitchIdx++;
        if (sSFPProfHitchStored < SFP_PROF_HITCH_MAX) sSFPProfHitchStored++;
        if (dtMs >= 1000.0) sSFPProfSpikeFlag = YES;
    }
    pthread_mutex_unlock(&sSFPProfLock);
}

static BOOL sfp_prof_presentRenderbuffer(id self, SEL _cmd, NSUInteger target) {
    if (!sSFPProfEnabled) {
        return sSFPProfOrigPresent ? sSFPProfOrigPresent(self, _cmd, target) : NO;
    }
    if (sSFPProfRenderThread == MACH_PORT_NULL) {
        sSFPProfRenderThread = mach_thread_self(); /* keep the send right for the app's lifetime */
    }
    double tBefore = CACurrentMediaTime();
    BOOL ok = sSFPProfOrigPresent ? sSFPProfOrigPresent(self, _cmd, target) : NO;
    double tAfter = CACurrentMediaTime();
    sSFPProfRenderBeat = tAfter;
    SFPProfRecordFrame(tBefore, tAfter);
    return ok;
}

// ---------------------------------------------------------------------------
// Sampler + stall watchdog thread
// ---------------------------------------------------------------------------
static BOOL SFPProfGetPCLR(mach_port_t th, uintptr_t *pc, uintptr_t *lr) {
    if (th == MACH_PORT_NULL) return NO;
    arm_thread_state_t st;
    SFPProfZero(&st, sizeof(st));
    mach_msg_type_number_t cnt = ARM_THREAD_STATE_COUNT;
    kern_return_t kr = KERN_FAILURE;
    if (thread_suspend(th) == KERN_SUCCESS) {
        /* Nothing that can allocate or lock between suspend and resume */
        kr = thread_get_state(th, ARM_THREAD_STATE, (thread_state_t)&st, &cnt);
        thread_resume(th);
    }
    if (kr != KERN_SUCCESS) return NO;
    *pc = (uintptr_t)st.__pc;
    *lr = (uintptr_t)st.__lr;
    return YES;
}

static void SFPProfAddSample(uintptr_t pc) {
    BOOL inGame = SFPProfInGame(pc);
    uint32_t key = (uint32_t)(inGame ? pc - sSFPProfSlide : pc);
    uint32_t h = (key * 2654435761U) & (SFP_PROF_PC_SLOTS - 1);
    pthread_mutex_lock(&sSFPProfSampLock);
    sSFPProfSampTotal++;
    if (inGame) sSFPProfSampInGame++;
    for (uint32_t probe = 0; probe < 32; probe++) {
        SFPProfPCSlot *s = &sSFPProfPCs[(h + probe) & (SFP_PROF_PC_SLOTS - 1)];
        if (s->count == 0) {
            s->pc = key;
            s->inGame = inGame;
            s->count = 1;
            pthread_mutex_unlock(&sSFPProfSampLock);
            return;
        }
        if (s->pc == key && s->inGame == inGame) {
            s->count++;
            pthread_mutex_unlock(&sSFPProfSampLock);
            return;
        }
    }
    sSFPProfSampDropped++;
    pthread_mutex_unlock(&sSFPProfSampLock);
}

static void SFPProfAddStall(const char *thread, double startT, double durMs, uintptr_t pc, uintptr_t lr) {
    pthread_mutex_lock(&sSFPProfSampLock);
    if (sSFPProfStallCount < SFP_PROF_STALL_MAX) {
        SFPProfStall *s = &sSFPProfStalls[sSFPProfStallCount++];
        double winStart = (sSFPProfWindowStart > 0.0) ? sSFPProfWindowStart : startT;
        s->offsetSec = (float)((startT > winStart) ? startT - winStart : 0.0);
        s->durationMs = (float)durMs;
        size_t ti = 0;
        while (thread[ti] != '\0' && ti + 1 < sizeof(s->thread)) { s->thread[ti] = thread[ti]; ti++; }
        s->thread[ti] = '\0';
        s->pcInGame = SFPProfInGame(pc);
        s->lrInGame = SFPProfInGame(lr);
        s->pc = (uint32_t)(s->pcInGame ? pc - sSFPProfSlide : pc);
        s->lr = (uint32_t)(s->lrInGame ? lr - sSFPProfSlide : lr);
    }
    pthread_mutex_unlock(&sSFPProfSampLock);
    if (durMs >= 1000.0) sSFPProfSpikeFlag = YES;
}

static volatile int32_t sSFPProfMainAck = 1;

static void *SFPProfThreadLoop(void *unused) {
    (void)unused;
    pthread_setname_np("sfp.profiler");
    double renderStallStart = 0.0, renderStallBeat = 0.0;
    uintptr_t renderStallPC = 0, renderStallLR = 0;
    double mainPingAt = 0.0, mainNextPing = 0.0, mainStallStart = 0.0;
    uintptr_t mainStallPC = 0, mainStallLR = 0;
    for (;;) {
        usleep(SFP_PROF_SAMPLE_US);
        if (!sSFPProfEnabled || !sSFPProfAppActive) {
            renderStallStart = 0.0;
            mainStallStart = 0.0;
            if (sSFPProfMainAck) mainPingAt = 0.0;
            usleep(200000);
            continue;
        }
        double now = CACurrentMediaTime();
        uintptr_t pc = 0, lr = 0;
        mach_port_t rt = sSFPProfRenderThread;
        if (rt != MACH_PORT_NULL && SFPProfGetPCLR(rt, &pc, &lr)) {
            SFPProfAddSample(pc);
            double beat = sSFPProfRenderBeat;
            if (beat > 0.0 && (now - beat) * 1000.0 >= SFP_PROF_STALL_MS) {
                if (renderStallStart <= 0.0 || renderStallBeat != beat) {
                    renderStallStart = beat;
                    renderStallBeat = beat;
                    renderStallPC = pc;
                    renderStallLR = lr;
                }
            } else if (renderStallStart > 0.0) {
                double dur = ((beat > 0.0 ? beat : now) - renderStallStart) * 1000.0;
                if (dur >= SFP_PROF_STALL_MS) {
                    SFPProfAddStall("render", renderStallStart, dur, renderStallPC, renderStallLR);
                }
                renderStallStart = 0.0;
            }
        }

        /* UI (main) thread: ping every 0.5 s; if the ping waits >= 350 ms, sample where it is stuck */
        if (sSFPProfMainThread != MACH_PORT_NULL) {
            if (mainPingAt <= 0.0) {
                if (now >= mainNextPing) {
                    sSFPProfMainAck = 0;
                    OSMemoryBarrier();
                    mainPingAt = now;
                    dispatch_async(dispatch_get_main_queue(), ^{
                        sSFPProfMainAck = 1;
                        OSMemoryBarrier();
                    });
                }
            } else if (sSFPProfMainAck) {
                if (mainStallStart > 0.0) {
                    SFPProfAddStall("main", mainStallStart, (now - mainStallStart) * 1000.0, mainStallPC, mainStallLR);
                    mainStallStart = 0.0;
                }
                mainPingAt = 0.0;
                mainNextPing = now + 0.5;
            } else if (mainStallStart <= 0.0 && (now - mainPingAt) * 1000.0 >= SFP_PROF_STALL_MS) {
                if (SFPProfGetPCLR(sSFPProfMainThread, &mainStallPC, &mainStallLR)) {
                    mainStallStart = mainPingAt;
                }
            }
        }
    }
    return NULL;
}

// ---------------------------------------------------------------------------
// Public API (called by Core on the main thread)
// ---------------------------------------------------------------------------
static void SFPProfilerSetEnabled(BOOL enabled, SFPProfHookFn hookFn) {
    if (enabled && !sSFPProfInstalled) {
        sSFPProfInstalled = YES;
        SFPProfInitImageBounds();
        if ([NSThread isMainThread]) sSFPProfMainThread = mach_thread_self();
        Class eagl = objc_getClass("EAGLContext");
        SEL sel = sel_registerName("presentRenderbuffer:");
        Method m = eagl ? class_getInstanceMethod(eagl, sel) : NULL;
        if (m) {
            IMP prev = method_getImplementation(m);
            if (class_addMethod(eagl, sel, (IMP)sfp_prof_presentRenderbuffer, method_getTypeEncoding(m))) {
                sSFPProfOrigPresent = (SFPProfPresentFn)prev;
            } else {
                sSFPProfOrigPresent = (SFPProfPresentFn)method_setImplementation(m, (IMP)sfp_prof_presentRenderbuffer);
            }
        }
    }
    if (enabled) {
        SFPProfHookGL(hookFn);
        if (!sSFPProfThreadStarted) {
            pthread_t th;
            pthread_attr_t attr;
            pthread_attr_init(&attr);
            pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
            sSFPProfThreadStarted = (pthread_create(&th, &attr, SFPProfThreadLoop, NULL) == 0);
            pthread_attr_destroy(&attr);
        }
    }
    sSFPProfEnabled = enabled;
    OSMemoryBarrier();
}

static void SFPProfilerSetAppActive(BOOL active) {
    sSFPProfAppActive = active;
    if (!active) {
        pthread_mutex_lock(&sSFPProfLock);
        sSFPProfPrevFrameEnd = 0.0; /* the background gap is not a frame */
        pthread_mutex_unlock(&sSFPProfLock);
    }
}

static BOOL SFPProfilerTakeSpikeFlag(void) {
    BOOL f = sSFPProfSpikeFlag;
    sSFPProfSpikeFlag = NO;
    return f;
}

static int SFPProfCmpFloat(const void *a, const void *b) {
    float x = *(const float *)a, y = *(const float *)b;
    return (x < y) ? -1 : (x > y) ? 1 : 0;
}

static int SFPProfCmpSlotDesc(const void *a, const void *b) {
    uint32_t x = ((const SFPProfPCSlot *)a)->count, y = ((const SFPProfPCSlot *)b)->count;
    return (x > y) ? -1 : (x < y) ? 1 : 0;
}

static NSNumber *SFPProfR1(double v) { return [NSNumber numberWithDouble:round(v * 10.0) / 10.0]; }

static NSString *SFPProfModuleName(uintptr_t addr) {
    Dl_info dl;
    if (addr && dladdr((const void *)addr, &dl) && dl.dli_fname) {
        const char *slash = strrchr(dl.dli_fname, '/');
        return [NSString stringWithUTF8String:(slash ? slash + 1 : dl.dli_fname)];
    }
    return @"?";
}

static NSDictionary *SFPProfSystemSnapshot(void) {
    struct task_basic_info tbi;
    mach_msg_type_number_t tCount = TASK_BASIC_INFO_COUNT;
    uint32_t ramMB = 0;
    if (task_info(mach_task_self(), TASK_BASIC_INFO, (task_info_t)&tbi, &tCount) == KERN_SUCCESS) {
        ramMB = ((uint32_t)tbi.resident_size) >> 20;
    }
    static uint32_t sPeak = 0;
    if (ramMB > sPeak) sPeak = ramMB;
    vm_statistics_data_t vm;
    mach_msg_type_number_t vmCnt = HOST_VM_INFO_COUNT;
    uint32_t freeMB = 0;
    if (host_statistics(mach_host_self(), HOST_VM_INFO, (host_info_t)&vm, &vmCnt) == KERN_SUCCESS) {
        freeMB = (uint32_t)(((uint64_t)vm.free_count * (uint64_t)vm_page_size) >> 20);
    }

    float total = 0.0f, mainPct = 0.0f, renderPct = 0.0f;
    NSMutableArray *threads = [NSMutableArray array];
    thread_act_array_t list = NULL;
    mach_msg_type_number_t n = 0;
    if (task_threads(mach_task_self(), &list, &n) == KERN_SUCCESS && list) {
        NSMutableArray *rows = [NSMutableArray array];
        for (mach_msg_type_number_t i = 0; i < n; i++) {
            thread_basic_info_data_t tb;
            mach_msg_type_number_t c = THREAD_BASIC_INFO_COUNT;
            if (thread_info(list[i], THREAD_BASIC_INFO, (thread_info_t)&tb, &c) == KERN_SUCCESS && !(tb.flags & TH_FLAGS_IDLE)) {
                float pct = ((float)tb.cpu_usage / (float)TH_USAGE_SCALE) * 100.0f;
                total += pct;
                BOOL isMain = (list[i] == sSFPProfMainThread);
                BOOL isRender = (list[i] == sSFPProfRenderThread);
                if (isMain) mainPct = pct;
                if (isRender) renderPct = pct;
                char name[48] = "";
                pthread_t pt = pthread_from_mach_thread_np(list[i]);
                if (pt) pthread_getname_np(pt, name, sizeof(name));
                NSString *nm = name[0] ? [NSString stringWithUTF8String:name]
                             : (isMain ? @"main" : (isRender ? @"render" : [NSString stringWithFormat:@"thread_%u", (unsigned)i]));
                [rows addObject:[NSDictionary dictionaryWithObjectsAndKeys:
                                 nm, @"name",
                                 [NSNumber numberWithBool:isMain], @"is_main",
                                 [NSNumber numberWithBool:isRender], @"is_render",
                                 SFPProfR1(pct), @"cpu_pct", nil]];
            }
            mach_port_deallocate(mach_task_self(), list[i]);
        }
        vm_deallocate(mach_task_self(), (vm_address_t)list, n * sizeof(thread_act_t));
        [rows sortUsingDescriptors:[NSArray arrayWithObject:[NSSortDescriptor sortDescriptorWithKey:@"cpu_pct" ascending:NO]]];
        for (NSUInteger j = 0; j < rows.count && j < 8; j++) [threads addObject:[rows objectAtIndex:j]];
    }
    NSDictionary *mem = [NSDictionary dictionaryWithObjectsAndKeys:
                         [NSNumber numberWithUnsignedInt:ramMB], @"ram_mb",
                         [NSNumber numberWithUnsignedInt:sPeak], @"peak_ram_mb",
                         [NSNumber numberWithUnsignedInt:freeMB], @"host_free_mb",
                         [NSNumber numberWithInt:(int)sSFPProfMemWarnings], @"memory_warnings", nil];
    NSDictionary *cpu = [NSDictionary dictionaryWithObjectsAndKeys:
                         SFPProfR1(total), @"total_cpu_pct",
                         SFPProfR1(mainPct), @"main_thread_cpu_pct",
                         SFPProfR1(renderPct), @"render_thread_cpu_pct",
                         [NSNumber numberWithUnsignedInt:(unsigned)n], @"thread_count",
                         threads, @"threads", nil];
    return [NSDictionary dictionaryWithObjectsAndKeys:mem, @"memory", cpu, @"cpu", nil];
}

/* Collects and resets the current window. Returns nil when there is too little to send. */
static NSDictionary *SFPProfilerTakeWindow(BOOL force) {
    double now = CACurrentMediaTime();
    static float ring[SFP_PROF_RING_LEN];
    static SFPProfPCSlot slots[SFP_PROF_PC_SLOTS];
    SFPProfHitch hitches[SFP_PROF_HITCH_MAX];
    SFPProfStall stalls[SFP_PROF_STALL_MAX];

    pthread_mutex_lock(&sSFPProfLock);
    double winSec = (sSFPProfWindowStart > 0.0 && now > sSFPProfWindowStart) ? now - sSFPProfWindowStart : 0.0;
    uint32_t frames = sSFPProfFrames, h100 = sSFPProfHitches100;
    double sumDt = sSFPProfSumDt, sumWork = sSFPProfSumWork, sumPres = sSFPProfSumPresent;
    float minMs = sSFPProfMinMs, maxMs = sSFPProfMaxMs;
    uint32_t bkt[7];
    SFPProfCopy(bkt, sSFPProfBuckets, sizeof(bkt));
    uint32_t ringLen = (sSFPProfRingIdx < SFP_PROF_RING_LEN) ? sSFPProfRingIdx : SFP_PROF_RING_LEN;
    for (uint32_t i = 0; i < ringLen; i++) {
        ring[i] = sSFPProfRing[(sSFPProfRingIdx - ringLen + i) & (SFP_PROF_RING_LEN - 1)];
    }
    uint64_t totDraws = sSFPProfTotDraws, totTex = sSFPProfTotTexOps, totTexBytes = sSFPProfTotTexBytes;
    uint32_t pkDraws = sSFPProfPeakDraws, pkTex = sSFPProfPeakTexOps;
    uint32_t hitchN = sSFPProfHitchStored;
    for (uint32_t i = 0; i < hitchN; i++) {
        SFPProfCopy(&hitches[i], &sSFPProfHitchBuf[(sSFPProfHitchIdx - hitchN + i) % SFP_PROF_HITCH_MAX], sizeof(SFPProfHitch));
    }
    sSFPProfWindowStart = now;
    sSFPProfRingIdx = sSFPProfFrames = sSFPProfHitches100 = 0;
    sSFPProfSumDt = sSFPProfSumWork = sSFPProfSumPresent = 0.0;
    sSFPProfMinMs = sSFPProfMaxMs = 0.0f;
    SFPProfZero(sSFPProfBuckets, sizeof(sSFPProfBuckets));
    sSFPProfTotDraws = sSFPProfTotTexOps = sSFPProfTotTexBytes = 0;
    sSFPProfPeakDraws = sSFPProfPeakTexOps = 0;
    sSFPProfHitchIdx = sSFPProfHitchStored = 0;
    pthread_mutex_unlock(&sSFPProfLock);

    pthread_mutex_lock(&sSFPProfSampLock);
    uint32_t sampTotal = sSFPProfSampTotal, sampGame = sSFPProfSampInGame, sampDropped = sSFPProfSampDropped;
    SFPProfCopy(slots, sSFPProfPCs, sizeof(slots));
    SFPProfZero(sSFPProfPCs, sizeof(sSFPProfPCs));
    sSFPProfSampTotal = sSFPProfSampInGame = sSFPProfSampDropped = 0;
    uint32_t stallN = sSFPProfStallCount;
    SFPProfCopy(stalls, sSFPProfStalls, sizeof(SFPProfStall) * stallN);
    sSFPProfStallCount = 0;
    pthread_mutex_unlock(&sSFPProfSampLock);

    if (!force && frames < 15 && stallN == 0) return nil;

    float p50 = 0.0f, p95 = 0.0f, p99 = 0.0f;
    if (ringLen > 0) {
        qsort(ring, ringLen, sizeof(float), SFPProfCmpFloat);
        p50 = ring[(ringLen - 1) * 50 / 100];
        p95 = ring[(ringLen - 1) * 95 / 100];
        p99 = ring[(ringLen - 1) * 99 / 100];
    }
    double avgDt = frames ? sumDt / frames : 0.0;
    NSDictionary *buckets = [NSDictionary dictionaryWithObjectsAndKeys:
                             [NSNumber numberWithUnsignedInt:bkt[0]], @"<17",
                             [NSNumber numberWithUnsignedInt:bkt[1]], @"17-34",
                             [NSNumber numberWithUnsignedInt:bkt[2]], @"34-50",
                             [NSNumber numberWithUnsignedInt:bkt[3]], @"50-100",
                             [NSNumber numberWithUnsignedInt:bkt[4]], @"100-250",
                             [NSNumber numberWithUnsignedInt:bkt[5]], @"250-500",
                             [NSNumber numberWithUnsignedInt:bkt[6]], @">500", nil];
    NSDictionary *framesDict = [NSDictionary dictionaryWithObjectsAndKeys:
                                [NSNumber numberWithUnsignedInt:frames], @"count",
                                SFPProfR1(avgDt > 0.1 ? 1000.0 / avgDt : 0.0), @"avg_fps",
                                SFPProfR1(minMs), @"min_ms",
                                SFPProfR1(p50), @"p50_ms",
                                SFPProfR1(p95), @"p95_ms",
                                SFPProfR1(p99), @"p99_ms",
                                SFPProfR1(maxMs), @"max_ms",
                                SFPProfR1(frames ? sumWork / frames : 0.0), @"avg_work_ms",
                                SFPProfR1(frames ? sumPres / frames : 0.0), @"avg_present_ms",
                                [NSNumber numberWithInt:0], @"avg_sleep_ms",
                                [NSNumber numberWithUnsignedInt:h100], @"hitches_100ms",
                                buckets, @"buckets", nil];
    NSDictionary *glDict = [NSDictionary dictionaryWithObjectsAndKeys:
                            [NSNumber numberWithBool:sSFPProfGLHooked && sSFPProfOrigDrawElements != NULL], @"counters_active",
                            SFPProfR1(frames ? (double)totDraws / frames : 0.0), @"avg_draw_calls",
                            [NSNumber numberWithUnsignedInt:pkDraws], @"peak_draw_calls_per_frame",
                            [NSNumber numberWithUnsignedLongLong:totDraws], @"total_draw_calls",
                            [NSNumber numberWithUnsignedLongLong:totTex], @"total_tex_uploads",
                            [NSNumber numberWithUnsignedInt:pkTex], @"peak_tex_uploads_per_frame",
                            [NSNumber numberWithUnsignedLongLong:totTexBytes >> 10], @"total_tex_upload_kb",
                            SFPProfR1(winSec > 0.1 ? ((double)(totTexBytes >> 10)) / winSec : 0.0), @"tex_upload_kb_per_sec", nil];

    NSMutableArray *hitchArr = [NSMutableArray array];
    for (uint32_t i = 0; i < hitchN; i++) {
        SFPProfHitch *hp = &hitches[i];
        [hitchArr addObject:[NSDictionary dictionaryWithObjectsAndKeys:
                             SFPProfR1(hp->offsetSec), @"offset_sec",
                             SFPProfR1(hp->dtMs), @"dt_ms",
                             SFPProfR1(hp->workMs), @"work_ms",
                             SFPProfR1(hp->presentMs), @"present_ms",
                             [NSNumber numberWithUnsignedInt:hp->draws], @"draws",
                             [NSNumber numberWithUnsignedInt:hp->texOps], @"tex_ops",
                             [NSNumber numberWithUnsignedInt:hp->texKB], @"tex_kb",
                             [NSNumber numberWithUnsignedInt:hp->maxTexDim], @"max_tex_dim", nil]];
    }
    NSMutableArray *stallArr = [NSMutableArray array];
    for (uint32_t i = 0; i < stallN; i++) {
        SFPProfStall *sp = &stalls[i];
        [stallArr addObject:[NSDictionary dictionaryWithObjectsAndKeys:
                             [NSString stringWithUTF8String:sp->thread], @"thread",
                             SFPProfR1(sp->offsetSec), @"offset_sec",
                             [NSNumber numberWithDouble:round(sp->durationMs)], @"duration_ms",
                             (sp->pcInGame ? @"SIMS3_UNIVERSAL" : SFPProfModuleName(sp->pc)), @"module",
                             (sp->lrInGame ? @"SIMS3_UNIVERSAL" : SFPProfModuleName(sp->lr)), @"lr_module",
                             [NSString stringWithFormat:@"0x%08x", sp->pc], @"unslid_pc",
                             [NSString stringWithFormat:@"0x%08x", sp->lr], @"unslid_lr", nil]];
    }

    /* Top sampled addresses; outside the game binary they are grouped by library */
    qsort(slots, SFP_PROF_PC_SLOTS, sizeof(SFPProfPCSlot), SFPProfCmpSlotDesc);
    NSMutableArray *top = [NSMutableArray array];
    NSMutableDictionary *modules = [NSMutableDictionary dictionary];
    for (uint32_t i = 0; i < SFP_PROF_PC_SLOTS && slots[i].count > 0; i++) {
        if (slots[i].inGame) {
            if (top.count < SFP_PROF_TOP_PCS) {
                [top addObject:[NSDictionary dictionaryWithObjectsAndKeys:
                                [NSString stringWithFormat:@"0x%08x", slots[i].pc], @"pc",
                                [NSNumber numberWithUnsignedInt:slots[i].count], @"n", nil]];
            }
        } else {
            NSString *mod = SFPProfModuleName(slots[i].pc);
            NSNumber *prev = [modules objectForKey:mod];
            [modules setObject:[NSNumber numberWithUnsignedInt:(prev ? [prev unsignedIntValue] : 0U) + slots[i].count] forKey:mod];
        }
    }
    NSDictionary *samples = [NSDictionary dictionaryWithObjectsAndKeys:
                             @"render", @"thread",
                             [NSNumber numberWithInt:(int)(1000000 / SFP_PROF_SAMPLE_US)], @"hz",
                             [NSNumber numberWithUnsignedInt:sampTotal], @"total",
                             [NSNumber numberWithUnsignedInt:sampGame], @"in_game",
                             [NSNumber numberWithUnsignedInt:sampDropped], @"dropped",
                             top, @"top_game_pcs",
                             modules, @"other_modules", nil];

    NSDictionary *sys = SFPProfSystemSnapshot();
    NSMutableDictionary *out = [NSMutableDictionary dictionary];
    [out setObject:SFPProfR1(winSec) forKey:@"window_sec"];
    [out setObject:framesDict forKey:@"frames"];
    [out setObject:glDict forKey:@"gl"];
    [out setObject:([sys objectForKey:@"memory"] ?: [NSDictionary dictionary]) forKey:@"memory"];
    [out setObject:([sys objectForKey:@"cpu"] ?: [NSDictionary dictionary]) forKey:@"cpu"];
    [out setObject:hitchArr forKey:@"hitches"];
    [out setObject:stallArr forKey:@"stalls"];
    [out setObject:samples forKey:@"samples"];
    return out;
}

#endif /* SFP_PROFILER_H */
