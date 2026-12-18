package com.sfp.privateclient;

import android.app.Activity;
import android.content.Context;
import android.widget.Toast;

import com.sfp.boot.SFPBootState;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;

/**
 * Keeps the SFP client current without reinstalling the APK.
 *
 * GET /private/android/client says which client build the server has. A newer build is
 * downloaded, checked against its SHA-256 and staged as files/sfp/next.dex; the boot
 * loader (com.sfp.boot.SFPBootState) switches to it on the next launch. After the client has
 * run for {@link #HEALTHY_AFTER_MS} it marks itself healthy, which disarms the rollback.
 */
public final class SFPUpdater {
    static final long HEALTHY_AFTER_MS = 30000L;
    private static volatile boolean sChecked;
    private static volatile boolean sHealthScheduled;

    private SFPUpdater() {}

    /** Called from SFPPrivateClient.onActivityResume. */
    public static void onResume(Activity activity) {
        if (activity == null) return;
        final Context app = activity.getApplicationContext();
        final File dir = new File(app.getFilesDir(), "sfp");
        if (!sHealthScheduled) {
            sHealthScheduled = true;
            SFPClientBridge.MAIN.postDelayed(new Runnable() {
                @Override public void run() {
                    new Thread(new Runnable() {
                        @Override public void run() { SFPBootState.markHealthy(dir); }
                    }, "sfp-health").start();
                }
            }, HEALTHY_AFTER_MS);
        }
        if (!sChecked) {
            sChecked = true;
            new Thread(new Runnable() {
                @Override public void run() { check(app, dir); }
            }, "sfp-update").start();
        }
    }

    /** "bundled" or "server", and the loaded build, for the panel. */
    public static String describe() {
        String sha = System.getProperty("sfp.client.sha", "");
        String src = System.getProperty("sfp.client.source", "?");
        return "Client build " + SFPBuildInfo.BUILD_LABEL + " (" + src + (sha.length() >= 8 ? " " + sha.substring(0, 8) : "") + ")";
    }

    static void check(final Context app, File dir) {
        try {
            String base = SFPClientBridge.serverUrl();
            if (base.isEmpty()) return;
            JSONObject info = SFPClientBridge.httpJson("GET", base + "/private/android/client", null, null);
            if (info == null || !info.optBoolean("ok", false)) return;
            String sha = info.optString("sha256", "");
            long build = info.optLong("build", 0L);
            long size = info.optLong("size", 0L);
            String url = info.optString("url", "");
            if (sha.length() != 64 || size <= 0 || size > SFPBootState.MAX_DEX_BYTES || url.isEmpty()) return;
            if (build <= SFPBuildInfo.BUILD) return; // never downgrade (a newer APK may bundle a newer client)
            if (sha.equals(System.getProperty("sfp.client.sha"))) return;
            if (SFPBootState.isBadSha(dir, sha)) return;
            File next = new File(dir, "next.dex");
            File nextSha = new File(dir, "next.sha");
            if (next.isFile() && sha.equals(SFPBootState.readText(nextSha))) return; // already staged
            if (!url.startsWith("http://") && !url.startsWith("https://")) url = base + (url.startsWith("/") ? "" : "/") + url;
            File tmp = new File(dir, "next.tmp");
            if (!download(url, tmp, size, sha)) {
                tmp.delete();
                return;
            }
            nextSha.delete();
            next.delete();
            try (OutputStream os = new FileOutputStream(nextSha)) {
                os.write(sha.getBytes(StandardCharsets.UTF_8));
            }
            if (!tmp.renameTo(next)) return;
            SFPClientBridge.MAIN.post(new Runnable() {
                @Override public void run() {
                    Toast.makeText(app, "SFP update downloaded. Restart the game to use it.", Toast.LENGTH_LONG).show();
                }
            });
        } catch (Throwable ignored) {
        }
    }

    private static boolean download(String url, File out, long size, String sha) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(url).openConnection();
            SFPClientBridge.strictTls(c);
            c.setConnectTimeout(10000);
            c.setReadTimeout(30000);
            if (c.getResponseCode() != 200) return false;
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            long total = 0;
            try (InputStream in = c.getInputStream(); OutputStream os = new FileOutputStream(out)) {
                byte[] buf = new byte[65536];
                int n;
                while ((n = in.read(buf)) > 0) {
                    total += n;
                    if (total > size) return false;
                    md.update(buf, 0, n);
                    os.write(buf, 0, n);
                }
            }
            return total == size && sha.equals(SFPBootState.hex(md.digest()));
        } catch (Throwable t) {
            return false;
        } finally {
            if (c != null) c.disconnect();
        }
    }
}
