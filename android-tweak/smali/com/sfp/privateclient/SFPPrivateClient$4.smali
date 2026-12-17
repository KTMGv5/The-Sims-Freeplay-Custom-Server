.class Lcom/sfp/privateclient/SFPPrivateClient$4;
.super Ljava/lang/Object;
.implements Ljava/lang/Runnable;

.field final mAction:I
.field final mA:Ljava/lang/String;
.field final mB:Ljava/lang/String;
.field final mC:Ljava/lang/String;
.field final mStatusView:Landroid/widget/TextView;
.field final mWorker:Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;
.field final mCallback:J
.field final mFbWorker:Lcom/firemonkeys/cloudcellapi/FacebookWorker;
.field final mUserObj:J

.method constructor <init>(ILjava/lang/String;Ljava/lang/String;Ljava/lang/String;Landroid/widget/TextView;)V
    .locals 2

    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    iput p1, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mAction:I
    iput-object p2, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mA:Ljava/lang/String;
    iput-object p3, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mB:Ljava/lang/String;
    iput-object p4, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mC:Ljava/lang/String;
    iput-object p5, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mStatusView:Landroid/widget/TextView;
    const/4 v0, 0x0
    iput-object v0, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mWorker:Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;
    iput-object v0, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mFbWorker:Lcom/firemonkeys/cloudcellapi/FacebookWorker;
    const-wide/16 v0, 0x0
    iput-wide v0, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mCallback:J
    iput-wide v0, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mUserObj:J
    return-void
.end method

.method constructor <init>(ILcom/firemonkeys/cloudcellapi/GooglePlayWorker;J)V
    .locals 2

    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    iput p1, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mAction:I
    const/4 v0, 0x0
    iput-object v0, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mA:Ljava/lang/String;
    iput-object v0, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mB:Ljava/lang/String;
    iput-object v0, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mC:Ljava/lang/String;
    iput-object v0, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mStatusView:Landroid/widget/TextView;
    iput-object p2, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mWorker:Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;
    iput-object v0, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mFbWorker:Lcom/firemonkeys/cloudcellapi/FacebookWorker;
    iput-wide p3, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mCallback:J
    const-wide/16 v0, 0x0
    iput-wide v0, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mUserObj:J
    return-void
.end method

.method constructor <init>(ILcom/firemonkeys/cloudcellapi/FacebookWorker;JJ)V
    .locals 2

    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    iput p1, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mAction:I
    const/4 v0, 0x0
    iput-object v0, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mA:Ljava/lang/String;
    iput-object v0, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mB:Ljava/lang/String;
    iput-object v0, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mC:Ljava/lang/String;
    iput-object v0, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mStatusView:Landroid/widget/TextView;
    iput-object v0, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mWorker:Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;
    iput-object p2, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mFbWorker:Lcom/firemonkeys/cloudcellapi/FacebookWorker;
    iput-wide p3, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mCallback:J
    iput-wide p5, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mUserObj:J
    return-void
.end method

.method public run()V
    .locals 13

    iget v0, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mAction:I
    const/4 v1, 0x0

    # Action 1: Login | Action 2: Register
    const/4 v2, 0x1
    if-eq v0, v2, :cond_auth
    const/4 v2, 0x2
    if-ne v0, v2, :cond_chk_redeem

    :cond_auth
    :try_start_0
    new-instance v2, Lorg/json/JSONObject;
    invoke-direct {v2}, Lorg/json/JSONObject;-><init>()V
    const-string v3, "username"
    iget-object v4, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mA:Ljava/lang/String;
    invoke-virtual {v2, v3, v4}, Lorg/json/JSONObject;->put(Ljava/lang/String;Ljava/lang/Object;)Lorg/json/JSONObject;
    # Never send the password itself: the server accepts the same login hash iOS Core sends
    const-string v3, "password_prehash"
    iget-object v4, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mA:Ljava/lang/String;
    iget-object v5, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mB:Ljava/lang/String;
    invoke-static {v4, v5}, Lcom/sfp/privateclient/SFPLoginHash;->prehash(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
    move-result-object v4
    invoke-virtual {v2, v3, v4}, Lorg/json/JSONObject;->put(Ljava/lang/String;Ljava/lang/Object;)Lorg/json/JSONObject;
    const/4 v3, 0x2
    if-ne v0, v3, :cond_login_path
    const-string v3, "/private/register"
    goto :goto_do_auth

    :cond_login_path
    const-string v3, "/private/login"

    :goto_do_auth
    const-string v4, "POST"
    invoke-static {v3, v4, v2}, Lcom/sfp/privateclient/SFPPrivateClient;->httpJson(Ljava/lang/String;Ljava/lang/String;Lorg/json/JSONObject;)Lorg/json/JSONObject;
    move-result-object v1
    :try_end_0
    .catch Ljava/lang/Throwable; {:try_start_0 .. :try_end_0} :catch_done
    goto :goto_post

    :cond_chk_redeem
    const/4 v2, 0x3
    if-ne v0, v2, :cond_chk_hb
    :try_start_1
    new-instance v2, Lorg/json/JSONObject;
    invoke-direct {v2}, Lorg/json/JSONObject;-><init>()V
    const-string v3, "token"
    sget-object v4, Lcom/sfp/privateclient/SFPPrivateClient;->sAuthToken:Ljava/lang/String;
    invoke-virtual {v2, v3, v4}, Lorg/json/JSONObject;->put(Ljava/lang/String;Ljava/lang/Object;)Lorg/json/JSONObject;
    const-string v3, "reward_key"
    iget-object v4, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mA:Ljava/lang/String;
    invoke-virtual {v2, v3, v4}, Lorg/json/JSONObject;->put(Ljava/lang/String;Ljava/lang/Object;)Lorg/json/JSONObject;
    const-string v3, "/private/redeem-reward"
    const-string v4, "POST"
    invoke-static {v3, v4, v2}, Lcom/sfp/privateclient/SFPPrivateClient;->httpJson(Ljava/lang/String;Ljava/lang/String;Lorg/json/JSONObject;)Lorg/json/JSONObject;
    move-result-object v1
    :try_end_1
    .catch Ljava/lang/Throwable; {:try_start_1 .. :try_end_1} :catch_done
    goto :goto_post

    :cond_chk_hb
    const/4 v2, 0x4
    if-ne v0, v2, :cond_chk_refresh
    :try_start_2
    new-instance v2, Lorg/json/JSONObject;
    invoke-direct {v2}, Lorg/json/JSONObject;-><init>()V
    const-string v3, "token"
    sget-object v4, Lcom/sfp/privateclient/SFPPrivateClient;->sAuthToken:Ljava/lang/String;
    invoke-virtual {v2, v3, v4}, Lorg/json/JSONObject;->put(Ljava/lang/String;Ljava/lang/Object;)Lorg/json/JSONObject;
    const-string v3, "/private/heartbeat"
    const-string v4, "POST"
    invoke-static {v3, v4, v2}, Lcom/sfp/privateclient/SFPPrivateClient;->httpJson(Ljava/lang/String;Ljava/lang/String;Lorg/json/JSONObject;)Lorg/json/JSONObject;
    move-result-object v1
    :try_end_2
    .catch Ljava/lang/Throwable; {:try_start_2 .. :try_end_2} :catch_done
    goto :goto_post

    :cond_chk_refresh
    # Action 0 (Save & Test) and Action 5 (Refresh / Me): GET /private/me if logged in, else GET /private/friends
    if-eqz v0, :cond_test_or_me
    const/4 v2, 0x5
    if-ne v0, v2, :cond_chk_friends

    :cond_test_or_me
    invoke-static {}, Lcom/sfp/privateclient/SFPPrivateClient;->isLoggedIn()Z
    move-result v2
    if-eqz v2, :cond_public_friends
    new-instance v2, Ljava/lang/StringBuilder;
    const-string v3, "/private/me?token="
    invoke-direct {v2, v3}, Ljava/lang/StringBuilder;-><init>(Ljava/lang/String;)V
    sget-object v3, Lcom/sfp/privateclient/SFPPrivateClient;->sAuthToken:Ljava/lang/String;
    invoke-virtual {v2, v3}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v2}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v2
    const-string v3, "GET"
    invoke-static {v2, v3, v1}, Lcom/sfp/privateclient/SFPPrivateClient;->httpJson(Ljava/lang/String;Ljava/lang/String;Lorg/json/JSONObject;)Lorg/json/JSONObject;
    move-result-object v1
    goto :goto_post

    :cond_public_friends
    const-string v2, "/private/friends"
    const-string v3, "GET"
    invoke-static {v2, v3, v1}, Lcom/sfp/privateclient/SFPPrivateClient;->httpJson(Ljava/lang/String;Ljava/lang/String;Lorg/json/JSONObject;)Lorg/json/JSONObject;
    move-result-object v1
    :try_start_ww
    const-string v2, "/private/world"
    const/4 v4, 0x0
    invoke-static {v2, v3, v4}, Lcom/sfp/privateclient/SFPPrivateClient;->httpJson(Ljava/lang/String;Ljava/lang/String;Lorg/json/JSONObject;)Lorg/json/JSONObject;
    move-result-object v2
    if-eqz v2, :cond_ww_skip
    if-eqz v1, :cond_use_ww
    const-string v3, "world_weather"
    invoke-virtual {v2, v3}, Lorg/json/JSONObject;->optJSONObject(Ljava/lang/String;)Lorg/json/JSONObject;
    move-result-object v2
    if-eqz v2, :cond_ww_skip
    invoke-virtual {v1, v3, v2}, Lorg/json/JSONObject;->put(Ljava/lang/String;Ljava/lang/Object;)Lorg/json/JSONObject;
    goto :cond_ww_skip

    :cond_use_ww
    move-object v1, v2
    :try_end_ww
    .catch Ljava/lang/Throwable; {:try_start_ww .. :try_end_ww} :catch_done

    :cond_ww_skip
    goto :goto_post

    :cond_chk_friends
    const/16 v2, 0xa
    if-ne v0, v2, :cond_chk_fb_f
    :try_start_wonly
    const-string v2, "/private/world"
    const-string v3, "GET"
    const/4 v4, 0x0
    invoke-static {v2, v3, v4}, Lcom/sfp/privateclient/SFPPrivateClient;->httpJson(Ljava/lang/String;Ljava/lang/String;Lorg/json/JSONObject;)Lorg/json/JSONObject;
    move-result-object v1
    :try_end_wonly
    .catch Ljava/lang/Throwable; {:try_start_wonly .. :try_end_wonly} :catch_done
    goto :goto_post

    :cond_chk_fb_f
    const/4 v2, 0x6
    if-eq v0, v2, :cond_fetch_friends
    const/4 v2, 0x7
    if-ne v0, v2, :cond_post

    :cond_fetch_friends
    new-instance v2, Ljava/lang/StringBuilder;
    const-string v3, "/private/friends?token="
    invoke-direct {v2, v3}, Ljava/lang/StringBuilder;-><init>(Ljava/lang/String;)V
    sget-object v3, Lcom/sfp/privateclient/SFPPrivateClient;->sAuthToken:Ljava/lang/String;
    invoke-virtual {v2, v3}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v2}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v2
    const-string v3, "GET"
    invoke-static {v2, v3, v1}, Lcom/sfp/privateclient/SFPPrivateClient;->httpJson(Ljava/lang/String;Ljava/lang/String;Lorg/json/JSONObject;)Lorg/json/JSONObject;
    move-result-object v1

    :catch_done
    :cond_post
    :goto_post
    sget-object v2, Lcom/sfp/privateclient/SFPPrivateClient;->sHandler:Landroid/os/Handler;
    new-instance v3, Lcom/sfp/privateclient/SFPPrivateClient$5;
    iget v4, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mAction:I
    iget-object v6, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mStatusView:Landroid/widget/TextView;
    iget-object v7, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mWorker:Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;
    iget-wide v8, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mCallback:J
    iget-object v10, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mFbWorker:Lcom/firemonkeys/cloudcellapi/FacebookWorker;
    iget-wide v11, p0, Lcom/sfp/privateclient/SFPPrivateClient$4;->mUserObj:J
    move-object v5, v1
    invoke-direct/range {v3 .. v12}, Lcom/sfp/privateclient/SFPPrivateClient$5;-><init>(ILorg/json/JSONObject;Landroid/widget/TextView;Lcom/firemonkeys/cloudcellapi/GooglePlayWorker;JLcom/firemonkeys/cloudcellapi/FacebookWorker;J)V
    invoke-virtual {v2, v3}, Landroid/os/Handler;->post(Ljava/lang/Runnable;)Z
    return-void
.end method
