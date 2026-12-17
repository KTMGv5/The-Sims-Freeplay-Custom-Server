package com.sfp.privateclient;

import android.os.Handler;
import android.os.Looper;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/** Java helpers' view of the smali client (SFPPrivateClient), plus a small HTTP helper. */
final class SFPClientBridge {
    static final Handler MAIN = new Handler(Looper.getMainLooper());

    private SFPClientBridge() {}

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
        return s;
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
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(url).openConnection();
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
            if (c.getResponseCode() / 100 != 2) return null;
            try (InputStream in = c.getInputStream()) {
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
