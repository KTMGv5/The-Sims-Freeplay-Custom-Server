/*
 * SFPAddonAPI.h — Shared Core <-> Addons bridge contract (iOS 8.0+ / armv7 / MRC).
 *
 * `SFPPrivateCore.dylib` hosts `SFPAddonHost` and `SFPPrivateAddons.dylib` discovers
 * it at runtime via `NSClassFromString(@"SFPAddonHost")` + `kSFPPrivateCoreDidInitNotification`
 * so the two dylibs have zero hard dyld symbol coupling and load cleanly in any order.
 */

#ifndef SFP_ADDON_API_H
#define SFP_ADDON_API_H

#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>

#ifndef SFP_TWEAK_VERSION
#define SFP_TWEAK_VERSION "2.6.11" /* build.sh passes -DSFP_TWEAK_VERSION from VER */
#endif
#define SFP_ADDON_API_VERSION 4

static NSString *const kSFPPrivateCoreDidInitNotification = @"SFPPrivateCoreDidInitNotification";
static NSString *const kSFPWorldWeatherChangedNotification = @"SFPWorldWeatherChanged";

typedef void (^SFPAddonJSONCallback)(NSDictionary *json, NSError *error);
typedef void (^SFPAddonWorldPayloadHandler)(NSDictionary *worldJSON);
typedef NSDictionary *(^SFPAddonTelemetryProvider)(void);
typedef void (^SFPAddonNetworkTapHandler)(NSString *dir, NSString *method, NSString *url,
                                          NSInteger status, NSInteger bytes, NSString *preview);
typedef BOOL (^SFPAddonCommandHandler)(NSArray *commands);
typedef BOOL (^SFPAddonEngineVarSetter)(NSString *name, double value);
typedef BOOL (^SFPAddonEngineVarResetter)(NSString *name);
typedef BOOL (^SFPAddonEngineActionTrigger)(NSString *name);
typedef BOOL (^SFPAddonEngineVarReader)(NSString *name, double *outVal, double *outMin, double *outMax);

@protocol SFPAddonPanelDelegate <NSObject>
@optional
- (NSString *)addonDisplayName;
- (NSString *)addonStatusLine;
- (NSString *)sfpPluginIdentifier;
- (NSString *)sfpPluginDisplayName;
- (NSString *)sfpPluginVersion;
- (NSString *)sfpPluginMinRole;
- (NSString *)sfpPluginDescription;
- (CGFloat)buildAddonUIInContainer:(UIView *)card
                            startY:(CGFloat)startY
                             width:(CGFloat)cardWidth
                        controller:(UIViewController *)controller;
- (void)refreshAddonUI;
@end

@interface SFPAddonHost : NSObject
+ (instancetype)shared;
+ (NSInteger)addonAPIVersion;

// Read-only Core environment & session state
- (NSString *)serverURL;
- (NSString *)authToken;
- (NSInteger)accountID;
- (NSString *)username;
- (NSString *)displayName;
- (NSString *)userRole;
- (BOOL)isDevUser;
- (BOOL)isAdminUser;
- (NSString *)deviceKey;
- (BOOL)isLoggedIn;
- (UIWindow *)mainWindow;
- (UIView *)hudOverlayView;
- (UIViewController *)topViewController;
- (NSUInteger)binarySlide;
- (int)ncpu;
- (unsigned long long)physMem;
- (NSValue *)msHookFunctionPtr;

// Runtime Plugin Management (v2.3.0)
- (NSArray *)loadedPluginsInfo;
- (BOOL)isPluginEnabled:(NSString *)pluginId;
- (void)setPluginId:(NSString *)pluginId enabled:(BOOL)enabled;
- (void)resetPluginCrashStrike:(NSString *)pluginId;

// Shared Core services for Addons
- (void)recordBreadcrumbCategory:(NSString *)category detail:(NSString *)detail;
- (void)sendJSONToPath:(NSString *)path
                method:(NSString *)method
                  body:(NSDictionary *)body
            completion:(SFPAddonJSONCallback)completion;
- (void)presentViewController:(UIViewController *)vc;
- (void)showToastOrAlertTitle:(NSString *)title message:(NSString *)message;
- (void)setHUDStatus:(NSString *)text duration:(NSTimeInterval)duration isError:(BOOL)isError;
- (void)setHUDPillHidden:(BOOL)hidden;
- (void)requestWorldSyncNow;
- (void)attachHUDOverlaySubview:(UIView *)view;
- (void)syncHUDOverlayLayout;

// Addon registration hooks (safe to call from any thread / order)
- (void)registerAddonPanelDelegate:(id<SFPAddonPanelDelegate>)delegate;
- (void)registerWorldPayloadHandler:(SFPAddonWorldPayloadHandler)handler;
- (void)registerHeartbeatTelemetryProvider:(SFPAddonTelemetryProvider)provider;
- (void)registerNetworkTapHandler:(SFPAddonNetworkTapHandler)handler;
- (void)registerDevCommandHandler:(SFPAddonCommandHandler)handler;

// Engine Variable & Action Bridge (API v4 · wired by Addons, consumed by any Plugin)
- (void)registerEngineBridgeWithSetter:(SFPAddonEngineVarSetter)setter
                              resetter:(SFPAddonEngineVarResetter)resetter
                               trigger:(SFPAddonEngineActionTrigger)trigger
                                reader:(SFPAddonEngineVarReader)reader;
- (BOOL)isEngineBridgeReady;
- (BOOL)setEngineVar:(NSString *)name value:(double)value;
- (BOOL)resetEngineVar:(NSString *)name;
- (BOOL)triggerEngineAction:(NSString *)name;
- (BOOL)readEngineVar:(NSString *)name value:(double *)outVal min:(double *)outMin max:(double *)outMax;
@end

#endif /* SFP_ADDON_API_H */
