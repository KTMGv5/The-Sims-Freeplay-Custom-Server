/*
 * SFPPrivateAddons.m — Essential game fixes for SFPPrivateCore (iOS 8.0+ / armv7, MRC).
 *
 * Only what the private server needs; everything else lives in Core.
 *   1. Town map fix: record cap + site trim (train station crash at 0x007ea798 and
 *      the road-vehicle hang that a cap alone causes).
 *   2. Park fix: animation-rig entry copy guard (memmove from 0 at 0x00e5937c).
 *   3. Server world weather inside lots (WeatherSystem lot weather / time-of-day).
 *   4. Town map weather sky: swaps the town map skydome model for the server's
 *      weather (night / storm / snow variants shipped as DLC by
 *      tools/build_townmap_sky_pack.py).
 *   5. Boot-crash safe mode: two quick crashes in a row skip all game hooks.
 *
 * Every game address is verified against its original instructions before it is
 * hooked or patched, so a different game build is left untouched.
 */

#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#import <dlfcn.h>
#import <libkern/OSAtomic.h>
#import <libkern/OSCacheControl.h>
#import <mach/mach.h>
#import <mach-o/dyld.h>
#import <mach-o/loader.h>
#import <stdio.h>
#import <time.h>

#import "SFPAddonAPI.h"

#ifndef SFP_TWEAK_VERSION
#define SFP_TWEAK_VERSION "2.6.13" /* build.sh passes -DSFP_TWEAK_VERSION from VER */
#endif
#ifndef SFP_ADDONS_BUILD_VERSION
#define SFP_ADDONS_BUILD_VERSION SFP_TWEAK_VERSION
#endif

// Exported so SFPPrivateCore can stamp the exact Addons build into crash reports.
__attribute__((used, visibility("default"))) const char SFPAddonsBuildVersion[] = SFP_ADDONS_BUILD_VERSION;

static NSString *const kSFPPrefBootStrikes = @"sfp_addons_boot_strikes";
static BOOL sSFPAddonsSafeMode = NO;
static uintptr_t sSFPSlide = 0;

// ============================================================================
// Helpers
// ============================================================================
typedef void (*SFPMSHookFunctionFn)(void *symbol, void *replace, void **result);
typedef void (*SFPCrashAttachFn)(uint32_t slot, const char *label, const void *p, uint32_t len);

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
    if ([v isKindOfClass:[NSNumber class]] || [v isKindOfClass:[NSString class]]) return [v integerValue];
    return defVal;
}

static BOOL SFPJsonBool(NSDictionary *d, NSString *k) {
    if (![d isKindOfClass:[NSDictionary class]] || !k) return NO;
    id v = [d objectForKey:k];
    if ([v isKindOfClass:[NSNumber class]] || [v isKindOfClass:[NSString class]]) return [v boolValue];
    return NO;
}

static SFPAddonHost *SFPHost(void) {
    Class cls = NSClassFromString(@"SFPAddonHost");
    if (cls && [cls respondsToSelector:@selector(shared)]) {
        return (SFPAddonHost *)[cls performSelector:@selector(shared)];
    }
    return nil;
}

static void SFPAddonBreadcrumb(const char *tag, const char *detail) {
    SFPAddonHost *h = SFPHost();
    if (h) {
        [h recordBreadcrumbCategory:(tag ? [NSString stringWithUTF8String:tag] : @"addon")
                             detail:(detail ? [NSString stringWithUTF8String:detail] : @"")];
    }
}

static SFPMSHookFunctionFn SFPResolveMSHookFunction(void) {
    static SFPMSHookFunctionFn sCachedHookFn = NULL;
    static BOOL sAttempted = NO;
    if (sCachedHookFn) return sCachedHookFn;
    if (sAttempted) return NULL;
    sAttempted = YES;
    SFPMSHookFunctionFn fn = (SFPMSHookFunctionFn)dlsym(RTLD_DEFAULT, "MSHookFunction");
    if (!fn) {
        void *subHandle = dlopen("/Library/Frameworks/CydiaSubstrate.framework/CydiaSubstrate", RTLD_LAZY);
        if (!subHandle) subHandle = dlopen("/usr/lib/libsubstrate.dylib", RTLD_LAZY);
        if (subHandle) fn = (SFPMSHookFunctionFn)dlsym(subHandle, "MSHookFunction");
    }
    sCachedHookFn = fn;
    return fn;
}

static BOOL SFPVerifyWords4(uintptr_t addr, uint32_t w0, uint32_t w1, uint32_t w2, uint32_t w3) {
    const uint32_t *insns = (const uint32_t *)addr;
    return (insns[0] == w0 && insns[1] == w1 && insns[2] == w2 && insns[3] == w3);
}

// Writes `count` words at `addr` iff the current words equal `expect`.
// Returns 1 when patched, 2 when already patched, 0 when the code differs
// or the page could not be made writable.
static int SFPPatchCodeWords(uintptr_t addr, const uint32_t *expect, const uint32_t *patch, uint32_t count) {
    volatile uint32_t *code = (volatile uint32_t *)addr;
    BOOL isOrig = YES, isPatched = YES;
    for (uint32_t i = 0; i < count; i++) {
        if (code[i] != expect[i]) isOrig = NO;
        if (code[i] != patch[i]) isPatched = NO;
    }
    if (isPatched) return 2;
    if (!isOrig) return 0;

    vm_size_t page = vm_page_size;
    vm_address_t start = (vm_address_t)(addr & ~(uintptr_t)(page - 1));
    vm_size_t len = (vm_size_t)(((addr + count * 4U + page - 1) & ~(uintptr_t)(page - 1)) - start);
    if (vm_protect(mach_task_self(), start, len, FALSE,
                   VM_PROT_READ | VM_PROT_WRITE | VM_PROT_COPY) != KERN_SUCCESS) {
        return 0;
    }
    for (uint32_t i = 0; i < count; i++) code[i] = patch[i];
    vm_protect(mach_task_self(), start, len, FALSE, VM_PROT_READ | VM_PROT_EXECUTE);
    sys_icache_invalidate((void *)addr, count * 4U);
    return 1;
}

// ============================================================================
// 1. Town map fix (train station crash at 0x007ea798)
// ============================================================================
// 0x005b25c0(M, grid) builds one site per matching town map tile: 16-byte
// positions at M+0x00 and 0x60-byte records at M+0xa0 (both std::vector
// begin/end/cap), counted in [sp,#0x3c]. Its second loop stores a 4-bit
// direction code per site at M+0x10+i*4: room for only 35 codes, so site 35
// overwrites M+0x9c (the town map pointer) and the next lookup faults.
//
// a) The count patch at 0x005b2ef0 saturates the counter at 35, so the code
//    loop never leaves the array. The original 8 words load a mask pointer into
//    r4 only to copy it to r6 (r4 is dead after 0x5b2f14); loading straight into
//    r6 frees the slot for the compare. Flags are dead until the tst at
//    0x5b2f30 and nothing branches into 0x5b2ef4..0x5b2f0c.
// b) The cap alone is NOT enough: the road-vehicle steering at 0x002853dc picks
//    the nearest site from M+0x00 and loops rand(0,4) until it hits a set bit
//    0..3 of code[idx]. For idx >= 35 that "code" is a pointer with those bits
//    clear, so the loop never ends (watchdog kill). sfp_TownMapTrimSites
//    therefore drops sites 35+ from both vectors after every fill. Their
//    elements are plain floats/ints, so moving `end` back equals resize().
#define SFP_TM_FILL_ADDR       0x005b25c0UL
#define SFP_TM_CAP_ADDR        0x005b2ef0UL
#define SFP_TM_CODE_SLOTS      35U        // (0x9c - 0x10) / 4
#define SFP_TM_SITES_POS_OFF   0x00U
#define SFP_TM_SITES_POS_SIZE  0x10U
#define SFP_TM_SITES_REC_OFF   0xa0U
#define SFP_TM_SITES_REC_SIZE  0x60U
_Static_assert((0x9cU - 0x10U) / 4U == SFP_TM_CODE_SLOTS, "code array must end at the owner field");

static const uint32_t kSFPTMCapOrig[8] = {
    0xe30a433cU, // movw r4, #0xa33c
    0xe34040c5U, // movt r4, #0xc5
    0xe59d003cU, // ldr  r0, [sp, #0x3c]   ; site count
    0xe79f4004U, // ldr  r4, [pc, r4]
    0xe2800001U, // add  r0, r0, #1
    0xe58d003cU, // str  r0, [sp, #0x3c]
    0xe59d0014U, // ldr  r0, [sp, #0x14]
    0xe1a06004U, // mov  r6, r4
};
static const uint32_t kSFPTMCapPatch[8] = {
    0xe30a633cU, // movw r6, #0xa33c
    0xe34060c5U, // movt r6, #0xc5
    0xe59d003cU, // ldr  r0, [sp, #0x3c]
    0xe79f6006U, // ldr  r6, [pc, r6]      ; same pc, same literal offset
    0xe3500023U, // cmp  r0, #35
    0x32800001U, // addlo r0, r0, #1       ; saturate at SFP_TM_CODE_SLOTS
    0xe58d003cU, // str  r0, [sp, #0x3c]
    0xe59d0014U, // ldr  r0, [sp, #0x14]
};

typedef void (*SFPTownMapFloodFillFn)(void *m, void *grid);
static SFPTownMapFloodFillFn sOrigTownMapFloodFill = NULL;
static BOOL sSFPTownMapCapPatched = NO;

static void sfp_TownMapTrimSites(void *m) {
    volatile uint32_t *w = (volatile uint32_t *)m;
    uint32_t pb = w[SFP_TM_SITES_POS_OFF / 4], pe = w[SFP_TM_SITES_POS_OFF / 4 + 1];
    uint32_t rb = w[SFP_TM_SITES_REC_OFF / 4], re = w[SFP_TM_SITES_REC_OFF / 4 + 1];
    if (pe < pb || re < rb) return;
    uint32_t nPos = (pe - pb) / SFP_TM_SITES_POS_SIZE;
    uint32_t nRec = (re - rb) / SFP_TM_SITES_REC_SIZE;
    if (nPos <= SFP_TM_CODE_SLOTS && nRec <= SFP_TM_CODE_SLOTS) return;
    if (nPos > SFP_TM_CODE_SLOTS) w[SFP_TM_SITES_POS_OFF / 4 + 1] = pb + SFP_TM_CODE_SLOTS * SFP_TM_SITES_POS_SIZE;
    if (nRec > SFP_TM_CODE_SLOTS) w[SFP_TM_SITES_REC_OFF / 4 + 1] = rb + SFP_TM_CODE_SLOTS * SFP_TM_SITES_REC_SIZE;
    char msg[64];
    snprintf(msg, sizeof(msg), "trimmed sites pos=%u rec=%u -> %u", (unsigned)nPos, (unsigned)nRec,
             (unsigned)SFP_TM_CODE_SLOTS);
    SFPAddonBreadcrumb("tm_ff", msg);
}

static void sfp_TownMapFloodFill(void *m, void *grid) {
    sOrigTownMapFloodFill(m, grid);
    if (sSFPTownMapCapPatched && m) sfp_TownMapTrimSites(m);
}

// ============================================================================
// 2. Park fix: animation-rig entry copy guard (memmove from 0 at 0x00e5937c)
// ============================================================================
// 0x00e59070(instance, entry) copies one 0x30-byte rig entry holding two engine
// strings {begin, end, cap} at +0x0c and +0x1c. Seen on device: a string
// {0, S, S+1}, where S is the engine's shared empty-string buffer (pointer slot
// 0x0120c1fc), i.e. a valid empty string whose `begin` word had been zeroed.
// The copy then memmoves (S - 0) bytes from address 0. The guard restores
// that to {S, S, S+1} (which the destructor never frees), logs it and attaches the
// entry to the crash report. 2.6.12 report: {S, S-0xcf, S+1} (end's low byte hit),
// so every string the copy would choke on is now reset to the empty string.
#define SFP_RIG_COPY_ADDR   0x00e59070UL
#define SFP_EMPTY_STR_SLOT  0x0120c1fcUL
#define SFP_RIG_ENTRY_SIZE  0x30U

typedef void (*SFPRigEntryCopyFn)(void *inst, void *entry);
static SFPRigEntryCopyFn sOrigRigEntryCopy = NULL;
static SFPCrashAttachFn sSFPCrashAttachSnapshot = NULL;
static volatile int32_t sSFPRigRepairs = 0;

static void sfp_rig_check_string(uint32_t *entry, uint32_t off, uint32_t emptyBuf, BOOL *flagged) {
    volatile uint32_t *str = (volatile uint32_t *)((uint8_t *)entry + off);
    uint32_t b = str[0], e = str[1], c = str[2];
    BOOL emptyCap = (c == emptyBuf + 1U);   // capacity of the shared empty buffer: must be {S, S, S+1}
    BOOL sharedBad = emptyCap && (b != emptyBuf || e != emptyBuf);
    BOOL broken = (b == 0) != (e == 0) || (b != 0 && e < b) || (e - b) > 0x10000U || (c != 0 && c < e);
    if (!sharedBad && !broken) return;
    // Anything the copy would choke on becomes the shared empty string. The destructor never
    // frees that buffer, so at worst a corrupted heap string leaks instead of aborting the game.
    str[0] = emptyBuf;
    str[1] = emptyBuf;
    str[2] = emptyBuf + 1U;
    int32_t n = OSAtomicIncrement32Barrier(&sSFPRigRepairs);
    char msg[112];
    snprintf(msg, sizeof(msg), "repaired str entry=%p +0x%x b=%x e=%x c=%x (#%d)", (void *)entry, (unsigned)off,
             (unsigned)b, (unsigned)e, (unsigned)c, (int)n);
    SFPAddonBreadcrumb("rig_copy", msg);
    *flagged = YES;
}

// Every live entry starts with the vtable the entry destructor (0x00e57154) installs:
// *(0x01210640) + 8. 2.6.12 report: an entry with vtable 0x13478 (junk) and a zeroed name
// had its strings repaired on the way in, then crashed the park's teardown (0x00e62a00)
// calling vf2 through the junk vtable when the player left. A junk entry is turned into a
// valid empty one (vtable + both strings empty); its destructor then frees nothing.
#define SFP_RIG_ENTRY_VT_SLOT 0x01210640UL
#define SFP_RIG_DTOR_ADDR     0x00e62a00UL
#define SFP_VTABLES_BEGIN     0x0121a480UL   // __DATA,__const: every C++ vtable lives here
#define SFP_VTABLES_END       0x012560bcUL

static BOOL sfp_is_vtable(uint32_t v) {
    return v >= sSFPSlide + SFP_VTABLES_BEGIN && v < sSFPSlide + SFP_VTABLES_END && (v & 3U) == 0;
}

static uint32_t sfp_rig_empty_buf(void) {
    static uint32_t sEmptyBuf = 0;
    if (!sEmptyBuf) sEmptyBuf = *(const volatile uint32_t *)(sSFPSlide + SFP_EMPTY_STR_SLOT);
    return sEmptyBuf;
}

static uint32_t sfp_rig_entry_vt(void) {
    static uint32_t sVt = 0;
    if (!sVt) {
        uint32_t base = *(const volatile uint32_t *)(sSFPSlide + SFP_RIG_ENTRY_VT_SLOT);
        if (base) sVt = base + 8U;
    }
    return sVt;
}

static void sfp_rig_attach(const char *label, const uint32_t *snap) {
    if (!sSFPCrashAttachSnapshot) {
        sSFPCrashAttachSnapshot = (SFPCrashAttachFn)dlsym(RTLD_DEFAULT, "SFPCrashAttachSnapshot");
    }
    if (sSFPCrashAttachSnapshot) sSFPCrashAttachSnapshot(3, label, snap, SFP_RIG_ENTRY_SIZE);
}

// Returns YES when the entry's vtable was junk (the entry has been rebuilt as an empty one).
static BOOL sfp_rig_sanitize_entry(uint32_t *entry, const char *where, BOOL *flagged) {
    uint32_t emptyBuf = sfp_rig_empty_buf(), vt = sfp_rig_entry_vt();
    if (!entry || !emptyBuf || !vt) return NO;
    volatile uint32_t *w = (volatile uint32_t *)entry;
    if (!sfp_is_vtable(w[0])) {
        uint32_t snap[SFP_RIG_ENTRY_SIZE / 4];
        for (uint32_t i = 0; i < SFP_RIG_ENTRY_SIZE / 4; i++) snap[i] = w[i];
        w[0] = vt;
        w[3] = emptyBuf; w[4] = emptyBuf; w[5] = emptyBuf + 1U;
        w[7] = emptyBuf; w[8] = emptyBuf; w[9] = emptyBuf + 1U;
        int32_t n = OSAtomicIncrement32Barrier(&sSFPRigRepairs);
        char msg[112];
        snprintf(msg, sizeof(msg), "%s: rebuilt junk entry=%p vt=%x (#%d)", where, (void *)entry,
                 (unsigned)snap[0], (int)n);
        SFPAddonBreadcrumb("rig_copy", msg);
        sfp_rig_attach("rig entry (junk vtable)", snap);
        *flagged = YES;
        return YES;
    }
    // Fast path: both strings look sane (begin set, end >= begin)
    if (w[3] != 0 && w[4] >= w[3] && w[7] != 0 && w[8] >= w[7]) return NO;
    uint32_t snap[SFP_RIG_ENTRY_SIZE / 4];
    for (uint32_t i = 0; i < SFP_RIG_ENTRY_SIZE / 4; i++) snap[i] = w[i];
    BOOL strFlag = NO;
    sfp_rig_check_string(entry, 0x0cU, emptyBuf, &strFlag);
    sfp_rig_check_string(entry, 0x1cU, emptyBuf, &strFlag);
    if (strFlag) {
        sfp_rig_attach("rig entry (before repair)", snap);
        *flagged = YES;
    }
    return NO;
}

static void sfp_RigEntryCopy(void *inst, void *entry) {
    // The original dereferences `entry` unconditionally, so plain reads add no new risk.
    BOOL flagged = NO;
    if (sfp_rig_sanitize_entry((uint32_t *)entry, "copy", &flagged)) {
        return;   // junk source: copying it would only spread garbage; the rig keeps one entry fewer
    }
    sOrigRigEntryCopy(inst, entry);
}

typedef void *(*SFPRigDtorFn)(void *rig);
static SFPRigDtorFn sOrigRigDtor = NULL;

static void sfp_rig_sanitize_vector(uint8_t *rig, uint32_t off) {
    uint32_t b = *(const uint32_t *)(rig + off), e = *(const uint32_t *)(rig + off + 4);
    if (!b || e <= b || (e - b) % SFP_RIG_ENTRY_SIZE != 0 || (e - b) > SFP_RIG_ENTRY_SIZE * 4096U) return;
    BOOL flagged = NO;
    for (uint32_t p = b; p < e; p += SFP_RIG_ENTRY_SIZE) {
        uint32_t *entry = (uint32_t *)(uintptr_t)p;
        if (!sfp_is_vtable(entry[0])) sfp_rig_sanitize_entry(entry, "teardown", &flagged);
    }
}

static void *sfp_RigDtor(void *rig) {
    if (rig) {
        sfp_rig_sanitize_vector((uint8_t *)rig, 0x0c);
        sfp_rig_sanitize_vector((uint8_t *)rig, 0x1c);
    }
    return sOrigRigDtor(rig);
}

// ============================================================================
// 2a. Animation cursor guard (park: keyframe table read after it was freed)
// ============================================================================
// 0x00e64ec4 is InterleavedAnimationCursor's sample (vf0). For each channel it reads the
// packet table at cursor+0x18 (0x18-byte entries: t0, t1, int offset at +8, int stride at
// +0x10) and lerps keys at base(+0x28)+offset and +offset+stride. 2.6.12 report: an offset
// that was a float bit pattern (~0x3f98....), i.e. the table had been freed and reused while
// a Sim's cursor still pointed at it, and the lerp read 0x5bfeb010. When the table does not
// look like offsets, skip this sample (the Sim keeps last frame's pose), log it and attach
// the cursor to the crash report.
#define SFP_ANIM_SAMPLE_ADDR 0x00e64ec4UL

typedef void (*SFPAnimSampleFn)(void *cursor);
static SFPAnimSampleFn sOrigAnimSample = NULL;
static volatile int32_t sSFPAnimSkips = 0;

static BOOL sfp_addon_safe_read32(uint32_t addr, uint32_t *out);

// An animation source keeps its file path at +0x70 as an engine string {begin, end, cap}.
// Copies the file name (after the last '/') into `out` with checked reads; "?" if unreadable.
static void sfp_anim_source_name(const uint8_t *src, char *out, uint32_t cap) {
    uint32_t b = 0, e = 0, w = 0, n = 0;
    out[0] = '?';
    out[1] = 0;
    if (!src || cap < 8 || !sfp_addon_safe_read32((uint32_t)(uintptr_t)(src + 0x70), &b) ||
        !sfp_addon_safe_read32((uint32_t)(uintptr_t)(src + 0x74), &e) || e <= b || e - b > 256U) {
        return;
    }
    uint32_t start = b;
    for (uint32_t a = b; a < e; a++) {
        if ((a & 3U) == 0 || a == b) {
            if (!sfp_addon_safe_read32(a & ~3U, &w)) return;
        }
        if ((char)(w >> ((a & 3U) * 8)) == '/') start = a + 1;
    }
    for (uint32_t a = start; a < e && n < cap - 1; a++) {
        if ((a & 3U) == 0 || a == start) {
            if (!sfp_addon_safe_read32(a & ~3U, &w)) break;
        }
        char ch = (char)(w >> ((a & 3U) * 8));
        out[n++] = (ch >= 32 && ch < 127) ? ch : '.';
    }
    out[n] = 0;
}

// 0x00e64a84 resets a cursor onto its source (called from InterleavedAnimationSource vf5
// 0x00e65a68 on attach). It reads the source's snapshot pointer at +0x98, which vf5 set to
// buffer(+0xa0)->data(+0xc) + offset(+0x8c); +0x9c likewise uses +0x90. 2.6.12 report: +0x98
// held the right pointer + ~0x3f800000 (1.0f read as an int, added on top) and the reset
// read it. With a buffer loaded the right values are known, so put them back.
#define SFP_ANIM_RESET_ADDR 0x00e64a84UL

typedef void (*SFPAnimResetFn)(void *cursor);
static SFPAnimResetFn sOrigAnimReset = NULL;
static volatile int32_t sSFPAnimRepairs = 0;

static void sfp_AnimReset(void *cursor) {
    uint8_t *src = cursor ? *(uint8_t **)((uint8_t *)cursor + 4) : NULL;
    const uint8_t *buf = src ? *(const uint8_t * const *)(src + 0xa0) : NULL;
    if (buf) {
        uint32_t data = *(const uint32_t *)(buf + 0xc);
        uint32_t want98 = data + *(const uint32_t *)(src + 0x8c);
        uint32_t want9c = data + *(const uint32_t *)(src + 0x90);
        uint32_t *p98 = (uint32_t *)(src + 0x98), *p9c = (uint32_t *)(src + 0x9c);
        if (data && (*p98 != want98 || *p9c != want9c)) {
            int32_t k = OSAtomicIncrement32Barrier(&sSFPAnimRepairs);
            if (k <= 3 || (k & 255) == 0) {
                char msg[192], name[64];
                sfp_anim_source_name(src, name, sizeof(name));
                snprintf(msg, sizeof(msg), "repaired %s src=%p +98 %x->%x +9c %x->%x (#%d)", name, (void *)src,
                         (unsigned)*p98, (unsigned)want98, (unsigned)*p9c, (unsigned)want9c, (int)k);
                SFPAddonBreadcrumb("anim_guard", msg);
            }
            if (k == 1) {
                if (!sSFPCrashAttachSnapshot) {
                    sSFPCrashAttachSnapshot = (SFPCrashAttachFn)dlsym(RTLD_DEFAULT, "SFPCrashAttachSnapshot");
                }
                if (sSFPCrashAttachSnapshot) sSFPCrashAttachSnapshot(0, "anim source +0x70 (bad +98)", src + 0x70, 0x40);
            }
            *p98 = want98;
            *p9c = want9c;
        }
    }
    sOrigAnimReset(cursor);
}

static void sfp_AnimSample(void *cursor) {
    const uint8_t *cur = (const uint8_t *)cursor;
    const uint8_t *src = cur ? *(const uint8_t * const *)(cur + 4) : NULL;
    const uint8_t *tbl = cur ? *(const uint8_t * const *)(cur + 0x18) : NULL;
    const uint8_t *base = cur ? *(const uint8_t * const *)(cur + 0x28) : NULL;
    if (src) {
        int32_t span = *(const int32_t *)(src + 0x10) - *(const int32_t *)(src + 0xc);
        BOOL bad = NO;
        int32_t badOff = 0, badStride = 0, n = span > 0 ? span / 48 : 0;
        if (span > 0 && (span > 48 * 4096 || !tbl || !base)) {
            bad = YES;
        } else {
            for (int32_t i = 0; i < n; i++) {
                int32_t off = *(const int32_t *)(tbl + i * 0x18 + 8);
                int32_t stride = *(const int32_t *)(tbl + i * 0x18 + 0x10);
                if (off < 0 || off > 0x4000000 || stride < 0 || stride > 0x100000) {
                    bad = YES;
                    badOff = off;
                    badStride = stride;
                    break;
                }
            }
        }
        if (bad) {
            int32_t k = OSAtomicIncrement32Barrier(&sSFPAnimSkips);
            if (k <= 3 || (k & 255) == 0) {
                char msg[192], name[64];
                sfp_anim_source_name(src, name, sizeof(name));
                snprintf(msg, sizeof(msg), "skipped %s cursor=%p src=%p tbl=%p n=%d off=%x stride=%x (#%d)",
                         name, cursor, (const void *)src, (const void *)tbl, (int)n, (unsigned)badOff,
                         (unsigned)badStride, (int)k);
                SFPAddonBreadcrumb("anim_guard", msg);
            }
            if (k == 1) {
                if (!sSFPCrashAttachSnapshot) {
                    sSFPCrashAttachSnapshot = (SFPCrashAttachFn)dlsym(RTLD_DEFAULT, "SFPCrashAttachSnapshot");
                }
                if (sSFPCrashAttachSnapshot) {
                    sSFPCrashAttachSnapshot(1, "anim cursor (bad table)", cur, 0x40);
                    if (tbl) sSFPCrashAttachSnapshot(0, "anim cursor table", tbl, 0x60);
                }
            }
            return;
        }
    }
    sOrigAnimSample(cursor);
}

// ============================================================================
// 2b. Skinned mesh teardown guard (use-after-free in m3g::SkinnedMesh dtor)
// ============================================================================
// 0x00cacc74 is m3g::SkinnedMesh's destructor (vtable 0x0124bc1c). It drops
// refcounted engine objects held at +0x1a4, +0x1c8, +0x1cc and in a vector of
// 0x40-byte bone entries at +0x1a8/+0x1ac/+0x1b0 (entry word 0 = object), by
// calling obj->vtable[2] (release, returns 1 on last ref) then vtable[1].
// Seen on two devices (2.6.5, 2026-12-13): a bone entry pointing at freed memory
// (vtable word in the heap -> blx 0) and a bone vector whose storage had been
// reused (entry word 0 = float data -> fault at 0x00cacd80). The guard checks
// every pointer the destructor will follow before it runs. A bad single ref is
// cleared; a bad bone vector is detached whole (begin/end/cap = 0) so nothing is
// written into memory that may now belong to someone else. Both leak a little
// instead of crashing.
#define SFP_SKM_DTOR_ADDR     0x00cacc74UL
#define SFP_SKM_BONES_OFF     0x1a8U
#define SFP_SKM_BONE_SIZE     0x40U
#define SFP_SKM_MAX_BONES     1024U
#define SFP_GAME_TEXT_START   0x00004000UL
#define SFP_GAME_TEXT_END     0x0120c000UL
#define SFP_GAME_DATA_END     0x01358000UL

typedef void *(*SFPSkinnedMeshDtorFn)(void *mesh);
static SFPSkinnedMeshDtorFn sOrigSkinnedMeshDtor = NULL;
static volatile int32_t sSFPSkmRepairs = 0;

static BOOL sfp_addon_safe_read32(uint32_t addr, uint32_t *out) {
    if (addr < 0x1000U || (addr & 3U)) return NO;
    vm_size_t got = 0;
    kern_return_t kr = vm_read_overwrite(mach_task_self(), (vm_address_t)addr, 4, (vm_address_t)out, &got);
    return (kr == KERN_SUCCESS && got == 4);
}

// A live engine object: readable, vtable inside the game's __DATA/__TEXT data,
// release and delete slots pointing into the game's code.
static BOOL sfp_skm_object_ok(uint32_t obj) {
    if (obj == 0) return YES;
    uint32_t vt = 0, fnDelete = 0, fnRelease = 0;
    if (!sfp_addon_safe_read32(obj, &vt)) return NO;
    if (vt < sSFPSlide + SFP_GAME_TEXT_START || vt >= sSFPSlide + SFP_GAME_DATA_END) return NO;
    if (!sfp_addon_safe_read32(vt + 4U, &fnDelete) || !sfp_addon_safe_read32(vt + 8U, &fnRelease)) return NO;
    uint32_t lo = (uint32_t)(sSFPSlide + SFP_GAME_TEXT_START), hi = (uint32_t)(sSFPSlide + SFP_GAME_TEXT_END);
    return (fnDelete >= lo && fnDelete < hi && fnRelease >= lo && fnRelease < hi);
}

static void sfp_skm_note(void *mesh, const char *what, uint32_t a, uint32_t b) {
    int32_t n = OSAtomicIncrement32Barrier(&sSFPSkmRepairs);
    char msg[96];
    snprintf(msg, sizeof(msg), "%s mesh=%p %x %x (#%d)", what, mesh, (unsigned)a, (unsigned)b, (int)n);
    SFPAddonBreadcrumb("skm_guard", msg);
}

static void *sfp_SkinnedMeshDtor(void *mesh) {
    if (mesh) {
        volatile uint32_t *w = (volatile uint32_t *)mesh;
        static const uint32_t kRefOffs[3] = { 0x1a4U, 0x1c8U, 0x1ccU };
        for (int i = 0; i < 3; i++) {
            uint32_t obj = w[kRefOffs[i] / 4];
            if (!sfp_skm_object_ok(obj)) {
                sfp_skm_note(mesh, "dropped ref", kRefOffs[i], obj);
                w[kRefOffs[i] / 4] = 0;
            }
        }
        uint32_t b = w[SFP_SKM_BONES_OFF / 4], e = w[SFP_SKM_BONES_OFF / 4 + 1], c = w[SFP_SKM_BONES_OFF / 4 + 2];
        BOOL bad = NO;
        if (b != 0 || e != 0) {
            if (e < b || c < e || ((e - b) % SFP_SKM_BONE_SIZE) != 0 ||
                (e - b) / SFP_SKM_BONE_SIZE > SFP_SKM_MAX_BONES) {
                bad = YES;
            }
            for (uint32_t p = b; !bad && p < e; p += SFP_SKM_BONE_SIZE) {
                uint32_t obj = 0;
                if (!sfp_addon_safe_read32(p, &obj) || !sfp_skm_object_ok(obj)) bad = YES;
            }
        }
        if (bad) {
            volatile uint32_t snap[64];
            for (uint32_t i = 0; i < 64; i++) snap[i] = 0;
            snap[0] = (uint32_t)(uintptr_t)mesh; snap[1] = b; snap[2] = e; snap[3] = c;
            for (uint32_t i = 0; i < 60 && b + i * 4U < e; i++) {
                uint32_t v = 0;
                if (!sfp_addon_safe_read32(b + i * 4U, &v)) break;
                snap[4 + i] = v;
            }
            if (!sSFPCrashAttachSnapshot) {
                sSFPCrashAttachSnapshot = (SFPCrashAttachFn)dlsym(RTLD_DEFAULT, "SFPCrashAttachSnapshot");
            }
            if (sSFPCrashAttachSnapshot) sSFPCrashAttachSnapshot(2, "skinned mesh bones (detached)", (const void *)snap, sizeof(snap));
            sfp_skm_note(mesh, "detached bones", b, (e >= b) ? (e - b) / SFP_SKM_BONE_SIZE : 0);
            w[SFP_SKM_BONES_OFF / 4] = 0;
            w[SFP_SKM_BONES_OFF / 4 + 1] = 0;
            w[SFP_SKM_BONES_OFF / 4 + 2] = 0;
        }
    }
    return sOrigSkinnedMeshDtor(mesh);
}

// ============================================================================
// 2c. Native buy catalog (UICollectionView instead of one widget tree per item)
// ============================================================================
#import "SFPBuyCatalog.h"

// ============================================================================
// 3. Server world weather (lots)
// ============================================================================
// Primary path: WeatherSystem lot weather / time-of-day getters return the
// server's symbols, and a changed weather reloads the current lot scene.
// Fallback path (getters not verified): the game's built-in debug weather
// actions ("Game/Cheats/Weather/...") are captured from the debug registry
// and invoked from the game tick.
typedef void (*SFPBoostInvokerFn)(const void **functorPtr);
typedef struct {
    BOOL ready;
    SFPBoostInvokerFn invoker;
    uint32_t functorWords[4];
} SFPWeatherSlot;

typedef uint32_t (*SFPGetLotAttrFn)(void *weatherSystem);
typedef uint32_t *(*SFPGetSymbolHashFn)(uint32_t *outSym, uint32_t symIdx);
typedef void *(*SFPGetGameInstanceFn)(void);
typedef void *(*SFPGetSceneManagerFn)(void *gameInstance);
typedef void (*SFPReloadCurrentSceneFn)(void *sceneMgr);
typedef void (*SFPGameTickFn)(void *appEngine);
typedef void *(*SFPWeatherTeardownFn)(void *self);

static SFPWeatherSlot sSFPWeatherActions[7];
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
static NSString *sSFPServerWeatherSummary = nil;

static SFPGetLotAttrFn sOrigGetLotWeather = NULL;
static SFPGetLotAttrFn sOrigGetLotToD = NULL;
static SFPGetSymbolHashFn sSFPGetSymbolHash = NULL;
static SFPGetGameInstanceFn sSFPGetGameInstance = NULL;
static SFPGetSceneManagerFn sSFPGetSceneManager = NULL;
static SFPReloadCurrentSceneFn sSFPReloadCurrentScene = NULL;
static SFPGameTickFn sOrigGameTick = NULL;
static SFPWeatherTeardownFn sOrigWeatherTeardown = NULL;

static uint32_t sfp_GetLotWeather(void *ws) {
    if (ws) sSFPActiveWeatherSystem = ws;
    if (sSFPServerWeatherActive && sSFPDesiredWeatherSymIdx > 0 && sSFPGetSymbolHash) {
        uint32_t sym = 0;
        sSFPGetSymbolHash(&sym, (uint32_t)sSFPDesiredWeatherSymIdx);
        sSFPSceneServedWithServerWeather = YES;
        sSFPWeatherNeedsLiveReload = NO;
        sSFPServerWeatherAppliedRev = sSFPServerWeatherDesiredRev;
        return sym;
    }
    sSFPSceneServedWithServerWeather = NO;
    return sOrigGetLotWeather ? sOrigGetLotWeather(ws) : 0;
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

// Scene unload: only forget the live WeatherSystem and the captured actions.
// Never request a reload here (entering the town map must keep its icons).
static void *sfp_WeatherTeardown(void *self) {
    if (self == sSFPActiveWeatherSystem) sSFPActiveWeatherSystem = NULL;
    for (int i = 0; i < 7; i++) sSFPWeatherActions[i].ready = NO;
    sSFPWeatherReapplyTicks = 0;
    OSMemoryBarrier();
    return sOrigWeatherTeardown ? sOrigWeatherTeardown(self) : self;
}

static NSString *SFPServerWeatherDisplayText(void) {
    @synchronized (@"SFPWW") {
        if (sSFPServerWeatherSummary) return [[sSFPServerWeatherSummary retain] autorelease];
    }
    return @"World Weather: Syncing with server...";
}

static void SFPSetWeatherSummary(NSString *summary) {
    @synchronized (@"SFPWW") {
        [sSFPServerWeatherSummary release];
        sSFPServerWeatherSummary = [summary copy];
    }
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
        if (sSFPServerWeatherWasEnabled && changed) sSFPServerWeatherRestoreOnce = YES;
        sSFPServerWeatherWasEnabled = NO;
        sSFPServerWeatherDesiredRev = (int32_t)rev;
        if (changed) sSFPWeatherNeedsLiveReload = YES;
        SFPSetWeatherSummary(@"World Weather: Local Day/Night (Server Off)");
        OSMemoryBarrier();
        return;
    }

    int32_t wIdx = -1, wSymIdx = 0x0a55;
    NSString *wLbl = @"Sunny";
    if ([weather isEqualToString:@"sunny"])          { wIdx = 3; wSymIdx = 0x0a55; wLbl = @"Sunny"; }
    else if ([weather isEqualToString:@"auto"])      { wIdx = 3; wSymIdx = 0x0a55; wLbl = @"Auto (Sunny)"; }
    else if ([weather isEqualToString:@"snow"])      { wIdx = 4; wSymIdx = 0x0a56; wLbl = @"Snow"; }
    else if ([weather isEqualToString:@"snow_xmas"]) { wIdx = 5; wSymIdx = 0x0a57; wLbl = @"Xmas Snow"; }
    else if ([weather isEqualToString:@"stormy"])    { wIdx = 6; wSymIdx = 0x0a58; wLbl = @"Storm"; }

    int32_t tIdx = -1, tSymIdx = 0x0a5c;
    NSString *tLbl = @"Day/Night";
    if ([tod isEqualToString:@"day"])           { tIdx = 0; tSymIdx = 0x0a5a; tLbl = @"Day"; }
    else if ([tod isEqualToString:@"night"])    { tIdx = 1; tSymIdx = 0x0a5b; tLbl = @"Night"; }
    else if ([tod isEqualToString:@"daynight"]) { tIdx = 2; tSymIdx = 0x0a5c; tLbl = @"Day/Night"; }
    else if ([tod isEqualToString:@"auto"])     { tIdx = 2; tSymIdx = 0x0a5c; tLbl = @"Auto (Day/Night)"; }

    BOOL shouldReload = NO;
    if (!sSFPWeatherHasSyncedOnce) {
        sSFPWeatherHasSyncedOnce = YES;
        if (sSFPActiveWeatherSystem != NULL && !sSFPSceneServedWithServerWeather) shouldReload = YES;
    } else if (!sSFPPrevWWEnabled || sSFPPrevWWSym != wSymIdx || sSFPPrevWWTod != tSymIdx) {
        shouldReload = YES;
    }
    sSFPPrevWWEnabled = YES;
    sSFPPrevWWSym = wSymIdx;
    sSFPPrevWWTod = tSymIdx;
    SFPSetWeatherSummary([NSString stringWithFormat:@"World Weather: %@ · %@ (Server)", tLbl, wLbl]);

    sSFPServerWeatherWasEnabled = YES;
    sSFPServerWeatherRestoreOnce = NO;
    sSFPServerWeatherDesiredTime = tIdx;
    sSFPServerWeatherDesiredWthr = wIdx;
    sSFPDesiredWeatherSymIdx = wSymIdx;
    sSFPDesiredTodSymIdx = tSymIdx;
    OSMemoryBarrier();
    sSFPServerWeatherDesiredRev = (int32_t)rev;
    sSFPServerWeatherActive = YES;
    if (shouldReload) sSFPWeatherNeedsLiveReload = YES;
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

// Reloads the current lot scene when the server weather differs from what the
// scene was built with. Scene manager state 6/7 = a lot scene is live.
static void SFPTriggerWeatherReloadIfNeeded(void) {
    if (!sSFPWeatherNeedsLiveReload && !sSFPServerWeatherRestoreOnce) return;
    void *ws = sSFPActiveWeatherSystem;
    if (!ws || !sSFPGetGameInstance || !sSFPGetSceneManager || !sSFPReloadCurrentScene || !sSFPGetSymbolHash) return;
    void *gi = sSFPGetGameInstance();
    void *sm = gi ? sSFPGetSceneManager(gi) : NULL;
    if (!sm || (((*(uint32_t *)((uint8_t *)sm + 0x4c)) & ~1U) != 6U)) return;

    if (sSFPServerWeatherActive) {
        uint32_t curSym = *(uint32_t *)((uint8_t *)ws + 0x2c);
        uint32_t targetSym = 0;
        if (sSFPDesiredWeatherSymIdx > 0) sSFPGetSymbolHash(&targetSym, (uint32_t)sSFPDesiredWeatherSymIdx);
        BOOL todChanged = (sSFPDesiredTodSymIdx > 0 && sSFPLastAppliedTodSymIdx > 0 &&
                           sSFPLastAppliedTodSymIdx != sSFPDesiredTodSymIdx);
        sSFPWeatherNeedsLiveReload = NO;
        sSFPServerWeatherAppliedRev = sSFPServerWeatherDesiredRev;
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
                }
            } else if (sSFPWeatherReapplyTicks > 0) {
                sSFPWeatherReapplyTicks--;
                if (sSFPWeatherReapplyTicks == 0 && tReady && wReady && (tIdx >= 0 || wIdx >= 0)) {
                    if (tIdx >= 0) sfp_InvokeWeatherSlot(tIdx);
                    if (wIdx >= 0) sfp_InvokeWeatherSlot(wIdx);
                }
            }
        }
    } else if (sSFPServerWeatherRestoreOnce) {
        sSFPWeatherReapplyTicks = 0;
        if (sSFPWeatherGettersHooked) {
            if (sSFPActiveWeatherSystem != NULL) SFPTriggerWeatherReloadIfNeeded();
        } else if (sSFPWeatherActions[2].ready && sSFPWeatherActions[3].ready) {
            sSFPServerWeatherRestoreOnce = NO;
            sfp_InvokeWeatherSlot(2);
            sfp_InvokeWeatherSlot(3);
        }
    }
    SFPBuyCatalogTick();
    if (sOrigGameTick) sOrigGameTick(appEngine);
}

// The release build compiles the debug registry to stubs that zero their
// 8-byte output; the replacement keeps that contract and never calls the stub.
static void *(*sOrigDebugAddAction)(void *outPtr, const void *nameStr, const void * const *bfn) = NULL;
static void *sfp_DebugAddAction(void *outPtr, const void *nameStr, const void * const *bfn) {
    if (outPtr) {
        ((uint32_t *)outPtr)[0] = 0;
        ((uint32_t *)outPtr)[1] = 0;
    }
    const char *cname = nameStr ? *(const char * const *)nameStr : NULL;
    if (!cname || !bfn || !bfn[0] || !bfn[1]) return outPtr;
    int idx = -1;
    if      (SFPCStringEqual(cname, "Game/Cheats/Weather/Day"))      idx = 0;
    else if (SFPCStringEqual(cname, "Game/Cheats/Weather/Night"))    idx = 1;
    else if (SFPCStringEqual(cname, "Game/Cheats/Weather/DayNight")) idx = 2;
    else if (SFPCStringEqual(cname, "Game/Cheats/Weather/Sunny"))    idx = 3;
    else if (SFPCStringEqual(cname, "Game/Cheats/Weather/Snow"))     idx = 4;
    else if (SFPCStringEqual(cname, "Game/Cheats/Weather/SnowXmas")) idx = 5;
    else if (SFPCStringEqual(cname, "Game/Cheats/Weather/Stormy"))   idx = 6;
    if (idx < 0 || (((uintptr_t)bfn[0] & 1UL) != 0)) return outPtr;

    const void * const *vtable = (const void * const *)bfn[0];
    SFPBoostInvokerFn inv = (SFPBoostInvokerFn)vtable[1];
    uintptr_t invAddr = (uintptr_t)inv;
    if (invAddr > sSFPSlide && invAddr < sSFPSlide + 0x01208000UL) {
        const uint32_t *words = (const uint32_t *)bfn[1];
        sSFPWeatherActions[idx].invoker = inv;
        for (int i = 0; i < 4; i++) sSFPWeatherActions[idx].functorWords[i] = words[i];
        OSMemoryBarrier();
        sSFPWeatherActions[idx].ready = YES;
        OSMemoryBarrier();
    }
    return outPtr;
}

// ============================================================================
// 4. Town map weather sky
// ============================================================================
// Town map setup (0x000f27dc) loads "models/townmap_skydome.m3g" through
// 0x0003a25c(&out, ctx, &path), where `path` is an engine string
// {begin, end, cap} that the loader only reads. For the server's weather we
// pass "models/townmap_skydome_<code>.m3g" instead. When that model is not
// installed the loader stores 0 in `out` and returns; we then retry with the
// stock path, so a missing DLC never leaves the map without a sky.
#define SFP_LOAD_MODEL_ADDR  0x0003a25cUL

typedef void (*SFPLoadModelFn)(void **out, void *ctx, const uint32_t *path);
static SFPLoadModelFn sOrigLoadModel = NULL;
static const char kSFPStockSky[] = "models/townmap_skydome.m3g";

// Variant code for the town map sky, or NULL for the stock day sky.
static const char *SFPTownMapSkyCode(void) {
    if (!sSFPServerWeatherActive) return NULL;
    int32_t w = sSFPServerWeatherDesiredWthr;
    if (w == 6) return "stm";
    if (w == 4 || w == 5) return "snw";
    int32_t t = sSFPServerWeatherDesiredTime;
    if (t == 1) return "ngt";
    if (t == 2) {  // day/night cycle follows the device clock
        time_t now = time(NULL);
        struct tm lt;
        if (localtime_r(&now, &lt) && (lt.tm_hour < 6 || lt.tm_hour >= 20)) return "ngt";
    }
    return NULL;
}

static BOOL SFPPathIsStockSky(const uint32_t *path) {
    if (!path || !path[0] || path[1] < path[0]) return NO;
    uint32_t len = path[1] - path[0];
    if (len != sizeof(kSFPStockSky) - 1) return NO;
    const char *s = (const char *)(uintptr_t)path[0];
    for (uint32_t i = 0; i < len; i++) {
        if (s[i] != kSFPStockSky[i]) return NO;
    }
    return YES;
}

static void sfp_LoadModel(void **out, void *ctx, const uint32_t *path) {
    const char *code = SFPPathIsStockSky(path) ? SFPTownMapSkyCode() : NULL;
    if (code && out) {
        char name[48];
        int len = snprintf(name, sizeof(name), "models/townmap_skydome_%s.m3g", code);
        uint32_t alt[3] = {
            (uint32_t)(uintptr_t)name,
            (uint32_t)(uintptr_t)(name + len),
            (uint32_t)(uintptr_t)(name + len + 1),
        };
        sOrigLoadModel(out, ctx, alt);
        char msg[48];
        snprintf(msg, sizeof(msg), "%s %s", code, *out ? "loaded" : "missing, stock sky");
        SFPAddonBreadcrumb("tm_sky", msg);
        if (*out) return;
    }
    sOrigLoadModel(out, ctx, path);
}

// ============================================================================
// Hook installation (game thread code; all addresses unslid, verified first)
// ============================================================================
static void SFPInstallGameHooks(void) {
    NSString *bid = [[NSBundle mainBundle] bundleIdentifier];
    if (!bid || ![bid hasPrefix:@"com.ea.sims3"]) return;
    const struct mach_header *mh = _dyld_get_image_header(0);
    if (!mh || mh->magic != MH_MAGIC || mh->cputype != CPU_TYPE_ARM) return;
    SFPMSHookFunctionFn hookFn = SFPResolveMSHookFunction();
    if (!hookFn) return;

    uintptr_t slide = (uintptr_t)_dyld_get_image_vmaddr_slide(0);
    sSFPSlide = slide;
    int hooked = 0;
    char bbuf[96];

    // 1. Town map: wrapper (trim) first, then the count cap that relies on it
    if (SFPVerifyWords4(slide + SFP_TM_FILL_ADDR, 0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24d4020U)) {
        hookFn((void *)(slide + SFP_TM_FILL_ADDR), (void *)sfp_TownMapFloodFill, (void **)&sOrigTownMapFloodFill);
        hooked++;
    }
    int capRc = 0;
    if (sOrigTownMapFloodFill != NULL) {
        capRc = SFPPatchCodeWords(slide + SFP_TM_CAP_ADDR, kSFPTMCapOrig, kSFPTMCapPatch, 8);
    }
    sSFPTownMapCapPatched = (capRc != 0);
    snprintf(bbuf, sizeof(bbuf), "tm_cap=%s", capRc == 1 ? "patched" : (capRc == 2 ? "already" : "SKIPPED"));
    SFPAddonBreadcrumb("hooks", bbuf);

    // 2. Park: rig entry copy guard
    if (SFPVerifyWords4(slide + SFP_RIG_COPY_ADDR, 0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xed2d8b02U)) {
        hookFn((void *)(slide + SFP_RIG_COPY_ADDR), (void *)sfp_RigEntryCopy, (void **)&sOrigRigEntryCopy);
        hooked++;
    }
    if (SFPVerifyWords4(slide + SFP_RIG_DTOR_ADDR, 0xe92d40f0U, 0xe28d700cU, 0xe1a04000U, 0xe30c0c04U)) {
        hookFn((void *)(slide + SFP_RIG_DTOR_ADDR), (void *)sfp_RigDtor, (void **)&sOrigRigDtor);
        if (sOrigRigDtor) hooked++;
    }
    if (SFPVerifyWords4(slide + SFP_ANIM_RESET_ADDR, 0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24dd008U)) {
        hookFn((void *)(slide + SFP_ANIM_RESET_ADDR), (void *)sfp_AnimReset, (void **)&sOrigAnimReset);
        if (sOrigAnimReset) hooked++;
    }
    if (SFPVerifyWords4(slide + SFP_ANIM_SAMPLE_ADDR, 0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24d4018U)) {
        hookFn((void *)(slide + SFP_ANIM_SAMPLE_ADDR), (void *)sfp_AnimSample, (void **)&sOrigAnimSample);
        if (sOrigAnimSample) hooked++;
    }

    // 2b. Skinned mesh teardown guard
    if (SFPVerifyWords4(slide + SFP_SKM_DTOR_ADDR, 0xe92d40f0U, 0xe28d700cU, 0xe52d8004U, 0xe1a08000U)) {
        hookFn((void *)(slide + SFP_SKM_DTOR_ADDR), (void *)sfp_SkinnedMeshDtor, (void **)&sOrigSkinnedMeshDtor);
        hooked++;
    }

    // 3. Weather: debug action capture (fallback), game tick, teardown, getters
    uintptr_t addrAction = slide + 0x00ced148UL;
    const uint32_t *stub = (const uint32_t *)addrAction;
    if (stub[0] == 0xf2c00010U && stub[1] == 0xedc00b00U && stub[2] == 0xe12fff1eU) {
        hookFn((void *)addrAction, (void *)sfp_DebugAddAction, (void **)&sOrigDebugAddAction);
        hooked++;
    }
    if (SFPVerifyWords4(slide + 0x000237f0UL, 0xe92d40f0U, 0xe28d700cU, 0xe52d8004U, 0xe24dd030U)) {
        hookFn((void *)(slide + 0x000237f0UL), (void *)sfp_GameRunLoopTick, (void **)&sOrigGameTick);
        hooked++;
    }
    const uint32_t *wdtor = (const uint32_t *)(slide + 0x005d4d68UL);
    if (SFPVerifyWords4(slide + 0x005d4d68UL, 0xe92d40f0U, 0xe28d700cU, 0xe92d0500U, 0xe24dd008U) &&
        wdtor[4] == 0xe1a04000U) {
        hookFn((void *)(slide + 0x005d4d68UL), (void *)sfp_WeatherTeardown, (void **)&sOrigWeatherTeardown);
        hooked++;
    }
    uintptr_t addrGetLotWeather = slide + 0x005d57dcUL;
    uintptr_t addrGetLotToD     = slide + 0x005d56f4UL;
    uintptr_t addrGetSymHash    = slide + 0x00216670UL;
    uintptr_t addrGetGameInst   = slide + 0x000348acUL;
    uintptr_t addrGetSceneMgr   = slide + 0x0003500cUL;
    uintptr_t addrReloadScene   = slide + 0x000dc168UL;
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
        hooked += 2;
    }

    // 4. Town map weather sky
    if (SFPVerifyWords4(slide + SFP_LOAD_MODEL_ADDR, 0xe92d40f0U, 0xe28d700cU, 0xe24dd010U, 0xe1a06002U)) {
        hookFn((void *)(slide + SFP_LOAD_MODEL_ADDR), (void *)sfp_LoadModel, (void **)&sOrigLoadModel);
        hooked++;
    }

    // 5. Native buy catalog
    hooked += SFPInstallBuyCatalogHooks(slide, hookFn);

    snprintf(bbuf, sizeof(bbuf), "hooks=%d", hooked);
    SFPAddonBreadcrumb("hooks", bbuf);
}

// ============================================================================
// Core bridge: server weather in, one status line out
// ============================================================================
@interface SFPAddonsManager : NSObject <SFPAddonPanelDelegate> {
    BOOL _attached;
    SFPAddonHost *_host;
}
+ (instancetype)shared;
- (void)attachToHostIfReady:(SFPAddonHost *)candidateHost;
@end

@implementation SFPAddonsManager

+ (instancetype)shared {
    static SFPAddonsManager *sInst = nil;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        sInst = [[SFPAddonsManager alloc] init];
    });
    return sInst;
}

- (id)init {
    if ((self = [super init])) {
        [[NSNotificationCenter defaultCenter] addObserver:self
                                                 selector:@selector(onCoreDidInit:)
                                                     name:kSFPPrivateCoreDidInitNotification
                                                   object:nil];
    }
    return self;
}

- (void)dealloc {
    [[NSNotificationCenter defaultCenter] removeObserver:self];
    [_host release];
    [super dealloc];
}

- (void)onCoreDidInit:(NSNotification *)note {
    [self attachToHostIfReady:[note object]];
}

- (void)attachToHostIfReady:(SFPAddonHost *)candidateHost {
    @synchronized (self) {
        if (_attached) return;
        SFPAddonHost *h = ([candidateHost isKindOfClass:[NSObject class]] ? candidateHost : nil) ?: SFPHost();
        if (!h) return;
        _attached = YES;
        _host = [h retain];
    }
    [_host registerAddonPanelDelegate:self];
    [_host registerWorldPayloadHandler:^(NSDictionary *json) {
        NSDictionary *ww = [json objectForKey:@"world_weather"];
        if ([ww isKindOfClass:[NSDictionary class]]) {
            SFPApplyServerWorldWeather(SFPJsonBool(ww, @"enabled"), SFPJsonStr(ww, @"weather", @""),
                                       SFPJsonStr(ww, @"time_of_day", @""), SFPJsonInt(ww, @"revision", 0));
        }
    }];
    [[NSNotificationCenter defaultCenter] addObserverForName:@"SFPNativeBuyCatalogChanged" object:nil
        queue:[NSOperationQueue mainQueue] usingBlock:^(NSNotification *n) {
            SFPSetNativeBuyCatalogEnabled(SFPBuyCatalogEnabledPref());
        }];
    NSLog(@"[SFPPrivateAddons] v%s attached to SFPAddonHost (SafeMode=%d).", SFP_ADDONS_BUILD_VERSION,
          (int)sSFPAddonsSafeMode);
}

- (NSString *)addonDisplayName {
    return @"Game Fixes & Weather";
}

- (NSString *)addonStatusLine {
    if (sSFPAddonsSafeMode) return @"Safe mode: game hooks skipped after repeated launch crashes";
    return SFPServerWeatherDisplayText();
}

@end

// ============================================================================
// Entry point (boot-crash safe mode: two launches that crash within 12s in a
// row skip every game hook on the next launch)
// ============================================================================
__attribute__((constructor))
static void SFPPrivateAddonsInitialize(void) {
    NSAutoreleasePool *pool = [[NSAutoreleasePool alloc] init];
    if (getenv("SFP_PRIVATE_ADDONS_LOADED") != NULL) {
        [pool drain];
        return;
    }
    setenv("SFP_PRIVATE_ADDONS_LOADED", "1", 1);

    NSUserDefaults *ud = [NSUserDefaults standardUserDefaults];
    NSInteger strikes = [ud integerForKey:kSFPPrefBootStrikes];
    if (strikes >= 2) {
        sSFPAddonsSafeMode = YES;
        NSLog(@"[SFPPrivateAddons] Boot safe-mode active (strikes=%ld); game hooks skipped.", (long)strikes);
    } else {
        [ud setInteger:(strikes + 1) forKey:kSFPPrefBootStrikes];
        [ud synchronize];
        SFPInstallGameHooks();
    }
    // Clear the strike counter once this launch has survived 12 seconds
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(12.0 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        NSUserDefaults *d = [NSUserDefaults standardUserDefaults];
        if ([d integerForKey:kSFPPrefBootStrikes] != 0) {
            [d setInteger:0 forKey:kSFPPrefBootStrikes];
            [d synchronize];
        }
    });

    [[SFPAddonsManager shared] attachToHostIfReady:nil];
    [pool drain];
}
