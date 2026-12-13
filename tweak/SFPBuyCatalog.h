/*
 * SFPBuyCatalog.h - native (UICollectionView) buy-mode catalog for SFPPrivateAddons.
 * Included once by SFPPrivateAddons.m (static functions, MRC, armv7, iOS 8+).
 *
 * Why: the stock BuildModeList builds one full "build_mode_layout" card widget per item
 * at category open (populate 0x004ac368) and keeps all of them in the scene, so big
 * categories (Living 551 items) lag. Here the game still runs populate, but with an empty
 * category mask, so it clears itself and builds nothing; we read the same item list the
 * game would show and display it in a UICollectionView that only creates visible cells.
 * A tap calls the game's own handler 0x004acd7c(list, ObjectType*, fromInventory) on the
 * game thread, which shows the locked popup or starts StatePlacement.
 *
 * Threading: populate, the list destructor and the game tick run on the game's Run Loop
 * thread; UIKit work is dispatched to the main thread. A generation counter invalidates
 * taps that were queued for a list that has since been rebuilt or destroyed.
 *
 * RE notes: data/re/buymode/NOTES.md (all addresses unslid, SIMS3_UNIVERSAL 5.26.1).
 */

#import <pthread.h>

#define SFP_BUY_POPULATE_ADDR   0x004ac368UL   // BuildModeList::Populate(list, uint32 mask[2])
#define SFP_BUY_LIST_DTOR_ADDR  0x004a99e0UL   // BuildModeList destructor body (primary this)
#define SFP_BUY_ON_TAP_ADDR     0x004acd7cUL   // item tapped: (list, ObjectType*, int fromInventory)
#define SFP_BUY_OBJDB_ADDR      0x00015da0UL   // returns app object; ObjectType db at +0x358
#define SFP_BUY_GAMEINST_ADDR   0x000348acUL   // GameInstance(); store order list at *(*(gi+0xbc)+4)+0x30
#define SFP_BUY_LIST_COUNT_ADDR 0x00d9eb88UL   // count(list)
#define SFP_BUY_LIST_SYM_ADDR   0x002493bcUL   // objectid Symbol of entry i
#define SFP_BUY_DB_FIND_ADDR    0x001dd848UL   // ObjectType* find(db, Symbol*)
#define SFP_BUY_EXT_MATCH_ADDR  0x00248984UL   // special ext-category match(L, ot)
#define SFP_BUY_INV_COUNT_ADDR  0x00248730UL   // inventory count(L, ot)
#define SFP_BUY_UNLOCKED_ADDR   0x001e4be0UL   // unlocked(ot, uint32 *mask=0x1ff)

#define SFP_NODE_OFF_PARENT     0x44U          // scene2d::Node parent (event bubbling walks it)
#define SFP_NODE_OFF_VISIBLE    0x70U          // u8 visible
#define SFP_OT_OFF_BUYCAT       0x48U
#define SFP_OT_OFF_BUYCAT_EXT   0x4cU
#define SFP_OT_OFF_STOREFLAGS   0xacU          // bit 1: shown in store
#define SFP_BUY_MAX_ITEMS       4096U

static NSString *const kSFPPrefNativeBuyCatalog = @"sfp_native_buy_catalog";

typedef void (*SFPBuyPopulateFn)(void *list, uint32_t *mask);
typedef void *(*SFPBuyListDtorFn)(void *list);
typedef void (*SFPBuyOnTapFn)(void *list, void *ot, int fromInventory);
typedef void *(*SFPBuyVoidFn)(void);
typedef uint32_t (*SFPBuyCountFn)(void *L);
typedef uint32_t (*SFPBuySymFn)(void *L, uint32_t idx);
typedef void *(*SFPBuyFindFn)(void *db, uint32_t *sym);
typedef int (*SFPBuyMatchFn)(void *L, void *ot);
typedef int (*SFPBuyUnlockedFn)(void *ot, uint32_t *mask);

static SFPBuyPopulateFn sOrigBuyPopulate = NULL;
static SFPBuyListDtorFn sOrigBuyListDtor = NULL;
static SFPBuyOnTapFn sSFPBuyOnTap = NULL;
static SFPBuyVoidFn sSFPBuyObjDb = NULL;
static SFPBuyVoidFn sSFPBuyGameInst = NULL;
static SFPBuyCountFn sSFPBuyListCount = NULL;
static SFPBuySymFn sSFPBuyListSym = NULL;
static SFPBuyFindFn sSFPBuyDbFind = NULL;
static SFPBuyMatchFn sSFPBuyExtMatch = NULL;
static SFPBuyMatchFn sSFPBuyInvCount = NULL;
static SFPBuyUnlockedFn sSFPBuyUnlocked = NULL;

static volatile BOOL sSFPBuyCatalogOn = NO;
static void *volatile sSFPBuyList = NULL;      // game thread writes; tick reads
static volatile int32_t sSFPBuyGen = 0;
static void *sSFPBuyListRoot = NULL;           // top of the list's parent chain at populate
static int sSFPBuyLastVisible = -1;

static pthread_mutex_t sSFPBuyTapLock = PTHREAD_MUTEX_INITIALIZER;
static int32_t sSFPBuyTapGen = 0;
static void *sSFPBuyTapOT = NULL;
static int sSFPBuyTapFlag = 0;
static BOOL sSFPBuyTapPending = NO;

static void SFPBuyCatalogPostItems(NSArray *items, int32_t gen);
static void SFPBuyCatalogPostVisible(BOOL visible, int32_t gen);

static BOOL SFPBuyCatalogEnabledPref(void) {
    id v = [[NSUserDefaults standardUserDefaults] objectForKey:kSFPPrefNativeBuyCatalog];
    return v ? [v boolValue] : NO;   // off by default until thumbnails land (stage 2)
}

// Walks the parent chain: visible only if the list and every ancestor are visible and the
// chain still ends at the root seen at populate time (a detached layer keeps its flags).
static BOOL SFPBuyListOnScreen(void *list) {
    if (!list) return NO;
    uint8_t *n = (uint8_t *)list;
    uint8_t *top = n;
    for (int depth = 0; n && depth < 64; depth++) {
        if (*(volatile uint8_t *)(n + SFP_NODE_OFF_VISIBLE) == 0) return NO;
        top = n;
        n = *(uint8_t *volatile *)(n + SFP_NODE_OFF_PARENT);
    }
    return (n == NULL && (void *)top == sSFPBuyListRoot);
}

static void *SFPBuyListRootOf(void *list) {
    uint8_t *n = (uint8_t *)list, *top = n;
    for (int depth = 0; n && depth < 64; depth++) {
        top = n;
        n = *(uint8_t *volatile *)(n + SFP_NODE_OFF_PARENT);
    }
    return top;
}

// Same filter as the stock populate loop (see NOTES.md), without building widgets.
static NSArray *SFPBuyCollectItems(uint32_t mask0, uint32_t mask1) {
    uint8_t *gi = (uint8_t *)sSFPBuyGameInst();
    if (!gi) return nil;
    uint8_t *p = *(uint8_t **)(gi + 0xbc);
    if (!p) return nil;
    uint8_t *L = *(uint8_t **)(p + 4);
    if (!L) return nil;
    L += 0x30;
    uint8_t *app = (uint8_t *)sSFPBuyObjDb();
    void *db = app ? *(void **)(app + 0x358) : NULL;
    if (!db) return nil;

    uint32_t count = sSFPBuyListCount(L);
    if (count > 20000U) count = 20000U;
    NSMutableArray *out = [NSMutableArray arrayWithCapacity:256];
    for (uint32_t i = 0; i < count && [out count] < SFP_BUY_MAX_ITEMS; i++) {
        uint32_t sym = sSFPBuyListSym(L, i);
        uint8_t *ot = (uint8_t *)sSFPBuyDbFind(db, &sym);
        if (!ot) continue;
        uint32_t bc = *(uint32_t *)(ot + SFP_OT_OFF_BUYCAT);
        uint32_t bx = *(uint32_t *)(ot + SFP_OT_OFF_BUYCAT_EXT);
        BOOL match = ((mask0 & bc) != 0) || ((mask1 & bx) != 0) ||
                     (((mask1 & 0x20000000U) != 0) && sSFPBuyExtMatch(L, ot) != 0);
        if (!match || (ot[SFP_OT_OFF_STOREFLAGS] & 2U) == 0) continue;
        const char *tid = *(const char **)ot;   // typeid Symbol: interned C string
        int inv = sSFPBuyInvCount(L, ot);
        uint32_t lockMask = 0x1ff;
        BOOL unlocked = sSFPBuyUnlocked(ot, &lockMask) != 0;
        NSString *tidStr = (tid && tid[0]) ? [NSString stringWithUTF8String:tid] : @"";
        [out addObject:[NSDictionary dictionaryWithObjectsAndKeys:
                        tidStr ?: @"", @"id",
                        [NSNumber numberWithUnsignedLong:(unsigned long)(uintptr_t)ot], @"ot",
                        [NSNumber numberWithInt:inv], @"inv",
                        [NSNumber numberWithBool:(!unlocked && inv <= 0)], @"locked",
                        nil]];
    }
    return out;
}

static void sfp_BuyPopulate(void *list, uint32_t *mask) {
    if (!sSFPBuyCatalogOn || !list || !mask) {
        sOrigBuyPopulate(list, mask);
        return;
    }
    uint32_t m0 = mask[0], m1 = mask[1];
    uint32_t none[2] = { 0, 0 };
    sOrigBuyPopulate(list, none);   // clears the stock list and builds no cards

    int32_t gen = OSAtomicIncrement32Barrier(&sSFPBuyGen);
    sSFPBuyList = list;
    sSFPBuyListRoot = SFPBuyListRootOf(list);
    sSFPBuyLastVisible = -1;
    @autoreleasepool {
        NSArray *items = SFPBuyCollectItems(m0, m1);
        char msg[80];
        snprintf(msg, sizeof(msg), "populate mask=%08x/%08x items=%u", (unsigned)m0, (unsigned)m1,
                 (unsigned)[items count]);
        SFPAddonBreadcrumb("buycat", msg);
        SFPBuyCatalogPostItems(items ?: [NSArray array], gen);
    }
}

static void *sfp_BuyListDtor(void *list) {
    if (list && list == sSFPBuyList) {
        sSFPBuyList = NULL;
        sSFPBuyListRoot = NULL;
        int32_t gen = OSAtomicIncrement32Barrier(&sSFPBuyGen);
        SFPBuyCatalogPostVisible(NO, gen);
    }
    return sOrigBuyListDtor(list);
}

// Game thread, once per frame (from the Addons game tick hook).
static void SFPBuyCatalogTick(void) {
    void *list = sSFPBuyList;
    if (!list) return;
    int32_t gen = sSFPBuyGen;
    BOOL vis = SFPBuyListOnScreen(list);
    if ((int)vis != sSFPBuyLastVisible) {
        sSFPBuyLastVisible = (int)vis;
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
        SFPAddonBreadcrumb("buycat", flag ? "tap (inventory)" : "tap");
        sSFPBuyOnTap(list, ot, flag);
    }
}

// Main thread: queue a tap for the game thread.
static void SFPBuyCatalogQueueTap(int32_t gen, void *ot, int fromInventory) {
    pthread_mutex_lock(&sSFPBuyTapLock);
    sSFPBuyTapGen = gen;
    sSFPBuyTapOT = ot;
    sSFPBuyTapFlag = fromInventory ? 1 : 0;
    sSFPBuyTapPending = YES;
    pthread_mutex_unlock(&sSFPBuyTapLock);
}

// Returns the number of hooks installed (0 when the binary does not match).
static int SFPInstallBuyCatalogHooks(uintptr_t slide, SFPMSHookFunctionFn hookFn) {
    sSFPBuyCatalogOn = SFPBuyCatalogEnabledPref();
    BOOL ok =
        SFPVerifyWords4(slide + SFP_BUY_POPULATE_ADDR,   0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24dd0a0U) &&
        SFPVerifyWords4(slide + SFP_BUY_LIST_DTOR_ADDR,  0xe92d40f0U, 0xe28d700cU, 0xe92d0500U, 0xe1a08000U) &&
        SFPVerifyWords4(slide + SFP_BUY_ON_TAP_ADDR,     0xe92d40f0U, 0xe28d700cU, 0xe52d8004U, 0xe24dd01cU) &&
        SFPVerifyWords4(slide + SFP_BUY_OBJDB_ADDR,      0xe92d4080U, 0xe1a0700dU, 0xebffffb9U, 0xe2400008U) &&
        SFPVerifyWords4(slide + SFP_BUY_GAMEINST_ADDR,   0xe30c03a0U, 0xe340012cU, 0xe79f0000U, 0xe12fff1eU) &&
        SFPVerifyWords4(slide + SFP_BUY_LIST_COUNT_ADDR, 0xe92d4090U, 0xe28d7004U, 0xe1a04000U, 0xe3a00000U) &&
        SFPVerifyWords4(slide + SFP_BUY_LIST_SYM_ADDR,   0xe92d4090U, 0xe28d7004U, 0xe24dd01cU, 0xe28d4004U) &&
        SFPVerifyWords4(slide + SFP_BUY_DB_FIND_ADDR,    0xe92d40f0U, 0xe28d700cU, 0xe52d8004U, 0xe1a06001U) &&
        SFPVerifyWords4(slide + SFP_BUY_EXT_MATCH_ADDR,  0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24dd01cU) &&
        SFPVerifyWords4(slide + SFP_BUY_INV_COUNT_ADDR,  0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24dd01cU) &&
        SFPVerifyWords4(slide + SFP_BUY_UNLOCKED_ADDR,   0xe92d40f0U, 0xe28d700cU, 0xe92d0d00U, 0xe24dd038U);
    if (!ok) {
        SFPAddonBreadcrumb("buycat", "SKIPPED: binary mismatch");
        return 0;
    }
    sSFPBuyOnTap     = (SFPBuyOnTapFn)(slide + SFP_BUY_ON_TAP_ADDR);
    sSFPBuyObjDb     = (SFPBuyVoidFn)(slide + SFP_BUY_OBJDB_ADDR);
    sSFPBuyGameInst  = (SFPBuyVoidFn)(slide + SFP_BUY_GAMEINST_ADDR);
    sSFPBuyListCount = (SFPBuyCountFn)(slide + SFP_BUY_LIST_COUNT_ADDR);
    sSFPBuyListSym   = (SFPBuySymFn)(slide + SFP_BUY_LIST_SYM_ADDR);
    sSFPBuyDbFind    = (SFPBuyFindFn)(slide + SFP_BUY_DB_FIND_ADDR);
    sSFPBuyExtMatch  = (SFPBuyMatchFn)(slide + SFP_BUY_EXT_MATCH_ADDR);
    sSFPBuyInvCount  = (SFPBuyMatchFn)(slide + SFP_BUY_INV_COUNT_ADDR);
    sSFPBuyUnlocked  = (SFPBuyUnlockedFn)(slide + SFP_BUY_UNLOCKED_ADDR);
    hookFn((void *)(slide + SFP_BUY_LIST_DTOR_ADDR), (void *)sfp_BuyListDtor, (void **)&sOrigBuyListDtor);
    hookFn((void *)(slide + SFP_BUY_POPULATE_ADDR), (void *)sfp_BuyPopulate, (void **)&sOrigBuyPopulate);
    return (sOrigBuyPopulate && sOrigBuyListDtor) ? 2 : 0;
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

static NSString *SFPBuyPriceText(NSDictionary *info) {
    long s = [[info objectForKey:@"s"] longValue], lp = [[info objectForKey:@"lp"] longValue];
    long sp = [[info objectForKey:@"sp"] longValue];
    NSMutableArray *parts = [NSMutableArray array];
    if (s > 0) [parts addObject:[@"§" stringByAppendingString:SFPBuyGroupedInt(s)]];
    if (lp > 0) [parts addObject:[NSString stringWithFormat:@"%@ LP", SFPBuyGroupedInt(lp)]];
    if (sp > 0) [parts addObject:[NSString stringWithFormat:@"%@ SP", SFPBuyGroupedInt(sp)]];
    return [parts count] ? [parts componentsJoinedByString:@" + "] : @"Free";
}

// ============================================================================
// UI
// ============================================================================
@interface SFPBuyCell : UICollectionViewCell {
    UILabel *_name;
    UILabel *_price;
    UILabel *_badge;
    UILabel *_lock;
}
- (void)configureWithItem:(NSDictionary *)item info:(NSDictionary *)info;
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

        _name = [[UILabel alloc] initWithFrame:CGRectZero];
        _name.numberOfLines = 3;
        _name.font = [UIFont boldSystemFontOfSize:14.0f];
        _name.textColor = [UIColor colorWithRed:0.13f green:0.20f blue:0.30f alpha:1.0f];
        _name.textAlignment = NSTextAlignmentCenter;
        [bg addSubview:_name];

        _price = [[UILabel alloc] initWithFrame:CGRectZero];
        _price.font = [UIFont boldSystemFontOfSize:13.0f];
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
    }
    return self;
}

- (void)dealloc {
    [_name release];
    [_price release];
    [_badge release];
    [_lock release];
    [super dealloc];
}

- (void)layoutSubviews {
    [super layoutSubviews];
    CGRect b = self.contentView.bounds;
    _name.frame = CGRectMake(8.0f, 10.0f, b.size.width - 16.0f, b.size.height - 58.0f);
    _price.frame = CGRectMake(6.0f, b.size.height - 44.0f, b.size.width - 12.0f, 18.0f);
    _lock.frame = CGRectMake(0.0f, b.size.height - 22.0f, b.size.width, 22.0f);
    _badge.frame = CGRectMake(b.size.width - 34.0f, 6.0f, 28.0f, 20.0f);
}

- (void)configureWithItem:(NSDictionary *)item info:(NSDictionary *)info {
    NSString *tid = [item objectForKey:@"id"];
    NSString *name = [info objectForKey:@"n"];
    _name.text = ([name length] ? name : SFPBuyPrettyId(tid));
    _price.text = info ? SFPBuyPriceText(info) : @"";
    int inv = [[item objectForKey:@"inv"] intValue];
    _badge.hidden = (inv <= 0);
    _badge.text = inv > 0 ? [NSString stringWithFormat:@"%d", inv] : @"";
    BOOL locked = [[item objectForKey:@"locked"] boolValue];
    long lvl = [[info objectForKey:@"lvl"] longValue];
    _lock.hidden = !locked;
    _lock.text = lvl > 0 ? [NSString stringWithFormat:@"Level %ld", lvl] : @"Locked";
    self.contentView.alpha = locked ? 0.65f : 1.0f;
}
@end

@interface SFPBuyCatalogView : UIView <UICollectionViewDataSource, UICollectionViewDelegate> {
    UICollectionView *_cv;
    NSArray *_items;
    int32_t _gen;
    BOOL _haveItems;
    BOOL _listVisible;
    BOOL _suppressedByTap;
}
+ (instancetype)shared;
- (void)setItems:(NSArray *)items gen:(int32_t)gen;
- (void)setListVisible:(BOOL)visible gen:(int32_t)gen;
- (void)reloadNames;
- (void)updateShown;
@end

@implementation SFPBuyCatalogView
+ (instancetype)shared {
    static SFPBuyCatalogView *s = nil;
    if (!s) s = [[SFPBuyCatalogView alloc] initWithFrame:CGRectZero];
    return s;
}

- (instancetype)initWithFrame:(CGRect)frame {
    if ((self = [super initWithFrame:frame])) {
        self.backgroundColor = [UIColor colorWithRed:0.93f green:0.96f blue:0.99f alpha:0.97f];
        self.layer.cornerRadius = 14.0f;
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
        [self addSubview:_cv];
    }
    return self;
}

- (void)dealloc {
    [_cv release];
    [_items release];
    [super dealloc];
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
    CGFloat h = MIN(MAX(wb.size.height * 0.24f, 170.0f), 240.0f);
    self.frame = CGRectMake(8.0f, wb.size.height - h - 8.0f, wb.size.width - 16.0f, h);
    _cv.frame = self.bounds;
    UICollectionViewFlowLayout *fl = (UICollectionViewFlowLayout *)_cv.collectionViewLayout;
    CGFloat cellH = h - 20.0f;
    fl.itemSize = CGSizeMake(MIN(150.0f, cellH * 0.85f), cellH);
}

- (void)updateShown {
    BOOL show = sSFPBuyCatalogOn && _haveItems && _listVisible && !_suppressedByTap;
    if (show) [self layoutInWindow];
    self.hidden = !show;
}

- (void)setItems:(NSArray *)items gen:(int32_t)gen {
    [_items release];
    _items = [items retain];
    _gen = gen;
    _haveItems = YES;
    _listVisible = YES;
    _suppressedByTap = NO;
    [_cv reloadData];
    if ([_items count]) [_cv setContentOffset:CGPointZero animated:NO];
    [self updateShown];
    if (!sSFPBuyNames || [sSFPBuyNames count] == 0) {
        SFPBuyFetchCatalog(^{ [[SFPBuyCatalogView shared] reloadNames]; });
    }
}

- (void)setListVisible:(BOOL)visible gen:(int32_t)gen {
    if (gen < _gen) return;
    if (visible && !_listVisible) _suppressedByTap = NO;   // buy menu came back
    _listVisible = visible;
    if (!visible) _haveItems = (gen == _gen) && _haveItems;
    [self updateShown];
}

- (void)reloadNames {
    [_cv reloadData];
}

- (NSInteger)collectionView:(UICollectionView *)cv numberOfItemsInSection:(NSInteger)section {
    return (NSInteger)[_items count];
}

- (UICollectionViewCell *)collectionView:(UICollectionView *)cv cellForItemAtIndexPath:(NSIndexPath *)ip {
    SFPBuyCell *cell = (SFPBuyCell *)[cv dequeueReusableCellWithReuseIdentifier:@"c" forIndexPath:ip];
    NSDictionary *item = [_items objectAtIndex:(NSUInteger)ip.item];
    [cell configureWithItem:item info:[sSFPBuyNames objectForKey:[item objectForKey:@"id"]]];
    return cell;
}

- (void)collectionView:(UICollectionView *)cv didSelectItemAtIndexPath:(NSIndexPath *)ip {
    if ((NSUInteger)ip.item >= [_items count]) return;
    NSDictionary *item = [_items objectAtIndex:(NSUInteger)ip.item];
    void *ot = (void *)(uintptr_t)[[item objectForKey:@"ot"] unsignedLongValue];
    int inv = [[item objectForKey:@"inv"] intValue];
    SFPBuyCatalogQueueTap(_gen, ot, inv > 0);
    if (![[item objectForKey:@"locked"] boolValue]) {
        _suppressedByTap = YES;   // placement starts; come back when the buy menu does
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

// Main thread (Addons panel switch). Takes effect on the next category open.
static void SFPSetNativeBuyCatalogEnabled(BOOL on) {
    [[NSUserDefaults standardUserDefaults] setBool:on forKey:kSFPPrefNativeBuyCatalog];
    sSFPBuyCatalogOn = on;
    OSMemoryBarrier();
    [[SFPBuyCatalogView shared] updateShown];
}
