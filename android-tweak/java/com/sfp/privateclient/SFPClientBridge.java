package com.sfp.privateclient;

import android.os.Handler;
import android.os.Looper;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

import javax.net.ssl.HostnameVerifier;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;

/** Java helpers' view of the smali client (SFPPrivateClient), plus a small HTTP helper. */
final class SFPClientBridge {
    static final Handler MAIN = new Handler(Looper.getMainLooper());

    /** The public server answers on HTTPS too; custom LAN servers usually don't. */
    static final String PUBLIC_HOST = "fp.idobyte.com";

    private static volatile HostnameVerifier sSystemVerifier;

    private SFPClientBridge() {}

    /** Called just before SFPPrivateClient.installTrustAllSsl replaces the process defaults. */
    static void captureTlsDefaults() {
        sSystemVerifier = HttpsURLConnection.getDefaultHostnameVerifier();
    }

    /** `http://fp.idobyte.com` -> `https://fp.idobyte.com`; other servers are left alone. */
    static String secureBase(String base) {
        if (base == null) return "";
        String s = base.trim();
        String low = s.toLowerCase(java.util.Locale.ROOT);
        for (String p : new String[] {"http://" + PUBLIC_HOST, "http://" + PUBLIC_HOST + ":80"}) {
            if (low.equals(p) || low.startsWith(p + "/")) return "https://" + PUBLIC_HOST + s.substring(p.length());
        }
        return s;
    }

    /**
     * The game's own traffic accepts any certificate (installTrustAllSsl). Requests that carry the
     * session token or fetch code must not, so check the public server's certificate properly.
     */
    static void strictTls(HttpURLConnection c) throws IOException {
        if (!(c instanceof HttpsURLConnection) || !PUBLIC_HOST.equalsIgnoreCase(c.getURL().getHost())) return;
        HostnameVerifier v = sSystemVerifier;
        if (v == null) throw new IOException("TLS defaults unavailable");
        try {
            SSLContext ctx = SSLContext.getInstance("TLS");
            ctx.init(null, null, null); // the system's trust store
            ((HttpsURLConnection) c).setSSLSocketFactory(ctx.getSocketFactory());
            ((HttpsURLConnection) c).setHostnameVerifier(v);
        } catch (java.security.GeneralSecurityException e) {
            throw new IOException(e);
        }
        // A redirect could lead to a host these checks don't cover
        c.setInstanceFollowRedirects(false);
    }

    static void setStatic(String field, Object value) {
        try {
            client().getField(field).set(null, value);
        } catch (Throwable ignored) {
        }
    }

    static Class<?> client() throws ClassNotFoundException {
        return Class.forName("com.sfp.privateclient.SFPPrivateClient");
    }

    static String staticString(String field) {
        try {
            Field f = client().getField(field);
            Object v = f.get(null);
            return v == null ? "" : v.toString();
        } catch (Throwable t) {
            return "";
        }
    }

    static String serverUrl() {
        String s = staticString("sServerUrl").trim();
        while (s.endsWith("/")) s = s.substring(0, s.length() - 1);
        return secureBase(s);
    }

    static String authToken() {
        return staticString("sAuthToken");
    }

    /** SFPPrivateClient.makeSectionLabel(ctx, text), or null if it can't be called. */
    static Object call(String method, Class<?>[] types, Object... args) {
        try {
            Method m = client().getMethod(method, types);
            return m.invoke(null, args);
        } catch (Throwable t) {
            return null;
        }
    }

    /** GET or POST JSON; returns null on any failure. */
    static JSONObject httpJson(String method, String url, JSONObject body, String token) {
        return send(method, url, body, token, false);
    }

    /** Like httpJson, but error responses with a JSON body are returned too. */
    static JSONObject request(String method, String url, JSONObject body, String token) {
        return send(method, url, body, token, true);
    }

    private static JSONObject send(String method, String url, JSONObject body, String token, boolean errors) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(url).openConnection();
            strictTls(c);
            c.setConnectTimeout(10000);
            c.setReadTimeout(15000);
            c.setRequestMethod(method);
            c.setRequestProperty("Accept", "application/json");
            if (token != null && !token.isEmpty()) c.setRequestProperty("Authorization", "Bearer " + token);
            if (body != null) {
                byte[] data = body.toString().getBytes(StandardCharsets.UTF_8);
                c.setDoOutput(true);
                c.setRequestProperty("Content-Type", "application/json");
                c.setFixedLengthStreamingMode(data.length);
                try (OutputStream os = c.getOutputStream()) {
                    os.write(data);
                }
            }
            boolean good = c.getResponseCode() / 100 == 2;
            if (!good && !errors) return null;
            try (InputStream in = good ? c.getInputStream() : c.getErrorStream()) {
                if (in == null) return null;
                ByteArrayOutputStream bos = new ByteArrayOutputStream();
                byte[] buf = new byte[8192];
                int n;
                while ((n = in.read(buf)) > 0 && bos.size() < (1 << 20)) bos.write(buf, 0, n);
                return new JSONObject(bos.toString("UTF-8"));
            }
        } catch (Throwable t) {
            return null;
        } finally {
            if (c != null) c.disconnect();
        }
    }
}
