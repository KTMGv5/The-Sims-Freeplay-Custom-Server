.class Lcom/sfp/privateclient/SFPCrashReporter$1;
.super Ljava/lang/Object;
.implements Ljava/lang/Runnable;

.field final mFilesDir:Ljava/io/File;

.method constructor <init>(Ljava/io/File;)V
    .locals 0

    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    iput-object p1, p0, Lcom/sfp/privateclient/SFPCrashReporter$1;->mFilesDir:Ljava/io/File;
    return-void
.end method

.method public run()V
    .locals 10

    :try_start_all
    const-wide/16 v0, 0xfa0
    invoke-static {v0, v1}, Ljava/lang/Thread;->sleep(J)V

    iget-object v0, p0, Lcom/sfp/privateclient/SFPCrashReporter$1;->mFilesDir:Ljava/io/File;
    if-nez v0, :cond_chk_file
    return-void

    :cond_chk_file
    new-instance v1, Ljava/io/File;
    const-string v2, "sfp_crash_pending.txt"
    invoke-direct {v1, v0, v2}, Ljava/io/File;-><init>(Ljava/io/File;Ljava/lang/String;)V
    invoke-virtual {v1}, Ljava/io/File;->exists()Z
    move-result v0
    if-eqz v0, :cond_ret

    # Opt-in only: without consent the pending report is deleted, never sent
    iget-object v2, p0, Lcom/sfp/privateclient/SFPCrashReporter$1;->mFilesDir:Ljava/io/File;
    invoke-static {v2}, Lcom/sfp/privateclient/SFPDiagnostics;->isEnabled(Ljava/io/File;)Z
    move-result v0
    if-nez v0, :cond_consented
    invoke-virtual {v1}, Ljava/io/File;->delete()Z
    goto :cond_ret

    :cond_consented

    invoke-virtual {v1}, Ljava/io/File;->length()J
    move-result-wide v2
    const-wide/16 v4, 0x0
    cmp-long v0, v2, v4
    if-lez v0, :cond_ret

    const-wide/32 v4, 0x40000
    cmp-long v0, v2, v4
    if-lez v0, :cond_len_ok
    move-wide v2, v4

    :cond_len_ok
    long-to-int v0, v2
    new-array v2, v0, [B
    const/4 v4, 0x0
    const/4 v9, 0x0
    :try_start_fis
    new-instance v3, Ljava/io/FileInputStream;
    invoke-direct {v3, v1}, Ljava/io/FileInputStream;-><init>(Ljava/io/File;)V
    move-object v9, v3
    invoke-virtual {v9, v2, v4, v0}, Ljava/io/FileInputStream;->read([BII)I
    move-result v0
    :try_end_fis
    .catchall {:try_start_fis .. :try_end_fis} :catchall_fis
    :try_start_close1
    invoke-virtual {v9}, Ljava/io/FileInputStream;->close()V
    :try_end_close1
    .catch Ljava/lang/Throwable; {:try_start_close1 .. :try_end_close1} :catch_close1

    :catch_close1
    goto :goto_after_read

    :catchall_fis
    move-exception v0
    if-eqz v9, :cond_rethrow_fis
    :try_start_close2
    invoke-virtual {v9}, Ljava/io/FileInputStream;->close()V
    :try_end_close2
    .catch Ljava/lang/Throwable; {:try_start_close2 .. :try_end_close2} :catch_close2

    :catch_close2
    :cond_rethrow_fis
    throw v0

    :goto_after_read
    if-gtz v0, :cond_build_json
    return-void

    :cond_build_json
    new-instance v3, Ljava/lang/String;
    const-string v5, "UTF-8"
    invoke-direct {v3, v2, v4, v0, v5}, Ljava/lang/String;-><init>([BIILjava/lang/String;)V

    const-string v0, "UnknownError"
    const-string v2, "\n"
    invoke-virtual {v3, v2}, Ljava/lang/String;->indexOf(Ljava/lang/String;)I
    move-result v2
    if-lez v2, :cond_sig_ok
    const/16 v0, 0x40
    if-le v2, v0, :cond_sig_len
    move v2, v0

    :cond_sig_len
    invoke-virtual {v3, v4, v2}, Ljava/lang/String;->substring(II)Ljava/lang/String;
    move-result-object v0

    :cond_sig_ok
    invoke-virtual {v1}, Ljava/io/File;->lastModified()J
    move-result-wide v4
    const-wide/16 v6, 0x3e8
    div-long v6, v4, v6

    new-instance v2, Lorg/json/JSONObject;
    invoke-direct {v2}, Lorg/json/JSONObject;-><init>()V

    const-string v8, "consent"
    const/4 v4, 0x1
    invoke-virtual {v2, v8, v4}, Lorg/json/JSONObject;->put(Ljava/lang/String;Z)Lorg/json/JSONObject;

    const-string v8, "source"
    const-string p0, "android_java"
    invoke-virtual {v2, v8, p0}, Lorg/json/JSONObject;->put(Ljava/lang/String;Ljava/lang/Object;)Lorg/json/JSONObject;

    const-string v8, "filename"
    new-instance p0, Ljava/lang/StringBuilder;
    const-string v4, "android_crash_"
    invoke-direct {p0, v4}, Ljava/lang/StringBuilder;-><init>(Ljava/lang/String;)V
    invoke-virtual {p0, v6, v7}, Ljava/lang/StringBuilder;->append(J)Ljava/lang/StringBuilder;
    const-string v4, ".txt"
    invoke-virtual {p0, v4}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {p0}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object p0
    invoke-virtual {v2, v8, p0}, Lorg/json/JSONObject;->put(Ljava/lang/String;Ljava/lang/Object;)Lorg/json/JSONObject;

    const-string v8, "device_model"
    new-instance p0, Ljava/lang/StringBuilder;
    invoke-direct {p0}, Ljava/lang/StringBuilder;-><init>()V
    sget-object v4, Landroid/os/Build;->MANUFACTURER:Ljava/lang/String;
    invoke-virtual {p0, v4}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    const-string v4, " "
    invoke-virtual {p0, v4}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    sget-object v4, Landroid/os/Build;->MODEL:Ljava/lang/String;
    invoke-virtual {p0, v4}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {p0}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object p0
    invoke-virtual {v2, v8, p0}, Lorg/json/JSONObject;->put(Ljava/lang/String;Ljava/lang/Object;)Lorg/json/JSONObject;

    const-string v8, "ios_version"
    new-instance p0, Ljava/lang/StringBuilder;
    const-string v4, "Android "
    invoke-direct {p0, v4}, Ljava/lang/StringBuilder;-><init>(Ljava/lang/String;)V
    sget-object v4, Landroid/os/Build$VERSION;->RELEASE:Ljava/lang/String;
    invoke-virtual {p0, v4}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {p0}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object p0
    invoke-virtual {v2, v8, p0}, Lorg/json/JSONObject;->put(Ljava/lang/String;Ljava/lang/Object;)Lorg/json/JSONObject;

    const-string v8, "tweak_version"
    const-string p0, "v119-private"
    invoke-virtual {v2, v8, p0}, Lorg/json/JSONObject;->put(Ljava/lang/String;Ljava/lang/Object;)Lorg/json/JSONObject;

    const-string v8, "app_version"
    const-string p0, "119.0.286149"
    invoke-virtual {v2, v8, p0}, Lorg/json/JSONObject;->put(Ljava/lang/String;Ljava/lang/Object;)Lorg/json/JSONObject;

    const-string v8, "signal"
    invoke-virtual {v2, v8, v0}, Lorg/json/JSONObject;->put(Ljava/lang/String;Ljava/lang/Object;)Lorg/json/JSONObject;

    const-string v8, "crashed_at"
    invoke-static {v6, v7}, Ljava/lang/String;->valueOf(J)Ljava/lang/String;
    move-result-object p0
    invoke-virtual {v2, v8, p0}, Lorg/json/JSONObject;->put(Ljava/lang/String;Ljava/lang/Object;)Lorg/json/JSONObject;

    const-string v8, "report"
    invoke-virtual {v2, v8, v3}, Lorg/json/JSONObject;->put(Ljava/lang/String;Ljava/lang/Object;)Lorg/json/JSONObject;

    const-string v8, "/private/crash-report"
    const-string p0, "POST"
    invoke-static {v8, p0, v2}, Lcom/sfp/privateclient/SFPPrivateClient;->httpJson(Ljava/lang/String;Ljava/lang/String;Lorg/json/JSONObject;)Lorg/json/JSONObject;
    move-result-object v0
    if-eqz v0, :cond_fail_retry
    const-string v2, "ok"
    const/4 v3, 0x0
    invoke-virtual {v0, v2, v3}, Lorg/json/JSONObject;->optBoolean(Ljava/lang/String;Z)Z
    move-result v0
    if-eqz v0, :cond_fail_retry
    invoke-virtual {v1}, Ljava/io/File;->delete()Z
    return-void
    :try_end_all
    .catch Ljava/lang/Throwable; {:try_start_all .. :try_end_all} :catch_done

    :cond_fail_retry
    :catch_done
    const/4 v0, 0x0
    sput-boolean v0, Lcom/sfp/privateclient/SFPCrashReporter;->sUploadStarted:Z

    :cond_ret
    return-void
.end method
