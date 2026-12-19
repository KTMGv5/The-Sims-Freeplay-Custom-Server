/*
 * SFP client for The Sims FreePlay v119 on current iOS (arm64, iOS 15+), no jailbreak.
 *
 * Embedded in the re-signed app as Frameworks/SFPModern.dylib (tools/build_modern_ipa.py). It only
 * uses the Objective-C runtime: no Substrate, no code patching, no writes to the game's code.
 *
 *   1. Network  EA hosts -> the private server. The game's request manager and downloader, and EA
 *               Nimble, all create NSURLSession tasks or NSURLConnections.
 *   2. Sign-in  GKLocalPlayer answers with the private account ("G:sfp_<id>"), as on 5.26.1.
 *   3. Store    StoreKit 1 purchases are paid with Playtime Points.
 *   4. Panel    the SFP button: Home, Towns, Account, Admin (admins) and Settings.
 *
 * The session token is sent in a header, and over HTTPS to the public server. The server checks the
 * account's role on every admin request; hiding the tab is only cosmetic.
 */
#import <CommonCrypto/CommonKeyDerivation.h>
#import <GameKit/GameKit.h>
#import <StoreKit/StoreKit.h>
#import <UIKit/UIKit.h>
#import <objc/runtime.h>

#ifndef SFP_VERSION
#define SFP_VERSION "dev"
#endif
#define SFPLog(fmt, ...) NSLog(@"[SFPModern] " fmt, ##__VA_ARGS__)

static NSString *const kPublicHost = @"fp.idobyte.com";
static NSString *const kDefaultServer = @"https://fp.idobyte.com";
static NSString *const kServerKey = @"sfp_server_url";

static void SFPOnMain(dispatch_block_t b) {
    if ([NSThread isMainThread]) b(); else dispatch_async(dispatch_get_main_queue(), b);
}

static NSString *SFPStr(NSDictionary *d, NSString *k) {
    id v = [d isKindOfClass:[NSDictionary class]] ? d[k] : nil;
    if ([v isKindOfClass:[NSString class]]) return v;
    return [v isKindOfClass:[NSNumber class]] ? [v stringValue] : @"";
}
static NSInteger SFPInt(NSDictionary *d, NSString *k) { return [SFPStr(d, k) integerValue]; }
static BOOL SFPBool(NSDictionary *d, NSString *k) { return [SFPStr(d, k) boolValue]; }
static NSDictionary *SFPDict(NSDictionary *d, NSString *k) {
    id v = [d isKindOfClass:[NSDictionary class]] ? d[k] : nil;
    return [v isKindOfClass:[NSDictionary class]] ? v : nil;
}
static NSArray *SFPArr(NSDictionary *d, NSString *k) {
    id v = [d isKindOfClass:[NSDictionary class]] ? d[k] : nil;
    return [v isKindOfClass:[NSArray class]] ? v : @[];
}

// ---- hooks -------------------------------------------------------------------------------------

/* Replaces `sel` on `cls` itself (never on a superclass it is inherited from); *orig gets the old IMP. */
static BOOL SFPHook(Class cls, SEL sel, id block, IMP *orig) {
    Method m = cls ? class_getInstanceMethod(cls, sel) : NULL;
    if (!m) {
        SFPLog(@"no -[%@ %@]", cls, NSStringFromSelector(sel));
        return NO;
    }
    // The caller's block reads *orig, so it must be set before the replacement goes live
    if (orig) *orig = method_getImplementation(m);
    IMP old = class_replaceMethod(cls, sel, imp_implementationWithBlock(block), method_getTypeEncoding(m));
    if (orig && old) *orig = old;
    return YES;
}
static BOOL SFPHookClass(Class cls, SEL sel, id block, IMP *orig) {
    return cls ? SFPHook(object_getClass(cls), sel, block, orig) : NO;
}

// ---- server address and URL rewriting ----------------------------------------------------------

static NSString *SFPNormalizeServer(NSString *raw) {
    NSString *s = [raw ?: @"" stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
    while ([s hasSuffix:@"/"]) s = [s substringToIndex:s.length - 1];
    if (!s.length) return kDefaultServer;
    if ([s rangeOfString:@"://"].location == NSNotFound) s = [@"http://" stringByAppendingString:s];
    NSURLComponents *c = [NSURLComponents componentsWithString:s];
    if (!c.host.length) return kDefaultServer;
    // The public server has a valid certificate; home servers usually have none
    if ([c.host caseInsensitiveCompare:kPublicHost] == NSOrderedSame) return kDefaultServer;
    return s;
}

static NSString *SFPServer(void) {
    return SFPNormalizeServer([[NSUserDefaults standardUserDefaults] stringForKey:kServerKey]);
}

static BOOL SFPHostIn(NSString *host, NSArray<NSString *> *list) {
    for (NSString *d in list) {
        if ([host isEqualToString:d] || [host hasSuffix:[@"." stringByAppendingString:d]]) return YES;
    }
    return NO;
}

// File scope: clang 10 needs the C++ runtime for object statics inside functions
static NSArray<NSString *> *sAdHosts, *sGameHosts;

/* Same lists as the Android client (SFPPrivateClient.isTargetEADomain / isBlockedAdHost). */
static NSURL *SFPRewrite(NSURL *url) {
    NSString *host = url.host.lowercaseString, *scheme = url.scheme.lowercaseString;
    if (!host.length || !([scheme isEqualToString:@"http"] || [scheme isEqualToString:@"https"])) return url;
    // The server hands out http links for old iOS devices; use its certificate here
    if ([host isEqualToString:kPublicHost]) {
        if ([scheme isEqualToString:@"https"]) return url;
        NSURLComponents *c = [NSURLComponents componentsWithURL:url resolvingAgainstBaseURL:YES];
        c.scheme = @"https";
        c.port = nil;
        return c.URL ?: url;
    }
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        sAdHosts = @[@"doubleclick.net", @"googlesyndication.com", @"googleadservices.com", @"admob.com", @"ironsrc.com",
                @"supersonicads.com", @"applovin.com", @"applvn.com", @"tapjoy.com", @"anzu.io", @"unityads.unity3d.com",
                @"mediation.unity3d.com", @"vungle.com", @"mintegral.com", @"rayjump.com", @"mbridge.com", @"inmobi.com",
                @"chartboost.com", @"mopub.com", @"ads.eamobile.com", @"bidmachine.io", @"inner-active.mobi"];
        sGameHosts = @[@"cloudcell.com", @"eamobile.com", @"firemonkeys.akamaized.net", @"eamobile-a.akamaihd.net", @"tnt-ea.com",
               @"firemonkeys.com", @"firemonkeys.com.au", @"ea-mct-live.com", @"glulive.com", @"gluops.com", @"popcap.com", @"ea.com"];
    });
    if (SFPHostIn(host, sAdHosts)) return [NSURL URLWithString:@"http://127.0.0.1:1/blocked-ad"];
    if (!SFPHostIn(host, sGameHosts)) return url;
    NSURLComponents *from = [NSURLComponents componentsWithURL:url resolvingAgainstBaseURL:YES];
    NSURLComponents *to = [NSURLComponents componentsWithString:SFPServer()];
    if (!from || !to) return url;
    to.percentEncodedPath = [(to.percentEncodedPath ?: @"") stringByAppendingString:from.percentEncodedPath ?: @""];
    to.percentEncodedQuery = from.percentEncodedQuery;
    NSURL *out = to.URL ?: url;
    // Path only: queries can carry ids
    SFPLog(@"%@%@ -> %@", host, url.path, out.host);
    return out;
}

static NSURLRequest *SFPRewriteRequest(NSURLRequest *r) {
    if (!r.URL) return r;
    NSURL *u = SFPRewrite(r.URL);
    if (u == r.URL) return r;
    NSMutableURLRequest *m = [r mutableCopy];
    m.URL = u;
    if ([m valueForHTTPHeaderField:@"Host"]) [m setValue:nil forHTTPHeaderField:@"Host"];
    return m;
}

typedef id (*SFPMsg1)(id, SEL, id);
typedef id (*SFPMsg2)(id, SEL, id, id);
typedef id (*SFPMsg3)(id, SEL, id, id, id);

/* Hooks `name` (first argument: request or URL) on each class that implements it. */
static void SFPHookTask(NSArray<Class> *classes, NSString *name) {
    SEL sel = NSSelectorFromString(name);
    NSUInteger args = [name componentsSeparatedByString:@":"].count - 1;
    for (Class cls in classes) {
        Method m = class_getInstanceMethod(cls, sel);
        Class sup = class_getSuperclass(cls);
        if (!m || (sup && class_getInstanceMethod(sup, sel) == m)) continue; // inherited: hooked on the class that has it
        __block IMP orig = NULL;
        id (^fix)(id) = ^id(id a) {
            if ([a isKindOfClass:[NSURLRequest class]]) return SFPRewriteRequest(a);
            return [a isKindOfClass:[NSURL class]] ? SFPRewrite(a) : a;
        };
        id block = nil;
        if (args == 1) block = ^id(id s, id a) { return ((SFPMsg1)orig)(s, sel, fix(a)); };
        else if (args == 2) block = ^id(id s, id a, id b) { return ((SFPMsg2)orig)(s, sel, fix(a), b); };
        else if (args == 3) block = ^id(id s, id a, id b, id c) { return ((SFPMsg3)orig)(s, sel, fix(a), b, c); };
        if (!block) continue;
        orig = method_getImplementation(m);
        method_setImplementation(m, imp_implementationWithBlock(block));
    }
}

static void SFPInstallNetwork(void) {
    // Sessions are instances of private subclasses that may override the task methods
    NSMutableArray<Class> *classes = [NSMutableArray array];
    NSURLSession *probe = [NSURLSession sessionWithConfiguration:[NSURLSessionConfiguration ephemeralSessionConfiguration]];
    for (NSURLSession *s in @[[NSURLSession sharedSession], probe]) {
        for (Class c = object_getClass(s); c && c != [NSObject class]; c = class_getSuperclass(c)) {
            if (![classes containsObject:c]) [classes addObject:c];
        }
    }
    if (![classes containsObject:[NSURLSession class]]) [classes addObject:[NSURLSession class]];
    [probe invalidateAndCancel];
    for (NSString *n in @[@"dataTaskWithRequest:", @"dataTaskWithRequest:completionHandler:", @"dataTaskWithURL:",
                          @"dataTaskWithURL:completionHandler:", @"downloadTaskWithRequest:", @"downloadTaskWithRequest:completionHandler:",
                          @"downloadTaskWithURL:", @"downloadTaskWithURL:completionHandler:", @"uploadTaskWithRequest:fromData:",
                          @"uploadTaskWithRequest:fromFile:", @"uploadTaskWithStreamedRequest:",
                          @"uploadTaskWithRequest:fromData:completionHandler:", @"uploadTaskWithRequest:fromFile:completionHandler:",
                          @"dataTaskWithRequest:delegate:completionHandler:"]) {
        SFPHookTask(classes, n);
    }
    Class conn = [NSURLConnection class];
    static IMP o1, o2, o3, o4;
    SFPHook(conn, @selector(initWithRequest:delegate:startImmediately:), ^id(id s, NSURLRequest *r, id d, BOOL now) {
        return ((id (*)(id, SEL, id, id, BOOL))o1)(s, @selector(initWithRequest:delegate:startImmediately:), SFPRewriteRequest(r), d, now);
    }, &o1);
    SFPHook(conn, @selector(initWithRequest:delegate:), ^id(id s, NSURLRequest *r, id d) {
        return ((id (*)(id, SEL, id, id))o2)(s, @selector(initWithRequest:delegate:), SFPRewriteRequest(r), d);
    }, &o2);
    SFPHookClass(conn, @selector(sendAsynchronousRequest:queue:completionHandler:), ^(id s, NSURLRequest *r, id q, id h) {
        ((void (*)(id, SEL, id, id, id))o3)(s, @selector(sendAsynchronousRequest:queue:completionHandler:), SFPRewriteRequest(r), q, h);
    }, &o3);
    SFPHookClass(conn, @selector(sendSynchronousRequest:returningResponse:error:), ^id(id s, NSURLRequest *r, void *resp, void *err) {
        return ((id (*)(id, SEL, id, void *, void *))o4)(s, @selector(sendSynchronousRequest:returningResponse:error:), SFPRewriteRequest(r), resp, err);
    }, &o4);
    // The game's downloader finds its own entry again by the finished task's originalRequest URL. If
    // only the task is rewritten, the entry never matches and the download screen waits forever.
    static IMP o5;
    SFPHook(NSClassFromString(@"DownloadServiceImpl"), NSSelectorFromString(@"taskForRequest:"), ^id(id s, NSURLRequest *r) {
        return ((SFPMsg1)o5)(s, NSSelectorFromString(@"taskForRequest:"), SFPRewriteRequest(r));
    }, &o5);
}

// ---- account -----------------------------------------------------------------------------------

typedef void (^SFPReply)(NSDictionary *json);

@interface SFPClient : NSObject
@property (atomic, copy) NSString *token, *playerID, *username, *displayName, *role;
@property (atomic) NSInteger points, pointsPerMinute;
@property (atomic, copy) NSArray<NSDictionary *> *friends;
@property (atomic, copy) NSDictionary *weather;
@property (nonatomic, copy) void (^gameAuth)(UIViewController *, NSError *);
@property (nonatomic) BOOL authPending;
@property (nonatomic, copy) NSString *lastAnnouncement;
+ (instancetype)shared;
- (BOOL)signedIn;
- (void)send:(NSString *)method path:(NSString *)path body:(NSDictionary *)body reply:(SFPReply)reply;
- (void)apply:(NSDictionary *)json;
- (void)refresh:(SFPReply)reply;
- (void)signOut;
- (void)finishGameAuth;
@end

@interface SFPPanel : UIView
+ (void)open;
+ (void)openTab:(NSString *)tab;
+ (void)accountChanged;
+ (void)installButton;
@end

static void SFPAlert(NSString *title, NSString *message);

static NSString *SFPPrehash(NSString *user, NSString *password) {
    NSString *name = [user stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
    NSData *salt = [[@"sfp-login-v1:" stringByAppendingString:name.lowercaseString] dataUsingEncoding:NSUTF8StringEncoding];
    NSData *pw = [password dataUsingEncoding:NSUTF8StringEncoding];
    unsigned char out[32];
    if (CCKeyDerivationPBKDF(kCCPBKDF2, pw.bytes, pw.length, salt.bytes, salt.length, kCCPRFHmacAlgSHA1, 10000, out, 32) != 0) return @"";
    NSMutableString *hex = [NSMutableString string];
    for (int i = 0; i < 32; i++) [hex appendFormat:@"%02x", out[i]];
    return hex;
}

static SFPClient *sClient;
static NSTimer *sHeartbeat;

@implementation SFPClient {
    NSURLSession *_http;
}

+ (instancetype)shared {
    static dispatch_once_t once;
    dispatch_once(&once, ^{ sClient = [SFPClient new]; });
    return sClient;
}

- (instancetype)init {
    if ((self = [super init])) {
        NSDictionary *d = [[NSUserDefaults standardUserDefaults] dictionaryForKey:@"sfp_account"];
        _token = SFPStr(d, @"token");
        _playerID = SFPStr(d, @"player");
        _username = SFPStr(d, @"user");
        _displayName = SFPStr(d, @"name");
        _role = @"";
        _points = SFPInt(d, @"points");
        _friends = @[];
        NSURLSessionConfiguration *cfg = [NSURLSessionConfiguration ephemeralSessionConfiguration];
        cfg.timeoutIntervalForRequest = 15;
        _http = [NSURLSession sessionWithConfiguration:cfg];
    }
    return self;
}

- (BOOL)signedIn { return self.token.length > 0 && self.playerID.length > 0; }

- (void)save {
    NSUserDefaults *u = [NSUserDefaults standardUserDefaults];
    if ([self signedIn]) {
        [u setObject:@{@"token": self.token, @"player": self.playerID, @"user": self.username ?: @"",
                       @"name": self.displayName ?: @"", @"points": @(self.points)} forKey:@"sfp_account"];
    } else {
        [u removeObjectForKey:@"sfp_account"];
    }
}

/* Replies on the main thread, always with a dictionary; failures have "ok": false and a "message". */
- (void)send:(NSString *)method path:(NSString *)path body:(NSDictionary *)body reply:(SFPReply)reply {
    NSMutableURLRequest *r = [NSMutableURLRequest requestWithURL:[NSURL URLWithString:[SFPServer() stringByAppendingString:path]]];
    r.HTTPMethod = method;
    [r setValue:@"application/json" forHTTPHeaderField:@"Accept"];
    NSString *token = self.token;
    if (token.length) [r setValue:[@"Bearer " stringByAppendingString:token] forHTTPHeaderField:@"Authorization"];
    if (body) {
        r.HTTPBody = [NSJSONSerialization dataWithJSONObject:body options:0 error:NULL];
        [r setValue:@"application/json" forHTTPHeaderField:@"Content-Type"];
    }
    [[_http dataTaskWithRequest:r completionHandler:^(NSData *data, NSURLResponse *resp, NSError *err) {
        id j = data ? [NSJSONSerialization JSONObjectWithData:data options:0 error:NULL] : nil;
        NSInteger code = [resp isKindOfClass:[NSHTTPURLResponse class]] ? ((NSHTTPURLResponse *)resp).statusCode : 0;
        NSMutableDictionary *out = [j isKindOfClass:[NSDictionary class]] ? [j mutableCopy] : [NSMutableDictionary dictionary];
        if (code / 100 != 2) out[@"ok"] = @NO;
        if (!SFPBool(out, @"ok") && !SFPStr(out, @"message").length) {
            NSString *e = SFPStr(out, @"error");
            out[@"message"] = e.length ? e : (code ? [NSString stringWithFormat:@"The server answered with an error (%ld).", (long)code]
                                                   : @"Couldn't reach the server.");
        }
        SFPOnMain(^{
            // The session was replaced (password changed elsewhere)
            if (code == 401 && token.length && [token isEqualToString:self.token]) [self signOut];
            if (reply) reply(out);
        });
    }] resume];
}

- (void)apply:(NSDictionary *)json {
    NSDictionary *a = SFPDict(json, @"account");
    NSString *role = SFPStr(json, @"role").length ? SFPStr(json, @"role") : SFPStr(a, @"role");
    if (role.length) self.role = role;
    if (a) {
        if (SFPStr(a, @"auth_token").length) self.token = SFPStr(a, @"auth_token");
        self.playerID = SFPStr(a, @"gc_player_id");
        self.username = SFPStr(a, @"username");
        self.displayName = SFPStr(a, @"display_name").length ? SFPStr(a, @"display_name") : self.username;
    }
    NSDictionary *pts = a[@"playtime_points"] ? a : json;
    if (pts[@"playtime_points"]) self.points = SFPInt(pts, @"playtime_points");
    if (SFPInt(json, @"points_per_minute") > 0) self.pointsPerMinute = SFPInt(json, @"points_per_minute");
    if (json[@"friends"]) self.friends = SFPArr(json, @"friends");
    if (SFPDict(json, @"world_weather")) self.weather = SFPDict(json, @"world_weather");
    [self save];
    [SFPPanel accountChanged];
    NSDictionary *ann = SFPDict(json, @"announcement");
    NSString *body = SFPStr(ann, @"body"), *key = [SFPStr(ann, @"id") stringByAppendingString:body];
    if (body.length && ![key isEqualToString:self.lastAnnouncement]) {
        self.lastAnnouncement = key;
        SFPAlert(SFPStr(ann, @"title").length ? SFPStr(ann, @"title") : @"Server announcement", body);
    }
}

- (void)refresh:(SFPReply)reply {
    if (![self signedIn]) {
        if (reply) reply(@{@"ok": @NO, @"message": @"Not signed in."});
        return;
    }
    [self send:@"GET" path:@"/private/me" body:nil reply:^(NSDictionary *j) {
        if (SFPBool(j, @"ok")) [self apply:j];
        if (reply) reply(j);
    }];
}

- (void)signOut {
    self.token = self.playerID = self.displayName = self.role = @"";
    self.points = 0;
    self.friends = @[];
    [self save];
    [SFPPanel accountChanged];
}

/* Tells the game the outcome of the sign-in it asked for. */
- (void)finishGameAuth {
    void (^h)(UIViewController *, NSError *) = self.gameAuth;
    self.authPending = NO;
    if (!h) return;
    BOOL in = [self signedIn];
    SFPOnMain(^{ h(nil, in ? nil : [NSError errorWithDomain:GKErrorDomain code:GKErrorCancelled userInfo:nil]); });
}

- (void)heartbeat {
    if (![self signedIn] || [UIApplication sharedApplication].applicationState != UIApplicationStateActive) return;
    [self send:@"POST" path:@"/private/heartbeat" body:@{@"elapsed_sec": @60} reply:^(NSDictionary *j) {
        if (SFPBool(j, @"ok")) [self apply:j];
    }];
}
@end

// ---- Game Center -------------------------------------------------------------------------------

@interface SFPFriend : GKPlayer
@property (nonatomic, copy) NSDictionary *info;
@end
@implementation SFPFriend
- (NSString *)playerID { return SFPStr(self.info, @"gc_player_id"); }
- (NSString *)gamePlayerID { return SFPStr(self.info, @"gc_player_id"); }
- (NSString *)teamPlayerID { return SFPStr(self.info, @"gc_player_id"); }
- (NSString *)alias { return SFPStr(self.info, @"username"); }
- (NSString *)displayName { return SFPStr(self.info, @"display_name"); }
- (BOOL)isFriend { return YES; }
@end

static NSArray *SFPFriends(NSArray *ids) {
    NSMutableArray *out = [NSMutableArray array];
    for (NSDictionary *f in [SFPClient shared].friends) {
        if (ids && ![ids containsObject:SFPStr(f, @"gc_player_id")]) continue;
        SFPFriend *p = [SFPFriend new];
        p.info = f;
        if (p) [out addObject:p];
    }
    return out;
}

static void SFPInstallGameCenter(void) {
    Class lp = [GKLocalPlayer class], pl = [GKPlayer class];
    SFPClient *c = [SFPClient shared];
    SFPHook(lp, @selector(isAuthenticated), ^BOOL(id s) { return [c signedIn]; }, NULL);
    SFPHook(lp, @selector(isUnderage), ^BOOL(id s) { return NO; }, NULL);
    for (NSString *n in @[@"playerID", @"gamePlayerID", @"teamPlayerID"]) {
        SFPHook(lp, NSSelectorFromString(n), ^NSString *(id s) { return c.playerID ?: @""; }, NULL);
    }
    for (NSString *n in @[@"alias", @"displayName"]) {
        SFPHook(lp, NSSelectorFromString(n), ^NSString *(id s) { return c.displayName ?: @""; }, NULL);
    }
    void (^start)(void) = ^{
        SFPOnMain(^{
            if ([c signedIn]) {
                // Also finishes offline, with the stored account
                [c refresh:^(NSDictionary *j) {
                    if ([c signedIn]) [c finishGameAuth];
                    else [SFPPanel openTab:@"Account"];
                }];
            } else {
                [SFPPanel openTab:@"Account"];
            }
        });
    };
    SFPHook(lp, @selector(setAuthenticateHandler:), ^(id s, void (^h)(UIViewController *, NSError *)) {
        c.gameAuth = h;
        if (!h) return;
        c.authPending = YES;
        start();
    }, NULL);
    SFPHook(lp, @selector(authenticateHandler), ^id(id s) { return c.gameAuth; }, NULL);
    SFPHook(lp, NSSelectorFromString(@"authenticateWithCompletionHandler:"), ^(id s, void (^h)(NSError *)) {
        c.gameAuth = h ? ^(UIViewController *vc, NSError *e) { h(e); } : nil;
        c.authPending = YES;
        start();
    }, NULL);
    for (NSString *n in @[@"loadFriendPlayersWithCompletionHandler:", @"loadFriends:", @"loadRecentPlayersWithCompletionHandler:",
                          @"loadChallengableFriendsWithCompletionHandler:"]) {
        SFPHook(lp, NSSelectorFromString(n), ^(id s, void (^h)(NSArray *, NSError *)) {
            [c refresh:^(NSDictionary *j) { if (h) h(SFPFriends(nil), nil); }];
        }, NULL);
    }
    SFPHook(lp, NSSelectorFromString(@"loadFriendsWithCompletionHandler:"), ^(id s, void (^h)(NSArray *, NSError *)) {
        [c refresh:^(NSDictionary *j) { if (h) h([c.friends valueForKey:@"gc_player_id"] ?: @[], nil); }];
    }, NULL);
    SFPHookClass(pl, @selector(loadPlayersForIdentifiers:withCompletionHandler:), ^(id s, NSArray *ids, void (^h)(NSArray *, NSError *)) {
        if (h) SFPOnMain(^{ h(SFPFriends(ids ?: @[]), nil); });
    }, NULL);
    SFPHook([GKAchievement class], @selector(reportAchievementWithCompletionHandler:), ^(id s, void (^h)(NSError *)) {
        if (h) SFPOnMain(^{ h(nil); });
    }, NULL);
    SFPHookClass([GKAchievement class], @selector(loadAchievementsWithCompletionHandler:), ^(id s, void (^h)(NSArray *, NSError *)) {
        if (h) SFPOnMain(^{ h(@[], nil); });
    }, NULL);
}

// ---- Playtime Store ----------------------------------------------------------------------------

@interface SFPProduct : SKProduct
@property (nonatomic, copy) NSDictionary *info;
@end
@implementation SFPProduct
- (NSString *)productIdentifier { return SFPStr(self.info, @"product_id"); }
- (NSString *)localizedTitle { return SFPStr(self.info, @"title"); }
- (NSString *)localizedDescription { return SFPStr(self.info, @"description"); }
- (NSDecimalNumber *)price { return [NSDecimalNumber decimalNumberWithMantissa:(unsigned long long)MAX(0, SFPInt(self.info, @"points_cost")) exponent:0 isNegative:NO]; }
- (NSLocale *)priceLocale { return [NSLocale localeWithLocaleIdentifier:@"en_US@currency=XTS"]; }
- (id)introductoryPrice { return nil; }
- (NSArray *)discounts { return @[]; }
- (id)subscriptionPeriod { return nil; }
- (NSString *)subscriptionGroupIdentifier { return nil; }
- (BOOL)isDownloadable { return NO; }
@end

@interface SFPProductsResponse : SKProductsResponse
@property (nonatomic, copy) NSArray *items;
@end
@implementation SFPProductsResponse
- (NSArray *)products { return self.items ?: @[]; }
- (NSArray *)invalidProductIdentifiers { return @[]; }
@end

@interface SFPTransaction : SKPaymentTransaction
@property (nonatomic, strong) SKPayment *pay;
@property (nonatomic) SKPaymentTransactionState st;
@property (nonatomic, copy) NSString *txid;
@property (nonatomic, strong) NSData *receipt;
@property (nonatomic, strong) NSError *failure;
@property (nonatomic, strong) NSDate *when;
@end
@implementation SFPTransaction
- (SKPayment *)payment { return self.pay; }
- (SKPaymentTransactionState)transactionState { return self.st; }
- (NSString *)transactionIdentifier { return self.txid; }
- (NSDate *)transactionDate { return self.when; }
- (NSData *)transactionReceipt { return self.receipt; }
- (NSError *)error { return self.failure; }
- (SKPaymentTransaction *)originalTransaction { return nil; }
- (NSArray *)downloads { return @[]; }
@end

static NSHashTable *sObservers;
static NSMutableArray *sTransactions;
static NSURL *sReceiptURL;

static void SFPDeliver(SKPaymentQueue *q, SFPTransaction *t) {
    if (![sTransactions containsObject:t]) [sTransactions addObject:t];
    for (id<SKPaymentTransactionObserver> o in sObservers.allObjects) [o paymentQueue:q updatedTransactions:@[t]];
}

static void SFPBuy(SKPaymentQueue *q, SKPayment *pay) {
    SFPClient *c = [SFPClient shared];
    SFPTransaction *t = [SFPTransaction new];
    t.pay = pay;
    t.when = [NSDate date];
    t.txid = @"sfp-tx-pending";
    t.st = SKPaymentTransactionStatePurchasing;
    SFPDeliver(q, t);
    void (^fail)(NSString *) = ^(NSString *why) {
        t.st = SKPaymentTransactionStateFailed;
        t.txid = @"sfp-tx-failed";
        t.failure = [NSError errorWithDomain:SKErrorDomain code:SKErrorPaymentCancelled userInfo:nil];
        SFPDeliver(q, t);
        SFPAlert(@"Playtime Store", why);
    };
    if (![c signedIn]) {
        fail(@"Sign in from the SFP button to use Playtime Points.");
        return;
    }
    [c send:@"POST" path:@"/private/store/purchase" body:@{@"token": c.token, @"product_id": pay.productIdentifier ?: @""} reply:^(NSDictionary *j) {
        if (!SFPBool(j, @"ok")) {
            if ([SFPStr(j, @"error") isEqualToString:@"insufficient_points"]) {
                fail([NSString stringWithFormat:@"This costs %ld PT and you have %ld PT. You earn %ld PT a minute while playing.",
                      (long)SFPInt(j, @"required"), (long)SFPInt(j, @"balance"), (long)MAX(1, c.pointsPerMinute)]);
            } else {
                fail(SFPStr(j, @"message"));
            }
            return;
        }
        c.points = SFPInt(j, @"balance");
        [c save];
        [SFPPanel accountChanged];
        t.receipt = [SFPStr(j, @"receipt_token") dataUsingEncoding:NSUTF8StringEncoding];
        NSURL *file = [NSURL fileURLWithPath:[NSTemporaryDirectory() stringByAppendingPathComponent:@"sfp_receipt.bin"]];
        if ([t.receipt writeToURL:file atomically:YES]) sReceiptURL = file;
        t.txid = [@"sfp-tx-" stringByAppendingString:SFPStr(j, @"tx_id")];
        t.st = SKPaymentTransactionStatePurchased;
        SFPDeliver(q, t);
    }];
}

static void SFPInstallStore(void) {
    sObservers = [NSHashTable weakObjectsHashTable];
    sTransactions = [NSMutableArray array];
    static char idsKey, cancelledKey;
    Class req = [SKProductsRequest class], queue = [SKPaymentQueue class];
    static IMP oInit, oReceipt, oFormat;
    SFPHook(req, @selector(initWithProductIdentifiers:), ^id(id s, NSSet *ids) {
        id r = ((id (*)(id, SEL, id))oInit)(s, @selector(initWithProductIdentifiers:), ids);
        if (r) objc_setAssociatedObject(r, &idsKey, ids, OBJC_ASSOCIATION_COPY);
        return r;
    }, &oInit);
    SFPHook(req, @selector(start), ^(SKProductsRequest *r) {
        NSSet *ids = objc_getAssociatedObject(r, &idsKey);
        SFPClient *c = [SFPClient shared];
        [c send:@"POST" path:@"/private/store/catalog" body:@{@"token": c.token ?: @"", @"product_ids": ids.allObjects ?: @[]} reply:^(NSDictionary *j) {
            if (objc_getAssociatedObject(r, &cancelledKey)) return;
            id<SKProductsRequestDelegate> d = r.delegate;
            if (!SFPBool(j, @"ok")) {
                if ([d respondsToSelector:@selector(request:didFailWithError:)])
                    [d request:r didFailWithError:[NSError errorWithDomain:SKErrorDomain code:SKErrorUnknown userInfo:nil]];
                return;
            }
            NSMutableArray *items = [NSMutableArray array];
            for (NSDictionary *p in SFPArr(j, @"products")) {
                SFPProduct *x = [SFPProduct new];
                x.info = p;
                if (x) [items addObject:x];
            }
            SFPProductsResponse *resp = [SFPProductsResponse new];
            resp.items = items;
            [d productsRequest:r didReceiveResponse:resp];
            if ([d respondsToSelector:@selector(requestDidFinish:)]) [d requestDidFinish:r];
        }];
    }, NULL);
    SFPHook(req, @selector(cancel), ^(id r) { objc_setAssociatedObject(r, &cancelledKey, @YES, OBJC_ASSOCIATION_RETAIN); }, NULL);

    SFPHookClass(queue, @selector(canMakePayments), ^BOOL(id s) { return YES; }, NULL);
    SFPHook(queue, @selector(addTransactionObserver:), ^(id s, id o) { SFPOnMain(^{ if (o) [sObservers addObject:o]; }); }, NULL);
    SFPHook(queue, @selector(removeTransactionObserver:), ^(id s, id o) { SFPOnMain(^{ [sObservers removeObject:o]; }); }, NULL);
    SFPHook(queue, @selector(transactions), ^NSArray *(id s) { return [sTransactions copy]; }, NULL);
    SFPHook(queue, @selector(addPayment:), ^(id s, SKPayment *p) { if (p) SFPOnMain(^{ SFPBuy(s, p); }); }, NULL);
    SFPHook(queue, @selector(finishTransaction:), ^(id s, id t) {
        SFPOnMain(^{
            if (!t) return;
            [sTransactions removeObject:t];
            for (id<SKPaymentTransactionObserver> o in sObservers.allObjects) {
                if ([o respondsToSelector:@selector(paymentQueue:removedTransactions:)]) [o paymentQueue:s removedTransactions:@[t]];
            }
        });
    }, NULL);
    SFPHook(queue, @selector(restoreCompletedTransactions), ^(id s) {
        SFPOnMain(^{
            for (id<SKPaymentTransactionObserver> o in sObservers.allObjects) {
                if ([o respondsToSelector:@selector(paymentQueueRestoreCompletedTransactionsFinished:)]) [o paymentQueueRestoreCompletedTransactionsFinished:s];
            }
        });
    }, NULL);
    NSBundle *mainBundle = [NSBundle mainBundle];
    SFPHook([NSBundle class], @selector(appStoreReceiptURL), ^NSURL *(NSBundle *b) {
        if (b == mainBundle && sReceiptURL) return sReceiptURL;
        return ((id (*)(id, SEL))oReceipt)(b, @selector(appStoreReceiptURL));
    }, &oReceipt);
    // Prices are in points: "250 PT"
    SFPHook([NSNumberFormatter class], @selector(stringFromNumber:), ^NSString *(NSNumberFormatter *f, NSNumber *n) {
        if (n && [[f.locale objectForKey:NSLocaleCurrencyCode] isEqual:@"XTS"]) return [NSString stringWithFormat:@"%ld PT", (long)n.integerValue];
        return ((id (*)(id, SEL, id))oFormat)(f, @selector(stringFromNumber:), n);
    }, &oFormat);
}

// ---- panel -------------------------------------------------------------------------------------

static UIColor *SFPColor(uint32_t v) {
    return [UIColor colorWithRed:((v >> 16) & 255) / 255.0 green:((v >> 8) & 255) / 255.0 blue:(v & 255) / 255.0 alpha:1];
}
enum { kBG = 0x0F172A, kCard = 0x1E293B, kLine = 0x334155, kText = 0xF1F5F9, kDim = 0x94A3B8, kAccent = 0x0284C7,
       kGood = 0x15803D, kBad = 0xB91C1C, kOkText = 0x86EFAC, kErrText = 0xFCA5A5, kHead = 0x38BDF8 };

static UIWindow *SFPWindow(void) {
    UIApplication *app = [UIApplication sharedApplication];
    id<UIApplicationDelegate> d = app.delegate;
    UIWindow *w = [d respondsToSelector:@selector(window)] ? d.window : nil;
    if (w) return w;
    for (UIWindow *x in app.windows) if (x.isKeyWindow) return x;
    return app.windows.firstObject;
}

static UIViewController *SFPTop(void) {
    UIViewController *v = SFPWindow().rootViewController;
    while (v.presentedViewController && !v.presentedViewController.isBeingDismissed) v = v.presentedViewController;
    return v;
}

static void SFPAlert(NSString *title, NSString *message) {
    SFPOnMain(^{
        UIAlertController *a = [UIAlertController alertControllerWithTitle:title message:message preferredStyle:UIAlertControllerStyleAlert];
        [a addAction:[UIAlertAction actionWithTitle:@"OK" style:UIAlertActionStyleDefault handler:nil]];
        [SFPTop() presentViewController:a animated:YES completion:nil];
    });
}

static NSString *SFPPretty(NSString *v) {
    NSDictionary *names = @{@"snow_xmas": @"Xmas snow", @"daynight": @"Day + night"};
    return names[v] ?: v.capitalizedString;
}

@interface SFPButton : UIButton
@property (nonatomic, copy) dispatch_block_t action;
@end
@implementation SFPButton
+ (instancetype)label:(NSString *)label color:(uint32_t)color action:(dispatch_block_t)action {
    SFPButton *b = [SFPButton buttonWithType:UIButtonTypeSystem];
    b.action = action;
    b.backgroundColor = SFPColor(color);
    b.layer.cornerRadius = 9;
    b.titleLabel.font = [UIFont boldSystemFontOfSize:13];
    b.titleLabel.numberOfLines = 2;
    b.titleLabel.textAlignment = NSTextAlignmentCenter;
    b.titleLabel.adjustsFontSizeToFitWidth = YES;
    b.titleLabel.minimumScaleFactor = 0.7;
    b.contentEdgeInsets = UIEdgeInsetsMake(8, 10, 8, 10);
    [b setTitle:label forState:UIControlStateNormal];
    [b setTitleColor:SFPColor(kText) forState:UIControlStateNormal];
    [b addTarget:b action:@selector(tapped) forControlEvents:UIControlEventTouchUpInside];
    [b.heightAnchor constraintGreaterThanOrEqualToConstant:38].active = YES;
    return b;
}
- (void)tapped { if (self.action) self.action(); }
@end

static SFPPanel *sPanel;
static SFPButton *sPill;
static NSString *sTab = @"Home";

@implementation SFPPanel {
    UIView *_card;
    UIStackView *_tabs, *_body;
    UIScrollView *_scroll;
    UILabel *_status;
    NSLayoutConstraint *_bottom;
    NSString *_builtFor;
    NSDictionary *_admin, *_towns;
    BOOL _busy;
}

+ (void)open { [self openTab:nil]; }

+ (void)openTab:(NSString *)tab {
    SFPOnMain(^{
        UIWindow *w = SFPWindow();
        if (!w) {
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC), dispatch_get_main_queue(), ^{ [self openTab:tab]; });
            return;
        }
        if (tab) sTab = tab;
        if (![[SFPClient shared] signedIn] && !tab) sTab = @"Account";
        if (!sPanel) {
            sPanel = [[SFPPanel alloc] initWithFrame:w.bounds];
            [w addSubview:sPanel];
        }
        [w bringSubviewToFront:sPanel];
        [sPanel render];
    });
}

+ (void)accountChanged {
    SFPOnMain(^{
        SFPClient *c = [SFPClient shared];
        [sPill setTitle:[c signedIn] ? [NSString stringWithFormat:@"SFP · %ld PT", (long)c.points] : @"SFP · Sign in" forState:UIControlStateNormal];
        if (sPanel && ![[sPanel stateKey] isEqualToString:sPanel->_builtFor]) [sPanel render];
    });
}

+ (void)installButton {
    UIWindow *w = SFPWindow();
    if (!w.rootViewController) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC), dispatch_get_main_queue(), ^{ [self installButton]; });
        return;
    }
    if (!sPill) {
        sPill = [SFPButton label:@"SFP" color:kBG action:^{ [SFPPanel open]; }];
        sPill.alpha = 0.88;
        sPill.layer.cornerRadius = 15;
        sPill.layer.borderWidth = 1;
        sPill.layer.borderColor = SFPColor(kHead).CGColor;
        sPill.titleLabel.font = [UIFont boldSystemFontOfSize:11.5];
        [sPill addGestureRecognizer:[[UIPanGestureRecognizer alloc] initWithTarget:self action:@selector(drag:)]];
        sPill.translatesAutoresizingMaskIntoConstraints = YES;
    }
    if (sPill.superview != w) {
        [w addSubview:sPill];
        [self placeButton];
    }
    [self accountChanged];
}

+ (void)placeButton {
    CGSize s = sPill.superview.bounds.size;
    NSArray *p = [[NSUserDefaults standardUserDefaults] arrayForKey:@"sfp_pill"];
    CGFloat fx = p.count == 2 ? [p[0] doubleValue] : 0.5, fy = p.count == 2 ? [p[1] doubleValue] : 0.05;
    sPill.bounds = CGRectMake(0, 0, 112, 30);
    sPill.center = CGPointMake(MIN(MAX(fx * s.width, 60), MAX(60, s.width - 60)), MIN(MAX(fy * s.height, 19), MAX(19, s.height - 19)));
}

+ (void)drag:(UIPanGestureRecognizer *)g {
    CGPoint p = [g locationInView:sPill.superview];
    CGSize s = sPill.superview.bounds.size;
    if (s.width <= 0 || s.height <= 0) return;
    sPill.center = CGPointMake(MIN(MAX(p.x, 60), MAX(60, s.width - 60)), MIN(MAX(p.y, 19), MAX(19, s.height - 19)));
    if (g.state == UIGestureRecognizerStateEnded)
        [[NSUserDefaults standardUserDefaults] setObject:@[@(sPill.center.x / s.width), @(sPill.center.y / s.height)] forKey:@"sfp_pill"];
}

- (instancetype)initWithFrame:(CGRect)frame {
    if (!(self = [super initWithFrame:frame])) return nil;
    self.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    self.backgroundColor = [UIColor colorWithWhite:0 alpha:0.5];
    _card = [UIView new];
    _card.backgroundColor = SFPColor(kBG);
    _card.layer.cornerRadius = 16;
    _card.layer.borderWidth = 1;
    _card.layer.borderColor = SFPColor(kHead).CGColor;
    _card.clipsToBounds = YES;
    [self addSubview:_card];

    UILabel *title = [self text:@"SFP" size:17 color:kText];
    title.font = [UIFont boldSystemFontOfSize:17];
    _tabs = [self stack:UILayoutConstraintAxisHorizontal];
    __weak SFPPanel *me = self;
    SFPButton *close = [SFPButton label:@"✕" color:kLine action:^{ [me close]; }];
    close.accessibilityLabel = @"Close";
    UIStackView *head = [self stack:UILayoutConstraintAxisHorizontal];
    UIView *space = [UIView new];
    [space setContentHuggingPriority:1 forAxis:UILayoutConstraintAxisHorizontal];
    for (UIView *v in @[title, _tabs, space, close]) [head addArrangedSubview:v];
    _status = [self text:@"" size:12.5 color:kOkText];
    _scroll = [UIScrollView new];
    _scroll.keyboardDismissMode = UIScrollViewKeyboardDismissModeInteractive;
    _body = [self stack:UILayoutConstraintAxisVertical];
    [_scroll addSubview:_body];
    for (UIView *v in @[head, _status, _scroll]) {
        v.translatesAutoresizingMaskIntoConstraints = NO;
        [_card addSubview:v];
    }
    _card.translatesAutoresizingMaskIntoConstraints = _body.translatesAutoresizingMaskIntoConstraints = NO;
    NSLayoutConstraint *wide = [_card.widthAnchor constraintEqualToAnchor:self.widthAnchor multiplier:0.94];
    wide.priority = 900;
    _bottom = [_card.bottomAnchor constraintEqualToAnchor:self.bottomAnchor constant:-10];
    [NSLayoutConstraint activateConstraints:@[
        wide, [_card.widthAnchor constraintLessThanOrEqualToConstant:640], _bottom,
        [_card.centerXAnchor constraintEqualToAnchor:self.centerXAnchor],
        [_card.topAnchor constraintEqualToAnchor:self.topAnchor constant:10],
        [head.topAnchor constraintEqualToAnchor:_card.topAnchor constant:10],
        [head.leadingAnchor constraintEqualToAnchor:_card.leadingAnchor constant:14],
        [head.trailingAnchor constraintEqualToAnchor:_card.trailingAnchor constant:-14],
        [_status.topAnchor constraintEqualToAnchor:head.bottomAnchor constant:8],
        [_status.leadingAnchor constraintEqualToAnchor:head.leadingAnchor],
        [_status.trailingAnchor constraintEqualToAnchor:head.trailingAnchor],
        [_scroll.topAnchor constraintEqualToAnchor:_status.bottomAnchor constant:6],
        [_scroll.leadingAnchor constraintEqualToAnchor:head.leadingAnchor],
        [_scroll.trailingAnchor constraintEqualToAnchor:head.trailingAnchor],
        [_scroll.bottomAnchor constraintEqualToAnchor:_card.bottomAnchor constant:-10],
        [_body.topAnchor constraintEqualToAnchor:_scroll.topAnchor],
        [_body.bottomAnchor constraintEqualToAnchor:_scroll.bottomAnchor],
        [_body.leadingAnchor constraintEqualToAnchor:_scroll.leadingAnchor],
        [_body.trailingAnchor constraintEqualToAnchor:_scroll.trailingAnchor],
        [_body.widthAnchor constraintEqualToAnchor:_scroll.widthAnchor],
    ]];
    [[NSNotificationCenter defaultCenter] addObserver:self selector:@selector(keyboard:) name:UIKeyboardWillChangeFrameNotification object:nil];
    return self;
}

- (void)dealloc { [[NSNotificationCenter defaultCenter] removeObserver:self]; }

- (void)keyboard:(NSNotification *)n {
    CGRect k = [self convertRect:[n.userInfo[UIKeyboardFrameEndUserInfoKey] CGRectValue] fromView:nil];
    _bottom.constant = -10 - MAX(0, CGRectGetMaxY(self.bounds) - CGRectGetMinY(k));
    [UIView animateWithDuration:0.25 animations:^{ [self layoutIfNeeded]; }];
}

- (void)close {
    [self endEditing:YES];
    [self removeFromSuperview];
    if (sPanel == self) sPanel = nil;
    // The game is waiting for the sign-in it asked for
    if ([SFPClient shared].authPending) [[SFPClient shared] finishGameAuth];
}

- (NSString *)stateKey {
    SFPClient *c = [SFPClient shared];
    return [NSString stringWithFormat:@"%@|%@", c.token, c.role];
}

- (UILabel *)text:(NSString *)s size:(CGFloat)size color:(uint32_t)color {
    UILabel *l = [UILabel new];
    l.text = s;
    l.numberOfLines = 0;
    l.font = [UIFont systemFontOfSize:size];
    l.textColor = SFPColor(color);
    return l;
}

- (UIStackView *)stack:(UILayoutConstraintAxis)axis {
    UIStackView *s = [UIStackView new];
    s.axis = axis;
    s.spacing = 8;
    return s;
}

- (void)say:(NSString *)m ok:(BOOL)ok {
    _status.textColor = SFPColor(ok ? kOkText : kErrText);
    _status.text = m.length ? m : @" ";
}

- (void)summary {
    SFPClient *c = [SFPClient shared];
    [self say:[c signedIn] ? [NSString stringWithFormat:@"@%@ · %ld PT", c.username, (long)c.points]
                           : [@"Not signed in · " stringByAppendingString:[NSURL URLWithString:SFPServer()].host ?: @""] ok:YES];
}

- (void)section:(NSString *)s {
    UILabel *l = [self text:s size:11 color:kHead];
    l.font = [UIFont boldSystemFontOfSize:11];
    if (_body.arrangedSubviews.count) [_body addArrangedSubview:[UIView new]];
    [_body addArrangedSubview:l];
}
- (void)note:(NSString *)s { [_body addArrangedSubview:[self text:s size:12 color:kDim]]; }
- (void)stat:(NSString *)k value:(NSString *)v {
    UIStackView *r = [self stack:UILayoutConstraintAxisHorizontal];
    UILabel *b = [self text:v size:13.5 color:kText];
    b.textAlignment = NSTextAlignmentRight;
    [r addArrangedSubview:[self text:k size:13 color:kDim]];
    [r addArrangedSubview:b];
    [_body addArrangedSubview:r];
}
- (void)row:(NSArray<UIView *> *)views {
    UIStackView *r = [self stack:UILayoutConstraintAxisHorizontal];
    r.distribution = UIStackViewDistributionFillEqually;
    for (UIView *v in views) [r addArrangedSubview:v];
    [_body addArrangedSubview:r];
}
- (UITextField *)field:(NSString *)hint value:(NSString *)value secret:(BOOL)secret {
    UITextField *f = [UITextField new];
    f.text = value;
    f.secureTextEntry = secret;
    f.textColor = SFPColor(kText);
    f.font = [UIFont systemFontOfSize:15];
    f.backgroundColor = SFPColor(kCard);
    f.layer.cornerRadius = 9;
    f.layer.borderWidth = 1;
    f.layer.borderColor = SFPColor(kLine).CGColor;
    f.autocorrectionType = UITextAutocorrectionTypeNo;
    f.autocapitalizationType = UITextAutocapitalizationTypeNone;
    f.attributedPlaceholder = [[NSAttributedString alloc] initWithString:hint attributes:@{NSForegroundColorAttributeName: SFPColor(0x64748B)}];
    f.leftView = [[UIView alloc] initWithFrame:CGRectMake(0, 0, 12, 1)];
    f.leftViewMode = UITextFieldViewModeAlways;
    [f.heightAnchor constraintEqualToConstant:40].active = YES;
    [_body addArrangedSubview:f];
    return f;
}

- (void)render {
    SFPClient *c = [SFPClient shared];
    _builtFor = [self stateKey];
    NSMutableArray *names = [NSMutableArray arrayWithObjects:@"Home", @"Account", @"Settings", nil];
    if ([c signedIn]) [names insertObject:@"Towns" atIndex:1];
    if ([c signedIn] && [c.role isEqualToString:@"admin"]) [names insertObject:@"Admin" atIndex:names.count - 1];
    if (![names containsObject:sTab]) sTab = @"Home";
    for (UIView *v in _tabs.arrangedSubviews) [v removeFromSuperview];
    for (UIView *v in _body.arrangedSubviews) [v removeFromSuperview];
    __weak SFPPanel *me = self;
    for (NSString *n in names) {
        [_tabs addArrangedSubview:[SFPButton label:n color:[n isEqualToString:sTab] ? kAccent : kCard action:^{
            [me endEditing:YES];
            sTab = n;
            [me forgetTowns];
            [me render];
        }]];
    }
    _scroll.contentOffset = CGPointZero;
    [self summary];
    if ([sTab isEqualToString:@"Account"]) [self account];
    else if ([sTab isEqualToString:@"Towns"]) [self towns];
    else if ([sTab isEqualToString:@"Admin"]) [self admin];
    else if ([sTab isEqualToString:@"Settings"]) [self settings];
    else [self home];
}

- (void)home {
    SFPClient *c = [SFPClient shared];
    __weak SFPPanel *me = self;
    if (![c signedIn]) {
        [self note:@"Sign in to save your town online, earn Playtime Points and visit other players."];
        [self row:@[[SFPButton label:@"Sign in" color:kAccent action:^{ sTab = @"Account"; [me render]; }]]];
        return;
    }
    [self section:@"YOUR TOWN"];
    [self stat:@"Signed in as" value:[@"@" stringByAppendingString:c.username]];
    [self stat:@"Playtime Points" value:[NSString stringWithFormat:@"%ld PT  (+%ld a minute)", (long)c.points, (long)c.pointsPerMinute]];
    [self stat:@"Players on your Party Boat" value:[NSString stringWithFormat:@"%lu", (unsigned long)c.friends.count]];
    [self stat:@"Weather" value:SFPBool(c.weather, @"enabled")
        ? [NSString stringWithFormat:@"%@, %@", SFPPretty(SFPStr(c.weather, @"weather")), SFPPretty(SFPStr(c.weather, @"time_of_day"))]
        : @"Your local day and night"];
    [self row:@[[SFPButton label:@"Refresh" color:kAccent action:^{
        [c refresh:^(NSDictionary *j) {
            [me render];
            if (!SFPBool(j, @"ok")) [me say:SFPStr(j, @"message") ok:NO];
        }];
    }]]];
}

// The game may have uploaded since the list was fetched
- (void)forgetTowns { _towns = nil; }

- (NSString *)about:(NSDictionary *)t {
    NSMutableArray *s = [NSMutableArray array];
    if (t[@"level"]) {
        [s addObject:[@"Level " stringByAppendingString:SFPStr(t, @"level")]];
        [s addObject:[SFPStr(t, @"sim_count") stringByAppendingString:@" Sims"]];
        [s addObject:[@"§" stringByAppendingString:[NSNumberFormatter localizedStringFromNumber:@(SFPInt(t, @"simoleons")) numberStyle:NSNumberFormatterDecimalStyle]]];
    }
    [s addObject:[SFPStr(t, @"game") isEqualToString:@"ios"] ? @"from the old game" : @"from the current game"];
    double at = [SFPStr(t, t[@"created_at"] ? @"created_at" : @"updated_at") doubleValue];
    [s addObject:[NSDateFormatter localizedStringFromDate:[NSDate dateWithTimeIntervalSince1970:at]
                                                dateStyle:NSDateFormatterMediumStyle timeStyle:NSDateFormatterShortStyle]];
    return [s componentsJoinedByString:@"  ·  "];
}

- (void)useTown:(NSString *)name body:(NSDictionary *)body {
    __weak SFPPanel *me = self;
    [self confirm:[NSString stringWithFormat:@"Switch to %@?", name]
          message:@"The town now in the Cloud is kept as a saved town. If you played since your last upload, upload first "
                  @"(Settings, then The Cloud), or that progress is lost when you load the other town."
              yes:@"Switch" action:^{ [me post:@"/private/towns/load" body:body done:nil]; }];
}

- (void)towns {
    __weak SFPPanel *me = self;
    if (!_towns) {
        [self note:@"Loading…"];
        [self request:@"GET" path:@"/private/towns" body:nil done:nil];
        return;
    }
    NSDictionary *mine = nil, *old = nil;
    for (NSDictionary *c in SFPArr(_towns, @"current")) {
        if ([SFPStr(c, @"slot") isEqualToString:@"v119"]) mine = c; else old = c;
    }
    [self section:@"IN THE CLOUD FOR THIS GAME"];
    if (!mine) {
        [self note:@"No town yet. In the game, open Settings, then The Cloud, to upload it."];
    } else {
        [_body addArrangedSubview:[self text:[self about:mine] size:13.5 color:kText]];
        if (SFPBool(mine, @"waiting"))
            [self note:@"Ready to load: in the game, open Settings, then The Cloud, choose Resume Saved Game, and pick Cloud Save."];
        UITextField *name = [self field:@"Name for a copy" value:@"" secret:NO];
        [self row:@[[SFPButton label:@"Keep a copy of this town" color:kGood action:^{
            [me endEditing:YES];
            [me post:@"/private/towns/keep" body:@{@"slot": @"v119", @"name": name.text ?: @""} done:nil];
        }]]];
    }
    if (old) {
        [self section:@"YOUR TOWN IN THE OLD GAME (5.26.1)"];
        [_body addArrangedSubview:[self text:[self about:old] size:13.5 color:kText]];
        [self row:@[[SFPButton label:@"Use this town here" color:kAccent action:^{
            [me useTown:@"your old-game town" body:@{@"slot": @"v119", @"from_slot": @"ios"}];
        }]]];
    }
    [self section:@"SAVED TOWNS"];
    NSArray *list = SFPArr(_towns, @"towns");
    if (!list.count) [self note:@"Copies you keep show up here. Playing never changes them."];
    for (NSDictionary *t in list) {
        NSString *name = SFPStr(t, @"name");
        NSNumber *tid = @(SFPInt(t, @"id"));
        UIStackView *words = [self stack:UILayoutConstraintAxisVertical], *r = [self stack:UILayoutConstraintAxisHorizontal];
        words.spacing = 2;
        UILabel *title = [self text:SFPBool(t, @"auto") ? [name stringByAppendingString:@"  (automatic copy)"] : name size:13.5 color:kText];
        title.font = [UIFont boldSystemFontOfSize:13.5];
        [words addArrangedSubview:title];
        [words addArrangedSubview:[self text:[self about:t] size:12 color:kDim]];
        [words setContentHuggingPriority:1 forAxis:UILayoutConstraintAxisHorizontal];
        r.alignment = UIStackViewAlignmentCenter;
        [r addArrangedSubview:words];
        [r addArrangedSubview:[SFPButton label:@"Use" color:kAccent action:^{ [me useTown:name body:@{@"slot": @"v119", @"town_id": tid}]; }]];
        [r addArrangedSubview:[SFPButton label:@"Delete" color:kLine action:^{
            [me confirm:[NSString stringWithFormat:@"Delete %@?", name] message:@"This copy can't be brought back." yes:@"Delete" action:^{
                [me post:@"/private/towns/delete" body:@{@"town_id": tid} done:nil];
            }];
        }]];
        [_body addArrangedSubview:r];
    }
}

- (void)account {
    SFPClient *c = [SFPClient shared];
    __weak SFPPanel *me = self;
    if (![c signedIn]) {
        [self section:@"SIGN IN OR CREATE AN ACCOUNT"];
        UITextField *u = [self field:@"Username" value:c.username secret:NO], *p = [self field:@"Password" value:@"" secret:YES];
        void (^go)(NSString *) = ^(NSString *path) {
            NSString *name = [u.text stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceCharacterSet]];
            if (!name.length || p.text.length < 4) {
                [me say:@"Enter a username and a password of at least 4 characters." ok:NO];
                return;
            }
            NSMutableDictionary *b = [@{@"username": name, @"password_prehash": SFPPrehash(name, p.text)} mutableCopy];
            [me post:path body:b done:^(NSDictionary *j) {
                [c apply:j];
                [c refresh:nil];
                if (c.authPending) [me close];
            }];
        };
        [self row:@[[SFPButton label:@"Sign in" color:kAccent action:^{ go(@"/private/login"); }],
                    [SFPButton label:@"Create account" color:kGood action:^{ go(@"/private/register"); }]]];
        return;
    }
    [self section:@"CHANGE PASSWORD"];
    [self note:@"Signs you out on your other devices."];
    UITextField *cur = [self field:@"Current password" value:@"" secret:YES], *next = [self field:@"New password" value:@"" secret:YES],
                *again = [self field:@"New password again" value:@"" secret:YES];
    [self row:@[[SFPButton label:@"Change password" color:kAccent action:^{
        if (!cur.text.length || !next.text.length) [me say:@"Fill in all three boxes." ok:NO];
        else if (![next.text isEqualToString:again.text]) [me say:@"The new passwords don't match." ok:NO];
        else if (next.text.length < 6) [me say:@"Use a new password of at least 6 characters." ok:NO];
        else [me post:@"/private/password" body:@{@"current_password_prehash": SFPPrehash(c.username, cur.text),
                                                  @"new_password_prehash": SFPPrehash(c.username, next.text)} done:^(NSDictionary *j) {
            [c apply:j];
            [me render];
            [me say:SFPStr(j, @"message") ok:YES];
        }];
    }]]];
    [self section:@"SESSION"];
    [self row:@[[SFPButton label:@"Sign out" color:kBad action:^{
        [me confirm:@"Sign out?" message:@"Your town stays on this device. Cloud saving stops until you sign in again." yes:@"Sign out" action:^{ [c signOut]; }];
    }]]];
}

- (void)settings {
    __weak SFPPanel *me = self;
    [self section:@"SERVER"];
    UITextField *f = [self field:kDefaultServer value:SFPServer() secret:NO];
    f.keyboardType = UIKeyboardTypeURL;
    [self row:@[[SFPButton label:@"Save and test" color:kAccent action:^{
        NSString *old = SFPServer(), *s = SFPNormalizeServer(f.text);
        // An account's token must not be sent to a different server
        if (![s isEqualToString:old]) [[SFPClient shared] signOut];
        [[NSUserDefaults standardUserDefaults] setObject:s forKey:kServerKey];
        [me render];
        [me say:@"Testing…" ok:YES];
        [[SFPClient shared] send:@"GET" path:@"/private/world" body:nil reply:^(NSDictionary *j) {
            BOOL ok = SFPBool(j, @"ok");
            [me say:ok ? [@"Connected to " stringByAppendingString:s] : SFPStr(j, @"message") ok:ok];
        }];
    }], [SFPButton label:@"Reset SFP button position" color:kLine action:^{
        [[NSUserDefaults standardUserDefaults] removeObjectForKey:@"sfp_pill"];
        [SFPPanel placeButton];
        [me say:@"The SFP button is back in its default place." ok:YES];
    }]]];
    [self note:@"SFP for iOS " @SFP_VERSION];
}

- (void)admin {
    __weak SFPPanel *me = self;
    if (!_admin) {
        [self note:@"Loading…"];
        [self request:@"GET" path:@"/private/admin/state" body:nil done:nil];
        return;
    }
    NSDictionary *ww = SFPDict(_admin, @"world_weather");
    BOOL on = SFPBool(ww, @"enabled"), rot = SFPBool(SFPDict(_admin, @"rotate"), @"enabled");
    NSString *weather = SFPStr(ww, @"weather"), *time = SFPStr(ww, @"time_of_day");
    void (^set)(BOOL, NSString *, NSString *) = ^(BOOL e, NSString *w, NSString *t) {
        [me post:@"/private/admin/weather" body:@{@"enabled": @(e), @"weather": w, @"time_of_day": t} done:nil];
    };
    [self section:@"WEATHER FOR EVERYONE"];
    [self note:@"Players see a change the next time the game loads or checks in. Choosing one stops auto-rotate."];
    NSMutableArray *row = [NSMutableArray array];
    for (NSString *w in SFPArr(_admin, @"weather_modes"))
        [row addObject:[SFPButton label:SFPPretty(w) color:on && [w isEqual:weather] ? kAccent : kCard action:^{ set(YES, w, time); }]];
    [self row:row];
    row = [NSMutableArray array];
    for (NSString *t in SFPArr(_admin, @"time_modes"))
        [row addObject:[SFPButton label:SFPPretty(t) color:on && [t isEqual:time] ? kAccent : kCard action:^{ set(YES, weather, t); }]];
    [self row:row];
    [self row:@[[SFPButton label:on ? @"Server weather: on" : @"Server weather: off" color:on ? kGood : kLine action:^{ set(!on, weather, time); }],
                [SFPButton label:rot ? @"Auto-rotate: on" : @"Auto-rotate: off" color:rot ? kGood : kLine action:^{
                    [me post:@"/private/admin/rotate" body:@{@"enabled": @(!rot)} done:nil];
                }],
                [SFPButton label:@"Skip to next" color:kLine action:^{ [me post:@"/private/admin/rotate" body:@{@"skip": @YES} done:nil]; }]]];

    [self section:@"EVENTS"];
    NSDictionary *ev = SFPDict(_admin, @"active_event");
    if (ev) {
        NSString *title = SFPStr(ev, @"title");
        [self stat:@"Running now" value:[NSString stringWithFormat:@"%@  (%@x points)", title, SFPStr(ev, @"pt_multiplier")]];
        [self row:@[[SFPButton label:@"End event" color:kBad action:^{
            [me confirm:[NSString stringWithFormat:@"End %@?", title] message:@"Bonus points stop and server weather turns off." yes:@"End event" action:^{
                [me post:@"/private/admin/event" body:@{@"end": @YES} done:nil];
            }];
        }]]];
    } else {
        for (NSDictionary *t in SFPArr(_admin, @"event_templates")) {
            NSString *about = [NSString stringWithFormat:@"%@x points for %ld hours", SFPStr(t, @"pt_multiplier"), (long)SFPInt(t, @"hours")];
            [self row:@[[SFPButton label:[NSString stringWithFormat:@"%@  ·  %@", SFPStr(t, @"title"), about] color:kCard action:^{
                [me confirm:[NSString stringWithFormat:@"Start %@?", SFPStr(t, @"title")]
                    message:[about stringByAppendingString:@". Every player gets an announcement."] yes:@"Start" action:^{
                    [me post:@"/private/admin/event" body:@{@"template": SFPStr(t, @"id")} done:nil];
                }];
            }]]];
        }
    }

    [self section:@"ANNOUNCEMENT"];
    UITextField *msg = [self field:@"Message to every player" value:@"" secret:NO];
    msg.autocapitalizationType = UITextAutocapitalizationTypeSentences;
    [self row:@[[SFPButton label:@"Send to everyone" color:kAccent action:^{
        NSString *m = [msg.text stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceCharacterSet]];
        if (!m.length) {
            [me say:@"Type a message first." ok:NO];
            return;
        }
        [me confirm:@"Send to everyone?" message:m yes:@"Send" action:^{
            [me post:@"/private/admin/announce" body:@{@"body": m} done:^(NSDictionary *j) { msg.text = @""; }];
        }];
    }]]];

    [self section:@"GIFT TO EVERYONE"];
    row = [NSMutableArray array];
    for (NSArray *g in @[@[@"§100K", @"simoleons", @100000], @[@"25 LP", @"lifepoints", @25], @[@"25 SP", @"socialpoints", @25]]) {
        [row addObject:[SFPButton label:g[0] color:kGood action:^{
            [me confirm:[NSString stringWithFormat:@"Send %@ to everyone?", g[0]]
                message:@"Every registered town gets this gift. It can't be taken back once collected." yes:@"Send gift" action:^{
                [me post:@"/private/admin/gift" body:@{g[1]: g[2]} done:nil];
            }];
        }]];
    }
    [self row:row];

    [self section:[NSString stringWithFormat:@"PLAYERS  ·  %ld ONLINE", (long)SFPInt(_admin, @"online")]];
    for (NSDictionary *p in SFPArr(_admin, @"players")) {
        BOOL online = SFPBool(p, @"online");
        NSNumber *pid = @(SFPInt(p, @"account_id"));
        UIStackView *r = [self stack:UILayoutConstraintAxisHorizontal];
        UILabel *who = [self text:[NSString stringWithFormat:@"%@  @%@   %@ PT", online ? @"●" : @"○", SFPStr(p, @"username"), SFPStr(p, @"playtime_points")]
                             size:13 color:online ? kOkText : kText];
        [who setContentHuggingPriority:1 forAxis:UILayoutConstraintAxisHorizontal];
        [r addArrangedSubview:who];
        [r addArrangedSubview:[SFPButton label:@"+100 PT" color:kLine action:^{
            [me post:@"/private/admin/points" body:@{@"account_id": pid, @"delta": @100} done:nil];
        }]];
        if (SFPBool(p, @"has_town")) {
            [r addArrangedSubview:[SFPButton label:@"Gift §100K" color:kLine action:^{
                [me post:@"/private/admin/gift" body:@{@"account_id": pid, @"simoleons": @100000} done:nil];
            }]];
        }
        [_body addArrangedSubview:r];
    }
}

- (void)post:(NSString *)path body:(NSDictionary *)body done:(SFPReply)done { [self request:@"POST" path:path body:body done:done]; }

/* One request at a time. `done` runs only on success. */
- (void)request:(NSString *)method path:(NSString *)path body:(NSDictionary *)body done:(SFPReply)done {
    if (_busy) return;
    _busy = YES;
    [self say:@"Working…" ok:YES];
    // Strong self: a changed password's new token must be stored even if the panel was closed
    [[SFPClient shared] send:method path:path body:body reply:^(NSDictionary *j) {
        self->_busy = NO;
        if (!SFPBool(j, @"ok")) {
            [self say:SFPStr(j, @"message") ok:NO];
            return;
        }
        if (j[@"event_templates"]) {
            self->_admin = j;
            if ([sTab isEqualToString:@"Admin"]) {
                CGPoint at = self->_scroll.contentOffset;
                [self render];
                [self->_scroll layoutIfNeeded];
                self->_scroll.contentOffset = at;
            }
        }
        if (j[@"towns"]) {
            self->_towns = j;
            if ([sTab isEqualToString:@"Towns"]) {
                CGPoint at = self->_scroll.contentOffset;
                [self render];
                [self->_scroll layoutIfNeeded];
                self->_scroll.contentOffset = at;
            }
        }
        NSString *m = SFPStr(j, @"message");
        if (m.length) [self say:m ok:YES]; else [self summary];
        if (done) done(j);
    }];
}

- (void)confirm:(NSString *)title message:(NSString *)message yes:(NSString *)yes action:(dispatch_block_t)action {
    UIAlertController *a = [UIAlertController alertControllerWithTitle:title message:message preferredStyle:UIAlertControllerStyleAlert];
    [a addAction:[UIAlertAction actionWithTitle:@"Cancel" style:UIAlertActionStyleCancel handler:nil]];
    [a addAction:[UIAlertAction actionWithTitle:yes style:UIAlertActionStyleDefault handler:^(UIAlertAction *x) { action(); }]];
    [SFPTop() presentViewController:a animated:YES completion:nil];
}
@end

// ---- start -------------------------------------------------------------------------------------

__attribute__((constructor)) static void SFPStart(void) {
    @autoreleasepool {
        SFPInstallNetwork();
        SFPInstallGameCenter();
        SFPInstallStore();
        NSNotificationCenter *nc = [NSNotificationCenter defaultCenter];
        [nc addObserverForName:UIApplicationDidBecomeActiveNotification object:nil queue:[NSOperationQueue mainQueue] usingBlock:^(NSNotification *n) {
            [SFPPanel installButton];
            [[SFPClient shared] refresh:nil];
            if (!sHeartbeat) sHeartbeat = [NSTimer scheduledTimerWithTimeInterval:60 target:[SFPClient shared] selector:@selector(heartbeat) userInfo:nil repeats:YES];
        }];
        SFPLog(@"" SFP_VERSION " loaded, server %@", SFPServer());
    }
}
