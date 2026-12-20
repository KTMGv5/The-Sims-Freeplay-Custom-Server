/*
 * SFPServerRedirect.h - direct server mode, shared by SFPPrivateCore (iOS 8+) and
 * SFPPrivateLegacy (iOS 5.1-7). Static functions, MRC. The including file installs the sfp_*
 * replacements (Core patches the system functions, legacy repoints the game's own imports)
 * and provides SFPRecordBreadcrumbC().
 */
#import <netdb.h>
#import <strings.h>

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
