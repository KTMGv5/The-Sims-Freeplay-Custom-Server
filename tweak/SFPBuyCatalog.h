/*
 * SFPBuyCatalog.h - native (UICollectionView) buy-mode catalog for SFPPrivateAddons.
 * Included once by SFPPrivateAddons.m (static functions, MRC, armv7, iOS 8+).
 *
 * Why: the stock BuildModeList builds one full "build_mode_layout" card widget per item
 * at category open and keeps all of them in the scene, so big categories (Living room has
 * hundreds of items) lag. The buy categories are filled by 0x004aa678(list, mask[2], flag),
 * which asks 0x004ab720 for the sorted ObjectType* vector and then builds a card for each.
 * We let it run unchanged, but when 0x004ab720 returns inside our populate we copy the
 * vector and empty it (end = begin), so the game builds no cards; the copied list (exact
 * same filter and order) is shown in a UICollectionView that only creates visible cells.
 * A tap calls the card's own handler 0x004acd7c(list, ObjectType*, 0) on the game thread,
 * which shows the locked popup or starts StatePlacement.
 * (0x004ac368 is the Inventory variant of populate and is left alone.)
 *
 * Threading: populate, the list destructor and the game tick run on the game's Run Loop
 * thread; UIKit work is dispatched to the main thread. A generation counter invalidates
 * taps that were queued for a list that has since been rebuilt or destroyed.
 *
 * RE notes: data/re/buymode/NOTES.md (all addresses unslid, SIMS3_UNIVERSAL 5.26.1).
 */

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
        {
            char chain[480];
            SFPBuyChainString(list, chain, sizeof(chain));
            SFPBuyTrace("populate list=%p gen=%d mask=%08x/%08x flag=%d enum=%d items=%u chain=%s", list, (int)gen,
                        (unsigned)mask[0], (unsigned)mask[1], flag, (int)sSFPBuyEnumRan, (unsigned)[items count], chain);
        }
        if (!sSFPBuyEnumRan) {
            // Special tabs (e.g. specials/social) build their cards another way: stock UI.
            sSFPBuyList = NULL;
            SFPBuyCatalogPostVisible(NO, gen);
            SFPAddonBreadcrumb("buycat", "populate: special tab, stock list");
            return;
        }
        sSFPBuyList = list;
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
        sSFPBuyLastVisible = -1;
        { int d = SFPBuyToolDepth(list); if (d >= 0 && (sSFPBuyBaseTools < 0 || d < sSFPBuyBaseTools)) sSFPBuyBaseTools = d; }
        SFPBuyTrace("inventory list=%p gen=%d mask=%08x/%08x items=%u", list, (int)gen, (unsigned)m0, (unsigned)m1,
                    (unsigned)[items count]);
        SFPBuyCatalogPostItems(items, gen);
    }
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
        char chain[480];
        SFPBuyChainString(list, chain, sizeof(chain));
        SFPBuyTrace("tick vis=%d busy=%d tools=%d/%d gen=%d chain=%s", (int)vis, (int)busy, depth, sSFPBuyBaseTools,
                    (int)gen, chain);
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
#define SFP_THUMB_PX            160            // rendered size (iPad retina card ~80 pt)
#define SFP_THUMB_MAX_INFLIGHT  4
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
    if (n) n += SFPInstallBuyThumbHooks(slide, hookFn);
    return n;
}

// ============================================================================
// Catalog data (names + base prices from the server, cached on disk with ETag)
// ============================================================================
static NSDictionary *sSFPBuyNames = nil;   // typeid -> {n, s, lp, sp, lvl}; main thread only
static BOOL sSFPBuyFetching = NO;

static NSString *SFPBuyCachePath(void) {
    NSString *dir = [NSSearchPathForDirectoriesInDomains(NSCachesDirectory, NSUserDomainMask, YES) firstObject];
    return [dir stringByAppendingPathComponent:@"sfp_buy_catalog.json"];
}

static BOOL SFPBuyLoadCatalogData(NSData *data) {
    if (!data) return NO;
    id json = [NSJSONSerialization JSONObjectWithData:data options:0 error:NULL];
    NSDictionary *items = [json isKindOfClass:[NSDictionary class]] ? [json objectForKey:@"items"] : nil;
    if (![items isKindOfClass:[NSDictionary class]]) return NO;
    [sSFPBuyNames release];
    sSFPBuyNames = [items retain];
    return YES;
}

static void SFPBuyFetchCatalog(void (^done)(void)) {
    if (!sSFPBuyNames) SFPBuyLoadCatalogData([NSData dataWithContentsOfFile:SFPBuyCachePath()]);
    if (sSFPBuyFetching) return;
    NSString *base = [[SFPHost() serverURL] description];
    if ([base length] == 0) return;
    while ([base hasSuffix:@"/"]) base = [base substringToIndex:[base length] - 1];
    NSURL *url = [NSURL URLWithString:[base stringByAppendingString:@"/private/buy-catalog"]];
    if (!url) return;
    sSFPBuyFetching = YES;
    NSMutableURLRequest *req = [NSMutableURLRequest requestWithURL:url
                                                       cachePolicy:NSURLRequestReloadIgnoringLocalCacheData
                                                   timeoutInterval:20.0];
    NSString *etag = [[NSUserDefaults standardUserDefaults] stringForKey:@"sfp_buy_catalog_etag"];
    if (etag && sSFPBuyNames) [req setValue:etag forHTTPHeaderField:@"If-None-Match"];
    void (^doneCopy)(void) = [done copy];
    NSURLSessionDataTask *task = [[NSURLSession sharedSession] dataTaskWithRequest:req
        completionHandler:^(NSData *data, NSURLResponse *resp, NSError *err) {
            NSInteger code = [resp isKindOfClass:[NSHTTPURLResponse class]] ? [(NSHTTPURLResponse *)resp statusCode] : 0;
            NSString *newTag = [resp isKindOfClass:[NSHTTPURLResponse class]]
                ? [[(NSHTTPURLResponse *)resp allHeaderFields] objectForKey:@"Etag"] : nil;
            dispatch_async(dispatch_get_main_queue(), ^{
                sSFPBuyFetching = NO;
                if (!err && code == 200 && SFPBuyLoadCatalogData(data)) {
                    [data writeToFile:SFPBuyCachePath() atomically:YES];
                    if (newTag) [[NSUserDefaults standardUserDefaults] setObject:newTag forKey:@"sfp_buy_catalog_etag"];
                    if (doneCopy) doneCopy();
                }
                [doneCopy release];
            });
        }];
    [task resume];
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
// Picture cache (UI side): memory NSCache + PNGs in Caches/sfp_buy_thumbs_v1
// ============================================================================
static NSCache *sSFPThumbMem = nil;
static NSMutableSet *sSFPThumbFailed = nil;      // rendered nothing this session; don't retry
static dispatch_queue_t sSFPThumbIO = NULL;
static NSString *const kSFPThumbReadyNote = @"SFPBuyThumbReady";

static void SFPThumbInit(void) {
    if (sSFPThumbMem) return;
    sSFPThumbMem = [[NSCache alloc] init];
    [sSFPThumbMem setCountLimit:400];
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
        NSString *caches = [NSSearchPathForDirectoriesInDomains(NSCachesDirectory, NSUserDomainMask, YES) firstObject];
        dir = [[caches stringByAppendingPathComponent:@"sfp_buy_thumbs_v1"] retain];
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

static NSMutableSet *sSFPThumbServerTried = nil;   // main thread: keys already asked of the server
static void SFPThumbFetchServer(NSString *key);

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
                    for (size_t x = 0; x < row; x++) dst[x] = src[x];
                }
                CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
                CGContextRef ctx = CGBitmapContextCreate(flip, (size_t)w, (size_t)h, 8, row, cs,
                                                         kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big);
                CGImageRef cg = ctx ? CGBitmapContextCreateImage(ctx) : NULL;
                if (cg) {
                    img = [UIImage imageWithCGImage:cg scale:2.0f orientation:UIImageOrientationUp];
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
    NSString *base = [[SFPHost() serverURL] description];
    while ([base hasSuffix:@"/"]) base = [base substringToIndex:[base length] - 1];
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
    NSURLRequest *req = [NSURLRequest requestWithURL:url cachePolicy:NSURLRequestUseProtocolCachePolicy
                                     timeoutInterval:20.0];
    [key retain];
    void (^fin)(UIImage *) = [finish copy];
    NSURLSessionDataTask *task = [[NSURLSession sharedSession] dataTaskWithRequest:req
        completionHandler:^(NSData *data, NSURLResponse *resp, NSError *err) {
            NSInteger code = [resp isKindOfClass:[NSHTTPURLResponse class]] ? [(NSHTTPURLResponse *)resp statusCode] : 0;
            UIImage *img = (!err && code == 200 && [data length]) ? [[UIImage alloc] initWithData:data scale:2.0f] : nil;
            if (img) [data writeToFile:SFPThumbPath(key) atomically:YES];
            dispatch_async(dispatch_get_main_queue(), ^{
                fin(img);
                [img release];
                [fin release];
                [key release];
            });
        }];
    [task resume];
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
        UIImage *disk = png ? [[UIImage alloc] initWithData:png scale:2.0f] : nil;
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
// Seasonal theme (picked in /admin, read from /private/store-theme when buy mode opens)
// ============================================================================
static UIColor *sSFPThemeBg = nil, *sSFPThemeCard = nil, *sSFPThemeBorder = nil;
static UIColor *sSFPThemeAccent = nil, *sSFPThemeText = nil;
static NSString *sSFPThemeId = nil, *sSFPThemeBanner = nil;
static NSArray *sSFPThemeFall = nil;
static BOOL sSFPThemeFetching = NO;
static CFAbsoluteTime sSFPThemeFetchedAt = 0;
static NSString *const kSFPThemeChangedNote = @"SFPBuyThemeChanged";

static UIColor *SFPThemeColor(id hex, float r, float g, float b) {
    unsigned v = 0;
    if ([hex isKindOfClass:[NSString class]] && [(NSString *)hex length] == 7 && [(NSString *)hex hasPrefix:@"#"] &&
        [[NSScanner scannerWithString:[(NSString *)hex substringFromIndex:1]] scanHexInt:&v]) {
        r = ((v >> 16) & 0xff) / 255.0f; g = ((v >> 8) & 0xff) / 255.0f; b = (v & 0xff) / 255.0f;
    }
    return [[UIColor colorWithRed:r green:g blue:b alpha:1.0f] retain];
}

static void SFPThemeApply(NSDictionary *t) {
    [sSFPThemeBg release];     sSFPThemeBg     = SFPThemeColor([t objectForKey:@"bg"], 0.20f, 0.64f, 0.80f);
    [sSFPThemeCard release];   sSFPThemeCard   = SFPThemeColor([t objectForKey:@"card"], 1.0f, 1.0f, 1.0f);
    [sSFPThemeBorder release]; sSFPThemeBorder = SFPThemeColor([t objectForKey:@"border"], 0.80f, 0.86f, 0.92f);
    [sSFPThemeAccent release]; sSFPThemeAccent = SFPThemeColor([t objectForKey:@"accent"], 0.10f, 0.50f, 0.20f);
    [sSFPThemeText release];   sSFPThemeText   = SFPThemeColor([t objectForKey:@"text"], 0.13f, 0.20f, 0.30f);
    id tid = [t objectForKey:@"id"], banner = [t objectForKey:@"banner"], fall = [t objectForKey:@"fall"];
    [sSFPThemeId release];     sSFPThemeId     = [([tid isKindOfClass:[NSString class]] ? tid : @"default") copy];
    [sSFPThemeBanner release]; sSFPThemeBanner = [([banner isKindOfClass:[NSString class]] ? banner : @"") copy];
    NSMutableArray *glyphs = [NSMutableArray array];
    if ([fall isKindOfClass:[NSArray class]]) {
        for (id g in (NSArray *)fall) {
            if ([g isKindOfClass:[NSString class]] && [(NSString *)g length] && [(NSString *)g length] <= 4 && [glyphs count] < 3)
                [glyphs addObject:g];
        }
    }
    [sSFPThemeFall release];   sSFPThemeFall   = [glyphs copy];
}

static void SFPThemeInit(void) {
    if (sSFPThemeBg) return;
    NSDictionary *saved = [[NSUserDefaults standardUserDefaults] dictionaryForKey:@"sfp_buy_theme"];
    SFPThemeApply(saved ?: [NSDictionary dictionary]);
}

// At most once a minute; the last theme is kept on disk so the strip opens themed offline.
static void SFPThemeRefresh(void) {
    SFPThemeInit();
    if (sSFPThemeFetching || (sSFPThemeFetchedAt > 0 && CFAbsoluteTimeGetCurrent() - sSFPThemeFetchedAt < 60.0)) return;
    NSString *base = [[SFPHost() serverURL] description];
    if ([base length] == 0) return;
    while ([base hasSuffix:@"/"]) base = [base substringToIndex:[base length] - 1];
    NSURL *url = [NSURL URLWithString:[base stringByAppendingString:@"/private/store-theme"]];
    if (!url) return;
    sSFPThemeFetching = YES;
    sSFPThemeFetchedAt = CFAbsoluteTimeGetCurrent();
    NSURLRequest *req = [NSURLRequest requestWithURL:url cachePolicy:NSURLRequestReloadIgnoringLocalCacheData
                                     timeoutInterval:15.0];
    NSURLSessionDataTask *task = [[NSURLSession sharedSession] dataTaskWithRequest:req
        completionHandler:^(NSData *data, NSURLResponse *resp, NSError *err) {
            NSInteger code = [resp isKindOfClass:[NSHTTPURLResponse class]] ? [(NSHTTPURLResponse *)resp statusCode] : 0;
            id json = (!err && code == 200 && data) ? [NSJSONSerialization JSONObjectWithData:data options:0 error:NULL] : nil;
            dispatch_async(dispatch_get_main_queue(), ^{
                sSFPThemeFetching = NO;
                if (![json isKindOfClass:[NSDictionary class]]) return;
                NSString *old = [[sSFPThemeId retain] autorelease];
                SFPThemeApply(json);
                [[NSUserDefaults standardUserDefaults] setObject:json forKey:@"sfp_buy_theme"];
                SFPBuyTrace("theme %s", [sSFPThemeId UTF8String]);
                if (![old isEqualToString:sSFPThemeId]) {
                    [[NSNotificationCenter defaultCenter] postNotificationName:kSFPThemeChangedNote object:nil];
                }
            });
        }];
    [task resume];
}

static UIImage *SFPThemeGlyphImage(NSString *glyph) {
    UIFont *font = [UIFont systemFontOfSize:22.0f];
    NSDictionary *attrs = [NSDictionary dictionaryWithObjectsAndKeys:font, NSFontAttributeName,
                           [UIColor whiteColor], NSForegroundColorAttributeName, nil];
    CGSize sz = [glyph sizeWithAttributes:attrs];
    if (sz.width < 1.0f || sz.height < 1.0f) return nil;
    UIGraphicsBeginImageContextWithOptions(sz, NO, 0.0f);
    [glyph drawAtPoint:CGPointZero withAttributes:attrs];
    UIImage *img = UIGraphicsGetImageFromCurrentImageContext();
    UIGraphicsEndImageContext();
    return img;
}

// ============================================================================
// Search + sort (UI side, main thread)
// ============================================================================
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

// ============================================================================
// UI
// ============================================================================
@interface SFPBuyCell : UICollectionViewCell {
    UIImageView *_thumb;
    NSString *_tid;
    UILabel *_name;
    UILabel *_price;
    UILabel *_badge;
    UILabel *_lock;
    UILabel *_stars;
}
- (void)configureWithItem:(NSDictionary *)item info:(NSDictionary *)info;
- (void)refreshThumbFor:(NSString *)tid;
- (void)setChosen:(BOOL)chosen;
@property (nonatomic, readonly) NSString *tid;
@end

@implementation SFPBuyCell
- (instancetype)initWithFrame:(CGRect)frame {
    if ((self = [super initWithFrame:frame])) {
        UIView *bg = self.contentView;
        bg.backgroundColor = [UIColor colorWithWhite:1.0f alpha:0.96f];
        bg.layer.cornerRadius = 12.0f;
        bg.layer.borderWidth = 1.0f;
        bg.layer.borderColor = [UIColor colorWithRed:0.80f green:0.86f blue:0.92f alpha:1.0f].CGColor;
        bg.clipsToBounds = YES;

        _thumb = [[UIImageView alloc] initWithFrame:CGRectZero];
        _thumb.contentMode = UIViewContentModeScaleAspectFit;
        [bg addSubview:_thumb];

        _name = [[UILabel alloc] initWithFrame:CGRectZero];
        _name.numberOfLines = 2;
        _name.adjustsFontSizeToFitWidth = YES;
        _name.minimumScaleFactor = 0.75f;
        _name.font = [UIFont boldSystemFontOfSize:11.0f];
        _name.textColor = [UIColor colorWithRed:0.13f green:0.20f blue:0.30f alpha:1.0f];
        _name.textAlignment = NSTextAlignmentCenter;
        [bg addSubview:_name];

        _price = [[UILabel alloc] initWithFrame:CGRectZero];
        _price.font = [UIFont boldSystemFontOfSize:12.0f];
        _price.textColor = [UIColor colorWithRed:0.10f green:0.50f blue:0.20f alpha:1.0f];
        _price.textAlignment = NSTextAlignmentCenter;
        _price.adjustsFontSizeToFitWidth = YES;
        _price.minimumScaleFactor = 0.6f;
        [bg addSubview:_price];

        _badge = [[UILabel alloc] initWithFrame:CGRectZero];
        _badge.font = [UIFont boldSystemFontOfSize:12.0f];
        _badge.textColor = [UIColor whiteColor];
        _badge.backgroundColor = [UIColor colorWithRed:0.20f green:0.55f blue:0.95f alpha:1.0f];
        _badge.textAlignment = NSTextAlignmentCenter;
        _badge.layer.cornerRadius = 10.0f;
        _badge.clipsToBounds = YES;
        [bg addSubview:_badge];

        _lock = [[UILabel alloc] initWithFrame:CGRectZero];
        _lock.font = [UIFont boldSystemFontOfSize:12.0f];
        _lock.textColor = [UIColor whiteColor];
        _lock.backgroundColor = [UIColor colorWithWhite:0.25f alpha:0.85f];
        _lock.textAlignment = NSTextAlignmentCenter;
        [bg addSubview:_lock];

        _stars = [[UILabel alloc] initWithFrame:CGRectZero];
        _stars.backgroundColor = [UIColor clearColor];
        _stars.font = [UIFont systemFontOfSize:13.0f];
        _stars.textAlignment = NSTextAlignmentLeft;
        _stars.shadowColor = [UIColor colorWithWhite:0.0f alpha:0.35f];
        _stars.shadowOffset = CGSizeMake(0.0f, 1.0f);
        [bg addSubview:_stars];
    }
    return self;
}

@synthesize tid = _tid;

- (void)dealloc {
    [_thumb release];
    [_tid release];
    [_name release];
    [_price release];
    [_badge release];
    [_lock release];
    [_stars release];
    [super dealloc];
}

- (void)layoutSubviews {
    [super layoutSubviews];
    CGRect b = self.contentView.bounds;
    CGFloat side = MAX(20.0f, MIN(b.size.width - 12.0f, b.size.height - 50.0f));
    _thumb.frame = CGRectMake(floorf((b.size.width - side) * 0.5f), 4.0f, side, side);
    _name.frame = CGRectMake(5.0f, 4.0f + side, b.size.width - 10.0f, 28.0f);
    _price.frame = CGRectMake(5.0f, b.size.height - 18.0f, b.size.width - 10.0f, 16.0f);
    _lock.frame = CGRectMake(0.0f, 4.0f + side - 18.0f, b.size.width, 18.0f);
    _badge.frame = CGRectMake(b.size.width - 34.0f, 6.0f, 28.0f, 20.0f);
    _stars.frame = CGRectMake(6.0f, 4.0f, b.size.width - 44.0f, 16.0f);
}

- (void)setChosen:(BOOL)chosen {
    BOOL themed = sSFPThemeId && ![sSFPThemeId isEqualToString:@"default"];
    self.contentView.layer.borderWidth = chosen ? 3.0f : (themed ? 1.5f : 0.0f);
    self.contentView.layer.borderColor = chosen ? [UIColor colorWithRed:1.0f green:0.84f blue:0.2f alpha:1.0f].CGColor
                                                : sSFPThemeBorder.CGColor;
}

- (void)refreshThumbFor:(NSString *)tid {
    if (tid && [tid isEqualToString:_tid]) _thumb.image = [sSFPThumbMem objectForKey:tid];
}

- (void)configureWithItem:(NSDictionary *)item info:(NSDictionary *)info {
    NSString *tid = [item objectForKey:@"id"];
    [_tid release];
    _tid = [tid copy];
    void *ot = (void *)(uintptr_t)[[item objectForKey:@"ot"] unsignedLongValue];
    // Surfaces and objects the game shows a prebuilt icon for ("ic") come from the server.
    _thumb.image = SFPThumbFor(tid, ot, [[item objectForKey:@"surf"] boolValue] || [[info objectForKey:@"ic"] boolValue]);
    NSString *name = [info objectForKey:@"n"];
    _name.text = ([name length] ? name : SFPBuyPrettyId(tid));
    if (sSFPThemeCard) {
        self.contentView.backgroundColor = [sSFPThemeCard colorWithAlphaComponent:0.96f];
        _name.textColor = sSFPThemeText;
        _price.textColor = sSFPThemeAccent;
    }
    NSArray *gp = [item objectForKey:@"gp"];
    if ([[item objectForKey:@"owned"] boolValue]) _price.text = @"In inventory";
    else _price.text = (info || gp) ? SFPBuyPriceText(info, gp) : @"";
    int inv = [[item objectForKey:@"inv"] intValue];
    _badge.hidden = (inv <= 0);
    _badge.text = inv > 0 ? [NSString stringWithFormat:@"%d", inv] : @"";
    BOOL locked = [[item objectForKey:@"locked"] boolValue];
    long lvl = [[info objectForKey:@"lvl"] longValue];
    _lock.hidden = !locked;
    // Quality stars like the stock card: filled stars of 3 (quality 4-5 shows them all filled).
    int q = [[item objectForKey:@"q"] intValue];
    if (q > 0) {
        int total = q > 3 ? q : 3;
        NSMutableAttributedString *st = [[[NSMutableAttributedString alloc] init] autorelease];
        for (int k = 0; k < total; k++) {
            UIColor *c = k < q ? [UIColor colorWithRed:1.0f green:0.78f blue:0.10f alpha:1.0f]
                               : [UIColor colorWithWhite:0.75f alpha:1.0f];
            [st appendAttributedString:[[[NSAttributedString alloc] initWithString:@"\u2605"
                attributes:[NSDictionary dictionaryWithObject:c forKey:NSForegroundColorAttributeName]] autorelease]];
        }
        _stars.attributedText = st;
        _stars.hidden = NO;
    } else {
        _stars.attributedText = nil;
        _stars.hidden = YES;
    }
    _lock.text = lvl > 0 ? [NSString stringWithFormat:@"Level %ld", lvl] : @"Locked";
    self.contentView.alpha = locked ? 0.65f : 1.0f;
}
@end

@interface SFPBuyCatalogView : UIView <UICollectionViewDataSource, UICollectionViewDelegate, UITextFieldDelegate> {
    UICollectionView *_cv;
    NSArray *_items;            // what the game listed
    NSArray *_shown;            // _items filtered by the search and sorted
    UITextField *_search;
    UIButton *_sort;
    UILabel *_empty;
    int _sortMode;
    CGFloat _kbTop;             // top of the keyboard in window coords, 0 when it is down
    UILabel *_banner;           // theme banner, a tab on the strip's top edge
    CAEmitterLayer *_fall;      // theme decorations drifting down over the strip
    NSString *_appliedTheme;
    int32_t _gen;
    BOOL _haveItems;
    BOOL _listVisible;
    BOOL _suppressedByTap;
    BOOL _hiddenSinceTap;
    NSString *_selectedId;
}
+ (instancetype)shared;
- (void)setItems:(NSArray *)items gen:(int32_t)gen;
- (void)setListVisible:(BOOL)visible gen:(int32_t)gen;
- (void)reloadNames;
- (void)updateShown;
- (void)rebuildShown;
@end

@implementation SFPBuyCatalogView
+ (instancetype)shared {
    static SFPBuyCatalogView *s = nil;
    if (!s) s = [[SFPBuyCatalogView alloc] initWithFrame:CGRectZero];
    return s;
}

- (instancetype)initWithFrame:(CGRect)frame {
    if ((self = [super initWithFrame:frame])) {
        self.backgroundColor = [UIColor colorWithRed:0.20f green:0.64f blue:0.80f alpha:1.0f];   // stock strip blue
        self.layer.cornerRadius = 4.0f;
        self.hidden = YES;
        UICollectionViewFlowLayout *fl = [[[UICollectionViewFlowLayout alloc] init] autorelease];
        fl.scrollDirection = UICollectionViewScrollDirectionHorizontal;
        fl.minimumInteritemSpacing = 10.0f;
        fl.minimumLineSpacing = 10.0f;
        fl.sectionInset = UIEdgeInsetsMake(10.0f, 12.0f, 10.0f, 12.0f);
        _cv = [[UICollectionView alloc] initWithFrame:CGRectZero collectionViewLayout:fl];
        _cv.backgroundColor = [UIColor clearColor];
        _cv.dataSource = self;
        _cv.delegate = self;
        _cv.showsHorizontalScrollIndicator = YES;
        _cv.alwaysBounceHorizontal = YES;
        [_cv registerClass:[SFPBuyCell class] forCellWithReuseIdentifier:@"c"];
        [[NSNotificationCenter defaultCenter] addObserver:self selector:@selector(onThumbReady:)
                                                     name:kSFPThumbReadyNote object:nil];
        [self addSubview:_cv];

        _sortMode = (int)[[NSUserDefaults standardUserDefaults] integerForKey:@"sfp_buy_sort"];
        if (_sortMode < 0 || _sortMode >= SFPBuySortCount) _sortMode = SFPBuySortGame;

        _search = [[UITextField alloc] initWithFrame:CGRectZero];
        _search.borderStyle = UITextBorderStyleRoundedRect;
        _search.font = [UIFont systemFontOfSize:13.0f];
        _search.placeholder = @"Search";
        _search.autocorrectionType = UITextAutocorrectionTypeNo;
        _search.autocapitalizationType = UITextAutocapitalizationTypeNone;
        _search.returnKeyType = UIReturnKeyDone;
        _search.clearButtonMode = UITextFieldViewModeAlways;
        _search.delegate = self;
        [_search addTarget:self action:@selector(queryChanged) forControlEvents:UIControlEventEditingChanged];
        [self addSubview:_search];

        _sort = [[UIButton buttonWithType:UIButtonTypeCustom] retain];
        _sort.backgroundColor = [UIColor colorWithWhite:1.0f alpha:0.96f];
        _sort.layer.cornerRadius = 6.0f;
        _sort.titleLabel.font = [UIFont boldSystemFontOfSize:12.0f];
        _sort.titleLabel.adjustsFontSizeToFitWidth = YES;
        [_sort setTitleColor:[UIColor colorWithRed:0.13f green:0.20f blue:0.30f alpha:1.0f] forState:UIControlStateNormal];
        [_sort setTitle:SFPBuySortTitle(_sortMode) forState:UIControlStateNormal];
        [_sort addTarget:self action:@selector(nextSort) forControlEvents:UIControlEventTouchUpInside];
        [self addSubview:_sort];

        _empty = [[UILabel alloc] initWithFrame:CGRectZero];
        _empty.backgroundColor = [UIColor clearColor];
        _empty.textColor = [UIColor whiteColor];
        _empty.font = [UIFont boldSystemFontOfSize:15.0f];
        _empty.textAlignment = NSTextAlignmentCenter;
        _empty.text = @"No matches";
        _empty.hidden = YES;
        [self addSubview:_empty];

        _banner = [[UILabel alloc] initWithFrame:CGRectZero];
        _banner.font = [UIFont boldSystemFontOfSize:12.0f];
        _banner.adjustsFontSizeToFitWidth = YES;
        _banner.minimumScaleFactor = 0.6f;
        _banner.backgroundColor = [UIColor clearColor];
        _banner.shadowColor = [UIColor colorWithWhite:0.0f alpha:0.4f];
        _banner.shadowOffset = CGSizeMake(0.0f, 1.0f);
        _banner.textColor = [UIColor whiteColor];
        _banner.textAlignment = NSTextAlignmentCenter;
        _banner.hidden = YES;
        [self addSubview:_banner];

        _fall = [[CAEmitterLayer layer] retain];
        _fall.emitterShape = kCAEmitterLayerLine;
        _fall.renderMode = kCAEmitterLayerUnordered;
        _fall.masksToBounds = YES;
        _fall.birthRate = 0.0f;
        [self.layer insertSublayer:_fall atIndex:0];   // behind the cards and controls

        NSNotificationCenter *nc = [NSNotificationCenter defaultCenter];
        [nc addObserver:self selector:@selector(applyTheme) name:kSFPThemeChangedNote object:nil];
        [nc addObserver:self selector:@selector(keyboardWillShow:) name:UIKeyboardWillShowNotification object:nil];
        [nc addObserver:self selector:@selector(keyboardWillHide:) name:UIKeyboardWillHideNotification object:nil];
    }
    return self;
}

- (void)dealloc {
    [[NSNotificationCenter defaultCenter] removeObserver:self];
    [_cv release];
    [_items release];
    [_shown release];
    [_search release];
    [_sort release];
    [_empty release];
    [_banner release];
    [_fall release];
    [_appliedTheme release];
    [super dealloc];
}

- (void)applyTheme {
    SFPThemeInit();
    self.backgroundColor = sSFPThemeBg;
    _banner.text = sSFPThemeBanner;
    _banner.hidden = ([sSFPThemeBanner length] == 0);
    [_sort setTitleColor:sSFPThemeText forState:UIControlStateNormal];
    if (![_appliedTheme isEqualToString:sSFPThemeId]) {
        [_appliedTheme release];
        _appliedTheme = [sSFPThemeId copy];
        NSMutableArray *cells = [NSMutableArray array];
        for (NSString *g in sSFPThemeFall) {
            UIImage *img = SFPThemeGlyphImage(g);
            if (!img) continue;
            CAEmitterCell *c = [CAEmitterCell emitterCell];
            c.contents = (id)img.CGImage;
            c.birthRate = 0.5f;
            c.lifetime = 14.0f;
            c.velocity = 22.0f;
            c.velocityRange = 10.0f;
            c.emissionLongitude = (CGFloat)M_PI;       // straight down (layer y grows downward)
            c.emissionRange = (CGFloat)(M_PI / 8.0);
            c.spin = 0.0f;
            c.spinRange = 1.2f;
            c.scale = 0.55f;
            c.scaleRange = 0.2f;
            c.alphaSpeed = -0.03f;
            [cells addObject:c];
        }
        _fall.emitterCells = cells;
    }
    [_cv reloadData];
    [self layoutFall];
}

- (void)layoutFall {
    CGRect b = self.bounds;
    _fall.frame = b;
    _fall.emitterPosition = CGPointMake(b.size.width * 0.5f, -10.0f);
    _fall.emitterSize = CGSizeMake(b.size.width, 1.0f);
    BOOL on = !self.hidden && [_fall.emitterCells count] > 0;
    _fall.birthRate = on ? 1.0f : 0.0f;
}

- (void)rebuildShown {
    [_shown release];
    _shown = [SFPBuyFilterSort(_items, _search.text, _sortMode) retain];
    _empty.hidden = !([_shown count] == 0 && [_items count] > 0);
    _search.placeholder = [_items count] ? [NSString stringWithFormat:@"Search %lu items", (unsigned long)[_items count]]
                                         : @"Search items";
}

- (void)refilter {
    [self rebuildShown];
    [_cv reloadData];
    if ([_shown count]) [_cv setContentOffset:CGPointZero animated:NO];
}

- (void)queryChanged {
    [self refilter];
}

- (void)nextSort {
    _sortMode = (_sortMode + 1) % SFPBuySortCount;
    [[NSUserDefaults standardUserDefaults] setInteger:_sortMode forKey:@"sfp_buy_sort"];
    [_sort setTitle:SFPBuySortTitle(_sortMode) forState:UIControlStateNormal];
    [self refilter];
}

- (BOOL)textFieldShouldReturn:(UITextField *)tf {
    [tf resignFirstResponder];
    return YES;
}

- (BOOL)textFieldShouldClear:(UITextField *)tf {
    tf.text = @"";
    [self refilter];
    return YES;
}

// The strip sits where the keyboard comes up: lift it above the keyboard while typing.
- (void)keyboardWillShow:(NSNotification *)note {
    if (![_search isFirstResponder] || !self.superview) return;
    CGRect kb = [[[note userInfo] objectForKey:UIKeyboardFrameEndUserInfoKey] CGRectValue];
    kb = [self.superview convertRect:kb fromView:nil];
    _kbTop = kb.origin.y;
    if (!self.hidden) [self layoutInWindow];
}

- (void)keyboardWillHide:(NSNotification *)note {
    if (_kbTop == 0.0f) return;
    _kbTop = 0.0f;
    if (!self.hidden) [self layoutInWindow];
}

- (void)layoutInWindow {
    UIWindow *w = [SFPHost() mainWindow];
    if (!w) return;
    if (self.superview != w) {
        [self removeFromSuperview];
        [w addSubview:self];
    }
    [w bringSubviewToFront:self];
    CGRect wb = w.bounds;
    CGFloat W = MAX(wb.size.width, wb.size.height), H = MIN(wb.size.width, wb.size.height);
    CGFloat h;
    if (UI_USER_INTERFACE_IDIOM() == UIUserInterfaceIdiomPad) {
        // The stock iPad item strip (measured on iPad 4): x 11.1%..88.9%, y 79.6%..99.3%,
        // between the Furniture/House and Outdoors/Inventory buttons, below the category tabs.
        h = floorf(H * 0.190f);
        self.frame = CGRectMake(floorf(W * 0.113f), floorf(H * 0.800f), floorf(W * 0.774f), h);
    } else {
        h = MIN(MAX(H * 0.24f, 120.0f), 200.0f);
        self.frame = CGRectMake(8.0f, H - h - 8.0f, W - 16.0f, h);
    }
    if (_kbTop > 0.0f && CGRectGetMaxY(self.frame) > _kbTop - 6.0f) {
        CGRect f = self.frame;
        f.origin.y = MAX(0.0f, _kbTop - h - 6.0f);
        self.frame = f;
    }
    // Search box over the sort button, in a column left of the items.
    BOOL pad = (UI_USER_INTERFACE_IDIOM() == UIUserInterfaceIdiomPad);
    CGFloat cw = pad ? 130.0f : 96.0f, gap = 8.0f;
    // The theme banner sits on top of the column, inside the strip (not over the game's tabs).
    CGFloat bannerH = _banner.hidden ? 0.0f : 18.0f;
    CGFloat rowH = MIN(34.0f, floorf((h - 3.0f * gap - bannerH) * 0.5f));
    CGFloat top = floorf((h - 2.0f * rowH - gap - bannerH) * 0.5f);
    _banner.frame = CGRectMake(gap, top, cw, bannerH);
    top += bannerH;
    _search.frame = CGRectMake(gap, top, cw, rowH);
    _sort.frame = CGRectMake(gap, top + rowH + gap, cw, rowH);
    _cv.frame = CGRectMake(cw + gap, 0.0f, self.bounds.size.width - cw - gap, h);
    _empty.frame = _cv.frame;
    [self layoutFall];
    UICollectionViewFlowLayout *fl = (UICollectionViewFlowLayout *)_cv.collectionViewLayout;
    CGFloat cellH = h - 16.0f;
    fl.sectionInset = UIEdgeInsetsMake(8.0f, 8.0f, 8.0f, 8.0f);
    fl.minimumLineSpacing = 8.0f;
    fl.itemSize = CGSizeMake(MIN(140.0f, floorf(cellH * 0.95f)), cellH);
}

- (void)updateShown {
    BOOL show = sSFPBuyCatalogOn && _haveItems && _listVisible && !_suppressedByTap;
    if (show != !self.hidden) {
        SFPBuyTrace("ui show=%d have=%d listVis=%d tapSup=%d gen=%d", (int)show, (int)_haveItems, (int)_listVisible,
                    (int)_suppressedByTap, (int)_gen);
    }
    if (show && self.hidden) {
        SFPThemeRefresh();
        [self applyTheme];
    }
    if (show) [self layoutInWindow];
    else if ([_search isFirstResponder]) [_search resignFirstResponder];
    self.hidden = !show;
    [self layoutFall];
}

- (void)setItems:(NSArray *)items gen:(int32_t)gen {
    [_items release];
    _items = [items retain];
    _gen = gen;
    _haveItems = YES;
    _listVisible = YES;
    // Selecting an item makes the game re-populate the list right away, a tick before its
    // placement tool shows up: keep the tap's hide until the tool starts (or the fallback).
    if (_hiddenSinceTap) _suppressedByTap = NO;
    [self rebuildShown];
    [_cv reloadData];
    if ([_shown count]) [_cv setContentOffset:CGPointZero animated:NO];
    [self updateShown];
    if (!sSFPBuyNames || [sSFPBuyNames count] == 0) {
        SFPBuyFetchCatalog(^{ [[SFPBuyCatalogView shared] reloadNames]; });
    }
}

- (void)setListVisible:(BOOL)visible gen:(int32_t)gen {
    SFPBuyTrace("ui setListVisible=%d gen=%d cur=%d", (int)visible, (int)gen, (int)_gen);
    if (gen < _gen) return;
    if (visible && !_listVisible) _suppressedByTap = NO;   // buy menu came back
    if (!visible) _hiddenSinceTap = YES;
    _listVisible = visible;
    if (!visible) _haveItems = (gen == _gen) && _haveItems;
    [self updateShown];
}

- (void)reloadNames {
    [self rebuildShown];
    [_cv reloadData];
}

- (void)onThumbReady:(NSNotification *)note {
    NSString *tid = [note object];
    for (UICollectionViewCell *c in [_cv visibleCells]) {
        if ([c isKindOfClass:[SFPBuyCell class]]) [(SFPBuyCell *)c refreshThumbFor:tid];
    }
}

- (void)collectionView:(UICollectionView *)cv willDisplayCell:(UICollectionViewCell *)cell
    forItemAtIndexPath:(NSIndexPath *)ip {
    if ((NSUInteger)ip.item >= [_shown count]) return;
    NSDictionary *item = [_shown objectAtIndex:(NSUInteger)ip.item];
    if ([[item objectForKey:@"owned"] boolValue]) return;
    static NSMutableSet *marked = nil;
    if (!marked) marked = [[NSMutableSet alloc] init];
    NSString *tid = [item objectForKey:@"id"];
    if (![tid length] || [marked containsObject:tid]) return;
    [marked addObject:tid];
    uint8_t *ot = (uint8_t *)(uintptr_t)[[item objectForKey:@"ot"] unsignedLongValue];
    if (!ot) return;
    // The Symbol the stock card keeps at +0x28: typeid (*ot) for objects, surfaceid for surfaces.
    NSNumber *symNum = [item objectForKey:@"sym"];
    uint32_t sym = symNum ? (uint32_t)[symNum unsignedIntValue] : *(uint32_t *)ot;
    pthread_mutex_lock(&sSFPBuySeenLock);
    if (sSFPBuySeenN < 256) sSFPBuySeenQ[sSFPBuySeenN++] = sym;
    pthread_mutex_unlock(&sSFPBuySeenLock);
}

- (void)collectionView:(UICollectionView *)cv didEndDisplayingCell:(UICollectionViewCell *)cell
    forItemAtIndexPath:(NSIndexPath *)ip {
    if ([cell isKindOfClass:[SFPBuyCell class]]) SFPThumbUnwant([(SFPBuyCell *)cell tid]);
}

- (NSInteger)collectionView:(UICollectionView *)cv numberOfItemsInSection:(NSInteger)section {
    return (NSInteger)[_shown count];
}

- (UICollectionViewCell *)collectionView:(UICollectionView *)cv cellForItemAtIndexPath:(NSIndexPath *)ip {
    SFPBuyCell *cell = (SFPBuyCell *)[cv dequeueReusableCellWithReuseIdentifier:@"c" forIndexPath:ip];
    NSDictionary *item = [_shown objectAtIndex:(NSUInteger)ip.item];
    [cell configureWithItem:item info:[sSFPBuyNames objectForKey:[item objectForKey:@"id"]]];
    [cell setChosen:(_selectedId && [_selectedId isEqualToString:[item objectForKey:@"id"]])];
    return cell;
}

- (void)collectionView:(UICollectionView *)cv didSelectItemAtIndexPath:(NSIndexPath *)ip {
    if ((NSUInteger)ip.item >= [_shown count]) return;
    NSDictionary *item = [_shown objectAtIndex:(NSUInteger)ip.item];
    void *ot = (void *)(uintptr_t)[[item objectForKey:@"ot"] unsignedLongValue];
    int inv = [[item objectForKey:@"inv"] intValue];
    SFPBuyCatalogQueueTap(_gen, ot, [[item objectForKey:@"surf"] boolValue] ? 2 : (inv > 0 ? 1 : 0));
    [_selectedId release];
    _selectedId = [[item objectForKey:@"id"] copy];
    for (SFPBuyCell *c in [_cv visibleCells]) [c setChosen:[c.tid isEqualToString:_selectedId]];
    if (![[item objectForKey:@"locked"] boolValue]) {
        // Placement/painting starts: the tick reports the list hidden while the game's tool
        // is active and visible again once it is placed or cancelled.
        _suppressedByTap = YES;
        _hiddenSinceTap = NO;
        [self updateShown];
        [self performSelector:@selector(tapFallback) withObject:nil afterDelay:1.5];
    }
}

// The game started no tool (e.g. it showed a dialog instead): don't stay hidden.
- (void)tapFallback {
    if (_suppressedByTap && !_hiddenSinceTap) {
        SFPBuyTrace("ui tap fallback: no tool started");
        _suppressedByTap = NO;
        [self updateShown];
    }
}
@end

static void SFPBuyCatalogPostItems(NSArray *items, int32_t gen) {
    NSArray *copy = [items copy];
    dispatch_async(dispatch_get_main_queue(), ^{
        [[SFPBuyCatalogView shared] setItems:copy gen:gen];
        [copy release];
    });
}

static void SFPBuyCatalogPostVisible(BOOL visible, int32_t gen) {
    dispatch_async(dispatch_get_main_queue(), ^{
        [[SFPBuyCatalogView shared] setListVisible:visible gen:gen];
    });
}

// Main thread (Core panel switch -> SFPNativeBuyCatalogChanged). Takes effect on the next
// category open; turning it off hides the overlay right away.
static void SFPSetNativeBuyCatalogEnabled(BOOL on) {
    sSFPBuyCatalogOn = on;
    OSMemoryBarrier();
    [[SFPBuyCatalogView shared] updateShown];
}
