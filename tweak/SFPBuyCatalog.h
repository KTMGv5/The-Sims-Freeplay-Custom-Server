/*
 * SFPBuyCatalog.h - buy-mode catalog UI for SFPPrivateAddons (UICollectionView, iOS 8+).
 * The game side (hooks, captured lists, pictures, names, sorting) is in SFPBuyCatalogGame.h,
 * which the iOS 5-7 tweak shares with its own plain UI (legacy/SFPBuyCatalogLite.h).
 */

// What SFPBuyCatalogGame.h needs from the tweak that includes it.
#define SFP_THUMB_PX            160            // rendered size (iPad retina card ~80 pt)
#define SFP_THUMB_MAX_INFLIGHT  4
#define SFP_THUMB_SCALE         2.0f
#define SFP_THUMB_MEM_COUNT     400
#define SFP_THUMB_DIR           @"sfp_buy_thumbs_v1"

static NSString *SFPBuyServerBase(void) {
    NSString *base = [[SFPHost() serverURL] description];
    while ([base hasSuffix:@"/"]) base = [base substringToIndex:[base length] - 1];
    return base;
}

// done runs on a background queue; data is nil on a transport error.
static void SFPBuyHTTPGet(NSURLRequest *req, void (^done)(NSInteger code, NSString *etag, NSData *data)) {
    NSURLSessionDataTask *task = [[NSURLSession sharedSession] dataTaskWithRequest:req
        completionHandler:^(NSData *data, NSURLResponse *resp, NSError *err) {
            BOOL http = [resp isKindOfClass:[NSHTTPURLResponse class]];
            done(http ? [(NSHTTPURLResponse *)resp statusCode] : 0,
                 http ? [[(NSHTTPURLResponse *)resp allHeaderFields] objectForKey:@"Etag"] : nil,
                 err ? nil : data);
        }];
    [task resume];
}

#import "SFPBuyCatalogGame.h"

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
    UICollectionViewFlowLayout *fl = (UICollectionViewFlowLayout *)_cv.collectionViewLayout;
    if (UI_USER_INTERFACE_IDIOM() != UIUserInterfaceIdiomPad) {
        [self layoutPhoneWidth:W height:H flow:fl];
        return;
    }
    // The stock iPad item strip (measured on iPad 4): x 11.1%..88.9%, y 79.6%..99.3%,
    // between the Furniture/House and Outdoors/Inventory buttons, below the category tabs.
    CGFloat h = floorf(H * 0.190f);
    self.frame = CGRectMake(floorf(W * 0.113f), floorf(H * 0.800f), floorf(W * 0.774f), h);
    if (_kbTop > 0.0f && CGRectGetMaxY(self.frame) > _kbTop - 6.0f) {
        CGRect f = self.frame;
        f.origin.y = MAX(0.0f, _kbTop - h - 6.0f);
        self.frame = f;
    }
    // Search box over the sort button, in a column left of the items.
    CGFloat cw = 130.0f, gap = 8.0f;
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
    CGFloat cellH = h - 16.0f;
    fl.sectionInset = UIEdgeInsetsMake(8.0f, 8.0f, 8.0f, 8.0f);
    fl.minimumLineSpacing = 8.0f;
    fl.itemSize = CGSizeMake(MIN(140.0f, floorf(cellH * 0.95f)), cellH);
}

// iPhone: search and sort in a row on top, then three columns that scroll up and down.
- (void)layoutPhoneWidth:(CGFloat)W height:(CGFloat)H flow:(UICollectionViewFlowLayout *)fl {
    CGRect f = SFPBuyPhoneFrame(W, H);
    if (_kbTop > 0.0f && CGRectGetMaxY(f) > _kbTop - 4.0f) {
        f.origin.y = 4.0f;
        f.size.height = MAX(60.0f, _kbTop - 8.0f);
    }
    self.frame = f;
    CGFloat gap = 5.0f, rowH = 28.0f, w = f.size.width;
    CGFloat sortW = floorf((w - 3.0f * gap) * 0.42f);
    _banner.frame = CGRectZero;   // no room for it
    _search.frame = CGRectMake(gap, gap, w - sortW - 3.0f * gap, rowH);
    _sort.frame = CGRectMake(w - sortW - gap, gap, sortW, rowH);
    CGFloat top = rowH + 2.0f * gap;
    _cv.frame = CGRectMake(0.0f, top, w, f.size.height - top);
    _cv.alwaysBounceHorizontal = NO;
    _cv.alwaysBounceVertical = YES;
    _empty.frame = _cv.frame;
    [self layoutFall];
    CGFloat cellW = floorf((w - 4.0f * gap) / 3.0f);
    fl.scrollDirection = UICollectionViewScrollDirectionVertical;
    fl.sectionInset = UIEdgeInsetsMake(0.0f, gap, gap, gap);
    fl.minimumInteritemSpacing = 0.0f;
    fl.minimumLineSpacing = gap;
    fl.itemSize = CGSizeMake(cellW, floorf(cellW * 1.4f));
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
    BOOL same = SFPBuySameCategory(_items, items);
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
    if ([_shown count] && !same) [_cv setContentOffset:CGPointZero animated:NO];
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
