/*
 * SFPBuyCatalogGame.h - game side of the fast buy-mode catalog, shared by SFPPrivateAddons
 * (iOS 8+) and SFPPrivateLegacy (iOS 5.1-7). Static functions, MRC, armv7. No UI in here.
 *
 * Why: the stock BuildModeList builds one full "build_mode_layout" card widget per item
 * at category open and keeps all of them in the scene, so big categories (Living room has
 * hundreds of items) lag. The buy categories are filled by 0x004aa678(list, mask[2], flag),
 * which asks 0x004ab720 for the sorted ObjectType* vector and then builds a card for each.
 * We let it run unchanged, but when 0x004ab720 returns inside our populate we copy the
 * vector and empty it (end = begin), so the game builds no cards; the copied list (exact
 * same filter and order) is shown by the including tweak, which only makes visible cells.
 * A tap calls the card's own handler 0x004acd7c(list, ObjectType*, 0) on the game thread,
 * which shows the locked popup or starts StatePlacement.
 *
 * iPad (BuildModeLayerIPad) and iPhone (BuildModeLayerIPhone) use the same list class and the
 * same two populates. The iPhone keeps two pages (categories / items) and goes back to the
 * categories when a refresh leaves the item list empty; sfp_BuyPhoneRefresh handles that.
 *
 * Threading: populate, the list destructor and the game tick run on the game's Run Loop
 * thread; UIKit work is dispatched to the main thread. A generation counter invalidates
 * taps that were queued for a list that has since been rebuilt or destroyed.
 *
 * The including file defines, before the #import:
 *   SFP_THUMB_PX, SFP_THUMB_MAX_INFLIGHT, SFP_THUMB_SCALE, SFP_THUMB_MEM_COUNT, SFP_THUMB_DIR
 *   SFPBuyServerBase(), SFPBuyHTTPGet(), SFPAddonBreadcrumb(), SFPVerifyWords4()
 *   SFP_BUY_LITE (optional): opaque pictures, names parsed off the main thread, no trace
 * and, after it, SFPBuyCatalogPostItems() and SFPBuyCatalogPostVisible().
 *
 * RE notes: data/re/buymode/NOTES.md (all addresses unslid, SIMS3_UNIVERSAL 5.26.1).
 */

#import <objc/runtime.h>
#import <pthread.h>

#define SFP_BUY_POPULATE_ADDR   0x004aa678UL   // BuildModeList::PopulateBuy(list, uint32 mask[2], int flag)
#define SFP_BUY_INV_POPULATE_ADDR 0x004ac368UL // inventory variant (list, mask[2]): hide our overlay
#define SFP_BUY_ENUM_ADDR       0x004ab720UL   // (vector<ObjectType*> *out, catalog, mask*, sorter*, int opts)
#define SFP_BUY_LIST_DTOR_ADDR  0x004a99e0UL   // BuildModeList destructor body (primary this)
#define SFP_BUY_ON_TAP_ADDR     0x004acd7cUL   // item tapped: (list, ObjectType*, int fromInventory)
#define SFP_BUY_UNLOCKED_ADDR   0x001e4be0UL   // unlocked(ot, uint32 *mask=0x1ff)
#define SFP_BUY_SURF_ENUM_ADDR  0x004ab0c8UL   // build tabs: (vector<SurfaceData*> *out, catalog, mask*, uint sortFlag)
#define SFP_BUY_SURF_TAP_ADDR   0x004adc18UL   // surface card tapped: (list, SurfaceData*) (apply, or unlock-early dialog)
#define SFP_BUY_STARS_ADDR       0x001e50d0UL  // (ObjectType*): 1 = the stock card shows its quality stars
#define SFP_OT_OFF_ECONOMY       0xb8          // ObjectEconomy*; int16 quality at +2 (1..5)
#define SFP_BUY_SURF_LOCKED_ADDR 0x0024bf48UL  // (SurfaceData*): 1 = available (level/event met or bought early)
#define SFP_SURF_OFF_ID         0x04U          // surfaceid Symbol (interned C string)
#define SFP_SURF_OFF_COST       0x50U          // Cost record (same layout as objects)
#define SFP_BUY_NEWMGR_ADDR     0x008470f0UL   // NewItems manager singleton ("new_items" save key)
#define SFP_BUY_MARK_SEEN_ADDR  0x0084a588UL   // (mgr, typeid Symbol): clears the "new" flag (what the stock list clear does)
#define SFP_BUY_OBJDB_ADDR      0x00015da0UL   // returns app object; ObjectType db at +0x358
#define SFP_BUY_GAMEINST_ADDR   0x000348acUL   // GameInstance(); inventory list at *(*(gi+0xbc)+4)+0x30
#define SFP_BUY_LIST_COUNT_ADDR 0x00d9eb88UL   // count(list)
#define SFP_BUY_LIST_SYM_ADDR   0x002493bcUL   // objectid Symbol of entry i
#define SFP_BUY_DB_FIND_ADDR    0x001dd848UL   // ObjectType* find(db, Symbol*)
#define SFP_BUY_EXT_MATCH_ADDR  0x00248984UL   // special ext-category match(L, ot)
#define SFP_BUY_INV_COUNT_ADDR  0x00248730UL   // inventory count(L, ot)
#define SFP_OT_OFF_BUYCAT       0x48U
#define SFP_OT_OFF_BUYCAT_EXT   0x4cU
#define SFP_OT_OFF_STOREFLAGS   0xacU          // bit 1: listed
#define SFP_BUY_COST_ADDR       0x001e50bcUL   // Cost *cost(ot, int tierOffset): current price record
#define SFP_BUY_COST_SPLIT_ADDR 0x005583d0UL   // (int out[3], Cost *): amounts (or the promo "free" record)

#define SFP_LIST_OFF_CTRL       0xe0U          // list -> build controller (taps go to 0x33d080 / 0x33d158 on it)
#define SFP_CTRL_OFF_STATE      0x48U          // controller -> build state
#define SFP_STATE_OFF_TOOLS     0xf0U          // state: vector<Tool*> begin/end; selecting an item pushes one (0x2b3fa0)
#define SFP_BUY_HOUSE_MASK_HI   0x10000000U    // build mode "House" tab: no shop list needed, stock UI
#define SFP_NODE_OFF_PARENT     0x44U          // scene2d::Node parent (event bubbling walks it)
#define SFP_NODE_OFF_VISIBLE    0x70U          // u8 visible
#define SFP_VT_SCROLLABLE       0x0121c69cUL   // im::app::Scrollable (unslid first-slot vtable)
#define SFP_BUY_MAX_ITEMS       4096U

#define SFP_BUY_PHONE_REFRESH_ADDR 0x00494480UL // BuildModeLayerIPhone refresh (vf31, on UPDATE_LOCKS)
#define SFP_BUY_PHONE_VIEWMODE_ADDR 0x0033d290UL // (layer, mask[2]): view mode for a category, after each refresh
#define SFP_PHONE_OFF_NEEDS_REFRESH 0x54U      // u8: a tool was pushed/popped, refresh when on top again
#define SFP_PHONE_OFF_ITEM_LIST 0x78U          // BuildModeListIPhone* of the items page
#define SFP_PHONE_OFF_CAT_TOOL  0x8cU          // u8: the category itself started a tool (walls, floors...)
#define SFP_PHONE_OFF_ON_CATS   0x8dU          // u8: categories page is showing
#define SFP_PHONE_OFF_IN_INV    0x8eU          // u8: browsing the inventory
#define SFP_PHONE_OFF_MASK      0x94U          // uint32[2]: category on the items page


typedef void (*SFPBuyPopulateFn)(void *list, uint32_t *mask, int flag);
typedef void (*SFPBuyEnumFn)(void **out, void *catalog, uint32_t *mask, void *sorter, int opts);
typedef void *(*SFPBuyListDtorFn)(void *list);
typedef void (*SFPBuyOnTapFn)(void *list, void *ot, int fromInventory);
typedef int (*SFPBuyUnlockedFn)(void *ot, uint32_t *mask);
typedef void *(*SFPBuyCostFn)(void *ot, int tierOffset);
typedef void (*SFPBuyCostSplitFn)(int32_t *out, void *cost);
static SFPBuyCostFn sSFPBuyCost = NULL;
static void *(*sSFPBuyNewMgr)(void) = NULL;
static void (*sOrigBuySurfEnum)(void **out, void *catalog, uint32_t *mask, uint32_t flag) = NULL;
static void (*sSFPBuySurfTap)(void *list, void *surf) = NULL;
static int (*sSFPBuySurfAvailable)(void *surf) = NULL;
static int (*sSFPBuyShowsStars)(void *ot) = NULL;

// The stock card (0x4b8d88): stars only when 0x1e50d0 says so, quality from the economy record.
static int SFPBuyStars(uint8_t *ot) {
    if (!ot || !sSFPBuyShowsStars || sSFPBuyShowsStars(ot) != 1) return 0;
    uint8_t *eco = *(uint8_t **)(ot + SFP_OT_OFF_ECONOMY);
    if (!eco) return 0;
    int q = *(int16_t *)(eco + 2);
    return (q >= 1 && q <= 5) ? q : 0;
}
static void (*sSFPBuyMarkSeen)(void *mgr, uint32_t sym) = NULL;
static void *(*sSFPBuyObjDb)(void) = NULL;
static void *(*sSFPBuyGameInst)(void) = NULL;
static uint32_t (*sSFPBuyListCount)(void *L) = NULL;
static uint32_t (*sSFPBuyListSym)(void *L, uint32_t idx) = NULL;
static void *(*sSFPBuyDbFind)(void *db, uint32_t *sym) = NULL;
static int (*sSFPBuyExtMatch)(void *L, void *ot) = NULL;
static int (*sSFPBuyInvCount)(void *L, void *ot) = NULL;

// "Seen" marks queued from the UI (main thread), applied on the game thread.
static pthread_mutex_t sSFPBuySeenLock = PTHREAD_MUTEX_INITIALIZER;
static uint32_t sSFPBuySeenQ[256];
static int sSFPBuySeenN = 0;
static SFPBuyCostSplitFn sSFPBuyCostSplit = NULL;

static SFPBuyPopulateFn sOrigBuyPopulate = NULL;
static SFPBuyEnumFn sOrigBuyEnum = NULL;
static void (*sOrigBuyInvPopulate)(void *list, uint32_t *mask) = NULL;
static SFPBuyListDtorFn sOrigBuyListDtor = NULL;
static SFPBuyOnTapFn sSFPBuyOnTap = NULL;
static SFPBuyUnlockedFn sSFPBuyUnlocked = NULL;

// Game thread only: set while our populate runs, filled by the enumerator hook.
static BOOL sSFPBuyCapturing = NO;
static BOOL sSFPBuyEnumRan = NO;
static NSMutableArray *sSFPBuyCaptured = nil;

static volatile BOOL sSFPBuyCatalogOn = NO;
static void *volatile sSFPBuyList = NULL;      // game thread writes; tick reads
static volatile int32_t sSFPBuyGen = 0;
static int sSFPBuyLastVisible = -1;
static NSUInteger sSFPBuyCount = 0;  // items in the current list (game thread)
static int sSFPBuyBaseTools = -1;   // tool-stack depth while browsing (set at populate)
static int SFPBuyToolDepth(void *list);

static pthread_mutex_t sSFPBuyTapLock = PTHREAD_MUTEX_INITIALIZER;
static int32_t sSFPBuyTapGen = 0;
static void *sSFPBuyTapOT = NULL;
static int sSFPBuyTapFlag = 0;
static BOOL sSFPBuyTapPending = NO;

static void SFPBuyCatalogPostItems(NSArray *items, int32_t gen);
static void SFPThumbTick(void);
static uintptr_t sSFPBuySlide = 0;

#ifdef SFP_BUY_LITE
#define SFPBuyTrace(...) do {} while (0)
#else
// ---------------------------------------------------------------------------
// Temporary event trace (beta): uploaded with the perf reports only when the
// player has diagnostics turned on. Helps line up our overlay with the game UI.
// ---------------------------------------------------------------------------
static pthread_mutex_t sSFPBuyTraceLock = PTHREAD_MUTEX_INITIALIZER;
static NSMutableArray *sSFPBuyTrace = nil;
static BOOL sSFPBuyTraceFlushQueued = NO;
static CFAbsoluteTime sSFPBuyTraceT0 = 0;
static void SFPBuyTraceFlush(void);

static void SFPBuyTrace(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void SFPBuyTrace(const char *fmt, ...) {
    if (![[NSUserDefaults standardUserDefaults] boolForKey:@"sfp_diagnostics_consent"]) return;
    char buf[640];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    CFAbsoluteTime now = CFAbsoluteTimeGetCurrent();
    BOOL schedule = NO;
    pthread_mutex_lock(&sSFPBuyTraceLock);
    if (!sSFPBuyTrace) { sSFPBuyTrace = [[NSMutableArray alloc] init]; sSFPBuyTraceT0 = now; }
    if ([sSFPBuyTrace count] < 400) {
        [sSFPBuyTrace addObject:[NSString stringWithFormat:@"%7.3f %s", now - sSFPBuyTraceT0, buf]];
    }
    if (!sSFPBuyTraceFlushQueued) { sSFPBuyTraceFlushQueued = YES; schedule = YES; }
    pthread_mutex_unlock(&sSFPBuyTraceLock);
    if (schedule) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(8 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            SFPBuyTraceFlush();
        });
    }
}

static void SFPBuyTraceFlush(void) {
    NSArray *lines = nil;
    pthread_mutex_lock(&sSFPBuyTraceLock);
    lines = [sSFPBuyTrace autorelease];
    sSFPBuyTrace = nil;
    sSFPBuyTraceFlushQueued = NO;
    pthread_mutex_unlock(&sSFPBuyTraceLock);
    SFPAddonHost *h = SFPHost();
    if (![lines count] || !h) return;
    NSDictionary *body = [NSDictionary dictionaryWithObjectsAndKeys:
                          [h authToken] ?: @"", @"token",
                          @"buycat_trace", @"trigger",
                          [[UIDevice currentDevice] systemVersion] ?: @"", @"ios_version",
                          @SFP_TWEAK_VERSION, @"tweak_version",
                          [NSNumber numberWithBool:YES], @"consent",
                          lines, @"trace",
                          nil];
    [h sendJSONToPath:@"/private/perf-log" method:@"POST" body:body completion:nil];
}
#endif

#ifndef SFP_BUY_LITE
// "vt v f" per node from the list up to the root (vt unslid; v = +0x70; f = flags +0x20).
static void SFPBuyChainString(void *list, char *out, size_t cap) {
    size_t used = 0;
    out[0] = 0;
    uint8_t *n = (uint8_t *)list;
    for (int depth = 0; n && depth < 24 && used + 40 < cap; depth++) {
        uintptr_t vt = *(uintptr_t *)n;
        int w = snprintf(out + used, cap - used, "%s%lx/%u/%x", depth ? " > " : "",
                         (unsigned long)(vt - sSFPBuySlide), (unsigned)n[SFP_NODE_OFF_VISIBLE],
                         (unsigned)*(uint32_t *)(n + 0x20));
        if (w < 0) break;
        used += (size_t)w;
        n = *(uint8_t **)(n + SFP_NODE_OFF_PARENT);
    }
}
#endif
static void SFPBuyCatalogPostVisible(BOOL visible, int32_t gen);

// The fast catalog is the buy UI now (no switch). The stock list still takes over when the
// prologue checks fail (another game build) or a tab has no enumerator (event items).
static BOOL SFPBuyCatalogEnabledPref(void) {
    return YES;
}

// On screen = the list and every ancestor have their visible flag set, except the list's
// Scrollable container: the game hides that ~90 ms after populate because the list has no
// cards (device trace 2.6.11: list > Scrollable(v=0) > LayoutWidget > LayoutWidget > layer).
static BOOL SFPBuyListOnScreen(void *list) {
    if (!list) return NO;
    uint8_t *n = (uint8_t *)list;
    int depth = 0;
    for (; n && depth < 64; depth++) {
        BOOL scroller = (depth > 0 && *(uintptr_t *)n - sSFPBuySlide == SFP_VT_SCROLLABLE);
        if (!scroller && *(volatile uint8_t *)(n + SFP_NODE_OFF_VISIBLE) == 0) return NO;
        n = *(uint8_t *volatile *)(n + SFP_NODE_OFF_PARENT);
    }
    return n == NULL && depth >= 2;
}

static void sfp_BuyEnum(void **out, void *catalog, uint32_t *mask, void *sorter, int opts) {
    sOrigBuyEnum(out, catalog, mask, sorter, opts);
    if (!sSFPBuyCapturing || !out || !sSFPBuyCaptured) return;
    sSFPBuyEnumRan = YES;
    void **begin = (void **)out[0], **end = (void **)out[1];
    if (!begin || end < begin) return;
    for (void **it = begin; it < end && [sSFPBuyCaptured count] < SFP_BUY_MAX_ITEMS; it++) {
        uint8_t *ot = (uint8_t *)*it;
        if (!ot) continue;
        const char *tid = *(const char **)ot;   // typeid Symbol: interned C string
        uint32_t lockMask = 0x1ff;
        BOOL unlocked = sSFPBuyUnlocked(ot, &lockMask) != 0;
        NSString *tidStr = (tid && tid[0]) ? [NSString stringWithUTF8String:tid] : nil;
        // The price the stock card shows (inherited tiers, level tier, promotions).
        volatile int32_t amt[4] = { 0, 0, 0, 0 };
        void *cost = sSFPBuyCost(ot, 0);
        if (cost) sSFPBuyCostSplit((int32_t *)amt, cost);
        NSArray *gp = [NSArray arrayWithObjects:[NSNumber numberWithInt:amt[0]], [NSNumber numberWithInt:amt[1]],
                                                [NSNumber numberWithInt:amt[2]], nil];
        if ([sSFPBuyCaptured count] < 6) {
            SFPBuyTrace("price %s %d/%d/%d", tid ? tid : "?", (int)amt[0], (int)amt[1], (int)amt[2]);
        }
        [sSFPBuyCaptured addObject:[NSDictionary dictionaryWithObjectsAndKeys:
                                    gp, @"gp",
                                    tidStr ?: @"", @"id",
                                    [NSNumber numberWithUnsignedLong:(unsigned long)(uintptr_t)ot], @"ot",
                                    [NSNumber numberWithInt:0], @"inv",
                                    [NSNumber numberWithBool:!unlocked], @"locked",
                                    [NSNumber numberWithInt:SFPBuyStars(ot)], @"q",
                                    nil]];
    }
    out[1] = out[0];   // the game now builds no cards (the vector is freed by capacity)
}

// Build tabs (Floors, Walls, Exterior Walls, Roofing...): the populate takes the special-mask
// branch and lists SurfaceData records instead of ObjectTypes. Same trick: copy, then empty.
static void sfp_BuySurfEnum(void **out, void *catalog, uint32_t *mask, uint32_t flag) {
    sOrigBuySurfEnum(out, catalog, mask, flag);
    if (!sSFPBuyCapturing || !out || !sSFPBuyCaptured) return;
    sSFPBuyEnumRan = YES;
    void **begin = (void **)out[0], **end = (void **)out[1];
    if (!begin || end < begin) return;
    for (void **it = begin; it < end && [sSFPBuyCaptured count] < SFP_BUY_MAX_ITEMS; it++) {
        uint8_t *surf = (uint8_t *)*it;
        if (!surf) continue;
        uint32_t sym = *(uint32_t *)(surf + SFP_SURF_OFF_ID);
        const char *sid = (const char *)(uintptr_t)sym;
        NSString *sidStr = (sid && sid[0]) ? [NSString stringWithUTF8String:sid] : nil;
        volatile int32_t amt[4] = { 0, 0, 0, 0 };
        sSFPBuyCostSplit((int32_t *)amt, surf + SFP_SURF_OFF_COST);
        BOOL locked = sSFPBuySurfAvailable(surf) == 0;
        NSArray *gp = [NSArray arrayWithObjects:[NSNumber numberWithInt:amt[0]], [NSNumber numberWithInt:amt[1]],
                                                [NSNumber numberWithInt:amt[2]], nil];
        if ([sSFPBuyCaptured count] < 4) {
            SFPBuyTrace("surf %s type=%u locked=%d %d/%d/%d", sid ? sid : "?", *(uint32_t *)surf, (int)locked,
                        (int)amt[0], (int)amt[1], (int)amt[2]);
        }
        [sSFPBuyCaptured addObject:[NSDictionary dictionaryWithObjectsAndKeys:
                                    gp, @"gp",
                                    sidStr ?: @"", @"id",
                                    [NSNumber numberWithUnsignedLong:(unsigned long)(uintptr_t)surf], @"ot",
                                    [NSNumber numberWithUnsignedInt:sym], @"sym",
                                    [NSNumber numberWithBool:YES], @"surf",
                                    [NSNumber numberWithInt:0], @"inv",
                                    [NSNumber numberWithBool:locked], @"locked",
                                    nil]];
    }
    out[1] = out[0];
}

static void sfp_BuyPopulate(void *list, uint32_t *mask, int flag) {
    if (!sSFPBuyCatalogOn || !list || !mask || sSFPBuyCapturing) {
        sOrigBuyPopulate(list, mask, flag);
        return;
    }
    if (mask[0] == 0 && mask[1] == SFP_BUY_HOUSE_MASK_HI) {
        sOrigBuyPopulate(list, mask, flag);
        sSFPBuyList = NULL;
        SFPBuyCatalogPostVisible(NO, OSAtomicIncrement32Barrier(&sSFPBuyGen));
        SFPBuyTrace("populate list=%p house tab: stock list", list);
        return;
    }
    @autoreleasepool {
        sSFPBuyCaptured = [[NSMutableArray alloc] initWithCapacity:256];
        sSFPBuyEnumRan = NO;
        sSFPBuyCapturing = YES;
        sOrigBuyPopulate(list, mask, flag);
        sSFPBuyCapturing = NO;
        NSArray *items = [sSFPBuyCaptured autorelease];
        sSFPBuyCaptured = nil;

        int32_t gen = OSAtomicIncrement32Barrier(&sSFPBuyGen);
#ifndef SFP_BUY_LITE
        {
            char chain[480];
            SFPBuyChainString(list, chain, sizeof(chain));
            SFPBuyTrace("populate list=%p gen=%d mask=%08x/%08x flag=%d enum=%d items=%u chain=%s", list, (int)gen,
                        (unsigned)mask[0], (unsigned)mask[1], flag, (int)sSFPBuyEnumRan, (unsigned)[items count], chain);
        }
#endif
        if (!sSFPBuyEnumRan) {
            // Special tabs (e.g. specials/social) build their cards another way: stock UI.
            sSFPBuyList = NULL;
            SFPBuyCatalogPostVisible(NO, gen);
            SFPAddonBreadcrumb("buycat", "populate: special tab, stock list");
            return;
        }
        sSFPBuyList = list;
        sSFPBuyCount = [items count];
        sSFPBuyLastVisible = -1;
        { int d = SFPBuyToolDepth(list); if (d >= 0 && (sSFPBuyBaseTools < 0 || d < sSFPBuyBaseTools)) sSFPBuyBaseTools = d; }
        char msg[80];
        snprintf(msg, sizeof(msg), "populate mask=%08x/%08x items=%u", (unsigned)mask[0], (unsigned)mask[1],
                 (unsigned)[items count]);
        SFPAddonBreadcrumb("buycat", msg);
        SFPBuyCatalogPostItems(items, gen);
    }
}

// Inventory tab: same filter as the stock loop (0x4ac368 walks the inventory list), no widgets.
static NSArray *SFPBuyCollectInventory(uint32_t mask0, uint32_t mask1) {
    uint8_t *gi = (uint8_t *)sSFPBuyGameInst();
    uint8_t *p = gi ? *(uint8_t **)(gi + 0xbc) : NULL;
    uint8_t *L = p ? *(uint8_t **)(p + 4) : NULL;
    uint8_t *app = (uint8_t *)sSFPBuyObjDb();
    void *db = app ? *(void **)(app + 0x358) : NULL;
    if (!L || !db) return nil;
    L += 0x30;
    uint32_t count = sSFPBuyListCount(L);
    if (count > 20000U) count = 20000U;
    NSMutableArray *out = [NSMutableArray arrayWithCapacity:64];
    for (uint32_t i = 0; i < count && [out count] < SFP_BUY_MAX_ITEMS; i++) {
        uint32_t sym = sSFPBuyListSym(L, i);
        uint8_t *ot = (uint8_t *)sSFPBuyDbFind(db, &sym);
        if (!ot) continue;
        uint32_t bc = *(uint32_t *)(ot + SFP_OT_OFF_BUYCAT);
        uint32_t bx = *(uint32_t *)(ot + SFP_OT_OFF_BUYCAT_EXT);
        BOOL match = ((mask0 & bc) != 0) || ((mask1 & bx) != 0) ||
                     (((mask1 & 0x20000000U) != 0) && sSFPBuyExtMatch(L, ot) != 0);
        if (!match || (ot[SFP_OT_OFF_STOREFLAGS] & 2U) == 0) continue;
        const char *tid = *(const char **)ot;
        int inv = sSFPBuyInvCount(L, ot);
        NSString *tidStr = (tid && tid[0]) ? [NSString stringWithUTF8String:tid] : @"";
        [out addObject:[NSDictionary dictionaryWithObjectsAndKeys:
                        tidStr ?: @"", @"id",
                        [NSNumber numberWithUnsignedLong:(unsigned long)(uintptr_t)ot], @"ot",
                        [NSNumber numberWithInt:inv], @"inv",
                        [NSNumber numberWithBool:NO], @"locked",
                        [NSNumber numberWithBool:YES], @"owned",
                        [NSNumber numberWithInt:SFPBuyStars(ot)], @"q",
                        nil]];
    }
    return out;
}

static void sfp_BuyInvPopulate(void *list, uint32_t *mask) {
    if (!sSFPBuyCatalogOn || !list || !mask) {
        sOrigBuyInvPopulate(list, mask);
        if (list && list == sSFPBuyList) {
            sSFPBuyList = NULL;
            SFPBuyCatalogPostVisible(NO, OSAtomicIncrement32Barrier(&sSFPBuyGen));
        }
        return;
    }
    uint32_t m0 = mask[0], m1 = mask[1];
    uint32_t none[2] = { 0, 0 };
    sOrigBuyInvPopulate(list, none);   // clears the stock list, builds no cards
    @autoreleasepool {
        NSArray *items = SFPBuyCollectInventory(m0, m1) ?: [NSArray array];
        int32_t gen = OSAtomicIncrement32Barrier(&sSFPBuyGen);
        sSFPBuyList = list;
        sSFPBuyCount = [items count];
        sSFPBuyLastVisible = -1;
        { int d = SFPBuyToolDepth(list); if (d >= 0 && (sSFPBuyBaseTools < 0 || d < sSFPBuyBaseTools)) sSFPBuyBaseTools = d; }
        SFPBuyTrace("inventory list=%p gen=%d mask=%08x/%08x items=%u", list, (int)gen, (unsigned)m0, (unsigned)m1,
                    (unsigned)[items count]);
        SFPBuyCatalogPostItems(items, gen);
    }
}

// iPhone: every placement marks the layer for a refresh. The stock refresh reloads the items page
// and returns to the categories when the list has no cards - which ours never has - so each placed
// item threw the player out of the category. Reload our list in place instead; the stock code still
// runs for the categories page, tool categories, tabs with stock cards, and a list that ran empty
// (last item taken out of the inventory).
static void (*sSFPBuyPhoneViewMode)(uint8_t *layer, uint32_t *mask) = NULL;
static void (*sOrigBuyPhoneRefresh)(uint8_t *layer) = NULL;
static void sfp_BuyPhoneRefresh(uint8_t *layer) {
    void *list = layer ? *(void **)(layer + SFP_PHONE_OFF_ITEM_LIST) : NULL;
    if (sSFPBuyCatalogOn && list && list == sSFPBuyList && !layer[SFP_PHONE_OFF_ON_CATS] &&
        !layer[SFP_PHONE_OFF_CAT_TOOL]) {
        uint32_t mask[2] = { ((uint32_t *)(layer + SFP_PHONE_OFF_MASK))[0],
                             ((uint32_t *)(layer + SFP_PHONE_OFF_MASK))[1] };
        if (mask[0] || mask[1]) {
            if (layer[SFP_PHONE_OFF_IN_INV]) sfp_BuyInvPopulate(list, mask);
            else sfp_BuyPopulate(list, mask, 0);
            if (list == sSFPBuyList && sSFPBuyCount > 0) {
                sSFPBuyPhoneViewMode(layer, mask);
                layer[SFP_PHONE_OFF_NEEDS_REFRESH] = 0;
                return;
            }
        }
    }
    sOrigBuyPhoneRefresh(layer);
}

static void *sfp_BuyListDtor(void *list) {
    SFPBuyTrace("dtor list=%p ours=%d", list, (int)(list == sSFPBuyList));
    sSFPBuyBaseTools = -1;   // next build-mode session measures its own browsing depth
    if (list && list == sSFPBuyList) {
        sSFPBuyList = NULL;
        int32_t gen = OSAtomicIncrement32Barrier(&sSFPBuyGen);
        SFPBuyCatalogPostVisible(NO, gen);
    }
    return sOrigBuyListDtor(list);
}

// Game thread, once per frame (from the Addons game tick hook).
// Same lookup as 0x84a588 (map header at mgr+0x60, root at +0x68, key node[4], flag node[9]).
// The game function rewrites the "new_items" save whenever it finds the key, so only call it
// for items still flagged new.
static BOOL SFPBuyIsFlaggedNew(uint8_t *mgr, uint32_t sym) {
    uint32_t *head = (uint32_t *)(mgr + 0x60);
    uint32_t *node = *(uint32_t **)(mgr + 0x68);
    uint32_t *best = head;
    int guard = 0;
    while (node && guard++ < 64) {
        if (sym <= node[4]) { best = node; node = (uint32_t *)node[1]; }
        else node = (uint32_t *)node[0];
    }
    if (best == head || best[4] > sym) return NO;
    return best[9] != 0;
}

static void SFPBuySeenTick(void) {
    uint32_t local[32];
    int n = 0;
    pthread_mutex_lock(&sSFPBuySeenLock);
    while (sSFPBuySeenN > 0 && n < 32) local[n++] = sSFPBuySeenQ[--sSFPBuySeenN];
    pthread_mutex_unlock(&sSFPBuySeenLock);
    if (!n || !sSFPBuyMarkSeen) return;
    void *mgr = sSFPBuyNewMgr();
    if (!mgr) return;
    for (int i = 0; i < n; i++)
        if (SFPBuyIsFlaggedNew((uint8_t *)mgr, local[i])) sSFPBuyMarkSeen(mgr, local[i]);
}

// Depth of the build state's tool stack; -1 if unreadable. Selecting an object or surface
// pushes a placement/paint tool; placing, cancelling or going back pops it.
static int SFPBuyToolDepth(void *list) {
    uint8_t *ctrl = *(uint8_t **)((uint8_t *)list + SFP_LIST_OFF_CTRL);
    uint8_t *state = ctrl ? *(uint8_t **)(ctrl + SFP_CTRL_OFF_STATE) : NULL;
    if (!state) return -1;
    uintptr_t b = *(uintptr_t *)(state + SFP_STATE_OFF_TOOLS), e = *(uintptr_t *)(state + SFP_STATE_OFF_TOOLS + 4);
    if (!b || e < b || e - b > 4096) return -1;
    return (int)((e - b) / 4);
}

static void SFPBuyCatalogTick(void) {
    SFPThumbTick();
    SFPBuySeenTick();
    void *list = sSFPBuyList;
    if (!list) return;
    int32_t gen = sSFPBuyGen;
    BOOL vis = SFPBuyListOnScreen(list);
    int depth = SFPBuyToolDepth(list);
    if (depth >= 0 && (sSFPBuyBaseTools < 0 || depth < sSFPBuyBaseTools)) sSFPBuyBaseTools = depth;   // browsing = lowest
    BOOL busy = depth >= 0 && sSFPBuyBaseTools >= 0 && depth > sSFPBuyBaseTools;
    vis = vis && !busy;   // an item is being placed/painted: stay out of the way
    if ((int)vis != sSFPBuyLastVisible) {
        sSFPBuyLastVisible = (int)vis;
#ifndef SFP_BUY_LITE
        char chain[480];
        SFPBuyChainString(list, chain, sizeof(chain));
        SFPBuyTrace("tick vis=%d busy=%d tools=%d/%d gen=%d chain=%s", (int)vis, (int)busy, depth, sSFPBuyBaseTools,
                    (int)gen, chain);
#endif
        SFPBuyCatalogPostVisible(vis, gen);
    }
    void *ot = NULL;
    int flag = 0;
    pthread_mutex_lock(&sSFPBuyTapLock);
    if (sSFPBuyTapPending) {
        sSFPBuyTapPending = NO;
        if (sSFPBuyTapGen == gen) { ot = sSFPBuyTapOT; flag = sSFPBuyTapFlag; }
    }
    pthread_mutex_unlock(&sSFPBuyTapLock);
    if (ot && vis) {
        if (flag == 2) {
            SFPAddonBreadcrumb("buycat", "tap (surface)");
            sSFPBuySurfTap(list, ot);
        } else {
            SFPAddonBreadcrumb("buycat", flag ? "tap (inventory)" : "tap");
            sSFPBuyOnTap(list, ot, flag);
        }
    }
}

// Main thread: queue a tap for the game thread.
// kind: 0 buy, 1 from inventory, 2 surface (build tabs).
static void SFPBuyCatalogQueueTap(int32_t gen, void *ot, int kind) {
    pthread_mutex_lock(&sSFPBuyTapLock);
    sSFPBuyTapGen = gen;
    sSFPBuyTapOT = ot;
    sSFPBuyTapFlag = kind;
    sSFPBuyTapPending = YES;
    pthread_mutex_unlock(&sSFPBuyTapLock);
}

// ============================================================================
// Item pictures (stage 2): the game renders, we read the pixels once and cache them.
// ThumbnailCache (global 0x1305d14) renders active providers one per frame inside its
// update. We request a provider exactly like the stock card (fn_1e6ed8 -> setSize ->
// activate), and while one of ours renders (provider vf+0x14 = 0x7617bc) we read the
// render target in the render-to-texture end (0x286f00), before the game unbinds it.
// ============================================================================
#import <OpenGLES/ES2/gl.h>

#define SFP_THUMB_REQUEST_ADDR  0x001e6ed8UL   // (Provider **out, ObjectType *ot): get/create (holds a ref)
#define SFP_THUMB_SETSIZE_ADDR  0x007637f4UL   // (Provider *, int w, int h)
#define SFP_THUMB_ACTIVATE_ADDR 0x00763800UL   // (Provider *): flags |= 1 under the cache lock
#define SFP_THUMB_RENDER_ADDR   0x007617bcUL   // ObjectThumbnailProvider render (vf +0x14)
#define SFP_THUMB_CACHE_ADDR    0x00762168UL   // ThumbnailCache *instance(); +0x78 = flush (sync load + render)
#define SFP_THUMB_RTT_END_ADDR  0x00286f00UL   // RTT end(helper): helper[0]=w, helper[1]=h; target still bound
#define SFP_THUMB_TIMEOUT_SEC   15.0   // model loads are serial in the bg queue

typedef void (*SFPThumbRequestFn)(void **out, void *ot);
typedef void (*SFPThumbSetSizeFn)(void *p, int w, int h);
typedef void (*SFPThumbActivateFn)(void *p);
typedef void (*SFPThumbRenderFn)(void *p, void *arg);
typedef void (*SFPThumbRttEndFn)(void *helper);

static SFPThumbRequestFn sSFPThumbRequest = NULL;
static SFPThumbSetSizeFn sSFPThumbSetSize = NULL;
static SFPThumbActivateFn sSFPThumbActivate = NULL;
static void *(*sSFPThumbCache)(void) = NULL;
static SFPThumbRenderFn sOrigThumbRender = NULL;
static SFPThumbRttEndFn sOrigRttEnd = NULL;
static BOOL sSFPThumbsReady = NO;

typedef struct {
    void *provider;          // our reference (released on the game thread)
    char tid[96];
    CFAbsoluteTime t0;
    uint8_t *pixels;         // RGBA, bottom-up, filled in the RTT end hook
    int w, h;
    int retry;               // second attempt (uses the cache flush)
    void *ot;
} SFPThumbJob;

static SFPThumbJob sSFPThumbJobs[SFP_THUMB_MAX_INFLIGHT];   // game thread only

// The armv7 SDK stub lacks memset/strlcpy on some paths: plain loops.
static void SFPThumbJobClear(SFPThumbJob *j) {
    volatile uint8_t *b = (volatile uint8_t *)j;
    for (size_t i = 0; i < sizeof(*j); i++) b[i] = 0;
}
static SFPThumbJob *sSFPThumbCapturing = NULL;               // set during one of our renders

// Wanted queue: main thread adds/removes, game thread takes.
static pthread_mutex_t sSFPThumbLock = PTHREAD_MUTEX_INITIALIZER;
static NSMutableArray *sSFPThumbWanted = nil;    // [{id, ot}], newest last
static NSMutableSet *sSFPThumbBusy = nil;        // ids queued or in flight (main-thread view)

static void SFPThumbDelivered(NSString *tid, uint8_t *pixels, int w, int h);   // UI side, any thread

// Intrusive refcount release, same sequence the game uses (count at +4, weak list at +8).
static void SFPThumbRelease(void *p) {
    if (!p) return;
    int32_t *rc = (int32_t *)((uint8_t *)p + 4);
    if (OSAtomicAdd32Barrier(-1, rc) != 0) return;
    void *weak;
    while ((weak = *(void *volatile *)((uint8_t *)p + 8)) != NULL) {
        void (*f)(void *) = (void (*)(void *))(*(void ***)weak)[2];
        f(weak);
    }
    void (*dtor)(void *) = (void (*)(void *))(*(void ***)p)[1];
    dtor(p);
}

static void sfp_ThumbRender(void *p, void *arg) {
    // The provider's model node (+0x3c) is added to the render world unchecked (vf 0x1c ->
    // Group::addChild): null when the object's mesh has not loaded, which crashed at 0xcc0474
    // (2.6.11 report). Skip the pass: the picture comes out empty and the catalog asks the server.
    if (!p || !*(void **)((uint8_t *)p + 0x3c)) {
        SFPAddonBreadcrumb("buythumb", "skipped render: no model");
        return;
    }
    SFPThumbJob *job = NULL;
    for (int i = 0; i < SFP_THUMB_MAX_INFLIGHT; i++) {
        if (sSFPThumbJobs[i].provider == p && !sSFPThumbJobs[i].pixels) { job = &sSFPThumbJobs[i]; break; }
    }
    sSFPThumbCapturing = job;
    sOrigThumbRender(p, arg);
    sSFPThumbCapturing = NULL;
}

static void sfp_RttEnd(void *helper) {
    SFPThumbJob *job = sSFPThumbCapturing;
    if (job && helper && !job->pixels) {
        int w = ((int *)helper)[0], h = ((int *)helper)[1];
        if (w >= 8 && h >= 8 && w <= 1024 && h <= 1024) {
            uint8_t *buf = (uint8_t *)malloc((size_t)w * (size_t)h * 4);
            if (buf) {
                glPixelStorei(GL_PACK_ALIGNMENT, 1);
                glReadPixels(0, 0, w, h, GL_RGBA, GL_UNSIGNED_BYTE, buf);
                job->pixels = buf;
                job->w = w;
                job->h = h;
            }
        }
        sSFPThumbCapturing = NULL;
    }
    sOrigRttEnd(helper);
}

// Game thread, every frame.
static void SFPThumbTick(void) {
    if (!sSFPThumbsReady) return;
    CFAbsoluteTime now = CFAbsoluteTimeGetCurrent();
    int inflight = 0;
    for (int i = 0; i < SFP_THUMB_MAX_INFLIGHT; i++) {
        SFPThumbJob *j = &sSFPThumbJobs[i];
        if (!j->provider) continue;
        if (!j->pixels && !j->retry && now - j->t0 > SFP_THUMB_TIMEOUT_SEC) {
            // Stuck behind the serial bg loader: retry once later with a synchronous flush.
            SFPBuyTrace("thumb retry %s", j->tid);
            NSString *tid = [[NSString alloc] initWithUTF8String:j->tid];
            pthread_mutex_lock(&sSFPThumbLock);
            [sSFPThumbWanted insertObject:[NSDictionary dictionaryWithObjectsAndKeys:tid, @"id",
                                           [NSNumber numberWithUnsignedLong:(unsigned long)(uintptr_t)j->ot], @"ot",
                                           [NSNumber numberWithBool:YES], @"retry", nil] atIndex:0];
            pthread_mutex_unlock(&sSFPThumbLock);
            [tid release];
            SFPThumbRelease(j->provider);
            SFPThumbJobClear(j);
            continue;
        }
        if (j->pixels || now - j->t0 > SFP_THUMB_TIMEOUT_SEC) {
            NSString *tid = [[NSString alloc] initWithUTF8String:j->tid];
            if (!j->pixels) SFPBuyTrace("thumb timeout %s", j->tid);
            SFPThumbDelivered(tid, j->pixels, j->w, j->h);   // takes ownership of pixels (may be NULL)
            [tid release];
            SFPThumbRelease(j->provider);
            SFPThumbJobClear(j);
            continue;
        }
        // ThumbnailCache::Update clears the active bit every frame (stock widgets re-activate
        // while on screen); without this, the bg model load finishes but the render never runs.
        sSFPThumbActivate(j->provider);
        inflight++;
    }
    if (inflight >= SFP_THUMB_MAX_INFLIGHT) return;
    NSDictionary *want = nil;
    pthread_mutex_lock(&sSFPThumbLock);
    if ([sSFPThumbWanted count]) {
        want = [[sSFPThumbWanted lastObject] retain];   // most recently shown first
        [sSFPThumbWanted removeLastObject];
    }
    pthread_mutex_unlock(&sSFPThumbLock);
    if (!want) return;
    void *ot = (void *)(uintptr_t)[[want objectForKey:@"ot"] unsignedLongValue];
    NSString *tid = [want objectForKey:@"id"];
    SFPThumbJob *slot = NULL;
    for (int i = 0; i < SFP_THUMB_MAX_INFLIGHT; i++) if (!sSFPThumbJobs[i].provider) { slot = &sSFPThumbJobs[i]; break; }
    void *p = NULL;
    if (ot && slot) sSFPThumbRequest(&p, ot);
    if (!p || !slot) {
        SFPThumbDelivered(tid, NULL, 0, 0);
        [want release];
        return;
    }
    SFPThumbJobClear(slot);
    slot->provider = p;
    slot->t0 = now;
    slot->ot = ot;
    slot->retry = [[want objectForKey:@"retry"] boolValue] ? 1 : 0;
    {
        const char *src = [tid UTF8String] ?: "";
        size_t i = 0;
        for (; src[i] && i + 1 < sizeof(slot->tid); i++) slot->tid[i] = src[i];
        slot->tid[i] = 0;
    }
    // A provider that already holds a texture will not render again: ask for a re-render.
    if (*(void **)((uint8_t *)p + 0x0c) != NULL) {
        volatile uint32_t *flags = (volatile uint32_t *)((uint8_t *)p + 0x2c);
        *flags |= 4U;
    }
    sSFPThumbSetSize(p, SFP_THUMB_PX, SFP_THUMB_PX);
    sSFPThumbActivate(p);
    if (slot->retry) {
        uint8_t *cache = (uint8_t *)sSFPThumbCache();
        if (cache) cache[0x78] = 1;   // next update loads + renders pending thumbnails synchronously
    }
    [want release];
}

static int SFPInstallBuyThumbHooks(uintptr_t slide, SFPMSHookFunctionFn hookFn) {
    BOOL ok =
        SFPVerifyWords4(slide + SFP_THUMB_REQUEST_ADDR,  0xe92d40f0U, 0xe28d700cU, 0xe24dd010U, 0xe3044cb0U) &&
        SFPVerifyWords4(slide + SFP_THUMB_SETSIZE_ADDR,  0xe5801030U, 0xe5802034U, 0xe12fff1eU, 0xe92d40b0U) &&
        SFPVerifyWords4(slide + SFP_THUMB_ACTIVATE_ADDR, 0xe92d40b0U, 0xe28d7008U, 0xe1a04000U, 0xebfffa55U) &&
        SFPVerifyWords4(slide + SFP_THUMB_RENDER_ADDR,   0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24dd080U) &&
        SFPVerifyWords4(slide + SFP_THUMB_RTT_END_ADDR,  0xe92d40f0U, 0xe28d700cU, 0xe24dd00cU, 0xe1a04000U) &&
        SFPVerifyWords4(slide + SFP_THUMB_CACHE_ADDR,    0xe3030b9cU, 0xe34000baU, 0xe79f0000U, 0xe12fff1eU);
    if (!ok) {
        SFPAddonBreadcrumb("buycat", "thumbs SKIPPED: binary mismatch");
        return 0;
    }
    sSFPThumbRequest  = (SFPThumbRequestFn)(slide + SFP_THUMB_REQUEST_ADDR);
    sSFPThumbSetSize  = (SFPThumbSetSizeFn)(slide + SFP_THUMB_SETSIZE_ADDR);
    sSFPThumbActivate = (SFPThumbActivateFn)(slide + SFP_THUMB_ACTIVATE_ADDR);
    sSFPThumbCache    = (void *(*)(void))(slide + SFP_THUMB_CACHE_ADDR);
    hookFn((void *)(slide + SFP_THUMB_RTT_END_ADDR), (void *)sfp_RttEnd, (void **)&sOrigRttEnd);
    hookFn((void *)(slide + SFP_THUMB_RENDER_ADDR), (void *)sfp_ThumbRender, (void **)&sOrigThumbRender);
    sSFPThumbsReady = (sOrigRttEnd && sOrigThumbRender);
    return sSFPThumbsReady ? 2 : 0;
}

// Returns the number of hooks installed (0 when the binary does not match).
static int SFPInstallBuyCatalogHooks(uintptr_t slide, SFPMSHookFunctionFn hookFn) {
    sSFPBuyCatalogOn = SFPBuyCatalogEnabledPref();
    sSFPBuySlide = slide;
    BOOL ok =
        SFPVerifyWords4(slide + SFP_BUY_POPULATE_ADDR,  0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24dd0e8U) &&
        SFPVerifyWords4(slide + SFP_BUY_INV_POPULATE_ADDR, 0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24dd0a0U) &&
        SFPVerifyWords4(slide + SFP_BUY_ENUM_ADDR,      0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24dd048U) &&
        SFPVerifyWords4(slide + SFP_BUY_LIST_DTOR_ADDR, 0xe92d40f0U, 0xe28d700cU, 0xe92d0500U, 0xe1a08000U) &&
        SFPVerifyWords4(slide + SFP_BUY_ON_TAP_ADDR,    0xe92d40f0U, 0xe28d700cU, 0xe52d8004U, 0xe24dd01cU) &&
        SFPVerifyWords4(slide + SFP_BUY_UNLOCKED_ADDR,  0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24dd038U) &&
        SFPVerifyWords4(slide + SFP_BUY_COST_ADDR,      0xe92d4080U, 0xe1a0700dU, 0xe5900080U, 0xeb0dcf4fU) &&
        SFPVerifyWords4(slide + SFP_BUY_COST_SPLIT_ADDR, 0xe92d40f0U, 0xe28d700cU, 0xe52d8004U, 0xe24dd004U) &&
        SFPVerifyWords4(slide + SFP_BUY_NEWMGR_ADDR,    0xe92d40f0U, 0xe28d700cU, 0xe24dd004U, 0xe30f65bcU) &&
        SFPVerifyWords4(slide + SFP_BUY_MARK_SEEN_ADDR, 0xe5902068U, 0xe2809060U, 0xe1a03009U, 0xe3520000U) &&
        SFPVerifyWords4(slide + SFP_BUY_OBJDB_ADDR,      0xe92d4080U, 0xe1a0700dU, 0xebffffb9U, 0xe2400008U) &&
        SFPVerifyWords4(slide + SFP_BUY_GAMEINST_ADDR,   0xe30c03a0U, 0xe340012cU, 0xe79f0000U, 0xe12fff1eU) &&
        SFPVerifyWords4(slide + SFP_BUY_LIST_COUNT_ADDR, 0xe92d4090U, 0xe28d7004U, 0xe1a04000U, 0xe3a00000U) &&
        SFPVerifyWords4(slide + SFP_BUY_LIST_SYM_ADDR,   0xe92d4090U, 0xe28d7004U, 0xe24dd01cU, 0xe28d4004U) &&
        SFPVerifyWords4(slide + SFP_BUY_DB_FIND_ADDR,    0xe92d40f0U, 0xe28d700cU, 0xe52d8004U, 0xe1a06001U) &&
        SFPVerifyWords4(slide + SFP_BUY_EXT_MATCH_ADDR,  0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24dd01cU) &&
        SFPVerifyWords4(slide + SFP_BUY_INV_COUNT_ADDR,  0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24dd01cU) &&
        SFPVerifyWords4(slide + SFP_BUY_SURF_ENUM_ADDR,  0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24dd030U) &&
        SFPVerifyWords4(slide + SFP_BUY_SURF_TAP_ADDR,   0xe92d40f0U, 0xe28d700cU, 0xe52d8004U, 0xe24dd00cU) &&
        SFPVerifyWords4(slide + SFP_BUY_SURF_LOCKED_ADDR, 0xe92d40f0U, 0xe28d700cU, 0xe1a05000U, 0xe3a04001U) &&
        SFPVerifyWords4(slide + SFP_BUY_STARS_ADDR,       0xe92d40f0U, 0xe28d700cU, 0xe92d0500U, 0xe24dd024U);
    if (!ok) {
        SFPAddonBreadcrumb("buycat", "SKIPPED: binary mismatch");
        return 0;
    }
    sSFPBuyOnTap    = (SFPBuyOnTapFn)(slide + SFP_BUY_ON_TAP_ADDR);
    sSFPBuyUnlocked = (SFPBuyUnlockedFn)(slide + SFP_BUY_UNLOCKED_ADDR);
    sSFPBuyCost      = (SFPBuyCostFn)(slide + SFP_BUY_COST_ADDR);
    sSFPBuyCostSplit = (SFPBuyCostSplitFn)(slide + SFP_BUY_COST_SPLIT_ADDR);
    sSFPBuyNewMgr    = (void *(*)(void))(slide + SFP_BUY_NEWMGR_ADDR);
    sSFPBuyMarkSeen  = (void (*)(void *, uint32_t))(slide + SFP_BUY_MARK_SEEN_ADDR);
    sSFPBuyObjDb     = (void *(*)(void))(slide + SFP_BUY_OBJDB_ADDR);
    sSFPBuyGameInst  = (void *(*)(void))(slide + SFP_BUY_GAMEINST_ADDR);
    sSFPBuyListCount = (uint32_t (*)(void *))(slide + SFP_BUY_LIST_COUNT_ADDR);
    sSFPBuyListSym   = (uint32_t (*)(void *, uint32_t))(slide + SFP_BUY_LIST_SYM_ADDR);
    sSFPBuyDbFind    = (void *(*)(void *, uint32_t *))(slide + SFP_BUY_DB_FIND_ADDR);
    sSFPBuyExtMatch  = (int (*)(void *, void *))(slide + SFP_BUY_EXT_MATCH_ADDR);
    sSFPBuyInvCount  = (int (*)(void *, void *))(slide + SFP_BUY_INV_COUNT_ADDR);
    sSFPBuySurfTap    = (void (*)(void *, void *))(slide + SFP_BUY_SURF_TAP_ADDR);
    sSFPBuySurfAvailable = (int (*)(void *))(slide + SFP_BUY_SURF_LOCKED_ADDR);
    sSFPBuyShowsStars    = (int (*)(void *))(slide + SFP_BUY_STARS_ADDR);
    hookFn((void *)(slide + SFP_BUY_LIST_DTOR_ADDR), (void *)sfp_BuyListDtor, (void **)&sOrigBuyListDtor);
    hookFn((void *)(slide + SFP_BUY_ENUM_ADDR), (void *)sfp_BuyEnum, (void **)&sOrigBuyEnum);
    hookFn((void *)(slide + SFP_BUY_SURF_ENUM_ADDR), (void *)sfp_BuySurfEnum, (void **)&sOrigBuySurfEnum);
    hookFn((void *)(slide + SFP_BUY_INV_POPULATE_ADDR), (void *)sfp_BuyInvPopulate, (void **)&sOrigBuyInvPopulate);
    hookFn((void *)(slide + SFP_BUY_POPULATE_ADDR), (void *)sfp_BuyPopulate, (void **)&sOrigBuyPopulate);
    int n = (sOrigBuyPopulate && sOrigBuyEnum && sOrigBuyListDtor && sOrigBuyInvPopulate && sOrigBuySurfEnum) ? 5 : 0;
    SFPAddonBreadcrumb("buycat", n ? "hooks installed" : "hook install failed");
    if (n && SFPVerifyWords4(slide + SFP_BUY_PHONE_REFRESH_ADDR, 0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xed2d8b02U) &&
        SFPVerifyWords4(slide + SFP_BUY_PHONE_VIEWMODE_ADDR, 0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24dd030U)) {
        sSFPBuyPhoneViewMode = (void (*)(uint8_t *, uint32_t *))(slide + SFP_BUY_PHONE_VIEWMODE_ADDR);
        hookFn((void *)(slide + SFP_BUY_PHONE_REFRESH_ADDR), (void *)sfp_BuyPhoneRefresh, (void **)&sOrigBuyPhoneRefresh);
        if (sOrigBuyPhoneRefresh) n++;
    }
    if (n) n += SFPInstallBuyThumbHooks(slide, hookFn);
    return n;
}

// ============================================================================
// Catalog data (names + base prices from the server, cached on disk with ETag)
// ============================================================================
static NSDictionary *sSFPBuyNames = nil;   // typeid -> {n, s, lp, sp, lvl}; main thread only
static BOOL sSFPBuyFetching = NO;

static NSString *SFPBuyCachePath(void) {
    NSString *dir = [NSSearchPathForDirectoriesInDomains(NSCachesDirectory, NSUserDomainMask, YES) lastObject];
    return [dir stringByAppendingPathComponent:@"sfp_buy_catalog.json"];
}

// Any thread. Retained typeid -> info dictionary, nil if the data is not a catalog.
static NSDictionary *SFPBuyNewNames(NSData *data) {
    if (![data length]) return nil;
    NSDictionary *out = nil;
    @autoreleasepool {
        id json = [NSJSONSerialization JSONObjectWithData:data options:0 error:NULL];
        NSDictionary *items = [json isKindOfClass:[NSDictionary class]] ? [json objectForKey:@"items"] : nil;
        if ([items isKindOfClass:[NSDictionary class]]) {
#ifdef SFP_BUY_LITE
            // Prices come from the game; keep only what the cells show (about 7,000 items).
            NSMutableDictionary *small = [[NSMutableDictionary alloc] initWithCapacity:[items count]];
            for (NSString *tid in items) {
                NSDictionary *info = [items objectForKey:tid];
                if (![info isKindOfClass:[NSDictionary class]]) continue;
                id n = [info objectForKey:@"n"], lvl = [info objectForKey:@"lvl"], ic = [info objectForKey:@"ic"];
                [small setObject:[NSDictionary dictionaryWithObjectsAndKeys:n ?: @"", @"n",
                                  lvl ?: [NSNumber numberWithInt:0], @"lvl", ic, @"ic", nil] forKey:tid];
            }
            out = small;
#else
            out = [items retain];
#endif
        }
    }
    return out;
}

// Main thread; takes ownership.
static void SFPBuySetNames(NSDictionary *names) {
    if (!names) return;
    [sSFPBuyNames release];
    sSFPBuyNames = names;
}

static void SFPBuyRequestCatalog(void (^done)(void)) {
    NSString *base = SFPBuyServerBase();
    NSURL *url = [base length] ? [NSURL URLWithString:[base stringByAppendingString:@"/private/buy-catalog"]] : nil;
    if (!url) { sSFPBuyFetching = NO; return; }
    // Looked up at run time: iOS 5-6 have these classes in Foundation, later versions in CFNetwork.
    NSMutableURLRequest *req = [objc_getClass("NSMutableURLRequest") requestWithURL:url
                                                       cachePolicy:NSURLRequestReloadIgnoringLocalCacheData
                                                   timeoutInterval:20.0];
    NSString *etag = [[NSUserDefaults standardUserDefaults] stringForKey:@"sfp_buy_catalog_etag"];
    if (etag && sSFPBuyNames) [req setValue:etag forHTTPHeaderField:@"If-None-Match"];
    void (^doneCopy)(void) = [done copy];
    SFPBuyHTTPGet(req, ^(NSInteger code, NSString *newTag, NSData *data) {
        NSDictionary *names = (code == 200) ? SFPBuyNewNames(data) : nil;
        if (names) [data writeToFile:SFPBuyCachePath() atomically:YES];
        dispatch_async(dispatch_get_main_queue(), ^{
            sSFPBuyFetching = NO;
            if (names) {
                SFPBuySetNames(names);
                if (newTag) [[NSUserDefaults standardUserDefaults] setObject:newTag forKey:@"sfp_buy_catalog_etag"];
                if (doneCopy) doneCopy();
            }
            [doneCopy release];
        });
    });
}

// Main thread: names from the disk cache, then the server's if they changed.
static void SFPBuyFetchCatalog(void (^done)(void)) {
    if (sSFPBuyFetching) return;
    sSFPBuyFetching = YES;
#ifdef SFP_BUY_LITE
    void (^doneCopy)(void) = [done copy];
    dispatch_async(dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_LOW, 0), ^{
        NSDictionary *names = SFPBuyNewNames([NSData dataWithContentsOfFile:SFPBuyCachePath()]);
        dispatch_async(dispatch_get_main_queue(), ^{
            if (names) {
                SFPBuySetNames(names);
                if (doneCopy) doneCopy();
            }
            SFPBuyRequestCatalog(doneCopy);
            [doneCopy release];
        });
    });
#else
    SFPBuySetNames(SFPBuyNewNames([NSData dataWithContentsOfFile:SFPBuyCachePath()]));
    SFPBuyRequestCatalog(done);
#endif
}

static NSString *SFPBuyPrettyId(NSString *tid) {
    NSString *s = [tid hasPrefix:@"OBJECT_"] ? [tid substringFromIndex:7] : tid;
    return [[[s stringByReplacingOccurrencesOfString:@"_" withString:@" "] lowercaseString] capitalizedString];
}

static NSString *SFPBuyGroupedInt(long v) {
    static NSNumberFormatter *fmt = nil;
    if (!fmt) {
        fmt = [[NSNumberFormatter alloc] init];
        [fmt setNumberStyle:NSNumberFormatterDecimalStyle];
    }
    return [fmt stringFromNumber:[NSNumber numberWithLong:v]];
}

static NSString *SFPBuyPriceText(NSDictionary *info, NSArray *gp) {
    long s = [[info objectForKey:@"s"] longValue], lp = [[info objectForKey:@"lp"] longValue];
    long sp = [[info objectForKey:@"sp"] longValue];
    if ([gp count] == 3) {
        s = [[gp objectAtIndex:0] longValue];
        lp = [[gp objectAtIndex:1] longValue];
        sp = [[gp objectAtIndex:2] longValue];
    }
    NSMutableArray *parts = [NSMutableArray array];
    if (s > 0) [parts addObject:[@"§" stringByAppendingString:SFPBuyGroupedInt(s)]];
    if (lp > 0) [parts addObject:[NSString stringWithFormat:@"%@ LP", SFPBuyGroupedInt(lp)]];
    if (sp > 0) [parts addObject:[NSString stringWithFormat:@"%@ SP", SFPBuyGroupedInt(sp)]];
    return [parts count] ? [parts componentsJoinedByString:@" + "] : @"Free";
}

// ============================================================================
// Picture cache (UI side): memory NSCache + PNGs in Caches/<SFP_THUMB_DIR>
// ============================================================================
static NSCache *sSFPThumbMem = nil;
static NSMutableSet *sSFPThumbFailed = nil;      // rendered nothing this session; don't retry
static dispatch_queue_t sSFPThumbIO = NULL;
static NSString *const kSFPThumbReadyNote = @"SFPBuyThumbReady";

static void SFPThumbInit(void) {
    if (sSFPThumbMem) return;
    sSFPThumbMem = [objc_getClass("NSCache") new];   // moved between frameworks, like NSURLRequest
    [sSFPThumbMem setCountLimit:SFP_THUMB_MEM_COUNT];
    sSFPThumbFailed = [[NSMutableSet alloc] init];
    sSFPThumbIO = dispatch_queue_create("sfp.buy.thumbs", DISPATCH_QUEUE_SERIAL);
    pthread_mutex_lock(&sSFPThumbLock);
    if (!sSFPThumbWanted) sSFPThumbWanted = [[NSMutableArray alloc] init];
    if (!sSFPThumbBusy) sSFPThumbBusy = [[NSMutableSet alloc] init];
    pthread_mutex_unlock(&sSFPThumbLock);
}

static NSString *SFPThumbPath(NSString *tid) {
    static NSString *dir = nil;
    if (!dir) {
        NSString *caches = [NSSearchPathForDirectoriesInDomains(NSCachesDirectory, NSUserDomainMask, YES) lastObject];
        dir = [[caches stringByAppendingPathComponent:SFP_THUMB_DIR] retain];
        [[NSFileManager defaultManager] createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:nil error:NULL];
    }
    NSMutableString *safe = [NSMutableString stringWithCapacity:[tid length]];
    for (NSUInteger i = 0; i < [tid length]; i++) {
        unichar c = [tid characterAtIndex:i];
        BOOL ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '-';
        [safe appendFormat:@"%C", (unichar)(ok ? c : '_')];
    }
    return [dir stringByAppendingPathComponent:[safe stringByAppendingPathExtension:@"png"]];
}

// Retained. -initWithData:scale: is iOS 6+, so set the scale through the CGImage.
static UIImage *SFPThumbNewImage(NSData *data) {
    UIImage *raw = [[UIImage alloc] initWithData:data];
    CGImageRef cg = [raw CGImage];
    UIImage *img = cg ? [[UIImage alloc] initWithCGImage:cg scale:SFP_THUMB_SCALE orientation:UIImageOrientationUp] : nil;
    [raw release];
    return img;
}

static NSMutableSet *sSFPThumbServerTried = nil;   // main thread: keys already asked of the server
static void SFPThumbFetchServer(NSString *key);

#ifdef SFP_BUY_LITE
#define SFP_THUMB_ALPHA kCGImageAlphaNoneSkipLast
#else
#define SFP_THUMB_ALPHA kCGImageAlphaPremultipliedLast
#endif
// RGBA bottom-up pixels (ownership taken) -> UIImage + PNG on disk; then notify on main.
static void SFPThumbDelivered(NSString *tid, uint8_t *pixels, int w, int h) {
    NSString *key = [tid copy];
    dispatch_async(sSFPThumbIO, ^{
        UIImage *img = nil;
        if (pixels && w > 0 && h > 0) {
            size_t row = (size_t)w * 4;
            uint8_t *flip = (uint8_t *)malloc(row * (size_t)h);
            if (flip) {
                for (int y = 0; y < h; y++) {
                    uint8_t *dst = flip + (size_t)y * row, *src = pixels + (size_t)(h - 1 - y) * row;
#ifdef SFP_BUY_LITE
                    // Flatten onto white: opaque pictures cost no blending on old GPUs.
                    for (size_t x = 0; x < row; x += 4) {
                        unsigned add = 255U - src[x + 3];
                        for (int c = 0; c < 3; c++) {
                            unsigned v = src[x + c] + add;
                            dst[x + c] = (uint8_t)(v > 255U ? 255U : v);
                        }
                        dst[x + 3] = 255;
                    }
#else
                    for (size_t x = 0; x < row; x++) dst[x] = src[x];
#endif
                }
                CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
                CGContextRef ctx = CGBitmapContextCreate(flip, (size_t)w, (size_t)h, 8, row, cs,
                                                         SFP_THUMB_ALPHA | kCGBitmapByteOrder32Big);
                CGImageRef cg = ctx ? CGBitmapContextCreateImage(ctx) : NULL;
                if (cg) {
                    img = [UIImage imageWithCGImage:cg scale:SFP_THUMB_SCALE orientation:UIImageOrientationUp];
                    [UIImagePNGRepresentation(img) writeToFile:SFPThumbPath(key) atomically:YES];
                    CGImageRelease(cg);
                }
                if (ctx) CGContextRelease(ctx);
                CGColorSpaceRelease(cs);
                free(flip);
            }
        }
        if (pixels) free(pixels);
        [img retain];
        dispatch_async(dispatch_get_main_queue(), ^{
            if (!img && ![sSFPThumbServerTried containsObject:key]) {
                SFPBuyTrace("thumb none %s -> server", [key UTF8String]);
                SFPThumbFetchServer(key);   // stays busy; finishes (ok or failed) there
                [key release];
                return;
            }
            pthread_mutex_lock(&sSFPThumbLock);
            [sSFPThumbBusy removeObject:key];
            pthread_mutex_unlock(&sSFPThumbLock);
            if (img) [sSFPThumbMem setObject:img forKey:key];
            else [sSFPThumbFailed addObject:key];
            SFPBuyTrace("thumb %s %s", img ? "ok" : "none", [key UTF8String]);
            [[NSNotificationCenter defaultCenter] postNotificationName:kSFPThumbReadyNote object:key];
            [img release];
            [key release];
        });
    });
}

// Main thread: pictures the device can't render (surface textures, prebuilt object icons)
// come from the server as PNGs.
static void SFPThumbFetchServer(NSString *key) {
    if (!sSFPThumbServerTried) sSFPThumbServerTried = [[NSMutableSet alloc] init];
    [sSFPThumbServerTried addObject:key];
    NSString *base = SFPBuyServerBase();
    NSURL *url = [base length] ? [NSURL URLWithString:[NSString stringWithFormat:@"%@/private/buy-thumb/%@.png", base,
                                  [key stringByAddingPercentEscapesUsingEncoding:NSUTF8StringEncoding]]] : nil;
    void (^finish)(UIImage *) = ^(UIImage *img) {
        pthread_mutex_lock(&sSFPThumbLock);
        [sSFPThumbBusy removeObject:key];
        pthread_mutex_unlock(&sSFPThumbLock);
        if (img) [sSFPThumbMem setObject:img forKey:key];
        else [sSFPThumbFailed addObject:key];
        SFPBuyTrace("thumb %s %s (server)", img ? "ok" : "none", [key UTF8String]);
        [[NSNotificationCenter defaultCenter] postNotificationName:kSFPThumbReadyNote object:key];
    };
    if (!url) { finish(nil); return; }
    NSURLRequest *req = [objc_getClass("NSURLRequest") requestWithURL:url cachePolicy:NSURLRequestUseProtocolCachePolicy
                                     timeoutInterval:20.0];
    [key retain];
    void (^fin)(UIImage *) = [finish copy];
    SFPBuyHTTPGet(req, ^(NSInteger code, NSString *etag, NSData *data) {
        UIImage *img = (code == 200 && [data length]) ? SFPThumbNewImage(data) : nil;
        if (img) [data writeToFile:SFPThumbPath(key) atomically:YES];
        dispatch_async(dispatch_get_main_queue(), ^{
            fin(img);
            [img release];
            [fin release];
            [key release];
        });
    });
}

// Main thread. Returns the cached picture, or nil after starting a disk load / game render
// (or, for a build-mode surface, a server fetch).
static UIImage *SFPThumbFor(NSString *tid, void *ot, BOOL surface) {
    if (![tid length] || !sSFPThumbsReady) return nil;
    SFPThumbInit();
    UIImage *img = [sSFPThumbMem objectForKey:tid];
    if (img || [sSFPThumbFailed containsObject:tid]) return img;
    pthread_mutex_lock(&sSFPThumbLock);
    BOOL busy = [sSFPThumbBusy containsObject:tid];
    if (!busy) [sSFPThumbBusy addObject:tid];
    pthread_mutex_unlock(&sSFPThumbLock);
    if (busy) return nil;
    NSString *key = [tid copy];
    NSNumber *otNum = [[NSNumber alloc] initWithUnsignedLong:(unsigned long)(uintptr_t)ot];
    dispatch_async(sSFPThumbIO, ^{
        NSData *png = [NSData dataWithContentsOfFile:SFPThumbPath(key)];
        UIImage *disk = png ? SFPThumbNewImage(png) : nil;
        dispatch_async(dispatch_get_main_queue(), ^{
            if (disk) {
                [sSFPThumbMem setObject:disk forKey:key];
                pthread_mutex_lock(&sSFPThumbLock);
                [sSFPThumbBusy removeObject:key];
                pthread_mutex_unlock(&sSFPThumbLock);
                [[NSNotificationCenter defaultCenter] postNotificationName:kSFPThumbReadyNote object:key];
            } else if (surface) {
                SFPThumbFetchServer(key);
            } else {
                pthread_mutex_lock(&sSFPThumbLock);
                [sSFPThumbWanted addObject:[NSDictionary dictionaryWithObjectsAndKeys:key, @"id", otNum, @"ot", nil]];
                pthread_mutex_unlock(&sSFPThumbLock);
            }
            [disk release];
            [key release];
            [otNum release];
        });
    });
    return nil;
}

// Main thread: a card scrolled away before its render started.
static void SFPThumbUnwant(NSString *tid) {
    if (![tid length] || !sSFPThumbWanted) return;
    pthread_mutex_lock(&sSFPThumbLock);
    for (NSInteger i = (NSInteger)[sSFPThumbWanted count] - 1; i >= 0; i--) {
        if ([[[sSFPThumbWanted objectAtIndex:(NSUInteger)i] objectForKey:@"id"] isEqualToString:tid]) {
            [sSFPThumbWanted removeObjectAtIndex:(NSUInteger)i];
            [sSFPThumbBusy removeObject:tid];
            break;
        }
    }
    pthread_mutex_unlock(&sSFPThumbLock);
}

// ============================================================================
// Search + sort (UI side, main thread)
// ============================================================================
// The game re-lists the open category after every placement: YES when b is that same category again,
// so the UI can keep its scroll position (the inventory may have lost one kind of item).
static BOOL SFPBuySameCategory(NSArray *a, NSArray *b) {
    NSUInteger na = [a count], nb = [b count];
    if (!na || !nb || na > nb + 1 || nb > na + 1) return NO;
    return [[[a objectAtIndex:0] objectForKey:@"id"] isEqual:[[b objectAtIndex:0] objectForKey:@"id"]] ||
           [[[a lastObject] objectForKey:@"id"] isEqual:[[b lastObject] objectForKey:@"id"]];
}

// iPhone: the items page is a panel on the right of the screen (published_iphone layout
// hud_store_home_items, design size 480x320): panel from x = 47%, header with the way back at
// y 8..38, list from y 47 to 6 above the bottom edge. Ours covers the list and nothing else.
static CGRect SFPBuyPhoneFrame(CGFloat W, CGFloat H) {
    CGFloat s = H / 320.0f, x = floorf(W * 0.47f + 6.0f * s), y = floorf(43.0f * s);
    return CGRectMake(x, y, floorf(W - 6.0f * s) - x, floorf(H - 3.0f * s) - y);
}

enum { SFPBuySortGame = 0, SFPBuySortPriceLow, SFPBuySortPriceHigh, SFPBuySortName, SFPBuySortLevel, SFPBuySortStars,
       SFPBuySortCount };

static NSString *SFPBuySortTitle(int mode) {
    switch (mode) {
        case SFPBuySortPriceLow:  return @"Lowest Price";
        case SFPBuySortPriceHigh: return @"Highest Price";
        case SFPBuySortName:      return @"Name (A-Z)";
        case SFPBuySortLevel:     return @"Unlock Level";
        case SFPBuySortStars:     return @"Best Quality";
        default:                  return @"Featured";
    }
}

static NSString *SFPBuyItemName(NSDictionary *item) {
    NSString *tid = [item objectForKey:@"id"];
    NSString *n = [[sSFPBuyNames objectForKey:tid] objectForKey:@"n"];
    return [n length] ? n : SFPBuyPrettyId(tid);
}

// Simoleons first (by amount), then LP, then SP prices; the game's own price when it gave one.
static void SFPBuyItemPrice(NSDictionary *item, int *tier, long *amount) {
    NSDictionary *info = [sSFPBuyNames objectForKey:[item objectForKey:@"id"]];
    long s = [[info objectForKey:@"s"] longValue], lp = [[info objectForKey:@"lp"] longValue];
    long sp = [[info objectForKey:@"sp"] longValue];
    NSArray *gp = [item objectForKey:@"gp"];
    if ([gp count] == 3) {
        s = [[gp objectAtIndex:0] longValue];
        lp = [[gp objectAtIndex:1] longValue];
        sp = [[gp objectAtIndex:2] longValue];
    }
    if (sp > 0)      { *tier = 2; *amount = sp; }
    else if (lp > 0) { *tier = 1; *amount = lp; }
    else             { *tier = 0; *amount = s; }
}

static NSArray *SFPBuyFilterSort(NSArray *items, NSString *query, int mode) {
    NSMutableArray *out = [NSMutableArray arrayWithCapacity:[items count]];
    NSMutableArray *order = [NSMutableArray arrayWithCapacity:[items count]];
    NSString *q = [query stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceCharacterSet]];
    NSStringCompareOptions opts = NSCaseInsensitiveSearch | NSDiacriticInsensitiveSearch;
    NSUInteger i = 0;
    for (NSDictionary *item in items) {
        NSUInteger pos = i++;
        if ([q length]) {
            NSString *n = SFPBuyItemName(item);
            if ([n rangeOfString:q options:opts].location == NSNotFound &&
                [[item objectForKey:@"id"] rangeOfString:q options:opts].location == NSNotFound) continue;
        }
        [out addObject:item];
        [order addObject:[NSNumber numberWithUnsignedInteger:pos]];
    }
    if (mode == SFPBuySortGame || [out count] < 2) return out;
    // Sort indices so ties keep the game's order.
    NSUInteger n = [out count];
    NSMutableArray *idx = [NSMutableArray arrayWithCapacity:n];
    for (NSUInteger k = 0; k < n; k++) [idx addObject:[NSNumber numberWithUnsignedInteger:k]];
    [idx sortUsingComparator:^NSComparisonResult(NSNumber *a, NSNumber *b) {
        NSDictionary *x = [out objectAtIndex:[a unsignedIntegerValue]], *y = [out objectAtIndex:[b unsignedIntegerValue]];
        NSComparisonResult r = NSOrderedSame;
        if (mode == SFPBuySortName) {
            r = [SFPBuyItemName(x) localizedCaseInsensitiveCompare:SFPBuyItemName(y)];
        } else if (mode == SFPBuySortStars) {
            int qx = [[x objectForKey:@"q"] intValue], qy = [[y objectForKey:@"q"] intValue];
            r = qx > qy ? NSOrderedAscending : (qx < qy ? NSOrderedDescending : NSOrderedSame);
        } else if (mode == SFPBuySortLevel) {
            long lx = [[[sSFPBuyNames objectForKey:[x objectForKey:@"id"]] objectForKey:@"lvl"] longValue];
            long ly = [[[sSFPBuyNames objectForKey:[y objectForKey:@"id"]] objectForKey:@"lvl"] longValue];
            r = lx < ly ? NSOrderedAscending : (lx > ly ? NSOrderedDescending : NSOrderedSame);
        } else {
            int tx, ty; long ax, ay;
            SFPBuyItemPrice(x, &tx, &ax);
            SFPBuyItemPrice(y, &ty, &ay);
            if (tx != ty) r = tx < ty ? NSOrderedAscending : NSOrderedDescending;
            else if (ax != ay) r = ax < ay ? NSOrderedAscending : NSOrderedDescending;
            if (mode == SFPBuySortPriceHigh) r = (NSComparisonResult)(-(NSInteger)r);
        }
        if (r != NSOrderedSame) return r;
        NSUInteger ox = [[order objectAtIndex:[a unsignedIntegerValue]] unsignedIntegerValue];
        NSUInteger oy = [[order objectAtIndex:[b unsignedIntegerValue]] unsignedIntegerValue];
        return ox < oy ? NSOrderedAscending : (ox > oy ? NSOrderedDescending : NSOrderedSame);
    }];
    NSMutableArray *sorted = [NSMutableArray arrayWithCapacity:n];
    for (NSNumber *k in idx) [sorted addObject:[out objectAtIndex:[k unsignedIntegerValue]]];
    return sorted;
}
