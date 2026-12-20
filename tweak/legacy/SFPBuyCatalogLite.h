/*
 * SFPBuyCatalogLite.h - buy-mode catalog for SFPPrivateLegacy (iOS 5.1-7, iPhone 3GS and up).
 * Game side: ../SFPBuyCatalogGame.h. This file is the plain UI: a scroll view that only keeps
 * the cells on screen, flat opaque views, no themes, shadows, rounded corners or animations.
 * UICollectionView, attributed labels and NSURLSession don't exist on iOS 5, so none of them here.
 */

#define SFP_BUY_LITE 1
#define SFP_THUMB_PX            (SFPGetNativeScreenScale() > 1.5f ? 128 : 64)
#define SFP_THUMB_SCALE         (SFPGetNativeScreenScale() > 1.5f ? 2.0f : 1.0f)
#define SFP_THUMB_MAX_INFLIGHT  2
#define SFP_THUMB_MEM_COUNT     96
#define SFP_THUMB_DIR           @"sfp_buy_thumbs_lite"
#define SFPAddonBreadcrumb      SFPRecordBreadcrumbC

static NSString *SFPBuyServerBase(void) {
    NSString *base = [[SFPPrivateManager shared] serverURL];
    while ([base hasSuffix:@"/"]) base = [base substringToIndex:[base length] - 1];
    return base;
}

// done runs on a background queue; data is nil on a transport error.
static void SFPBuyHTTPGet(NSURLRequest *req, void (^done)(NSInteger code, NSString *etag, NSData *data)) {
    static NSOperationQueue *q = nil;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        q = [[NSOperationQueue alloc] init];
        [q setMaxConcurrentOperationCount:2];
    });
    // Runtime lookup, like -requestPath: (these classes moved between frameworks after iOS 6).
    [objc_getClass("NSURLConnection") sendAsynchronousRequest:req queue:q
                                            completionHandler:^(NSURLResponse *resp, NSData *data, NSError *err) {
        BOOL http = [resp respondsToSelector:@selector(statusCode)];
        done(http ? [(id)resp statusCode] : 0,
             http ? [[(id)resp allHeaderFields] objectForKey:@"Etag"] : nil,
             err ? nil : data);
    }];
}

#import "../SFPBuyCatalogGame.h"

// ============================================================================
// Cell
// ============================================================================
@interface SFPLiteCell : UIView {
@public
    UIImageView *_thumb;
    UILabel *_name;
    UILabel *_price;
    UILabel *_tag;      // stars or inventory count
    NSString *_tid;
    NSUInteger _index;
}
@end

@implementation SFPLiteCell
- (UILabel *)label:(CGFloat)size lines:(NSInteger)lines {
    UILabel *l = [[UILabel alloc] initWithFrame:CGRectZero];
    l.backgroundColor = [UIColor whiteColor];
    l.font = [UIFont systemFontOfSize:size];
    l.textAlignment = NSTextAlignmentCenter;
    l.numberOfLines = lines;
    [self addSubview:l];
    return l;
}
- (id)initWithFrame:(CGRect)frame {
    self = [super initWithFrame:frame];
    if (self) {
        self.opaque = YES;
        self.backgroundColor = [UIColor whiteColor];
        _thumb = [[UIImageView alloc] initWithFrame:CGRectZero];
        _thumb.opaque = YES;
        _thumb.backgroundColor = [UIColor whiteColor];
        _thumb.contentMode = UIViewContentModeScaleAspectFit;
        [self addSubview:_thumb];
        _name = [self label:9.0f lines:2];
        _price = [self label:10.0f lines:1];
        _price.font = [UIFont boldSystemFontOfSize:10.0f];
        _price.adjustsFontSizeToFitWidth = YES;
        _tag = [self label:9.0f lines:1];
        _tag.textAlignment = NSTextAlignmentLeft;
    }
    return self;
}
- (void)dealloc {
    [_thumb release];
    [_name release];
    [_price release];
    [_tag release];
    [_tid release];
    [super dealloc];
}
- (void)layoutSubviews {
    [super layoutSubviews];
    CGSize s = self.bounds.size;
    CGFloat side = floorf(MIN(s.width - 4.0f, s.height - 36.0f));
    _thumb.frame = CGRectMake(floorf((s.width - side) * 0.5f), 1.0f, side, side);
    _name.frame = CGRectMake(1.0f, side + 1.0f, s.width - 2.0f, 22.0f);
    _price.frame = CGRectMake(1.0f, s.height - 13.0f, s.width - 2.0f, 12.0f);
    _tag.frame = CGRectMake(1.0f, 1.0f, 12.0f + 8.0f * (CGFloat)MAX((NSInteger)[_tag.text length] - 1, 0), 10.0f);
}
- (void)showItem:(NSDictionary *)item {
    NSString *tid = [item objectForKey:@"id"];
    NSDictionary *info = [sSFPBuyNames objectForKey:tid];
    [_tid release];
    _tid = [tid copy];
    void *ot = (void *)(uintptr_t)[[item objectForKey:@"ot"] unsignedLongValue];
    // Surfaces and objects with a prebuilt icon ("ic") come from the server.
    _thumb.image = SFPThumbFor(tid, ot, [[item objectForKey:@"surf"] boolValue] || [[info objectForKey:@"ic"] boolValue]);
    _name.text = SFPBuyItemName(item);
    BOOL locked = [[item objectForKey:@"locked"] boolValue];
    long lvl = [[info objectForKey:@"lvl"] longValue];
    int inv = [[item objectForKey:@"inv"] intValue], q = [[item objectForKey:@"q"] intValue];
    if (locked) _price.text = lvl > 0 ? [NSString stringWithFormat:@"Level %ld", lvl] : @"Locked";
    else if ([[item objectForKey:@"owned"] boolValue]) _price.text = @"Owned";
    else _price.text = SFPBuyPriceText(info, [item objectForKey:@"gp"]);
    _name.textColor = locked ? [UIColor grayColor] : [UIColor blackColor];
    _price.textColor = locked ? [UIColor grayColor] : [UIColor colorWithRed:0.0f green:0.40f blue:0.15f alpha:1.0f];
    if (inv > 0) {
        _tag.text = [NSString stringWithFormat:@"x%d", inv];
        _tag.textColor = [UIColor blueColor];
    } else {
        _tag.text = q > 0 ? [@"\u2605\u2605\u2605\u2605\u2605" substringToIndex:(NSUInteger)MIN(q, 5)] : nil;
        _tag.textColor = [UIColor orangeColor];
    }
    _tag.hidden = ([_tag.text length] == 0);
    [self setNeedsLayout];
}
- (void)setChosen:(BOOL)on {
    UIColor *c = on ? [UIColor colorWithRed:1.0f green:0.95f blue:0.65f alpha:1.0f] : [UIColor whiteColor];
    self.backgroundColor = c;
    _name.backgroundColor = c;
    _price.backgroundColor = c;
}
@end

// ============================================================================
// Grid: one row that scrolls sideways (iPad strip) or columns that scroll down (iPhone)
// ============================================================================
@class SFPBuyCatalogView;
@interface SFPLiteGrid : UIScrollView {
@public
    SFPBuyCatalogView *_owner;      // not retained
    NSArray *_rows;                 // items shown
    NSMutableArray *_live, *_spare;
    BOOL _down;                     // SFP_LITE_COLUMNS columns that scroll down, else one row sideways
    CGSize _cell;
    NSString *_selectedId;
}
- (void)reload;
@end

@interface SFPBuyCatalogView : UIView <UITextFieldDelegate> {
    SFPLiteGrid *_grid;
    NSArray *_items;            // what the game listed
    UITextField *_search;
    UIButton *_sort;
    UILabel *_empty;
    int _sortMode;
    CGFloat _kbTop;             // top of the keyboard in overlay coords, 0 when it is down
    int32_t _gen;
    BOOL _haveItems;
    BOOL _listVisible;
    BOOL _suppressedByTap;
    BOOL _hiddenSinceTap;
}
+ (SFPBuyCatalogView *)shared;
- (void)setItems:(NSArray *)items gen:(int32_t)gen;
- (void)setListVisible:(BOOL)visible gen:(int32_t)gen;
- (void)reloadNames;
- (void)tapItem:(NSDictionary *)item;
@end

#define SFP_LITE_GAP 4.0f
#define SFP_LITE_COLUMNS 3   // constant, so no __divsi3 call (missing from some old libSystems)

@implementation SFPLiteGrid
- (id)initWithFrame:(CGRect)frame {
    self = [super initWithFrame:frame];
    if (self) {
        _live = [[NSMutableArray alloc] init];
        _spare = [[NSMutableArray alloc] init];
        self.opaque = YES;
        self.scrollsToTop = NO;
        UITapGestureRecognizer *tap = [[UITapGestureRecognizer alloc] initWithTarget:self action:@selector(onTap:)];
        [self addGestureRecognizer:tap];
        [tap release];
        [[NSNotificationCenter defaultCenter] addObserver:self selector:@selector(onThumb:)
                                                     name:kSFPThumbReadyNote object:nil];
    }
    return self;
}
- (void)dealloc {
    [[NSNotificationCenter defaultCenter] removeObserver:self];
    [_rows release];
    [_live release];
    [_spare release];
    [_selectedId release];
    [super dealloc];
}
- (CGRect)rectFor:(NSUInteger)i {
    NSInteger col = _down ? (NSInteger)i % SFP_LITE_COLUMNS : (NSInteger)i;
    NSInteger row = _down ? (NSInteger)i / SFP_LITE_COLUMNS : 0;
    return CGRectMake(SFP_LITE_GAP + (CGFloat)col * (_cell.width + SFP_LITE_GAP),
                      SFP_LITE_GAP + (CGFloat)row * (_cell.height + SFP_LITE_GAP), _cell.width, _cell.height);
}
- (void)retire:(SFPLiteCell *)c {
    SFPThumbUnwant(c->_tid);    // not drawn yet and no longer needed
    c.hidden = YES;
    [_spare addObject:c];
    [_live removeObject:c];
}
- (void)updateContentSize {
    NSInteger n = (NSInteger)[_rows count];
    NSInteger lines = _down ? (n + SFP_LITE_COLUMNS - 1) / SFP_LITE_COLUMNS : n;
    CGFloat step = (_down ? _cell.height : _cell.width) + SFP_LITE_GAP, len = SFP_LITE_GAP + (CGFloat)lines * step;
    CGSize b = self.bounds.size;
    self.contentSize = _down ? CGSizeMake(b.width, len) : CGSizeMake(len, b.height);
    CGPoint o = self.contentOffset;
    o.x = MAX(0.0f, MIN(o.x, self.contentSize.width - b.width));
    o.y = MAX(0.0f, MIN(o.y, self.contentSize.height - b.height));
    if (!CGPointEqualToPoint(o, self.contentOffset)) self.contentOffset = o;
}
- (void)reload {
    for (SFPLiteCell *c in [NSArray arrayWithArray:_live]) [self retire:c];
    [self updateContentSize];
    [self setNeedsLayout];
}
// "Seen" marks clear the game's "new" badge, like the stock list does for the cards it shows.
- (void)markSeen:(NSDictionary *)item {
    if ([[item objectForKey:@"owned"] boolValue]) return;
    static NSMutableSet *marked = nil;
    if (!marked) marked = [[NSMutableSet alloc] init];
    NSString *tid = [item objectForKey:@"id"];
    uint8_t *ot = (uint8_t *)(uintptr_t)[[item objectForKey:@"ot"] unsignedLongValue];
    if (!ot || ![tid length] || [marked containsObject:tid]) return;
    [marked addObject:tid];
    NSNumber *symNum = [item objectForKey:@"sym"];
    uint32_t sym = symNum ? (uint32_t)[symNum unsignedIntValue] : *(uint32_t *)ot;
    pthread_mutex_lock(&sSFPBuySeenLock);
    if (sSFPBuySeenN < 256) sSFPBuySeenQ[sSFPBuySeenN++] = sym;
    pthread_mutex_unlock(&sSFPBuySeenLock);
}
- (void)layoutSubviews {
    [super layoutSubviews];
    NSUInteger n = [_rows count];
    if (!n || _cell.width < 1.0f || _cell.height < 1.0f) return;
    CGRect b = self.bounds;
    CGFloat step = (_down ? _cell.height : _cell.width) + SFP_LITE_GAP;
    CGFloat from = _down ? CGRectGetMinY(b) : CGRectGetMinX(b), to = _down ? CGRectGetMaxY(b) : CGRectGetMaxX(b);
    NSInteger per = _down ? SFP_LITE_COLUMNS : 1;
    NSInteger first = MAX(0, (NSInteger)floorf((from - SFP_LITE_GAP) / step)) * per;
    NSInteger last = MIN((NSInteger)n, ((NSInteger)floorf((to - SFP_LITE_GAP) / step) + 1) * per);   // exclusive
    for (NSInteger k = (NSInteger)[_live count] - 1; k >= 0; k--) {
        SFPLiteCell *c = [_live objectAtIndex:(NSUInteger)k];
        if ((NSInteger)c->_index < first || (NSInteger)c->_index >= last) [self retire:c];
    }
    for (NSInteger i = first; i < last; i++) {
        BOOL have = NO;
        for (SFPLiteCell *c in _live) if ((NSInteger)c->_index == i) { have = YES; break; }
        if (have) continue;
        SFPLiteCell *c = [[[_spare lastObject] retain] autorelease];
        if (c) [_spare removeLastObject];
        else {
            c = [[[SFPLiteCell alloc] initWithFrame:CGRectZero] autorelease];
            [self insertSubview:c atIndex:0];   // under the scroll indicators
        }
        NSDictionary *item = [_rows objectAtIndex:(NSUInteger)i];
        c->_index = (NSUInteger)i;
        c.frame = [self rectFor:(NSUInteger)i];
        c.hidden = NO;
        [c showItem:item];
        [c setChosen:(_selectedId && [_selectedId isEqualToString:c->_tid])];
        [_live addObject:c];
        [self markSeen:item];
    }
}
- (void)onThumb:(NSNotification *)note {
    for (SFPLiteCell *c in _live)
        if ([c->_tid isEqualToString:[note object]]) c->_thumb.image = [sSFPThumbMem objectForKey:c->_tid];
}
- (void)onTap:(UITapGestureRecognizer *)g {
    CGPoint p = [g locationInView:self];
    for (SFPLiteCell *c in _live) {
        if (!CGRectContainsPoint(c.frame, p) || c->_index >= [_rows count]) continue;
        NSDictionary *item = [_rows objectAtIndex:c->_index];
        [_selectedId release];
        _selectedId = [c->_tid copy];
        for (SFPLiteCell *o in _live) [o setChosen:[o->_tid isEqualToString:_selectedId]];
        [_owner tapItem:item];
        return;
    }
}
@end

// ============================================================================
// Panel: search box, sort button, grid
// ============================================================================
@implementation SFPBuyCatalogView
+ (SFPBuyCatalogView *)shared {
    static SFPBuyCatalogView *s = nil;
    if (!s) s = [[SFPBuyCatalogView alloc] initWithFrame:CGRectZero];
    return s;
}

- (id)initWithFrame:(CGRect)frame {
    self = [super initWithFrame:frame];
    if (self) {
        (void)SFPGetNativeScreenScale();    // cached here for the game thread (picture size)
        UIColor *bg = [UIColor colorWithRed:0.20f green:0.55f blue:0.75f alpha:1.0f];
        self.hidden = YES;
        self.opaque = YES;
        self.backgroundColor = bg;
        _grid = [[SFPLiteGrid alloc] initWithFrame:CGRectZero];
        _grid.backgroundColor = bg;
        _grid->_owner = self;
        [self addSubview:_grid];

        _search = [[UITextField alloc] initWithFrame:CGRectZero];
        _search.backgroundColor = [UIColor whiteColor];
        _search.borderStyle = UITextBorderStyleLine;
        _search.font = [UIFont systemFontOfSize:13.0f];
        _search.contentVerticalAlignment = UIControlContentVerticalAlignmentCenter;
        _search.placeholder = @"Search";
        _search.clearButtonMode = UITextFieldViewModeWhileEditing;
        _search.autocorrectionType = UITextAutocorrectionTypeNo;
        _search.autocapitalizationType = UITextAutocapitalizationTypeNone;
        _search.returnKeyType = UIReturnKeyDone;
        _search.delegate = self;
        [_search addTarget:self action:@selector(refilter) forControlEvents:UIControlEventEditingChanged];
        [self addSubview:_search];

        _sortMode = (int)[[NSUserDefaults standardUserDefaults] integerForKey:@"sfp_buy_sort"];
        if (_sortMode < 0 || _sortMode >= SFPBuySortCount) _sortMode = 0;
        _sort = [[UIButton buttonWithType:UIButtonTypeCustom] retain];
        _sort.backgroundColor = [UIColor whiteColor];
        _sort.titleLabel.font = [UIFont systemFontOfSize:12.0f];
        _sort.titleLabel.adjustsFontSizeToFitWidth = YES;
        [_sort setTitleColor:[UIColor blackColor] forState:UIControlStateNormal];
        [_sort setTitle:SFPBuySortTitle(_sortMode) forState:UIControlStateNormal];
        [_sort addTarget:self action:@selector(nextSort) forControlEvents:UIControlEventTouchUpInside];
        [self addSubview:_sort];

        _empty = [[UILabel alloc] initWithFrame:CGRectZero];
        _empty.backgroundColor = [UIColor clearColor];
        _empty.textColor = [UIColor whiteColor];
        _empty.font = [UIFont systemFontOfSize:13.0f];
        _empty.textAlignment = NSTextAlignmentCenter;
        _empty.text = @"No items match";
        _empty.hidden = YES;
        [self addSubview:_empty];

        NSNotificationCenter *nc = [NSNotificationCenter defaultCenter];
        [nc addObserver:self selector:@selector(keyboardWillShow:) name:UIKeyboardWillShowNotification object:nil];
        [nc addObserver:self selector:@selector(keyboardWillHide:) name:UIKeyboardWillHideNotification object:nil];
        [nc addObserver:self selector:@selector(onMemoryWarning) name:UIApplicationDidReceiveMemoryWarningNotification
                 object:nil];
    }
    return self;
}

- (void)onMemoryWarning {
    [sSFPThumbMem removeAllObjects];
}

- (void)rebuildShown {
    [_grid->_rows release];
    _grid->_rows = [SFPBuyFilterSort(_items, _search.text, _sortMode) retain];
    _empty.hidden = !([_grid->_rows count] == 0 && [_items count] > 0);
    [_grid reload];
}

- (void)refilter {
    [self rebuildShown];
    _grid.contentOffset = CGPointZero;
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

- (void)keyboardWillShow:(NSNotification *)note {
    if (![_search isFirstResponder] || !self.superview) return;
    CGRect kb = [[[note userInfo] objectForKey:UIKeyboardFrameEndUserInfoKey] CGRectValue];
    _kbTop = [self.superview convertRect:kb fromView:nil].origin.y;
    if (!self.hidden) [self place];
}

- (void)keyboardWillHide:(NSNotification *)note {
    if (_kbTop == 0.0f) return;
    _kbTop = 0.0f;
    if (!self.hidden) [self place];
}

// The overlay is already turned to landscape on iOS 5-7, so plain landscape coordinates here.
- (void)place {
    UIView *over = [[SFPPrivateManager shared] hudOverlayInFront];
    if (!over) return;
    if (self.superview != over) [over insertSubview:self atIndex:0];
    CGFloat W = over.bounds.size.width, H = over.bounds.size.height, gap = SFP_LITE_GAP;
    CGRect f;
    if (UI_USER_INTERFACE_IDIOM() == UIUserInterfaceIdiomPad) {
        // The stock iPad strip between the side buttons, below the category tabs.
        f = CGRectMake(floorf(W * 0.113f), floorf(H * 0.800f), floorf(W * 0.774f), floorf(H * 0.190f));
        if (_kbTop > 0.0f) f.origin.y = MAX(0.0f, _kbTop - f.size.height - 4.0f);
        CGFloat side = 130.0f, rowH = 34.0f, top = floorf((f.size.height - 2.0f * rowH - 8.0f) * 0.5f);
        _search.frame = CGRectMake(8.0f, top, side, rowH);
        _sort.frame = CGRectMake(8.0f, top + rowH + 8.0f, side, rowH);
        _grid.frame = CGRectMake(side + 12.0f, 0.0f, f.size.width - side - 12.0f, f.size.height);
        _grid->_down = NO;
        CGFloat ch = f.size.height - 2.0f * gap;
        _grid->_cell = CGSizeMake(floorf(MIN(110.0f, ch * 0.8f)), ch);
    } else {
        f = SFPBuyPhoneFrame(W, H);
        if (_kbTop > 0.0f) {
            f.origin.y = 4.0f;
            f.size.height = MAX(60.0f, _kbTop - 8.0f);
        }
        CGFloat rowH = 26.0f, sortW = floorf((f.size.width - 3.0f * gap) * 0.42f);
        _search.frame = CGRectMake(gap, gap, f.size.width - sortW - 3.0f * gap, rowH);
        _sort.frame = CGRectMake(f.size.width - sortW - gap, gap, sortW, rowH);
        CGFloat top = rowH + gap;
        _grid.frame = CGRectMake(0.0f, top, f.size.width, f.size.height - top);
        _grid->_down = YES;
        CGFloat cw = floorf((f.size.width - 4.0f * gap) / 3.0f);
        _grid->_cell = CGSizeMake(cw, floorf(cw * 0.75f) + 36.0f);
    }
    self.frame = f;
    _empty.frame = _grid.frame;
    [_grid reload];
}

- (void)updateShown {
    BOOL show = sSFPBuyCatalogOn && _haveItems && _listVisible && !_suppressedByTap;
    if (show) [self place];
    else if ([_search isFirstResponder]) [_search resignFirstResponder];
    if (self.hidden == !show) return;
    self.hidden = !show;
    [[SFPPrivateManager shared] setPillCovered:show];
}

- (void)setItems:(NSArray *)items gen:(int32_t)gen {
    BOOL same = SFPBuySameCategory(_items, items);
    [_items release];
    _items = [items retain];
    _gen = gen;
    _haveItems = YES;
    _listVisible = YES;
    // Selecting an item makes the game list the category again right away, a tick before its
    // placement tool shows up: keep the tap's hide until the tool starts (or the fallback).
    if (_hiddenSinceTap) _suppressedByTap = NO;
    if (!same && [_search.text length]) _search.text = @"";
    [self rebuildShown];
    if (!same) _grid.contentOffset = CGPointZero;
    [self updateShown];
    if (![sSFPBuyNames count]) SFPBuyFetchCatalog(^{ [[SFPBuyCatalogView shared] reloadNames]; });
}

- (void)setListVisible:(BOOL)visible gen:(int32_t)gen {
    if (gen < _gen) return;
    if (visible && !_listVisible) _suppressedByTap = NO;   // buy menu came back
    if (!visible) _hiddenSinceTap = YES;
    _listVisible = visible;
    if (!visible) _haveItems = (gen == _gen) && _haveItems;
    [self updateShown];
}

- (void)reloadNames {
    [self rebuildShown];
}

- (void)tapItem:(NSDictionary *)item {
    void *ot = (void *)(uintptr_t)[[item objectForKey:@"ot"] unsignedLongValue];
    int inv = [[item objectForKey:@"inv"] intValue];
    SFPBuyCatalogQueueTap(_gen, ot, [[item objectForKey:@"surf"] boolValue] ? 2 : (inv > 0 ? 1 : 0));
    if ([[item objectForKey:@"locked"] boolValue]) return;
    // Placement starts: the tick reports the list hidden while the game's tool is active and
    // visible again once the item is placed or cancelled.
    _suppressedByTap = YES;
    _hiddenSinceTap = NO;
    [self updateShown];
    [NSObject cancelPreviousPerformRequestsWithTarget:self selector:@selector(tapFallback) object:nil];
    [self performSelector:@selector(tapFallback) withObject:nil afterDelay:2.5];
}

// The game started no tool (e.g. it showed a dialog instead): don't stay hidden.
- (void)tapFallback {
    if (_suppressedByTap && !_hiddenSinceTap) {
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
