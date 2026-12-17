.class public Lcom/sfp/privateclient/SFPPrivateClient;
.super Ljava/lang/Object;

.field public static final DEFAULT_SERVER_URL:Ljava/lang/String; = "http://127.0.0.1:80"

.field private static final PREF_NAME:Ljava/lang/String; = "sfp_private_prefs"
.field private static final KEY_SERVER_URL:Ljava/lang/String; = "server_url"
.field private static final KEY_AUTH_TOKEN:Ljava/lang/String; = "auth_token"
.field private static final KEY_GC_ID:Ljava/lang/String; = "gc_player_id"
.field private static final KEY_USERNAME:Ljava/lang/String; = "username"
.field private static final KEY_DISPLAY_NAME:Ljava/lang/String; = "display_name"
.field private static final KEY_POINTS:Ljava/lang/String; = "playtime_points"
.field private static final KEY_PPM:Ljava/lang/String; = "points_per_minute"
.field private static final KEY_HUD_X:Ljava/lang/String; = "hud_x"
.field private static final KEY_HUD_Y:Ljava/lang/String; = "hud_y"

.field public static volatile sServerUrl:Ljava/lang/String; = "http://127.0.0.1:80"
.field public static volatile sAuthToken:Ljava/lang/String; = ""
.field public static volatile sGcPlayerId:Ljava/lang/String; = ""
.field public static volatile sUsername:Ljava/lang/String; = ""
.field public static volatile sDisplayName:Ljava/lang/String; = ""
.field public static volatile sPoints:I = 0
.field public static volatile sPpm:I = 10
.field public static volatile sFriendCount:I = 0
.field public static volatile sHudX:F = -1.0f
.field public static volatile sHudY:F = -1.0f

.field public static volatile sHudStatus:Ljava/lang/String; = ""
.field public static volatile sHudStatusUntilMs:J = 0L

.field public static volatile sPrefsLoaded:Z = false
.field public static volatile sSslInstalled:Z = false
.field public static volatile sLocalNetRequested:Z = false
.field public static volatile sCurrentActivity:Ljava/lang/ref/WeakReference;
.field public static volatile sHudPill:Landroid/widget/TextView;
.field public static volatile sActiveDialog:Landroid/app/Dialog;
.field public static volatile sActiveServerInput:Landroid/widget/EditText;
.field public static sHandler:Landroid/os/Handler;
.field public static sHeartbeatRunnable:Ljava/lang/Runnable;
.field public static volatile sHeartbeatRunning:Z = false
.field public static volatile sPendingLoginWorker:Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;
.field public static volatile sPendingLoginCallback:J = 0L
.field public static volatile sSessionChanged:Z = false
.field public static volatile sPendingAccountMgr:Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;
.field public static volatile sPendingAccountCb:J = 0L
.field public static volatile sPendingAccountUser:J = 0L
.field public static volatile sPendingFbWorker:Lcom/firemonkeys/cloudcellapi/FacebookWorker;
.field public static volatile sPendingFbCb:J = 0L
.field public static volatile sPendingFbUser:J = 0L
.field public static volatile sLastAnnouncementId:I = -1
.field public static volatile sServerWeatherLabel:Ljava/lang/String; = ""

.method static constructor <clinit>()V
    .locals 2

    new-instance v0, Landroid/os/Handler;
    invoke-static {}, Landroid/os/Looper;->getMainLooper()Landroid/os/Looper;
    move-result-object v1
    invoke-direct {v0, v1}, Landroid/os/Handler;-><init>(Landroid/os/Looper;)V
    sput-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sHandler:Landroid/os/Handler;

    return-void
.end method

.method public constructor <init>()V
    .locals 0

    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    return-void
.end method

.method public static ensurePrefsLoaded(Landroid/content/Context;)V
    .locals 3

    if-nez p0, :cond_has_ctx
    return-void

    :cond_has_ctx
    sget-boolean v0, Lcom/sfp/privateclient/SFPPrivateClient;->sPrefsLoaded:Z
    if-eqz v0, :cond_load
    return-void

    :cond_load
    const-string v0, "sfp_private_prefs"
    const/4 v1, 0x0
    invoke-virtual {p0, v0, v1}, Landroid/content/Context;->getSharedPreferences(Ljava/lang/String;I)Landroid/content/SharedPreferences;
    move-result-object v0

    const-string v1, "server_url"
    const-string v2, "http://127.0.0.1:80"
    invoke-interface {v0, v1, v2}, Landroid/content/SharedPreferences;->getString(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
    move-result-object v1
    invoke-static {v1}, Lcom/sfp/privateclient/SFPPrivateClient;->normalizeServerUrl(Ljava/lang/String;)Ljava/lang/String;
    move-result-object v1
    sput-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sServerUrl:Ljava/lang/String;

    const-string v1, "auth_token"
    const-string v2, ""
    invoke-interface {v0, v1, v2}, Landroid/content/SharedPreferences;->getString(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
    move-result-object v1
    sput-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sAuthToken:Ljava/lang/String;

    const-string v1, "gc_player_id"
    invoke-interface {v0, v1, v2}, Landroid/content/SharedPreferences;->getString(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
    move-result-object v1
    sput-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sGcPlayerId:Ljava/lang/String;

    const-string v1, "username"
    invoke-interface {v0, v1, v2}, Landroid/content/SharedPreferences;->getString(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
    move-result-object v1
    sput-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sUsername:Ljava/lang/String;

    const-string v1, "display_name"
    invoke-interface {v0, v1, v2}, Landroid/content/SharedPreferences;->getString(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
    move-result-object v1
    sput-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sDisplayName:Ljava/lang/String;

    const-string v1, "playtime_points"
    const/4 v2, 0x0
    invoke-interface {v0, v1, v2}, Landroid/content/SharedPreferences;->getInt(Ljava/lang/String;I)I
    move-result v1
    sput v1, Lcom/sfp/privateclient/SFPPrivateClient;->sPoints:I

    const-string v1, "points_per_minute"
    const/16 v2, 0xa
    invoke-interface {v0, v1, v2}, Landroid/content/SharedPreferences;->getInt(Ljava/lang/String;I)I
    move-result v1
    sput v1, Lcom/sfp/privateclient/SFPPrivateClient;->sPpm:I

    const-string v1, "hud_x"
    const/high16 v2, -0x40800000    # -1.0f
    invoke-interface {v0, v1, v2}, Landroid/content/SharedPreferences;->getFloat(Ljava/lang/String;F)F
    move-result v1
    sput v1, Lcom/sfp/privateclient/SFPPrivateClient;->sHudX:F

    const-string v1, "hud_y"
    invoke-interface {v0, v1, v2}, Landroid/content/SharedPreferences;->getFloat(Ljava/lang/String;F)F
    move-result v1
    sput v1, Lcom/sfp/privateclient/SFPPrivateClient;->sHudY:F

    const/4 v0, 0x1
    sput-boolean v0, Lcom/sfp/privateclient/SFPPrivateClient;->sPrefsLoaded:Z
    return-void
.end method

.method public static persistPrefs(Landroid/content/Context;)V
    .locals 2

    if-nez p0, :cond_ok
    return-void

    :cond_ok
    const-string v0, "sfp_private_prefs"
    const/4 v1, 0x0
    invoke-virtual {p0, v0, v1}, Landroid/content/Context;->getSharedPreferences(Ljava/lang/String;I)Landroid/content/SharedPreferences;
    move-result-object v0
    invoke-interface {v0}, Landroid/content/SharedPreferences;->edit()Landroid/content/SharedPreferences$Editor;
    move-result-object v0

    const-string v1, "server_url"
    sget-object p0, Lcom/sfp/privateclient/SFPPrivateClient;->sServerUrl:Ljava/lang/String;
    invoke-interface {v0, v1, p0}, Landroid/content/SharedPreferences$Editor;->putString(Ljava/lang/String;Ljava/lang/String;)Landroid/content/SharedPreferences$Editor;

    const-string v1, "auth_token"
    sget-object p0, Lcom/sfp/privateclient/SFPPrivateClient;->sAuthToken:Ljava/lang/String;
    invoke-interface {v0, v1, p0}, Landroid/content/SharedPreferences$Editor;->putString(Ljava/lang/String;Ljava/lang/String;)Landroid/content/SharedPreferences$Editor;

    const-string v1, "gc_player_id"
    sget-object p0, Lcom/sfp/privateclient/SFPPrivateClient;->sGcPlayerId:Ljava/lang/String;
    invoke-interface {v0, v1, p0}, Landroid/content/SharedPreferences$Editor;->putString(Ljava/lang/String;Ljava/lang/String;)Landroid/content/SharedPreferences$Editor;

    const-string v1, "username"
    sget-object p0, Lcom/sfp/privateclient/SFPPrivateClient;->sUsername:Ljava/lang/String;
    invoke-interface {v0, v1, p0}, Landroid/content/SharedPreferences$Editor;->putString(Ljava/lang/String;Ljava/lang/String;)Landroid/content/SharedPreferences$Editor;

    const-string v1, "display_name"
    sget-object p0, Lcom/sfp/privateclient/SFPPrivateClient;->sDisplayName:Ljava/lang/String;
    invoke-interface {v0, v1, p0}, Landroid/content/SharedPreferences$Editor;->putString(Ljava/lang/String;Ljava/lang/String;)Landroid/content/SharedPreferences$Editor;

    const-string v1, "playtime_points"
    sget p0, Lcom/sfp/privateclient/SFPPrivateClient;->sPoints:I
    invoke-interface {v0, v1, p0}, Landroid/content/SharedPreferences$Editor;->putInt(Ljava/lang/String;I)Landroid/content/SharedPreferences$Editor;

    const-string v1, "points_per_minute"
    sget p0, Lcom/sfp/privateclient/SFPPrivateClient;->sPpm:I
    invoke-interface {v0, v1, p0}, Landroid/content/SharedPreferences$Editor;->putInt(Ljava/lang/String;I)Landroid/content/SharedPreferences$Editor;

    const-string v1, "hud_x"
    sget p0, Lcom/sfp/privateclient/SFPPrivateClient;->sHudX:F
    invoke-interface {v0, v1, p0}, Landroid/content/SharedPreferences$Editor;->putFloat(Ljava/lang/String;F)Landroid/content/SharedPreferences$Editor;

    const-string v1, "hud_y"
    sget p0, Lcom/sfp/privateclient/SFPPrivateClient;->sHudY:F
    invoke-interface {v0, v1, p0}, Landroid/content/SharedPreferences$Editor;->putFloat(Ljava/lang/String;F)Landroid/content/SharedPreferences$Editor;

    invoke-interface {v0}, Landroid/content/SharedPreferences$Editor;->apply()V
    return-void
.end method

.method public static syncServerUrlFromActiveInput()V
    .locals 2

    sget-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sActiveServerInput:Landroid/widget/EditText;
    if-eqz v0, :cond_done

    invoke-virtual {v0}, Landroid/widget/EditText;->getText()Landroid/text/Editable;
    move-result-object v1
    if-eqz v1, :cond_done

    invoke-virtual {v1}, Ljava/lang/Object;->toString()Ljava/lang/String;
    move-result-object v1
    invoke-static {v1}, Lcom/sfp/privateclient/SFPPrivateClient;->normalizeServerUrl(Ljava/lang/String;)Ljava/lang/String;
    move-result-object v1
    sput-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sServerUrl:Ljava/lang/String;

    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getActiveActivity()Landroid/app/Activity;
    move-result-object v1
    if-eqz v1, :cond_hud
    invoke-static {v1}, Lcom/sfp/privateclient/SFPPrivateClient;->persistPrefs(Landroid/content/Context;)V

    :cond_hud
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->refreshHudPill()V

    :cond_done
    return-void
.end method

.method public static dismissControlPanel()V
    .locals 2

    sget-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sActiveDialog:Landroid/app/Dialog;
    const/4 v1, 0x0
    sput-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sActiveDialog:Landroid/app/Dialog;
    sput-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sActiveServerInput:Landroid/widget/EditText;
    if-eqz v0, :cond_done

    :try_start_0
    invoke-virtual {v0}, Landroid/app/Dialog;->dismiss()V
    :try_end_0
    .catch Ljava/lang/Throwable; {:try_start_0 .. :try_end_0} :catch_0

    :catch_0
    :cond_done
    return-void
.end method

.method public static normalizeServerUrl(Ljava/lang/String;)Ljava/lang/String;
    .locals 4

    if-nez p0, :cond_trim
    const-string p0, "http://127.0.0.1:80"

    :cond_trim
    invoke-virtual {p0}, Ljava/lang/String;->trim()Ljava/lang/String;
    move-result-object v0

    :goto_slash
    const-string v1, "/"
    invoke-virtual {v0, v1}, Ljava/lang/String;->endsWith(Ljava/lang/String;)Z
    move-result v1
    if-eqz v1, :cond_no_slash
    invoke-virtual {v0}, Ljava/lang/String;->length()I
    move-result v1
    const/4 v2, 0x0
    add-int/lit8 v1, v1, -0x1
    invoke-virtual {v0, v2, v1}, Ljava/lang/String;->substring(II)Ljava/lang/String;
    move-result-object v0
    goto :goto_slash

    :cond_no_slash
    invoke-virtual {v0}, Ljava/lang/String;->length()I
    move-result v1
    if-nez v1, :cond_scheme
    const-string v0, "http://127.0.0.1:80"

    :cond_scheme
    sget-object v1, Ljava/util/Locale;->US:Ljava/util/Locale;
    invoke-virtual {v0, v1}, Ljava/lang/String;->toLowerCase(Ljava/util/Locale;)Ljava/lang/String;
    move-result-object v1

    const-string v2, "http://"
    invoke-virtual {v1, v2}, Ljava/lang/String;->startsWith(Ljava/lang/String;)Z
    move-result v3
    if-eqz v3, :cond_chk_https
    new-instance v1, Ljava/lang/StringBuilder;
    invoke-direct {v1, v2}, Ljava/lang/StringBuilder;-><init>(Ljava/lang/String;)V
    const/4 v2, 0x7
    invoke-virtual {v0, v2}, Ljava/lang/String;->substring(I)Ljava/lang/String;
    move-result-object v0
    invoke-virtual {v1, v0}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v1}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v0
    goto :goto_done

    :cond_chk_https
    const-string v3, "https://"
    invoke-virtual {v1, v3}, Ljava/lang/String;->startsWith(Ljava/lang/String;)Z
    move-result v1
    if-eqz v1, :cond_prepend
    new-instance v1, Ljava/lang/StringBuilder;
    invoke-direct {v1, v3}, Ljava/lang/StringBuilder;-><init>(Ljava/lang/String;)V
    const/16 v2, 0x8
    invoke-virtual {v0, v2}, Ljava/lang/String;->substring(I)Ljava/lang/String;
    move-result-object v0
    invoke-virtual {v1, v0}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v1}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v0
    goto :goto_done

    :cond_prepend
    new-instance v1, Ljava/lang/StringBuilder;
    invoke-direct {v1}, Ljava/lang/StringBuilder;-><init>()V
    invoke-virtual {v1, v2}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v1, v0}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v1}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v0

    :goto_done
    return-object v0
.end method

.method public static getActiveActivity()Landroid/app/Activity;
    .locals 1

    sget-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sCurrentActivity:Ljava/lang/ref/WeakReference;
    if-eqz v0, :cond_null
    invoke-virtual {v0}, Ljava/lang/ref/WeakReference;->get()Ljava/lang/Object;
    move-result-object v0
    check-cast v0, Landroid/app/Activity;
    return-object v0

    :cond_null
    const/4 v0, 0x0
    return-object v0
.end method

.method public static isTargetEADomain(Ljava/lang/String;)Z
    .locals 2

    if-nez p0, :cond_lower
    const/4 v0, 0x0
    return v0

    :cond_lower
    sget-object v0, Ljava/util/Locale;->US:Ljava/util/Locale;
    invoke-virtual {p0, v0}, Ljava/lang/String;->toLowerCase(Ljava/util/Locale;)Ljava/lang/String;
    move-result-object p0

    const-string v0, "cloudcell.com"
    invoke-virtual {p0, v0}, Ljava/lang/String;->contains(Ljava/lang/CharSequence;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "eamobile.com"
    invoke-virtual {p0, v0}, Ljava/lang/String;->contains(Ljava/lang/CharSequence;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "firemonkeys.akamaized.net"
    invoke-virtual {p0, v0}, Ljava/lang/String;->contains(Ljava/lang/CharSequence;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "eamobile-a.akamaihd.net"
    invoke-virtual {p0, v0}, Ljava/lang/String;->contains(Ljava/lang/CharSequence;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "tnt-ea.com"
    invoke-virtual {p0, v0}, Ljava/lang/String;->contains(Ljava/lang/CharSequence;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "firemonkeys.com"
    invoke-virtual {p0, v0}, Ljava/lang/String;->contains(Ljava/lang/CharSequence;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "synergy"
    invoke-virtual {p0, v0}, Ljava/lang/String;->contains(Ljava/lang/CharSequence;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "ea-mct-live.com"
    invoke-virtual {p0, v0}, Ljava/lang/String;->contains(Ljava/lang/CharSequence;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "glulive.com"
    invoke-virtual {p0, v0}, Ljava/lang/String;->contains(Ljava/lang/CharSequence;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "popcap.com"
    invoke-virtual {p0, v0}, Ljava/lang/String;->contains(Ljava/lang/CharSequence;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "ea.com"
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    move-result v0
    if-eqz v0, :cond_no

    :cond_yes
    const/4 v0, 0x1
    return v0

    :cond_no
    const/4 v0, 0x0
    return v0
.end method

.method public static matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    .locals 2

    invoke-virtual {p0, p1}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z
    move-result v0
    if-nez v0, :cond_hit

    new-instance v0, Ljava/lang/StringBuilder;
    const-string v1, "."
    invoke-direct {v0, v1}, Ljava/lang/StringBuilder;-><init>(Ljava/lang/String;)V
    invoke-virtual {v0, p1}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v0}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v0
    invoke-virtual {p0, v0}, Ljava/lang/String;->endsWith(Ljava/lang/String;)Z
    move-result v0
    if-eqz v0, :cond_miss

    :cond_hit
    const/4 v0, 0x1
    return v0

    :cond_miss
    const/4 v0, 0x0
    return v0
.end method

.method public static isBlockedAdHost(Ljava/lang/String;)Z
    .locals 2

    if-nez p0, :cond_lower
    const/4 v0, 0x0
    return v0

    :cond_lower
    sget-object v0, Ljava/util/Locale;->US:Ljava/util/Locale;
    invoke-virtual {p0, v0}, Ljava/lang/String;->toLowerCase(Ljava/util/Locale;)Ljava/lang/String;
    move-result-object p0

    const-string v0, "doubleclick.net"
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "googlesyndication.com"
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "googleadservices.com"
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "admob.com"
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "ironsrc.com"
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "supersonicads.com"
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "applovin.com"
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "applvn.com"
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "tapjoy.com"
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "anzu.io"
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "unityads.unity3d.com"
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "vungle.com"
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "mintegral.com"
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "mbridge.com"
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "inmobi.com"
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "chartboost.com"
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "mopub.com"
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    move-result v0
    if-nez v0, :cond_yes

    const-string v0, "ads.eamobile.com"
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->matchesDomain(Ljava/lang/String;Ljava/lang/String;)Z
    move-result v0
    if-eqz v0, :cond_no

    :cond_yes
    const/4 v0, 0x1
    return v0

    :cond_no
    const/4 v0, 0x0
    return v0
.end method

.method public static maybeUpdateStatusForPath(Ljava/lang/String;)V
    .locals 2

    if-nez p0, :cond_chk
    return-void

    :cond_chk
    const-string v0, "/sfp/live/"
    invoke-virtual {p0, v0}, Ljava/lang/String;->contains(Ljava/lang/CharSequence;)Z
    move-result v0
    if-nez v0, :cond_dlc
    const-string v0, "/fm-0036/"
    invoke-virtual {p0, v0}, Ljava/lang/String;->contains(Ljava/lang/CharSequence;)Z
    move-result v0
    if-eqz v0, :cond_cs_up

    :cond_dlc
    const-string v0, "DLC Check..."
    const/16 v1, 0xdac
    invoke-static {v0, v1}, Lcom/sfp/privateclient/SFPPrivateClient;->setTransientStatus(Ljava/lang/String;I)V
    return-void

    :cond_cs_up
    const-string v0, "/cloudsave/upload/"
    invoke-virtual {p0, v0}, Ljava/lang/String;->contains(Ljava/lang/CharSequence;)Z
    move-result v0
    if-eqz v0, :cond_cs_dl
    const-string v0, "Cloud Saving..."
    const/16 v1, 0xfa0
    invoke-static {v0, v1}, Lcom/sfp/privateclient/SFPPrivateClient;->setTransientStatus(Ljava/lang/String;I)V
    return-void

    :cond_cs_dl
    const-string v0, "/cloudsave/download/"
    invoke-virtual {p0, v0}, Ljava/lang/String;->contains(Ljava/lang/CharSequence;)Z
    move-result v0
    if-eqz v0, :cond_sync
    const-string v0, "legacy_p"
    invoke-virtual {p0, v0}, Ljava/lang/String;->contains(Ljava/lang/CharSequence;)Z
    move-result v0
    if-nez v0, :cond_sync
    const-string v0, "Cloud Loading..."
    const/16 v1, 0xbb8
    invoke-static {v0, v1}, Lcom/sfp/privateclient/SFPPrivateClient;->setTransientStatus(Ljava/lang/String;I)V
    return-void

    :cond_sync
    const-string v0, "/CC_Sync.php"
    invoke-virtual {p0, v0}, Ljava/lang/String;->contains(Ljava/lang/CharSequence;)Z
    move-result v0
    if-eqz v0, :cond_ret
    const-string v0, "Syncing..."
    const/16 v1, 0x9c4
    invoke-static {v0, v1}, Lcom/sfp/privateclient/SFPPrivateClient;->setTransientStatus(Ljava/lang/String;I)V

    :cond_ret
    return-void
.end method

.method public static rewriteUrl(Ljava/lang/String;)Ljava/lang/String;
    .locals 5

    if-nez p0, :cond_try
    const/4 v0, 0x0
    return-object v0

    :cond_try
    :try_start_0
    new-instance v0, Ljava/net/URL;
    invoke-direct {v0, p0}, Ljava/net/URL;-><init>(Ljava/lang/String;)V

    invoke-virtual {v0}, Ljava/net/URL;->getHost()Ljava/lang/String;
    move-result-object v1
    invoke-static {v1}, Lcom/sfp/privateclient/SFPPrivateClient;->isBlockedAdHost(Ljava/lang/String;)Z
    move-result v2
    if-eqz v2, :cond_not_ad
    const-string v0, "http://127.0.0.1:1/blocked-ad"
    return-object v0

    :cond_not_ad
    invoke-static {v1}, Lcom/sfp/privateclient/SFPPrivateClient;->isTargetEADomain(Ljava/lang/String;)Z
    move-result v1
    if-nez v1, :cond_rewrite
    return-object p0

    :cond_rewrite
    invoke-virtual {v0}, Ljava/net/URL;->getFile()Ljava/lang/String;
    move-result-object v1
    if-nez v1, :cond_has_file
    const-string v1, ""

    :cond_has_file
    invoke-static {v1}, Lcom/sfp/privateclient/SFPPrivateClient;->maybeUpdateStatusForPath(Ljava/lang/String;)V

    sget-object v2, Lcom/sfp/privateclient/SFPPrivateClient;->sServerUrl:Ljava/lang/String;
    invoke-static {v2}, Lcom/sfp/privateclient/SFPPrivateClient;->normalizeServerUrl(Ljava/lang/String;)Ljava/lang/String;
    move-result-object v2

    const-string v3, "/"
    invoke-virtual {v1, v3}, Ljava/lang/String;->startsWith(Ljava/lang/String;)Z
    move-result v4
    if-nez v4, :cond_cat
    new-instance v4, Ljava/lang/StringBuilder;
    invoke-direct {v4}, Ljava/lang/StringBuilder;-><init>()V
    invoke-virtual {v4, v2}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v4, v3}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v4, v1}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v4}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v0
    return-object v0

    :cond_cat
    new-instance v3, Ljava/lang/StringBuilder;
    invoke-direct {v3}, Ljava/lang/StringBuilder;-><init>()V
    invoke-virtual {v3, v2}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v3, v1}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v3}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v0
    :try_end_0
    .catch Ljava/lang/Throwable; {:try_start_0 .. :try_end_0} :catch_0

    return-object v0

    :catch_0
    return-object p0
.end method

.method public static rewriteURLObj(Ljava/net/URL;)Ljava/net/URL;
    .locals 3

    if-nez p0, :cond_try
    const/4 v0, 0x0
    return-object v0

    :cond_try
    :try_start_0
    invoke-virtual {p0}, Ljava/net/URL;->toString()Ljava/lang/String;
    move-result-object v0
    invoke-static {v0}, Lcom/sfp/privateclient/SFPPrivateClient;->rewriteUrl(Ljava/lang/String;)Ljava/lang/String;
    move-result-object v1
    invoke-virtual {v0, v1}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z
    move-result v0
    if-eqz v0, :cond_new
    return-object p0

    :cond_new
    new-instance v0, Ljava/net/URL;
    invoke-direct {v0, v1}, Ljava/net/URL;-><init>(Ljava/lang/String;)V
    :try_end_0
    .catch Ljava/lang/Throwable; {:try_start_0 .. :try_end_0} :catch_0

    return-object v0

    :catch_0
    return-object p0
.end method

.method public static setTransientStatus(Ljava/lang/String;I)V
    .locals 6

    sput-object p0, Lcom/sfp/privateclient/SFPPrivateClient;->sHudStatus:Ljava/lang/String;
    invoke-static {}, Landroid/os/SystemClock;->uptimeMillis()J
    move-result-wide v0
    int-to-long v2, p1
    add-long/2addr v0, v2
    sput-wide v0, Lcom/sfp/privateclient/SFPPrivateClient;->sHudStatusUntilMs:J
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->refreshHudPill()V

    sget-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sHandler:Landroid/os/Handler;
    new-instance v1, Lcom/sfp/privateclient/SFPPrivateClient$3;
    invoke-direct {v1}, Lcom/sfp/privateclient/SFPPrivateClient$3;-><init>()V
    const-wide/16 v4, 0x32
    add-long/2addr v2, v4
    const-wide/16 v4, 0x0
    cmp-long p0, v2, v4
    if-gez p0, :cond_post_delay
    move-wide v2, v4

    :cond_post_delay
    invoke-virtual {v0, v1, v2, v3}, Landroid/os/Handler;->postDelayed(Ljava/lang/Runnable;J)Z
    return-void
.end method

.method public static refreshHudPill()V
    .locals 2

    sget-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sHandler:Landroid/os/Handler;
    new-instance v1, Lcom/sfp/privateclient/SFPPrivateClient$3;
    invoke-direct {v1}, Lcom/sfp/privateclient/SFPPrivateClient$3;-><init>()V
    invoke-virtual {v0, v1}, Landroid/os/Handler;->post(Ljava/lang/Runnable;)Z
    return-void
.end method

.method public static requestLocalNetworkPermission(Landroid/app/Activity;Z)V
    .locals 3

    if-nez p0, :cond_sdk
    return-void

    :cond_sdk
    sget v0, Landroid/os/Build$VERSION;->SDK_INT:I
    const/16 v1, 0x24
    if-ge v0, v1, :cond_try
    return-void

    :cond_try
    :try_start_0
    const-string v1, "android.permission.ACCESS_LOCAL_NETWORK"
    invoke-virtual {p0, v1}, Landroid/app/Activity;->checkSelfPermission(Ljava/lang/String;)I
    move-result v0
    if-nez v0, :cond_chk_once
    return-void

    :cond_chk_once
    if-nez p1, :cond_req
    sget-boolean v0, Lcom/sfp/privateclient/SFPPrivateClient;->sLocalNetRequested:Z
    if-eqz v0, :cond_req
    return-void

    :cond_req
    const/4 v0, 0x1
    sput-boolean v0, Lcom/sfp/privateclient/SFPPrivateClient;->sLocalNetRequested:Z
    new-array v0, v0, [Ljava/lang/String;
    const/4 v2, 0x0
    aput-object v1, v0, v2
    const/16 v2, 0x5346
    invoke-virtual {p0, v0, v2}, Landroid/app/Activity;->requestPermissions([Ljava/lang/String;I)V
    :try_end_0
    .catch Ljava/lang/Throwable; {:try_start_0 .. :try_end_0} :catch_0

    :catch_0
    return-void
.end method

.method public static installTrustAllSsl()V
    .locals 5

    sget-boolean v0, Lcom/sfp/privateclient/SFPPrivateClient;->sSslInstalled:Z
    if-eqz v0, :cond_init
    return-void

    :cond_init
    const/4 v0, 0x1
    sput-boolean v0, Lcom/sfp/privateclient/SFPPrivateClient;->sSslInstalled:Z

    :try_start_0
    new-instance v0, Lcom/sfp/privateclient/SFPPrivateClient$TrustAll;
    invoke-direct {v0}, Lcom/sfp/privateclient/SFPPrivateClient$TrustAll;-><init>()V

    const/4 v1, 0x1
    new-array v1, v1, [Ljavax/net/ssl/TrustManager;
    const/4 v2, 0x0
    aput-object v0, v1, v2

    const-string v2, "TLS"
    invoke-static {v2}, Ljavax/net/ssl/SSLContext;->getInstance(Ljava/lang/String;)Ljavax/net/ssl/SSLContext;
    move-result-object v2

    const/4 v3, 0x0
    new-instance v4, Ljava/security/SecureRandom;
    invoke-direct {v4}, Ljava/security/SecureRandom;-><init>()V
    invoke-virtual {v2, v3, v1, v4}, Ljavax/net/ssl/SSLContext;->init([Ljavax/net/ssl/KeyManager;[Ljavax/net/ssl/TrustManager;Ljava/security/SecureRandom;)V

    invoke-virtual {v2}, Ljavax/net/ssl/SSLContext;->getSocketFactory()Ljavax/net/ssl/SSLSocketFactory;
    move-result-object v1
    invoke-static {v1}, Ljavax/net/ssl/HttpsURLConnection;->setDefaultSSLSocketFactory(Ljavax/net/ssl/SSLSocketFactory;)V
    invoke-static {v0}, Ljavax/net/ssl/HttpsURLConnection;->setDefaultHostnameVerifier(Ljavax/net/ssl/HostnameVerifier;)V
    :try_end_0
    .catch Ljava/lang/Throwable; {:try_start_0 .. :try_end_0} :catch_0

    :catch_0
    return-void
.end method

.method public static onActivityCreate(Landroid/app/Activity;)V
    .locals 1

    if-nez p0, :cond_ok
    return-void

    :cond_ok
    new-instance v0, Ljava/lang/ref/WeakReference;
    invoke-direct {v0, p0}, Ljava/lang/ref/WeakReference;-><init>(Ljava/lang/Object;)V
    sput-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sCurrentActivity:Ljava/lang/ref/WeakReference;

    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->installTrustAllSsl()V
    invoke-static {p0}, Lcom/sfp/privateclient/SFPPrivateClient;->ensurePrefsLoaded(Landroid/content/Context;)V
    invoke-static {p0}, Lcom/sfp/privateclient/SFPCrashReporter;->installAndUploadPending(Landroid/app/Activity;)V
    return-void
.end method

.method public static onActivityResume(Landroid/app/Activity;)V
    .locals 4

    if-nez p0, :cond_ok
    return-void

    :cond_ok
    new-instance v0, Ljava/lang/ref/WeakReference;
    invoke-direct {v0, p0}, Ljava/lang/ref/WeakReference;-><init>(Ljava/lang/Object;)V
    sput-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sCurrentActivity:Ljava/lang/ref/WeakReference;

    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->installTrustAllSsl()V
    invoke-static {p0}, Lcom/sfp/privateclient/SFPPrivateClient;->ensurePrefsLoaded(Landroid/content/Context;)V

    # Client updates from the server + the one-time crash report question
    invoke-static {p0}, Lcom/sfp/privateclient/SFPUpdater;->onResume(Landroid/app/Activity;)V
    invoke-static {p0}, Lcom/sfp/privateclient/SFPDiagnostics;->maybeAsk(Landroid/app/Activity;)V

    const/4 v0, 0x0
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->requestLocalNetworkPermission(Landroid/app/Activity;Z)V

    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->refreshHudPill()V

    # Refresh profile (or world weather if guest) in background
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->isLoggedIn()Z
    move-result v0
    if-eqz v0, :cond_guest_world
    const/4 v0, 0x5
    const/4 v1, 0x0
    invoke-static {v0, v1, v1, v1, v1}, Lcom/sfp/privateclient/SFPPrivateClient;->startAction(ILjava/lang/String;Ljava/lang/String;Ljava/lang/String;Landroid/widget/TextView;)V
    goto :cond_hb

    :cond_guest_world
    const/16 v0, 0xa
    const/4 v1, 0x0
    invoke-static {v0, v1, v1, v1, v1}, Lcom/sfp/privateclient/SFPPrivateClient;->startAction(ILjava/lang/String;Ljava/lang/String;Ljava/lang/String;Landroid/widget/TextView;)V

    :cond_hb
    sget-boolean v0, Lcom/sfp/privateclient/SFPPrivateClient;->sHeartbeatRunning:Z
    if-nez v0, :cond_done
    const/4 v0, 0x1
    sput-boolean v0, Lcom/sfp/privateclient/SFPPrivateClient;->sHeartbeatRunning:Z
    sget-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sHeartbeatRunnable:Ljava/lang/Runnable;
    if-nez v0, :cond_post
    new-instance v0, Lcom/sfp/privateclient/SFPPrivateClient$1;
    invoke-direct {v0}, Lcom/sfp/privateclient/SFPPrivateClient$1;-><init>()V
    sput-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sHeartbeatRunnable:Ljava/lang/Runnable;

    :cond_post
    sget-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sHandler:Landroid/os/Handler;
    const-wide/32 v2, 0xea60
    invoke-virtual {v1, v0, v2, v3}, Landroid/os/Handler;->postDelayed(Ljava/lang/Runnable;J)Z

    :cond_done
    return-void
.end method

.method public static onActivityPause(Landroid/app/Activity;)V
    .locals 2

    const/4 v0, 0x0
    sput-boolean v0, Lcom/sfp/privateclient/SFPPrivateClient;->sHeartbeatRunning:Z
    sget-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sHeartbeatRunnable:Ljava/lang/Runnable;
    if-eqz v0, :cond_done
    sget-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sHandler:Landroid/os/Handler;
    invoke-virtual {v1, v0}, Landroid/os/Handler;->removeCallbacks(Ljava/lang/Runnable;)V

    :cond_done
    return-void
.end method

.method public static isLoggedIn()Z
    .locals 1

    sget-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sAuthToken:Ljava/lang/String;
    if-eqz v0, :cond_no
    invoke-virtual {v0}, Ljava/lang/String;->length()I
    move-result v0
    if-lez v0, :cond_no
    sget-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sGcPlayerId:Ljava/lang/String;
    if-eqz v0, :cond_no
    invoke-virtual {v0}, Ljava/lang/String;->length()I
    move-result v0
    if-lez v0, :cond_no
    const/4 v0, 0x1
    return v0

    :cond_no
    const/4 v0, 0x0
    return v0
.end method

.method public static getPlayerId()Ljava/lang/String;
    .locals 1

    sget-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sGcPlayerId:Ljava/lang/String;
    if-nez v0, :cond_ok
    const-string v0, ""

    :cond_ok
    return-object v0
.end method

.method public static getDisplayName()Ljava/lang/String;
    .locals 1

    sget-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sDisplayName:Ljava/lang/String;
    if-eqz v0, :cond_try_user
    invoke-virtual {v0}, Ljava/lang/String;->length()I
    move-result v0
    if-lez v0, :cond_try_user
    sget-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sDisplayName:Ljava/lang/String;
    return-object v0

    :cond_try_user
    sget-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sUsername:Ljava/lang/String;
    if-eqz v0, :cond_empty
    invoke-virtual {v0}, Ljava/lang/String;->length()I
    move-result v0
    if-lez v0, :cond_empty
    sget-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sUsername:Ljava/lang/String;
    return-object v0

    :cond_empty
    const-string v0, "Player"
    return-object v0
.end method

.method public static getAuthToken()Ljava/lang/String;
    .locals 1

    sget-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sAuthToken:Ljava/lang/String;
    if-nez v0, :cond_ok
    const-string v0, ""

    :cond_ok
    return-object v0
.end method

.method public static consumeSessionChanged()Z
    .locals 2

    sget-boolean v0, Lcom/sfp/privateclient/SFPPrivateClient;->sSessionChanged:Z
    const/4 v1, 0x0
    sput-boolean v1, Lcom/sfp/privateclient/SFPPrivateClient;->sSessionChanged:Z
    return v0
.end method

.method public static postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V
    .locals 13

    new-instance v0, Lcom/sfp/privateclient/SFPPrivateClient$7;
    move v1, p0
    move-object v2, p1
    move-object v3, p2
    move-object/from16 v4, p3
    move-object/from16 v5, p4
    move-object/from16 v6, p5
    move/from16 v7, p6
    move-wide/from16 v8, p7
    move-wide/from16 v10, p9
    invoke-direct/range {v0 .. v11}, Lcom/sfp/privateclient/SFPPrivateClient$7;-><init>(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V
    sget-object v12, Lcom/sfp/privateclient/SFPPrivateClient;->sHandler:Landroid/os/Handler;
    invoke-virtual {v12, v0}, Landroid/os/Handler;->post(Ljava/lang/Runnable;)Z
    return-void
.end method

.method public static handleLogin(Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;JZ)V
    .locals 12

    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getActiveActivity()Landroid/app/Activity;
    move-result-object v11
    if-eqz v11, :cond_chk
    invoke-static {v11}, Lcom/sfp/privateclient/SFPPrivateClient;->ensurePrefsLoaded(Landroid/content/Context;)V

    :cond_chk
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->isLoggedIn()Z
    move-result v0
    if-eqz v0, :cond_not_logged_in

    const/4 v0, 0x0
    const/4 v2, 0x0
    const/4 v3, 0x0
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getPlayerId()Ljava/lang/String;
    move-result-object v4
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getDisplayName()Ljava/lang/String;
    move-result-object v5
    const/4 v6, 0x0
    const-wide/16 v9, 0x0
    move-object v1, p0
    move-wide v7, p1
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V
    return-void

    :cond_not_logged_in
    if-eqz p3, :cond_interactive
    const/4 v0, 0x0
    const/4 v2, 0x0
    const/4 v3, 0x0
    const-string v4, ""
    const-string v5, ""
    const/4 v6, 0x0
    const-wide/16 v9, 0x0
    move-object v1, p0
    move-wide v7, p1
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V
    return-void

    :cond_interactive
    sput-object p0, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingLoginWorker:Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;
    sput-wide p1, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingLoginCallback:J
    if-eqz v11, :cond_fail
    invoke-static {v11}, Lcom/sfp/privateclient/SFPPrivateClient;->showControlPanel(Landroid/app/Activity;)V
    return-void

    :cond_fail
    const/4 v0, 0x0
    const/4 v2, 0x0
    const/4 v3, 0x0
    const-string v4, ""
    const-string v5, ""
    const/4 v6, 0x0
    const-wide/16 v9, 0x0
    move-object v1, p0
    move-wide v7, p1
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V
    return-void
.end method

.method public static handleAndroidAccountLogin(Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;JJ)V
    .locals 12

    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getActiveActivity()Landroid/app/Activity;
    move-result-object v11
    if-eqz v11, :cond_chk
    invoke-static {v11}, Lcom/sfp/privateclient/SFPPrivateClient;->ensurePrefsLoaded(Landroid/content/Context;)V

    :cond_chk
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->isLoggedIn()Z
    move-result v0
    if-eqz v0, :cond_not_logged_in

    const/4 v0, 0x1
    const/4 v1, 0x0
    const/4 v3, 0x0
    const/4 v4, 0x0
    const/4 v5, 0x0
    const/4 v6, 0x1
    move-object v2, p0
    move-wide v7, p1
    move-wide v9, p3
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V
    return-void

    :cond_not_logged_in
    sput-object p0, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingAccountMgr:Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;
    sput-wide p1, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingAccountCb:J
    sput-wide p3, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingAccountUser:J
    if-eqz v11, :cond_fail
    invoke-static {v11}, Lcom/sfp/privateclient/SFPPrivateClient;->showControlPanel(Landroid/app/Activity;)V
    return-void

    :cond_fail
    const/4 v0, 0x1
    const/4 v1, 0x0
    const/4 v3, 0x0
    const/4 v4, 0x0
    const/4 v5, 0x0
    const/4 v6, 0x0
    move-object v2, p0
    move-wide v7, p1
    move-wide v9, p3
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V
    return-void
.end method

.method public static handleFacebookLogin(Lcom/firemonkeys/cloudcellapi/FacebookWorker;ZJJ)V
    .locals 12

    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getActiveActivity()Landroid/app/Activity;
    move-result-object v11
    if-eqz v11, :cond_chk
    invoke-static {v11}, Lcom/sfp/privateclient/SFPPrivateClient;->ensurePrefsLoaded(Landroid/content/Context;)V

    :cond_chk
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->isLoggedIn()Z
    move-result v0
    if-eqz v0, :cond_not_logged_in

    const/4 v0, 0x2
    const/4 v1, 0x0
    const/4 v2, 0x0
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getPlayerId()Ljava/lang/String;
    move-result-object v4
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getDisplayName()Ljava/lang/String;
    move-result-object v5
    const/4 v6, 0x1
    move-object v3, p0
    move-wide v7, p2
    move-wide/from16 v9, p4
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V
    return-void

    :cond_not_logged_in
    sput-object p0, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingFbWorker:Lcom/firemonkeys/cloudcellapi/FacebookWorker;
    sput-wide p2, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingFbCb:J
    sput-wide p4, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingFbUser:J
    if-eqz v11, :cond_fail
    invoke-static {v11}, Lcom/sfp/privateclient/SFPPrivateClient;->showControlPanel(Landroid/app/Activity;)V
    return-void

    :cond_fail
    const/4 v0, 0x2
    const/4 v1, 0x0
    const/4 v2, 0x0
    const-string v4, "0"
    const-string v5, ""
    const/4 v6, 0x0
    move-object v3, p0
    move-wide v7, p2
    move-wide/from16 v9, p4
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V
    return-void
.end method

.method public static handleFacebookRefresh(Lcom/firemonkeys/cloudcellapi/FacebookWorker;JJ)V
    .locals 12

    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getActiveActivity()Landroid/app/Activity;
    move-result-object v11
    if-eqz v11, :cond_chk
    invoke-static {v11}, Lcom/sfp/privateclient/SFPPrivateClient;->ensurePrefsLoaded(Landroid/content/Context;)V

    :cond_chk
    const/4 v0, 0x3
    const/4 v1, 0x0
    const/4 v2, 0x0
    const/4 v4, 0x0
    const/4 v5, 0x0
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->isLoggedIn()Z
    move-result v6
    move-object v3, p0
    move-wide v7, p1
    move-wide v9, p3
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V
    return-void
.end method

.method public static handleFacebookLogout(Lcom/firemonkeys/cloudcellapi/FacebookWorker;JJ)V
    .locals 11

    const/4 v0, 0x4
    const/4 v1, 0x0
    const/4 v2, 0x0
    const/4 v4, 0x0
    const/4 v5, 0x0
    const/4 v6, 0x1
    move-object v3, p0
    move-wide v7, p1
    move-wide v9, p3
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V
    return-void
.end method

.method public static handleFacebookLoadFriends(Lcom/firemonkeys/cloudcellapi/FacebookWorker;JJ)V
    .locals 11

    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->isLoggedIn()Z
    move-result v0
    if-nez v0, :cond_fetch

    const/4 v0, 0x5
    const/4 v1, 0x0
    const/4 v2, 0x0
    const/4 v4, 0x0
    const/4 v5, 0x0
    const/4 v6, 0x0
    move-object v3, p0
    move-wide v7, p1
    move-wide v9, p3
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V
    return-void

    :cond_fetch
    new-instance v0, Lcom/sfp/privateclient/SFPPrivateClient$4;
    const/4 v1, 0x7
    move-object v2, p0
    move-wide v3, p1
    move-wide v5, p3
    invoke-direct/range {v0 .. v6}, Lcom/sfp/privateclient/SFPPrivateClient$4;-><init>(ILcom/firemonkeys/cloudcellapi/FacebookWorker;JJ)V
    new-instance v1, Ljava/lang/Thread;
    invoke-direct {v1, v0}, Ljava/lang/Thread;-><init>(Ljava/lang/Runnable;)V
    invoke-virtual {v1}, Ljava/lang/Thread;->start()V
    return-void
.end method

.method public static handleFacebookPermissionCheck(Lcom/firemonkeys/cloudcellapi/FacebookWorker;JJ)V
    .locals 11

    const/4 v0, 0x6
    const/4 v1, 0x0
    const/4 v2, 0x0
    const/4 v4, 0x0
    const/4 v5, 0x0
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->isLoggedIn()Z
    move-result v6
    move-object v3, p0
    move-wide v7, p1
    move-wide v9, p3
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V
    return-void
.end method

.method public static handleFacebookPermissionGrant(Lcom/firemonkeys/cloudcellapi/FacebookWorker;JJ)V
    .locals 11

    const/4 v0, 0x7
    const/4 v1, 0x0
    const/4 v2, 0x0
    const/4 v4, 0x0
    const/4 v5, 0x0
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->isLoggedIn()Z
    move-result v6
    move-object v3, p0
    move-wide v7, p1
    move-wide v9, p3
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V
    return-void
.end method

.method public static handleFacebookLoadAvatarUrl(Lcom/firemonkeys/cloudcellapi/FacebookWorker;JJ)V
    .locals 11

    const/16 v0, 0x8
    const/4 v1, 0x0
    const/4 v2, 0x0
    const-string v4, ""
    const/4 v5, 0x0
    const/4 v6, 0x0
    move-object v3, p0
    move-wide v7, p1
    move-wide v9, p3
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V
    return-void
.end method

.method public static handleLoadFriends(Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;J)V
    .locals 11

    if-nez p0, :cond_nonnull
    return-void

    :cond_nonnull
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->isLoggedIn()Z
    move-result v0
    if-nez v0, :cond_fetch
    const/16 v0, 0xa
    const/4 v2, 0x0
    const/4 v3, 0x0
    const/4 v4, 0x0
    const/4 v5, 0x0
    const/4 v6, 0x0
    const-wide/16 v9, 0x0
    move-object v1, p0
    move-wide v7, p1
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V
    return-void

    :cond_fetch
    new-instance v0, Lcom/sfp/privateclient/SFPPrivateClient$4;
    const/4 v1, 0x6
    invoke-direct {v0, v1, p0, p1, p2}, Lcom/sfp/privateclient/SFPPrivateClient$4;-><init>(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;J)V
    new-instance v1, Ljava/lang/Thread;
    invoke-direct {v1, v0}, Ljava/lang/Thread;-><init>(Ljava/lang/Runnable;)V
    invoke-virtual {v1}, Ljava/lang/Thread;->start()V
    return-void
.end method

.method public static handleLoadProfile(Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;Ljava/lang/String;J)V
    .locals 11

    if-nez p0, :cond_nonnull
    return-void

    :cond_nonnull
    if-nez p1, :cond_has_id
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getPlayerId()Ljava/lang/String;
    move-result-object p1

    :cond_has_id
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getDisplayName()Ljava/lang/String;
    move-result-object v5
    const/16 v0, 0xb
    const/4 v2, 0x0
    const/4 v3, 0x0
    const/4 v6, 0x1
    const-wide/16 v9, 0x0
    move-object v1, p0
    move-object v4, p1
    move-wide v7, p2
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V
    return-void
.end method

.method public static handleLogout(Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;J)V
    .locals 11

    const/16 v0, 0x9
    const/4 v2, 0x0
    const/4 v3, 0x0
    const/4 v4, 0x0
    const/4 v5, 0x0
    const/4 v6, 0x1
    const-wide/16 v9, 0x0
    move-object v1, p0
    move-wide v7, p1
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V
    return-void
.end method

.method public static clearSession()V
    .locals 2

    const-string v0, ""
    sput-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sAuthToken:Ljava/lang/String;
    sput-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sGcPlayerId:Ljava/lang/String;
    sput-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sDisplayName:Ljava/lang/String;
    const/4 v0, 0x0
    sput v0, Lcom/sfp/privateclient/SFPPrivateClient;->sPoints:I
    sput v0, Lcom/sfp/privateclient/SFPPrivateClient;->sFriendCount:I
    const/4 v1, -0x1
    sput v1, Lcom/sfp/privateclient/SFPPrivateClient;->sLastAnnouncementId:I
    const/4 v1, 0x1
    sput-boolean v1, Lcom/sfp/privateclient/SFPPrivateClient;->sSessionChanged:Z
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getActiveActivity()Landroid/app/Activity;
    move-result-object v0
    if-eqz v0, :cond_hud
    invoke-static {v0}, Lcom/sfp/privateclient/SFPPrivateClient;->persistPrefs(Landroid/content/Context;)V

    :cond_hud
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->refreshHudPill()V
    return-void
.end method

.method public static notifyPendingLoginSuccess()V
    .locals 14

    const/4 v0, 0x1
    sput-boolean v0, Lcom/sfp/privateclient/SFPPrivateClient;->sSessionChanged:Z

    const/4 v11, 0x0
    const-wide/16 v12, 0x0

    sget-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingLoginWorker:Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;
    if-eqz v1, :cond_chk_acct
    sget-wide v7, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingLoginCallback:J
    sput-object v11, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingLoginWorker:Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;
    sput-wide v12, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingLoginCallback:J
    const/4 v0, 0x0
    const/4 v2, 0x0
    const/4 v3, 0x0
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getPlayerId()Ljava/lang/String;
    move-result-object v4
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getDisplayName()Ljava/lang/String;
    move-result-object v5
    const/4 v6, 0x0
    const-wide/16 v9, 0x0
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V

    :cond_chk_acct
    sget-object v2, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingAccountMgr:Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;
    if-eqz v2, :cond_chk_fb
    sget-wide v7, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingAccountCb:J
    sget-wide v9, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingAccountUser:J
    sput-object v11, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingAccountMgr:Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;
    sput-wide v12, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingAccountCb:J
    sput-wide v12, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingAccountUser:J
    const/4 v0, 0x1
    const/4 v1, 0x0
    const/4 v3, 0x0
    const/4 v4, 0x0
    const/4 v5, 0x0
    const/4 v6, 0x1
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V

    :cond_chk_fb
    sget-object v3, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingFbWorker:Lcom/firemonkeys/cloudcellapi/FacebookWorker;
    if-eqz v3, :cond_done
    sget-wide v7, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingFbCb:J
    sget-wide v9, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingFbUser:J
    sput-object v11, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingFbWorker:Lcom/firemonkeys/cloudcellapi/FacebookWorker;
    sput-wide v12, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingFbCb:J
    sput-wide v12, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingFbUser:J
    const/4 v0, 0x2
    const/4 v1, 0x0
    const/4 v2, 0x0
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getPlayerId()Ljava/lang/String;
    move-result-object v4
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getDisplayName()Ljava/lang/String;
    move-result-object v5
    const/4 v6, 0x1
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V

    :cond_done
    return-void
.end method

.method public static cancelPendingLogins()V
    .locals 14

    const/4 v11, 0x0
    const-wide/16 v12, 0x0

    sget-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingLoginWorker:Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;
    if-eqz v1, :cond_chk_acct
    sget-wide v7, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingLoginCallback:J
    sput-object v11, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingLoginWorker:Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;
    sput-wide v12, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingLoginCallback:J
    const/4 v0, 0x0
    const/4 v2, 0x0
    const/4 v3, 0x0
    const-string v4, ""
    const-string v5, ""
    const/4 v6, 0x0
    const-wide/16 v9, 0x0
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V

    :cond_chk_acct
    sget-object v2, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingAccountMgr:Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;
    if-eqz v2, :cond_chk_fb
    sget-wide v7, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingAccountCb:J
    sget-wide v9, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingAccountUser:J
    sput-object v11, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingAccountMgr:Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;
    sput-wide v12, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingAccountCb:J
    sput-wide v12, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingAccountUser:J
    const/4 v0, 0x1
    const/4 v1, 0x0
    const/4 v3, 0x0
    const/4 v4, 0x0
    const/4 v5, 0x0
    const/4 v6, 0x0
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V

    :cond_chk_fb
    sget-object v3, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingFbWorker:Lcom/firemonkeys/cloudcellapi/FacebookWorker;
    if-eqz v3, :cond_done
    sget-wide v7, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingFbCb:J
    sget-wide v9, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingFbUser:J
    sput-object v11, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingFbWorker:Lcom/firemonkeys/cloudcellapi/FacebookWorker;
    sput-wide v12, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingFbCb:J
    sput-wide v12, Lcom/sfp/privateclient/SFPPrivateClient;->sPendingFbUser:J
    const/4 v0, 0x2
    const/4 v1, 0x0
    const/4 v2, 0x0
    const-string v4, "0"
    const-string v5, ""
    const/4 v6, 0x0
    invoke-static/range {v0 .. v10}, Lcom/sfp/privateclient/SFPPrivateClient;->postAsyncCb(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;Lcom/firemonkeys/cloudcellapi/AndroidAccountManager;Lcom/firemonkeys/cloudcellapi/FacebookWorker;Ljava/lang/String;Ljava/lang/String;ZJJ)V

    :cond_done
    return-void
.end method

.method public static applyAccountJson(Lorg/json/JSONObject;)V
    .locals 4

    if-nez p0, :cond_ok
    return-void

    :cond_ok
    const-string v0, "account"
    invoke-virtual {p0, v0}, Lorg/json/JSONObject;->optJSONObject(Ljava/lang/String;)Lorg/json/JSONObject;
    move-result-object v0
    if-nez v0, :cond_use_acct
    move-object v0, p0

    :cond_use_acct
    const-string v1, "auth_token"
    invoke-virtual {v0, v1}, Lorg/json/JSONObject;->optString(Ljava/lang/String;)Ljava/lang/String;
    move-result-object v1
    if-eqz v1, :cond_gc
    invoke-virtual {v1}, Ljava/lang/String;->length()I
    move-result v2
    if-lez v2, :cond_gc
    sput-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sAuthToken:Ljava/lang/String;

    :cond_gc
    const-string v1, "gc_player_id"
    invoke-virtual {v0, v1}, Lorg/json/JSONObject;->optString(Ljava/lang/String;)Ljava/lang/String;
    move-result-object v1
    if-eqz v1, :cond_user
    invoke-virtual {v1}, Ljava/lang/String;->length()I
    move-result v2
    if-lez v2, :cond_user
    sget-object v2, Lcom/sfp/privateclient/SFPPrivateClient;->sGcPlayerId:Ljava/lang/String;
    invoke-virtual {v1, v2}, Ljava/lang/String;->equals(Ljava/lang/Object;)Z
    move-result v2
    if-nez v2, :cond_set_gc
    const/4 v2, 0x1
    sput-boolean v2, Lcom/sfp/privateclient/SFPPrivateClient;->sSessionChanged:Z

    :cond_set_gc
    sput-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sGcPlayerId:Ljava/lang/String;

    :cond_user
    const-string v1, "username"
    invoke-virtual {v0, v1}, Lorg/json/JSONObject;->optString(Ljava/lang/String;)Ljava/lang/String;
    move-result-object v1
    if-eqz v1, :cond_disp
    invoke-virtual {v1}, Ljava/lang/String;->length()I
    move-result v2
    if-lez v2, :cond_disp
    sput-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sUsername:Ljava/lang/String;

    :cond_disp
    const-string v1, "display_name"
    invoke-virtual {v0, v1}, Lorg/json/JSONObject;->optString(Ljava/lang/String;)Ljava/lang/String;
    move-result-object v1
    if-eqz v1, :cond_pts
    invoke-virtual {v1}, Ljava/lang/String;->length()I
    move-result v2
    if-lez v2, :cond_pts
    sput-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sDisplayName:Ljava/lang/String;

    :cond_pts
    const-string v1, "playtime_points"
    invoke-virtual {v0, v1}, Lorg/json/JSONObject;->has(Ljava/lang/String;)Z
    move-result v2
    if-eqz v2, :cond_top_pts
    invoke-virtual {v0, v1}, Lorg/json/JSONObject;->optInt(Ljava/lang/String;)I
    move-result v1
    sput v1, Lcom/sfp/privateclient/SFPPrivateClient;->sPoints:I
    goto :cond_ppm

    :cond_top_pts
    invoke-virtual {p0, v1}, Lorg/json/JSONObject;->has(Ljava/lang/String;)Z
    move-result v2
    if-eqz v2, :cond_acct_bal
    invoke-virtual {p0, v1}, Lorg/json/JSONObject;->optInt(Ljava/lang/String;)I
    move-result v1
    sput v1, Lcom/sfp/privateclient/SFPPrivateClient;->sPoints:I
    goto :cond_ppm

    :cond_acct_bal
    const-string v1, "balance"
    invoke-virtual {v0, v1}, Lorg/json/JSONObject;->has(Ljava/lang/String;)Z
    move-result v2
    if-eqz v2, :cond_top_bal
    invoke-virtual {v0, v1}, Lorg/json/JSONObject;->optInt(Ljava/lang/String;)I
    move-result v1
    sput v1, Lcom/sfp/privateclient/SFPPrivateClient;->sPoints:I
    goto :cond_ppm

    :cond_top_bal
    invoke-virtual {p0, v1}, Lorg/json/JSONObject;->has(Ljava/lang/String;)Z
    move-result v2
    if-eqz v2, :cond_ppm
    invoke-virtual {p0, v1}, Lorg/json/JSONObject;->optInt(Ljava/lang/String;)I
    move-result v1
    sput v1, Lcom/sfp/privateclient/SFPPrivateClient;->sPoints:I

    :cond_ppm
    const-string v1, "points_per_minute"
    invoke-virtual {p0, v1}, Lorg/json/JSONObject;->optInt(Ljava/lang/String;)I
    move-result v1
    if-lez v1, :cond_friends
    sput v1, Lcom/sfp/privateclient/SFPPrivateClient;->sPpm:I

    :cond_friends
    const-string v1, "friends"
    invoke-virtual {p0, v1}, Lorg/json/JSONObject;->optJSONArray(Ljava/lang/String;)Lorg/json/JSONArray;
    move-result-object v1
    if-eqz v1, :cond_save
    invoke-virtual {v1}, Lorg/json/JSONArray;->length()I
    move-result v1
    sput v1, Lcom/sfp/privateclient/SFPPrivateClient;->sFriendCount:I

    :cond_save
    const-string v1, "world_weather"
    invoke-virtual {p0, v1}, Lorg/json/JSONObject;->optJSONObject(Ljava/lang/String;)Lorg/json/JSONObject;
    move-result-object v1
    if-eqz v1, :cond_ann_chk
    const-string v2, "enabled"
    const/4 v3, 0x0
    invoke-virtual {v1, v2, v3}, Lorg/json/JSONObject;->optBoolean(Ljava/lang/String;Z)Z
    move-result v2
    if-eqz v2, :cond_ww_off
    const-string v2, "time_of_day"
    const-string v3, "daynight"
    invoke-virtual {v1, v2, v3}, Lorg/json/JSONObject;->optString(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
    move-result-object v2
    const-string v3, "weather"
    const-string v0, "sunny"
    invoke-virtual {v1, v3, v0}, Lorg/json/JSONObject;->optString(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
    move-result-object v1
    new-instance v3, Ljava/lang/StringBuilder;
    invoke-direct {v3}, Ljava/lang/StringBuilder;-><init>()V
    invoke-virtual {v3, v2}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    const-string v0, " \u00b7 "
    invoke-virtual {v3, v0}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v3, v1}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v3}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v1
    sput-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sServerWeatherLabel:Ljava/lang/String;
    goto :cond_ann_chk

    :cond_ww_off
    const-string v1, "local day/night"
    sput-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sServerWeatherLabel:Ljava/lang/String;

    :cond_ann_chk
    const-string v1, "announcement"
    invoke-virtual {p0, v1}, Lorg/json/JSONObject;->optJSONObject(Ljava/lang/String;)Lorg/json/JSONObject;
    move-result-object v1
    if-eqz v1, :cond_persist
    const-string v2, "body"
    invoke-virtual {v1, v2}, Lorg/json/JSONObject;->optString(Ljava/lang/String;)Ljava/lang/String;
    move-result-object v2
    if-eqz v2, :cond_persist
    invoke-virtual {v2}, Ljava/lang/String;->length()I
    move-result v3
    if-lez v3, :cond_persist
    const-string v3, "id"
    invoke-virtual {v1, v3}, Lorg/json/JSONObject;->optInt(Ljava/lang/String;)I
    move-result v3
    if-lez v3, :cond_show_ann
    sget v0, Lcom/sfp/privateclient/SFPPrivateClient;->sLastAnnouncementId:I
    if-eq v3, v0, :cond_persist
    sput v3, Lcom/sfp/privateclient/SFPPrivateClient;->sLastAnnouncementId:I

    :cond_show_ann
    const-string v0, "title"
    const-string v3, "Server Announcement"
    invoke-virtual {v1, v0, v3}, Lorg/json/JSONObject;->optString(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
    move-result-object v1
    invoke-static {v1, v2}, Lcom/sfp/privateclient/SFPPrivateClient;->showAnnouncementDialog(Ljava/lang/String;Ljava/lang/String;)V

    :cond_persist
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getActiveActivity()Landroid/app/Activity;
    move-result-object v1
    if-eqz v1, :cond_done
    invoke-static {v1}, Lcom/sfp/privateclient/SFPPrivateClient;->persistPrefs(Landroid/content/Context;)V

    :cond_done
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->refreshHudPill()V
    return-void
.end method

.method public static showAnnouncementDialog(Ljava/lang/String;Ljava/lang/String;)V
    .locals 2

    if-eqz p1, :cond_done
    invoke-virtual {p1}, Ljava/lang/String;->length()I
    move-result v0
    if-nez v0, :cond_post
    return-void

    :cond_post
    sget-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sHandler:Landroid/os/Handler;
    new-instance v1, Lcom/sfp/privateclient/SFPPrivateClient$9;
    invoke-direct {v1, p0, p1}, Lcom/sfp/privateclient/SFPPrivateClient$9;-><init>(Ljava/lang/String;Ljava/lang/String;)V
    invoke-virtual {v0, v1}, Landroid/os/Handler;->post(Ljava/lang/Runnable;)Z

    :cond_done
    return-void
.end method

.method public static startAction(ILjava/lang/String;Ljava/lang/String;Ljava/lang/String;Landroid/widget/TextView;)V
    .locals 7

    new-instance v0, Lcom/sfp/privateclient/SFPPrivateClient$4;
    move v1, p0
    move-object v2, p1
    move-object v3, p2
    move-object v4, p3
    move-object v5, p4
    invoke-direct/range {v0 .. v5}, Lcom/sfp/privateclient/SFPPrivateClient$4;-><init>(ILjava/lang/String;Ljava/lang/String;Ljava/lang/String;Landroid/widget/TextView;)V
    new-instance v1, Ljava/lang/Thread;
    invoke-direct {v1, v0}, Ljava/lang/Thread;-><init>(Ljava/lang/Runnable;)V
    invoke-virtual {v1}, Ljava/lang/Thread;->start()V
    return-void
.end method

.method public static makeErrorJson(Ljava/lang/String;)Lorg/json/JSONObject;
    .locals 3

    new-instance v0, Lorg/json/JSONObject;
    invoke-direct {v0}, Lorg/json/JSONObject;-><init>()V

    :try_start_0
    const-string v1, "ok"
    const/4 v2, 0x0
    invoke-virtual {v0, v1, v2}, Lorg/json/JSONObject;->put(Ljava/lang/String;Z)Lorg/json/JSONObject;
    const-string v1, "error"
    invoke-virtual {v0, v1, p0}, Lorg/json/JSONObject;->put(Ljava/lang/String;Ljava/lang/Object;)Lorg/json/JSONObject;
    :try_end_0
    .catch Ljava/lang/Throwable; {:try_start_0 .. :try_end_0} :catch_0

    :catch_0
    return-object v0
.end method

.method public static httpJson(Ljava/lang/String;Ljava/lang/String;Lorg/json/JSONObject;)Lorg/json/JSONObject;
    .locals 10

    const-string v0, ""
    const/4 v7, 0x0
    const/4 v8, 0x0
    const/4 v9, 0x0

    :try_start_0
    sget-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sServerUrl:Ljava/lang/String;
    invoke-static {v1}, Lcom/sfp/privateclient/SFPPrivateClient;->normalizeServerUrl(Ljava/lang/String;)Ljava/lang/String;
    move-result-object v1
    new-instance v2, Ljava/lang/StringBuilder;
    invoke-direct {v2}, Ljava/lang/StringBuilder;-><init>()V
    invoke-virtual {v2, v1}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v2, p0}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v2}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v0

    new-instance v2, Ljava/net/URL;
    invoke-direct {v2, v0}, Ljava/net/URL;-><init>(Ljava/lang/String;)V
    invoke-virtual {v2}, Ljava/net/URL;->openConnection()Ljava/net/URLConnection;
    move-result-object v1
    check-cast v1, Ljava/net/HttpURLConnection;
    move-object v7, v1

    const/16 v2, 0x2710
    invoke-virtual {v1, v2}, Ljava/net/HttpURLConnection;->setConnectTimeout(I)V
    invoke-virtual {v1, v2}, Ljava/net/HttpURLConnection;->setReadTimeout(I)V
    invoke-virtual {v1, p1}, Ljava/net/HttpURLConnection;->setRequestMethod(Ljava/lang/String;)V
    const-string v2, "Accept"
    const-string v3, "application/json"
    invoke-virtual {v1, v2, v3}, Ljava/net/HttpURLConnection;->setRequestProperty(Ljava/lang/String;Ljava/lang/String;)V

    sget-object v2, Lcom/sfp/privateclient/SFPPrivateClient;->sAuthToken:Ljava/lang/String;
    if-eqz v2, :cond_no_tok
    invoke-virtual {v2}, Ljava/lang/String;->length()I
    move-result v4
    if-lez v4, :cond_no_tok
    new-instance v4, Ljava/lang/StringBuilder;
    const-string v5, "Bearer "
    invoke-direct {v4, v5}, Ljava/lang/StringBuilder;-><init>(Ljava/lang/String;)V
    invoke-virtual {v4, v2}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v4}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v2
    const-string v4, "Authorization"
    invoke-virtual {v1, v4, v2}, Ljava/net/HttpURLConnection;->setRequestProperty(Ljava/lang/String;Ljava/lang/String;)V

    :cond_no_tok
    if-eqz p2, :cond_read
    const/4 v2, 0x1
    invoke-virtual {v1, v2}, Ljava/net/HttpURLConnection;->setDoOutput(Z)V
    const-string v2, "Content-Type"
    invoke-virtual {v1, v2, v3}, Ljava/net/HttpURLConnection;->setRequestProperty(Ljava/lang/String;Ljava/lang/String;)V
    invoke-virtual {p2}, Lorg/json/JSONObject;->toString()Ljava/lang/String;
    move-result-object v2
    const-string v3, "UTF-8"
    invoke-virtual {v2, v3}, Ljava/lang/String;->getBytes(Ljava/lang/String;)[B
    move-result-object v2
    invoke-virtual {v1}, Ljava/net/HttpURLConnection;->getOutputStream()Ljava/io/OutputStream;
    move-result-object v8
    invoke-virtual {v8, v2}, Ljava/io/OutputStream;->write([B)V
    invoke-virtual {v8}, Ljava/io/OutputStream;->close()V
    const/4 v8, 0x0

    :cond_read
    invoke-virtual {v1}, Ljava/net/HttpURLConnection;->getResponseCode()I
    move-result v6
    const/16 v3, 0x190
    if-lt v6, v3, :cond_ok_stream
    invoke-virtual {v1}, Ljava/net/HttpURLConnection;->getErrorStream()Ljava/io/InputStream;
    move-result-object v2
    goto :goto_got_stream

    :cond_ok_stream
    invoke-virtual {v1}, Ljava/net/HttpURLConnection;->getInputStream()Ljava/io/InputStream;
    move-result-object v2

    :goto_got_stream
    if-nez v2, :cond_buf
    invoke-virtual {v1}, Ljava/net/HttpURLConnection;->disconnect()V
    const/4 v7, 0x0
    new-instance v2, Ljava/lang/StringBuilder;
    const-string v3, "HTTP "
    invoke-direct {v2, v3}, Ljava/lang/StringBuilder;-><init>(Ljava/lang/String;)V
    invoke-virtual {v2, v6}, Ljava/lang/StringBuilder;->append(I)Ljava/lang/StringBuilder;
    const-string v3, " (empty body) ["
    invoke-virtual {v2, v3}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v2, v0}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    const-string v3, "]"
    invoke-virtual {v2, v3}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v2}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v2
    invoke-static {v2}, Lcom/sfp/privateclient/SFPPrivateClient;->makeErrorJson(Ljava/lang/String;)Lorg/json/JSONObject;
    move-result-object v2
    return-object v2

    :cond_buf
    new-instance v4, Ljava/io/InputStreamReader;
    const-string v5, "UTF-8"
    invoke-direct {v4, v2, v5}, Ljava/io/InputStreamReader;-><init>(Ljava/io/InputStream;Ljava/lang/String;)V
    new-instance v3, Ljava/io/BufferedReader;
    invoke-direct {v3, v4}, Ljava/io/BufferedReader;-><init>(Ljava/io/Reader;)V
    move-object v9, v3
    new-instance v4, Ljava/lang/StringBuilder;
    invoke-direct {v4}, Ljava/lang/StringBuilder;-><init>()V

    :goto_line
    invoke-virtual {v9}, Ljava/io/BufferedReader;->readLine()Ljava/lang/String;
    move-result-object v5
    if-eqz v5, :cond_eof
    invoke-virtual {v4, v5}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    goto :goto_line

    :cond_eof
    invoke-virtual {v9}, Ljava/io/BufferedReader;->close()V
    const/4 v9, 0x0
    invoke-virtual {v1}, Ljava/net/HttpURLConnection;->disconnect()V
    const/4 v7, 0x0
    invoke-virtual {v4}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v1
    :try_end_0
    .catch Ljava/lang/Throwable; {:try_start_0 .. :try_end_0} :catch_err

    :try_start_1
    new-instance v2, Lorg/json/JSONObject;
    invoke-direct {v2, v1}, Lorg/json/JSONObject;-><init>(Ljava/lang/String;)V
    const/16 v3, 0x190
    if-lt v6, v3, :cond_ret_parsed
    const-string v3, "ok"
    invoke-virtual {v2, v3}, Lorg/json/JSONObject;->has(Ljava/lang/String;)Z
    move-result v4
    if-nez v4, :cond_ret_parsed
    const/4 v4, 0x0
    invoke-virtual {v2, v3, v4}, Lorg/json/JSONObject;->put(Ljava/lang/String;Z)Lorg/json/JSONObject;

    :cond_ret_parsed
    return-object v2
    :try_end_1
    .catch Ljava/lang/Throwable; {:try_start_1 .. :try_end_1} :catch_bad_json

    :catch_bad_json
    new-instance v2, Ljava/lang/StringBuilder;
    const-string v3, "HTTP "
    invoke-direct {v2, v3}, Ljava/lang/StringBuilder;-><init>(Ljava/lang/String;)V
    invoke-virtual {v2, v6}, Ljava/lang/StringBuilder;->append(I)Ljava/lang/StringBuilder;
    const-string v3, " non-JSON ["
    invoke-virtual {v2, v3}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v2, v0}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    const-string v3, "]"
    invoke-virtual {v2, v3}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v2}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v2
    invoke-static {v2}, Lcom/sfp/privateclient/SFPPrivateClient;->makeErrorJson(Ljava/lang/String;)Lorg/json/JSONObject;
    move-result-object v2
    return-object v2

    :catch_err
    move-exception v1

    if-eqz v9, :cond_close_out
    :try_start_c9
    invoke-virtual {v9}, Ljava/io/BufferedReader;->close()V
    :try_end_c9
    .catch Ljava/lang/Throwable; {:try_start_c9 .. :try_end_c9} :catch_c9

    :catch_c9
    :cond_close_out
    if-eqz v8, :cond_disc_conn
    :try_start_c8
    invoke-virtual {v8}, Ljava/io/OutputStream;->close()V
    :try_end_c8
    .catch Ljava/lang/Throwable; {:try_start_c8 .. :try_end_c8} :catch_c8

    :catch_c8
    :cond_disc_conn
    if-eqz v7, :cond_fmt_err
    :try_start_c7
    invoke-virtual {v7}, Ljava/net/HttpURLConnection;->disconnect()V
    :try_end_c7
    .catch Ljava/lang/Throwable; {:try_start_c7 .. :try_end_c7} :catch_c7

    :catch_c7
    :cond_fmt_err
    invoke-virtual {v1}, Ljava/lang/Object;->getClass()Ljava/lang/Class;
    move-result-object v2
    invoke-virtual {v2}, Ljava/lang/Class;->getSimpleName()Ljava/lang/String;
    move-result-object v2
    invoke-virtual {v1}, Ljava/lang/Throwable;->getMessage()Ljava/lang/String;
    move-result-object v3

    new-instance v4, Ljava/lang/StringBuilder;
    invoke-direct {v4}, Ljava/lang/StringBuilder;-><init>()V
    invoke-virtual {v4, v2}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    if-eqz v3, :cond_no_msg
    const-string v2, ": "
    invoke-virtual {v4, v2}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v4, v3}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;

    :cond_no_msg
    const-string v2, " ["
    invoke-virtual {v4, v2}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v4, v0}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    const-string v2, "]"
    invoke-virtual {v4, v2}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v4}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v2

    const-string v3, "SFPPrivate"
    invoke-static {v3, v2, v1}, Landroid/util/Log;->e(Ljava/lang/String;Ljava/lang/String;Ljava/lang/Throwable;)I

    invoke-static {v2}, Lcom/sfp/privateclient/SFPPrivateClient;->makeErrorJson(Ljava/lang/String;)Lorg/json/JSONObject;
    move-result-object v2
    return-object v2
.end method

.method public static dp(Landroid/content/Context;I)I
    .locals 1

    invoke-virtual {p0}, Landroid/content/Context;->getResources()Landroid/content/res/Resources;
    move-result-object v0
    invoke-virtual {v0}, Landroid/content/res/Resources;->getDisplayMetrics()Landroid/util/DisplayMetrics;
    move-result-object v0
    iget v0, v0, Landroid/util/DisplayMetrics;->density:F
    int-to-float p1, p1
    mul-float/2addr v0, p1
    const/high16 p1, 0x3f000000    # 0.5f
    add-float/2addr v0, p1
    float-to-int v0, v0
    return v0
.end method

.method public static makeRoundedBg(IIFI)Landroid/graphics/drawable/GradientDrawable;
    .locals 1

    new-instance v0, Landroid/graphics/drawable/GradientDrawable;
    invoke-direct {v0}, Landroid/graphics/drawable/GradientDrawable;-><init>()V
    invoke-virtual {v0, p0}, Landroid/graphics/drawable/GradientDrawable;->setColor(I)V
    invoke-virtual {v0, p2}, Landroid/graphics/drawable/GradientDrawable;->setCornerRadius(F)V
    if-lez p3, :cond_done
    invoke-virtual {v0, p3, p1}, Landroid/graphics/drawable/GradientDrawable;->setStroke(II)V

    :cond_done
    return-object v0
.end method

.method public static makeSectionLabel(Landroid/content/Context;Ljava/lang/String;)Landroid/widget/TextView;
    .locals 4

    new-instance v0, Landroid/widget/TextView;
    invoke-direct {v0, p0}, Landroid/widget/TextView;-><init>(Landroid/content/Context;)V
    invoke-virtual {v0, p1}, Landroid/widget/TextView;->setText(Ljava/lang/CharSequence;)V
    const v1, 0xff38bdf8
    invoke-virtual {v0, v1}, Landroid/widget/TextView;->setTextColor(I)V
    const/high16 v1, 0x41280000    # 10.5f
    invoke-virtual {v0, v1}, Landroid/widget/TextView;->setTextSize(F)V
    sget-object v1, Landroid/graphics/Typeface;->DEFAULT_BOLD:Landroid/graphics/Typeface;
    invoke-virtual {v0, v1}, Landroid/widget/TextView;->setTypeface(Landroid/graphics/Typeface;)V
    const/16 v1, 0xa
    invoke-static {p0, v1}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v1
    const/4 v2, 0x4
    invoke-static {p0, v2}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v2
    const/4 v3, 0x0
    invoke-virtual {v0, v3, v1, v3, v2}, Landroid/widget/TextView;->setPadding(IIII)V
    return-object v0
.end method

.method public static makeStyledInput(Landroid/content/Context;Ljava/lang/String;Ljava/lang/String;Z)Landroid/widget/EditText;
    .locals 5

    new-instance v0, Landroid/widget/EditText;
    invoke-direct {v0, p0}, Landroid/widget/EditText;-><init>(Landroid/content/Context;)V

    if-eqz p1, :cond_hint
    invoke-virtual {v0, p1}, Landroid/widget/EditText;->setText(Ljava/lang/CharSequence;)V

    :cond_hint
    invoke-virtual {v0, p2}, Landroid/widget/EditText;->setHint(Ljava/lang/CharSequence;)V
    const v1, 0xfff8fafc
    invoke-virtual {v0, v1}, Landroid/widget/EditText;->setTextColor(I)V
    const v1, 0xff64748b
    invoke-virtual {v0, v1}, Landroid/widget/EditText;->setHintTextColor(I)V
    const/high16 v1, 0x41500000    # 13.0f
    invoke-virtual {v0, v1}, Landroid/widget/EditText;->setTextSize(F)V
    const/4 v1, 0x1
    invoke-virtual {v0, v1}, Landroid/widget/EditText;->setSingleLine(Z)V

    if-eqz p3, :cond_text_uri
    const/16 v1, 0x81
    invoke-virtual {v0, v1}, Landroid/widget/EditText;->setInputType(I)V
    goto :cond_bg

    :cond_text_uri
    const v1, 0x80011
    invoke-virtual {v0, v1}, Landroid/widget/EditText;->setInputType(I)V

    :cond_bg
    const/16 v1, 0xa
    invoke-static {p0, v1}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v1
    int-to-float v1, v1
    const/4 v2, 0x1
    invoke-static {p0, v2}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v3
    if-ge v3, v2, :cond_stroke
    move v3, v2

    :cond_stroke
    const v2, 0xff1e293b
    const v4, 0xff334155
    invoke-static {v2, v4, v1, v3}, Lcom/sfp/privateclient/SFPPrivateClient;->makeRoundedBg(IIFI)Landroid/graphics/drawable/GradientDrawable;
    move-result-object v1
    invoke-virtual {v0, v1}, Landroid/widget/EditText;->setBackgroundDrawable(Landroid/graphics/drawable/Drawable;)V

    const/16 v1, 0xb
    invoke-static {p0, v1}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v1
    const/16 v2, 0x8
    invoke-static {p0, v2}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v2
    invoke-virtual {v0, v1, v2, v1, v2}, Landroid/widget/EditText;->setPadding(IIII)V
    return-object v0
.end method

.method public static makePillButton(Landroid/content/Context;Ljava/lang/String;I)Landroid/widget/Button;
    .locals 3

    new-instance v0, Landroid/widget/Button;
    invoke-direct {v0, p0}, Landroid/widget/Button;-><init>(Landroid/content/Context;)V
    invoke-virtual {v0, p1}, Landroid/widget/Button;->setText(Ljava/lang/CharSequence;)V
    const/4 v1, -0x1
    invoke-virtual {v0, v1}, Landroid/widget/Button;->setTextColor(I)V
    const/high16 v1, 0x41480000    # 12.5f
    invoke-virtual {v0, v1}, Landroid/widget/Button;->setTextSize(F)V
    sget-object v1, Landroid/graphics/Typeface;->DEFAULT_BOLD:Landroid/graphics/Typeface;
    invoke-virtual {v0, v1}, Landroid/widget/Button;->setTypeface(Landroid/graphics/Typeface;)V
    const/4 v1, 0x0
    invoke-virtual {v0, v1}, Landroid/widget/Button;->setAllCaps(Z)V
    invoke-virtual {v0, v1}, Landroid/widget/Button;->setMinHeight(I)V
    invoke-virtual {v0, v1}, Landroid/widget/Button;->setMinimumHeight(I)V

    const/16 v2, 0xa
    invoke-static {p0, v2}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v2
    int-to-float v2, v2
    invoke-static {p2, v1, v2, v1}, Lcom/sfp/privateclient/SFPPrivateClient;->makeRoundedBg(IIFI)Landroid/graphics/drawable/GradientDrawable;
    move-result-object v1
    invoke-virtual {v0, v1}, Landroid/widget/Button;->setBackgroundDrawable(Landroid/graphics/drawable/Drawable;)V

    const/16 v1, 0xc
    invoke-static {p0, v1}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v1
    const/16 v2, 0x8
    invoke-static {p0, v2}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v2
    invoke-virtual {v0, v1, v2, v1, v2}, Landroid/widget/Button;->setPadding(IIII)V
    return-object v0
.end method

.method public static makeWeightLp(II)Landroid/widget/LinearLayout$LayoutParams;
    .locals 3

    new-instance v0, Landroid/widget/LinearLayout$LayoutParams;
    const/4 v1, 0x0
    const/4 v2, -0x2
    int-to-float p0, p0
    invoke-direct {v0, v1, v2, p0}, Landroid/widget/LinearLayout$LayoutParams;-><init>(IIF)V
    if-lez p1, :cond_done
    const/4 v1, 0x0
    invoke-virtual {v0, p1, v1, v1, v1}, Landroid/widget/LinearLayout$LayoutParams;->setMargins(IIII)V

    :cond_done
    return-object v0
.end method

.method public static resetHudPosition()V
    .locals 4

    const/high16 v0, -0x40800000    # -1.0f
    sput v0, Lcom/sfp/privateclient/SFPPrivateClient;->sHudX:F
    sput v0, Lcom/sfp/privateclient/SFPPrivateClient;->sHudY:F

    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->getActiveActivity()Landroid/app/Activity;
    move-result-object v0
    if-eqz v0, :cond_ret

    invoke-static {v0}, Lcom/sfp/privateclient/SFPPrivateClient;->persistPrefs(Landroid/content/Context;)V
    sget-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sHudPill:Landroid/widget/TextView;
    if-eqz v1, :cond_ret

    invoke-virtual {v0}, Landroid/app/Activity;->getResources()Landroid/content/res/Resources;
    move-result-object v2
    invoke-virtual {v2}, Landroid/content/res/Resources;->getDisplayMetrics()Landroid/util/DisplayMetrics;
    move-result-object v2
    iget v2, v2, Landroid/util/DisplayMetrics;->widthPixels:I
    div-int/lit8 v2, v2, 0x2
    const/16 v3, 0x34
    invoke-static {v0, v3}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v3
    sub-int/2addr v2, v3
    if-gez v2, :cond_x_ok
    const/4 v2, 0x4
    invoke-static {v0, v2}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v2

    :cond_x_ok
    int-to-float v2, v2
    invoke-virtual {v1, v2}, Landroid/widget/TextView;->setX(F)V
    const/16 v2, 0x8
    invoke-static {v0, v2}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v0
    int-to-float v0, v0
    invoke-virtual {v1, v0}, Landroid/widget/TextView;->setY(F)V

    :cond_ret
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->refreshHudPill()V
    return-void
.end method

.method public static showControlPanel(Landroid/app/Activity;)V
    .locals 14

    if-nez p0, :cond_ok
    return-void

    :cond_ok
    invoke-static {}, Landroid/os/Looper;->myLooper()Landroid/os/Looper;
    move-result-object v0
    invoke-static {}, Landroid/os/Looper;->getMainLooper()Landroid/os/Looper;
    move-result-object v1
    if-eq v0, v1, :cond_ui

    new-instance v0, Lcom/sfp/privateclient/SFPPrivateClient$8;
    invoke-direct {v0, p0}, Lcom/sfp/privateclient/SFPPrivateClient$8;-><init>(Landroid/app/Activity;)V
    sget-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sHandler:Landroid/os/Handler;
    invoke-virtual {v1, v0}, Landroid/os/Handler;->post(Ljava/lang/Runnable;)Z
    return-void

    :cond_ui
    invoke-static {p0}, Lcom/sfp/privateclient/SFPPrivateClient;->ensurePrefsLoaded(Landroid/content/Context;)V
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->dismissControlPanel()V

    const/16 v0, 0x8
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v10
    const/4 v0, 0x6
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v11

    # Outer dark slate card (v1)
    new-instance v1, Landroid/widget/LinearLayout;
    invoke-direct {v1, p0}, Landroid/widget/LinearLayout;-><init>(Landroid/content/Context;)V
    const/4 v0, 0x1
    invoke-virtual {v1, v0}, Landroid/widget/LinearLayout;->setOrientation(I)V
    const/16 v2, 0x10
    invoke-static {p0, v2}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v2
    invoke-virtual {v1, v2, v2, v2, v2}, Landroid/widget/LinearLayout;->setPadding(IIII)V

    const/4 v3, 0x2
    invoke-static {p0, v3}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v3
    const v4, 0xff0f172a
    const v5, 0xff38bdf8
    int-to-float v2, v2
    invoke-static {v4, v5, v2, v3}, Lcom/sfp/privateclient/SFPPrivateClient;->makeRoundedBg(IIFI)Landroid/graphics/drawable/GradientDrawable;
    move-result-object v2
    invoke-virtual {v1, v2}, Landroid/widget/LinearLayout;->setBackgroundDrawable(Landroid/graphics/drawable/Drawable;)V

    # Header Row (v2)
    new-instance v2, Landroid/widget/LinearLayout;
    invoke-direct {v2, p0}, Landroid/widget/LinearLayout;-><init>(Landroid/content/Context;)V
    const/4 v3, 0x0
    invoke-virtual {v2, v3}, Landroid/widget/LinearLayout;->setOrientation(I)V
    const/16 v4, 0x10
    invoke-virtual {v2, v4}, Landroid/widget/LinearLayout;->setGravity(I)V

    new-instance v4, Landroid/widget/LinearLayout;
    invoke-direct {v4, p0}, Landroid/widget/LinearLayout;-><init>(Landroid/content/Context;)V
    invoke-virtual {v4, v0}, Landroid/widget/LinearLayout;->setOrientation(I)V

    new-instance v5, Landroid/widget/TextView;
    invoke-direct {v5, p0}, Landroid/widget/TextView;-><init>(Landroid/content/Context;)V
    const-string v6, "Sims FreePlay Private Edition"
    invoke-virtual {v5, v6}, Landroid/widget/TextView;->setText(Ljava/lang/CharSequence;)V
    const v6, 0xfff8fafc
    invoke-virtual {v5, v6}, Landroid/widget/TextView;->setTextColor(I)V
    const/high16 v6, 0x41800000    # 16.0f
    invoke-virtual {v5, v6}, Landroid/widget/TextView;->setTextSize(F)V
    sget-object v6, Landroid/graphics/Typeface;->DEFAULT_BOLD:Landroid/graphics/Typeface;
    invoke-virtual {v5, v6}, Landroid/widget/TextView;->setTypeface(Landroid/graphics/Typeface;)V
    invoke-virtual {v4, v5}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;)V

    new-instance v5, Landroid/widget/TextView;
    invoke-direct {v5, p0}, Landroid/widget/TextView;-><init>(Landroid/content/Context;)V
    const-string v6, "v119.0 \u00b7 Cloud Save \u00b7 Playtime \u00b7 Server Weather"
    invoke-virtual {v5, v6}, Landroid/widget/TextView;->setText(Ljava/lang/CharSequence;)V
    const v6, 0xff94a3b8
    invoke-virtual {v5, v6}, Landroid/widget/TextView;->setTextColor(I)V
    const/high16 v6, 0x41300000    # 11.0f
    invoke-virtual {v5, v6}, Landroid/widget/TextView;->setTextSize(F)V
    invoke-virtual {v4, v5}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;)V

    invoke-static {v0, v3}, Lcom/sfp/privateclient/SFPPrivateClient;->makeWeightLp(II)Landroid/widget/LinearLayout$LayoutParams;
    move-result-object v5
    invoke-virtual {v2, v4, v5}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V

    const-string v4, "\u2715"
    const v5, 0xff334155
    invoke-static {p0, v4, v5}, Lcom/sfp/privateclient/SFPPrivateClient;->makePillButton(Landroid/content/Context;Ljava/lang/String;I)Landroid/widget/Button;
    move-result-object v4
    const/16 v5, 0x22
    invoke-static {p0, v5}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v5
    new-instance v6, Landroid/widget/LinearLayout$LayoutParams;
    invoke-direct {v6, v5, v5}, Landroid/widget/LinearLayout$LayoutParams;-><init>(II)V
    invoke-virtual {v2, v4, v6}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V
    invoke-virtual {v1, v2}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;)V

    # Status Banner (v9)
    new-instance v9, Landroid/widget/TextView;
    invoke-direct {v9, p0}, Landroid/widget/TextView;-><init>(Landroid/content/Context;)V
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->buildSummaryText()Ljava/lang/String;
    move-result-object v2
    invoke-virtual {v9, v2}, Landroid/widget/TextView;->setText(Ljava/lang/CharSequence;)V
    const v2, 0xffe2e8f0
    invoke-virtual {v9, v2}, Landroid/widget/TextView;->setTextColor(I)V
    const/high16 v2, 0x41400000    # 12.0f
    invoke-virtual {v9, v2}, Landroid/widget/TextView;->setTextSize(F)V
    const v2, 0xff1e293b
    const v5, 0xff334155
    const/16 v6, 0xa
    invoke-static {p0, v6}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v6
    int-to-float v6, v6
    invoke-static {p0, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v7
    invoke-static {v2, v5, v6, v7}, Lcom/sfp/privateclient/SFPPrivateClient;->makeRoundedBg(IIFI)Landroid/graphics/drawable/GradientDrawable;
    move-result-object v2
    invoke-virtual {v9, v2}, Landroid/widget/TextView;->setBackgroundDrawable(Landroid/graphics/drawable/Drawable;)V
    const/16 v2, 0xa
    invoke-static {p0, v2}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v2
    invoke-virtual {v9, v2, v10, v2, v10}, Landroid/widget/TextView;->setPadding(IIII)V
    new-instance v2, Landroid/widget/LinearLayout$LayoutParams;
    const/4 v5, -0x1
    const/4 v6, -0x2
    invoke-direct {v2, v5, v6}, Landroid/widget/LinearLayout$LayoutParams;-><init>(II)V
    invoke-virtual {v2, v3, v10, v3, v11}, Landroid/widget/LinearLayout$LayoutParams;->setMargins(IIII)V
    invoke-virtual {v1, v9, v2}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V

    # Hook Close button (v4) to Action 9 now that v9 exists
    new-instance v5, Lcom/sfp/privateclient/SFPPrivateClient$6;
    const/16 v6, 0x9
    const/4 v7, 0x0
    invoke-direct {v5, v6, v7, v9}, Lcom/sfp/privateclient/SFPPrivateClient$6;-><init>(ILjava/lang/String;Landroid/widget/TextView;)V
    invoke-virtual {v4, v5}, Landroid/widget/Button;->setOnClickListener(Landroid/view/View$OnClickListener;)V

    # ScrollView (v12) + Body LinearLayout (v2)
    new-instance v12, Landroid/widget/ScrollView;
    invoke-direct {v12, p0}, Landroid/widget/ScrollView;-><init>(Landroid/content/Context;)V
    invoke-virtual {v12, v0}, Landroid/widget/ScrollView;->setFillViewport(Z)V
    new-instance v2, Landroid/widget/LinearLayout;
    invoke-direct {v2, p0}, Landroid/widget/LinearLayout;-><init>(Landroid/content/Context;)V
    invoke-virtual {v2, v0}, Landroid/widget/LinearLayout;->setOrientation(I)V

    # Section: SERVER CONNECTION
    const-string v4, "SERVER CONNECTION"
    invoke-static {p0, v4}, Lcom/sfp/privateclient/SFPPrivateClient;->makeSectionLabel(Landroid/content/Context;Ljava/lang/String;)Landroid/widget/TextView;
    move-result-object v4
    invoke-virtual {v2, v4}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;)V

    new-instance v4, Landroid/widget/LinearLayout;
    invoke-direct {v4, p0}, Landroid/widget/LinearLayout;-><init>(Landroid/content/Context;)V
    invoke-virtual {v4, v3}, Landroid/widget/LinearLayout;->setOrientation(I)V
    sget-object v5, Lcom/sfp/privateclient/SFPPrivateClient;->sServerUrl:Ljava/lang/String;
    const-string v6, "http://cdn.skum.eamobile.com"
    invoke-static {p0, v5, v6, v3}, Lcom/sfp/privateclient/SFPPrivateClient;->makeStyledInput(Landroid/content/Context;Ljava/lang/String;Ljava/lang/String;Z)Landroid/widget/EditText;
    move-result-object v5
    sput-object v5, Lcom/sfp/privateclient/SFPPrivateClient;->sActiveServerInput:Landroid/widget/EditText;
    invoke-static {v0, v3}, Lcom/sfp/privateclient/SFPPrivateClient;->makeWeightLp(II)Landroid/widget/LinearLayout$LayoutParams;
    move-result-object v6
    invoke-virtual {v4, v5, v6}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V

    const-string v6, "Save & Test"
    const v7, 0xff0284c7
    invoke-static {p0, v6, v7}, Lcom/sfp/privateclient/SFPPrivateClient;->makePillButton(Landroid/content/Context;Ljava/lang/String;I)Landroid/widget/Button;
    move-result-object v6
    new-instance v7, Lcom/sfp/privateclient/SFPPrivateClient$6;
    const/4 v8, 0x0
    invoke-direct {v7, v3, v5, v8, v9}, Lcom/sfp/privateclient/SFPPrivateClient$6;-><init>(ILandroid/widget/EditText;Landroid/widget/EditText;Landroid/widget/TextView;)V
    invoke-virtual {v6, v7}, Landroid/widget/Button;->setOnClickListener(Landroid/view/View$OnClickListener;)V
    new-instance v5, Landroid/widget/LinearLayout$LayoutParams;
    const/4 v7, -0x2
    invoke-direct {v5, v7, v7}, Landroid/widget/LinearLayout$LayoutParams;-><init>(II)V
    invoke-virtual {v5, v10, v3, v3, v3}, Landroid/widget/LinearLayout$LayoutParams;->setMargins(IIII)V
    invoke-virtual {v4, v6, v5}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V
    invoke-virtual {v2, v4}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;)V

    # Section: PRIVATE ACCOUNT
    const-string v4, "PRIVATE ACCOUNT (CLOUD SAVE & PARTY BOAT)"
    invoke-static {p0, v4}, Lcom/sfp/privateclient/SFPPrivateClient;->makeSectionLabel(Landroid/content/Context;Ljava/lang/String;)Landroid/widget/TextView;
    move-result-object v4
    invoke-virtual {v2, v4}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;)V

    new-instance v4, Landroid/widget/LinearLayout;
    invoke-direct {v4, p0}, Landroid/widget/LinearLayout;-><init>(Landroid/content/Context;)V
    invoke-virtual {v4, v3}, Landroid/widget/LinearLayout;->setOrientation(I)V
    sget-object v5, Lcom/sfp/privateclient/SFPPrivateClient;->sUsername:Ljava/lang/String;
    const-string v6, "Username"
    invoke-static {p0, v5, v6, v3}, Lcom/sfp/privateclient/SFPPrivateClient;->makeStyledInput(Landroid/content/Context;Ljava/lang/String;Ljava/lang/String;Z)Landroid/widget/EditText;
    move-result-object v5
    invoke-static {v0, v3}, Lcom/sfp/privateclient/SFPPrivateClient;->makeWeightLp(II)Landroid/widget/LinearLayout$LayoutParams;
    move-result-object v6
    invoke-virtual {v4, v5, v6}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V

    const-string v6, "Password"
    invoke-static {p0, v8, v6, v0}, Lcom/sfp/privateclient/SFPPrivateClient;->makeStyledInput(Landroid/content/Context;Ljava/lang/String;Ljava/lang/String;Z)Landroid/widget/EditText;
    move-result-object v6
    invoke-static {v0, v10}, Lcom/sfp/privateclient/SFPPrivateClient;->makeWeightLp(II)Landroid/widget/LinearLayout$LayoutParams;
    move-result-object v7
    invoke-virtual {v4, v6, v7}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V
    invoke-virtual {v2, v4}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;)V

    # Account buttons row
    new-instance v4, Landroid/widget/LinearLayout;
    invoke-direct {v4, p0}, Landroid/widget/LinearLayout;-><init>(Landroid/content/Context;)V
    invoke-virtual {v4, v3}, Landroid/widget/LinearLayout;->setOrientation(I)V

    const-string v7, "Sign In"
    const v8, 0xff0284c7
    invoke-static {p0, v7, v8}, Lcom/sfp/privateclient/SFPPrivateClient;->makePillButton(Landroid/content/Context;Ljava/lang/String;I)Landroid/widget/Button;
    move-result-object v7
    new-instance v8, Lcom/sfp/privateclient/SFPPrivateClient$6;
    invoke-direct {v8, v0, v5, v6, v9}, Lcom/sfp/privateclient/SFPPrivateClient$6;-><init>(ILandroid/widget/EditText;Landroid/widget/EditText;Landroid/widget/TextView;)V
    invoke-virtual {v7, v8}, Landroid/widget/Button;->setOnClickListener(Landroid/view/View$OnClickListener;)V
    invoke-static {v0, v3}, Lcom/sfp/privateclient/SFPPrivateClient;->makeWeightLp(II)Landroid/widget/LinearLayout$LayoutParams;
    move-result-object v8
    invoke-virtual {v4, v7, v8}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V

    const-string v7, "Register"
    const v8, 0xff15803d
    invoke-static {p0, v7, v8}, Lcom/sfp/privateclient/SFPPrivateClient;->makePillButton(Landroid/content/Context;Ljava/lang/String;I)Landroid/widget/Button;
    move-result-object v7
    new-instance v8, Lcom/sfp/privateclient/SFPPrivateClient$6;
    const/4 v13, 0x2
    invoke-direct {v8, v13, v5, v6, v9}, Lcom/sfp/privateclient/SFPPrivateClient$6;-><init>(ILandroid/widget/EditText;Landroid/widget/EditText;Landroid/widget/TextView;)V
    invoke-virtual {v7, v8}, Landroid/widget/Button;->setOnClickListener(Landroid/view/View$OnClickListener;)V
    invoke-static {v0, v10}, Lcom/sfp/privateclient/SFPPrivateClient;->makeWeightLp(II)Landroid/widget/LinearLayout$LayoutParams;
    move-result-object v5
    invoke-virtual {v4, v7, v5}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V

    const-string v5, "Sign Out"
    const v6, 0xff991b1b
    invoke-static {p0, v5, v6}, Lcom/sfp/privateclient/SFPPrivateClient;->makePillButton(Landroid/content/Context;Ljava/lang/String;I)Landroid/widget/Button;
    move-result-object v5
    new-instance v6, Lcom/sfp/privateclient/SFPPrivateClient$6;
    const/16 v7, 0x8
    const/4 v8, 0x0
    invoke-direct {v6, v7, v8, v9}, Lcom/sfp/privateclient/SFPPrivateClient$6;-><init>(ILjava/lang/String;Landroid/widget/TextView;)V
    invoke-virtual {v5, v6}, Landroid/widget/Button;->setOnClickListener(Landroid/view/View$OnClickListener;)V
    new-instance v6, Landroid/widget/LinearLayout$LayoutParams;
    const/4 v7, -0x2
    invoke-direct {v6, v7, v7}, Landroid/widget/LinearLayout$LayoutParams;-><init>(II)V
    invoke-virtual {v6, v10, v3, v3, v3}, Landroid/widget/LinearLayout$LayoutParams;->setMargins(IIII)V
    invoke-virtual {v4, v5, v6}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V

    new-instance v5, Landroid/widget/LinearLayout$LayoutParams;
    const/4 v6, -0x1
    invoke-direct {v5, v6, v7}, Landroid/widget/LinearLayout$LayoutParams;-><init>(II)V
    invoke-virtual {v5, v3, v11, v3, v3}, Landroid/widget/LinearLayout$LayoutParams;->setMargins(IIII)V
    invoke-virtual {v2, v4, v5}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V

    # Section: PLAYTIME REWARDS (2x2 Grid)
    const-string v4, "PLAYTIME REWARDS (IN-GAME GIFT)"
    invoke-static {p0, v4}, Lcom/sfp/privateclient/SFPPrivateClient;->makeSectionLabel(Landroid/content/Context;Ljava/lang/String;)Landroid/widget/TextView;
    move-result-object v4
    invoke-virtual {v2, v4}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;)V

    # Row 1: +250K Simoleons | +100 LP
    new-instance v4, Landroid/widget/LinearLayout;
    invoke-direct {v4, p0}, Landroid/widget/LinearLayout;-><init>(Landroid/content/Context;)V
    invoke-virtual {v4, v3}, Landroid/widget/LinearLayout;->setOrientation(I)V

    const-string v5, "+250K \u00a7 (50 PT)"
    const v6, 0xffb45309
    invoke-static {p0, v5, v6}, Lcom/sfp/privateclient/SFPPrivateClient;->makePillButton(Landroid/content/Context;Ljava/lang/String;I)Landroid/widget/Button;
    move-result-object v5
    new-instance v7, Lcom/sfp/privateclient/SFPPrivateClient$6;
    const-string v8, "simoleons_250k"
    const/4 v13, 0x3
    invoke-direct {v7, v13, v8, v9}, Lcom/sfp/privateclient/SFPPrivateClient$6;-><init>(ILjava/lang/String;Landroid/widget/TextView;)V
    invoke-virtual {v5, v7}, Landroid/widget/Button;->setOnClickListener(Landroid/view/View$OnClickListener;)V
    invoke-static {v0, v3}, Lcom/sfp/privateclient/SFPPrivateClient;->makeWeightLp(II)Landroid/widget/LinearLayout$LayoutParams;
    move-result-object v7
    invoke-virtual {v4, v5, v7}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V

    const-string v5, "+100 LP (50 PT)"
    invoke-static {p0, v5, v6}, Lcom/sfp/privateclient/SFPPrivateClient;->makePillButton(Landroid/content/Context;Ljava/lang/String;I)Landroid/widget/Button;
    move-result-object v5
    new-instance v7, Lcom/sfp/privateclient/SFPPrivateClient$6;
    const-string v8, "lp_100"
    invoke-direct {v7, v13, v8, v9}, Lcom/sfp/privateclient/SFPPrivateClient$6;-><init>(ILjava/lang/String;Landroid/widget/TextView;)V
    invoke-virtual {v5, v7}, Landroid/widget/Button;->setOnClickListener(Landroid/view/View$OnClickListener;)V
    invoke-static {v0, v10}, Lcom/sfp/privateclient/SFPPrivateClient;->makeWeightLp(II)Landroid/widget/LinearLayout$LayoutParams;
    move-result-object v7
    invoke-virtual {v4, v5, v7}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V
    invoke-virtual {v2, v4}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;)V

    # Row 2: +100 SP | Mega Pack
    new-instance v4, Landroid/widget/LinearLayout;
    invoke-direct {v4, p0}, Landroid/widget/LinearLayout;-><init>(Landroid/content/Context;)V
    invoke-virtual {v4, v3}, Landroid/widget/LinearLayout;->setOrientation(I)V

    const-string v5, "+100 SP (50 PT)"
    invoke-static {p0, v5, v6}, Lcom/sfp/privateclient/SFPPrivateClient;->makePillButton(Landroid/content/Context;Ljava/lang/String;I)Landroid/widget/Button;
    move-result-object v5
    new-instance v7, Lcom/sfp/privateclient/SFPPrivateClient$6;
    const-string v8, "sp_100"
    invoke-direct {v7, v13, v8, v9}, Lcom/sfp/privateclient/SFPPrivateClient$6;-><init>(ILjava/lang/String;Landroid/widget/TextView;)V
    invoke-virtual {v5, v7}, Landroid/widget/Button;->setOnClickListener(Landroid/view/View$OnClickListener;)V
    invoke-static {v0, v3}, Lcom/sfp/privateclient/SFPPrivateClient;->makeWeightLp(II)Landroid/widget/LinearLayout$LayoutParams;
    move-result-object v7
    invoke-virtual {v4, v5, v7}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V

    const-string v5, "Mega Pack (150 PT)"
    const v6, 0xff7c3aed
    invoke-static {p0, v5, v6}, Lcom/sfp/privateclient/SFPPrivateClient;->makePillButton(Landroid/content/Context;Ljava/lang/String;I)Landroid/widget/Button;
    move-result-object v5
    new-instance v7, Lcom/sfp/privateclient/SFPPrivateClient$6;
    const-string v8, "mega_pack"
    invoke-direct {v7, v13, v8, v9}, Lcom/sfp/privateclient/SFPPrivateClient$6;-><init>(ILjava/lang/String;Landroid/widget/TextView;)V
    invoke-virtual {v5, v7}, Landroid/widget/Button;->setOnClickListener(Landroid/view/View$OnClickListener;)V
    invoke-static {v0, v10}, Lcom/sfp/privateclient/SFPPrivateClient;->makeWeightLp(II)Landroid/widget/LinearLayout$LayoutParams;
    move-result-object v7
    invoke-virtual {v4, v5, v7}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V

    new-instance v5, Landroid/widget/LinearLayout$LayoutParams;
    const/4 v6, -0x1
    const/4 v7, -0x2
    invoke-direct {v5, v6, v7}, Landroid/widget/LinearLayout$LayoutParams;-><init>(II)V
    invoke-virtual {v5, v3, v11, v3, v3}, Landroid/widget/LinearLayout$LayoutParams;->setMargins(IIII)V
    invoke-virtual {v2, v4, v5}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V

    # Row 3: +1M Simoleons | +500 LP | Builder Vault
    new-instance v4, Landroid/widget/LinearLayout;
    invoke-direct {v4, p0}, Landroid/widget/LinearLayout;-><init>(Landroid/content/Context;)V
    invoke-virtual {v4, v3}, Landroid/widget/LinearLayout;->setOrientation(I)V

    const-string v5, "+1M \u00a7 (120 PT)"
    const v6, 0xff0f766e
    invoke-static {p0, v5, v6}, Lcom/sfp/privateclient/SFPPrivateClient;->makePillButton(Landroid/content/Context;Ljava/lang/String;I)Landroid/widget/Button;
    move-result-object v5
    new-instance v7, Lcom/sfp/privateclient/SFPPrivateClient$6;
    const-string v8, "simoleons_1m"
    invoke-direct {v7, v13, v8, v9}, Lcom/sfp/privateclient/SFPPrivateClient$6;-><init>(ILjava/lang/String;Landroid/widget/TextView;)V
    invoke-virtual {v5, v7}, Landroid/widget/Button;->setOnClickListener(Landroid/view/View$OnClickListener;)V
    invoke-static {v0, v3}, Lcom/sfp/privateclient/SFPPrivateClient;->makeWeightLp(II)Landroid/widget/LinearLayout$LayoutParams;
    move-result-object v7
    invoke-virtual {v4, v5, v7}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V

    const-string v5, "+500 LP (150 PT)"
    invoke-static {p0, v5, v6}, Lcom/sfp/privateclient/SFPPrivateClient;->makePillButton(Landroid/content/Context;Ljava/lang/String;I)Landroid/widget/Button;
    move-result-object v5
    new-instance v7, Lcom/sfp/privateclient/SFPPrivateClient$6;
    const-string v8, "lp_500"
    invoke-direct {v7, v13, v8, v9}, Lcom/sfp/privateclient/SFPPrivateClient$6;-><init>(ILjava/lang/String;Landroid/widget/TextView;)V
    invoke-virtual {v5, v7}, Landroid/widget/Button;->setOnClickListener(Landroid/view/View$OnClickListener;)V
    invoke-static {v0, v10}, Lcom/sfp/privateclient/SFPPrivateClient;->makeWeightLp(II)Landroid/widget/LinearLayout$LayoutParams;
    move-result-object v7
    invoke-virtual {v4, v5, v7}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V

    const-string v5, "Vault (250 PT)"
    const v6, 0xff0369a1
    invoke-static {p0, v5, v6}, Lcom/sfp/privateclient/SFPPrivateClient;->makePillButton(Landroid/content/Context;Ljava/lang/String;I)Landroid/widget/Button;
    move-result-object v5
    new-instance v7, Lcom/sfp/privateclient/SFPPrivateClient$6;
    const-string v8, "builder_vault"
    invoke-direct {v7, v13, v8, v9}, Lcom/sfp/privateclient/SFPPrivateClient$6;-><init>(ILjava/lang/String;Landroid/widget/TextView;)V
    invoke-virtual {v5, v7}, Landroid/widget/Button;->setOnClickListener(Landroid/view/View$OnClickListener;)V
    invoke-static {v0, v10}, Lcom/sfp/privateclient/SFPPrivateClient;->makeWeightLp(II)Landroid/widget/LinearLayout$LayoutParams;
    move-result-object v7
    invoke-virtual {v4, v5, v7}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V

    new-instance v5, Landroid/widget/LinearLayout$LayoutParams;
    const/4 v6, -0x1
    const/4 v7, -0x2
    invoke-direct {v5, v6, v7}, Landroid/widget/LinearLayout$LayoutParams;-><init>(II)V
    invoke-virtual {v5, v3, v11, v3, v3}, Landroid/widget/LinearLayout$LayoutParams;->setMargins(IIII)V
    invoke-virtual {v2, v4, v5}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V

    # Section: PARTY BOAT & SYNC
    const-string v4, "PARTY BOAT & SYNC"
    invoke-static {p0, v4}, Lcom/sfp/privateclient/SFPPrivateClient;->makeSectionLabel(Landroid/content/Context;Ljava/lang/String;)Landroid/widget/TextView;
    move-result-object v4
    invoke-virtual {v2, v4}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;)V

    new-instance v4, Landroid/widget/LinearLayout;
    invoke-direct {v4, p0}, Landroid/widget/LinearLayout;-><init>(Landroid/content/Context;)V
    invoke-virtual {v4, v3}, Landroid/widget/LinearLayout;->setOrientation(I)V
    const/16 v5, 0x10
    invoke-virtual {v4, v5}, Landroid/widget/LinearLayout;->setGravity(I)V

    new-instance v5, Landroid/widget/TextView;
    invoke-direct {v5, p0}, Landroid/widget/TextView;-><init>(Landroid/content/Context;)V
    const-string v6, "All server players appear automatically on your Party Boat."
    invoke-virtual {v5, v6}, Landroid/widget/TextView;->setText(Ljava/lang/CharSequence;)V
    const v6, 0xff94a3b8
    invoke-virtual {v5, v6}, Landroid/widget/TextView;->setTextColor(I)V
    const/high16 v6, 0x41380000    # 11.5f
    invoke-virtual {v5, v6}, Landroid/widget/TextView;->setTextSize(F)V
    invoke-static {v0, v3}, Lcom/sfp/privateclient/SFPPrivateClient;->makeWeightLp(II)Landroid/widget/LinearLayout$LayoutParams;
    move-result-object v6
    invoke-virtual {v4, v5, v6}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V

    const-string v5, "Refresh"
    const v6, 0xff334155
    invoke-static {p0, v5, v6}, Lcom/sfp/privateclient/SFPPrivateClient;->makePillButton(Landroid/content/Context;Ljava/lang/String;I)Landroid/widget/Button;
    move-result-object v5
    new-instance v6, Lcom/sfp/privateclient/SFPPrivateClient$6;
    const/4 v7, 0x5
    const/4 v8, 0x0
    invoke-direct {v6, v7, v8, v9}, Lcom/sfp/privateclient/SFPPrivateClient$6;-><init>(ILjava/lang/String;Landroid/widget/TextView;)V
    invoke-virtual {v5, v6}, Landroid/widget/Button;->setOnClickListener(Landroid/view/View$OnClickListener;)V
    new-instance v6, Landroid/widget/LinearLayout$LayoutParams;
    const/4 v7, -0x2
    invoke-direct {v6, v7, v7}, Landroid/widget/LinearLayout$LayoutParams;-><init>(II)V
    invoke-virtual {v6, v10, v3, v3, v3}, Landroid/widget/LinearLayout$LayoutParams;->setMargins(IIII)V
    invoke-virtual {v4, v5, v6}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V

    const-string v5, "Reset Pill Pos"
    const v6, 0xff1e293b
    invoke-static {p0, v5, v6}, Lcom/sfp/privateclient/SFPPrivateClient;->makePillButton(Landroid/content/Context;Ljava/lang/String;I)Landroid/widget/Button;
    move-result-object v5
    new-instance v6, Lcom/sfp/privateclient/SFPPrivateClient$6;
    const/4 v7, 0x7
    const/4 v8, 0x0
    invoke-direct {v6, v7, v8, v9}, Lcom/sfp/privateclient/SFPPrivateClient$6;-><init>(ILjava/lang/String;Landroid/widget/TextView;)V
    invoke-virtual {v5, v6}, Landroid/widget/Button;->setOnClickListener(Landroid/view/View$OnClickListener;)V
    new-instance v6, Landroid/widget/LinearLayout$LayoutParams;
    const/4 v7, -0x2
    invoke-direct {v6, v7, v7}, Landroid/widget/LinearLayout$LayoutParams;-><init>(II)V
    invoke-virtual {v6, v10, v3, v3, v3}, Landroid/widget/LinearLayout$LayoutParams;->setMargins(IIII)V
    invoke-virtual {v4, v5, v6}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;Landroid/view/ViewGroup$LayoutParams;)V

    invoke-virtual {v2, v4}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;)V

    invoke-static {p0, v2}, Lcom/sfp/privateclient/SFPDiagnostics;->addPanelSection(Landroid/content/Context;Landroid/widget/LinearLayout;)V

    invoke-virtual {v12, v2}, Landroid/widget/ScrollView;->addView(Landroid/view/View;)V
    invoke-virtual {v1, v12}, Landroid/widget/LinearLayout;->addView(Landroid/view/View;)V

    invoke-virtual {p0}, Landroid/app/Activity;->isFinishing()Z
    move-result v0
    if-eqz v0, :cond_show_dlg
    const/4 v0, 0x0
    sput-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sActiveServerInput:Landroid/widget/EditText;
    return-void

    :cond_show_dlg
    const/4 v0, 0x1
    # Borderless dark Dialog
    new-instance v4, Landroid/app/Dialog;
    invoke-direct {v4, p0}, Landroid/app/Dialog;-><init>(Landroid/content/Context;)V
    invoke-virtual {v4, v0}, Landroid/app/Dialog;->requestWindowFeature(I)Z
    invoke-virtual {v4, v1}, Landroid/app/Dialog;->setContentView(Landroid/view/View;)V
    invoke-virtual {v4, v0}, Landroid/app/Dialog;->setCanceledOnTouchOutside(Z)V
    new-instance v0, Lcom/sfp/privateclient/SFPPrivateClient$11;
    invoke-direct {v0, v4}, Lcom/sfp/privateclient/SFPPrivateClient$11;-><init>(Landroid/app/Dialog;)V
    invoke-virtual {v4, v0}, Landroid/app/Dialog;->setOnDismissListener(Landroid/content/DialogInterface$OnDismissListener;)V
    :try_start_dlg
    sput-object v4, Lcom/sfp/privateclient/SFPPrivateClient;->sActiveDialog:Landroid/app/Dialog;
    invoke-virtual {v4}, Landroid/app/Dialog;->show()V
    :try_end_dlg
    .catch Ljava/lang/Throwable; {:try_start_dlg .. :try_end_dlg} :catch_dlg

    goto :cond_after_show

    :catch_dlg
    const/4 v0, 0x0
    sput-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sActiveDialog:Landroid/app/Dialog;
    sput-object v0, Lcom/sfp/privateclient/SFPPrivateClient;->sActiveServerInput:Landroid/widget/EditText;
    return-void

    :cond_after_show

    invoke-virtual {v4}, Landroid/app/Dialog;->getWindow()Landroid/view/Window;
    move-result-object v0
    if-eqz v0, :cond_done
    new-instance v1, Landroid/graphics/drawable/ColorDrawable;
    invoke-direct {v1, v3}, Landroid/graphics/drawable/ColorDrawable;-><init>(I)V
    invoke-virtual {v0, v1}, Landroid/view/Window;->setBackgroundDrawable(Landroid/graphics/drawable/Drawable;)V

    invoke-virtual {p0}, Landroid/app/Activity;->getResources()Landroid/content/res/Resources;
    move-result-object v1
    invoke-virtual {v1}, Landroid/content/res/Resources;->getDisplayMetrics()Landroid/util/DisplayMetrics;
    move-result-object v1
    iget v1, v1, Landroid/util/DisplayMetrics;->widthPixels:I
    int-to-float v1, v1
    const v2, 0x3f6147ae    # 0.88f
    mul-float/2addr v1, v2
    float-to-int v1, v1
    const/16 v2, 0x21c
    invoke-static {p0, v2}, Lcom/sfp/privateclient/SFPPrivateClient;->dp(Landroid/content/Context;I)I
    move-result v2
    if-le v1, v2, :cond_set_win
    move v1, v2

    :cond_set_win
    const/4 v2, -0x2
    invoke-virtual {v0, v1, v2}, Landroid/view/Window;->setLayout(II)V

    :cond_done
    return-void
.end method

.method public static buildSummaryText()Ljava/lang/String;
    .locals 2

    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->isLoggedIn()Z
    move-result v0
    if-eqz v0, :cond_signed_out

    new-instance v0, Ljava/lang/StringBuilder;
    const-string v1, "@"
    invoke-direct {v0, v1}, Ljava/lang/StringBuilder;-><init>(Ljava/lang/String;)V
    sget-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sUsername:Ljava/lang/String;
    invoke-virtual {v0, v1}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    const-string v1, " \u00b7 "
    invoke-virtual {v0, v1}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    sget v1, Lcom/sfp/privateclient/SFPPrivateClient;->sPoints:I
    invoke-virtual {v0, v1}, Ljava/lang/StringBuilder;->append(I)Ljava/lang/StringBuilder;
    const-string v1, " PT (+"
    invoke-virtual {v0, v1}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    sget v1, Lcom/sfp/privateclient/SFPPrivateClient;->sPpm:I
    invoke-virtual {v0, v1}, Ljava/lang/StringBuilder;->append(I)Ljava/lang/StringBuilder;
    const-string v1, "/m) \u00b7 Friends: "
    invoke-virtual {v0, v1}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    sget v1, Lcom/sfp/privateclient/SFPPrivateClient;->sFriendCount:I
    invoke-virtual {v0, v1}, Ljava/lang/StringBuilder;->append(I)Ljava/lang/StringBuilder;
    sget-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sServerWeatherLabel:Ljava/lang/String;
    if-eqz v1, :cond_str_in
    invoke-virtual {v1}, Ljava/lang/String;->length()I
    move-result v1
    if-lez v1, :cond_str_in
    const-string v1, " \u00b7 Weather: "
    invoke-virtual {v0, v1}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    sget-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sServerWeatherLabel:Ljava/lang/String;
    invoke-virtual {v0, v1}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;

    :cond_str_in
    invoke-virtual {v0}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v0
    return-object v0

    :cond_signed_out
    new-instance v0, Ljava/lang/StringBuilder;
    const-string v1, "Not signed in \u00b7 Server: "
    invoke-direct {v0, v1}, Ljava/lang/StringBuilder;-><init>(Ljava/lang/String;)V
    sget-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sServerUrl:Ljava/lang/String;
    invoke-virtual {v0, v1}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    sget-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sServerWeatherLabel:Ljava/lang/String;
    if-eqz v1, :cond_str_out
    invoke-virtual {v1}, Ljava/lang/String;->length()I
    move-result v1
    if-lez v1, :cond_str_out
    const-string v1, " \u00b7 Weather: "
    invoke-virtual {v0, v1}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    sget-object v1, Lcom/sfp/privateclient/SFPPrivateClient;->sServerWeatherLabel:Ljava/lang/String;
    invoke-virtual {v0, v1}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;

    :cond_str_out
    invoke-virtual {v0}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v0
    return-object v0
.end method
