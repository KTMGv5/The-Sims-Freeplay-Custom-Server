package com.sfp.boot;

import android.util.Log;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.security.MessageDigest;
import java.util.Properties;
import java.util.zip.ZipEntry;
import java.util.zip.ZipFile;

/**
 * Which client dex to load, shared by the boot loader and the client's updater (files only, no statics).
 *
 * files/sfp/
 *   bundled-<crc>.dex      assets/sfp/client.dex extracted from base.apk
 *   next.dex + next.sha    a download staged by the client; promoted on the next launch
 *   client-<sha256>.dex    the promoted server build
 *   state.properties       current=<sha256>, pending=<launches not yet marked healthy>, bad=<sha,...>
 *
 * A server build that reaches {@link #MAX_PENDING} launches without the client calling
 * {@link #markHealthy} is marked bad and the bundled client is used instead.
 * Loaded dex files are made read-only (required for targetSdk 34+).
 */
public final class SFPBootState {
    static final String TAG = "SFPBoot";
    public static final String BUNDLED_ASSET = "assets/sfp/client.dex";
    public static final int MAX_PENDING = 2;
    public static final long MAX_DEX_BYTES = 16L << 20;

    private SFPBootState() {}

    public static File chooseClientDex(File dir, String apkPath) {
        if (!dir.isDirectory() && !dir.mkdirs()) return null;
        Properties st = load(dir);
        String bad = st.getProperty("bad", "");

        File next = new File(dir, "next.dex");
        if (next.isFile()) {
            String want = readText(new File(dir, "next.sha"));
            String got = sha256(next);
            if (got != null && got.equals(want) && !isBad(bad, got)) {
                File target = new File(dir, "client-" + got + ".dex");
                target.delete();
                if (next.renameTo(target)) {
                    st.setProperty("current", got);
                    st.setProperty("pending", "0");
                    Log.i(TAG, "promoted client " + got);
                }
            }
            next.delete();
            new File(dir, "next.sha").delete();
        }

        String current = st.getProperty("current", "");
        if (current.length() == 64 && !isBad(bad, current)) {
            File f = new File(dir, "client-" + current + ".dex");
            int pending = parseInt(st.getProperty("pending", "0"));
            if (pending >= MAX_PENDING) {
                Log.w(TAG, "client " + current + " never became healthy; rolling back to bundled");
                st.setProperty("bad", bad.isEmpty() ? current : bad + "," + current);
                st.setProperty("current", "");
            } else if (f.isFile() && current.equals(sha256(f))) {
                st.setProperty("pending", Integer.toString(pending + 1));
                save(dir, st);
                deleteStale(dir, f.getName(), null);
                f.setReadOnly();
                System.setProperty("sfp.client.sha", current);
                System.setProperty("sfp.client.source", "server");
                return f;
            } else {
                st.setProperty("current", "");
            }
        }
        save(dir, st);

        File bundled = extractBundled(dir, apkPath);
        if (bundled == null) return null;
        deleteStale(dir, null, bundled.getName());
        String sha = sha256(bundled);
        System.setProperty("sfp.client.sha", sha == null ? "" : sha);
        System.setProperty("sfp.client.source", "bundled");
        return bundled;
    }

    /** Called by the client once it has run for a while: the loaded server build is good. */
    public static void markHealthy(File dir) {
        Properties st = load(dir);
        if (!"0".equals(st.getProperty("pending", "0"))) {
            st.setProperty("pending", "0");
            save(dir, st);
        }
    }

    public static boolean isBadSha(File dir, String sha) {
        return isBad(load(dir).getProperty("bad", ""), sha);
    }

    static File extractBundled(File dir, String apkPath) {
        ZipFile zip = null;
        try {
            zip = new ZipFile(apkPath);
            ZipEntry e = zip.getEntry(BUNDLED_ASSET);
            if (e == null) {
                Log.e(TAG, BUNDLED_ASSET + " missing from " + apkPath);
                return null;
            }
            File out = new File(dir, "bundled-" + Long.toHexString(e.getCrc()) + "-" + e.getSize() + ".dex");
            if (out.isFile() && out.length() == e.getSize()) {
                out.setReadOnly();
                return out;
            }
            File tmp = new File(dir, "bundled.tmp");
            tmp.delete();
            InputStream in = zip.getInputStream(e);
            OutputStream os = new FileOutputStream(tmp);
            try {
                copy(in, os);
            } finally {
                in.close();
                os.close();
            }
            out.delete();
            if (!tmp.renameTo(out)) return null;
            out.setReadOnly();
            return out;
        } catch (Throwable t) {
            Log.e(TAG, "extract bundled client failed", t);
            return null;
        } finally {
            if (zip != null) try { zip.close(); } catch (Throwable ignored) {}
        }
    }

    private static void deleteStale(File dir, String keepClient, String keepBundled) {
        File[] files = dir.listFiles();
        if (files == null) return;
        for (File f : files) {
            String n = f.getName();
            if (n.startsWith("client-") && n.endsWith(".dex") && !n.equals(keepClient)) f.delete();
            if (keepBundled != null && n.startsWith("bundled-") && !n.equals(keepBundled)) f.delete();
        }
    }

    private static boolean isBad(String bad, String sha) {
        if (sha == null || sha.isEmpty() || bad.isEmpty()) return false;
        for (String s : bad.split(",")) if (s.equals(sha)) return true;
        return false;
    }

    private static int parseInt(String s) {
        try { return Integer.parseInt(s.trim()); } catch (Throwable t) { return 0; }
    }

    static Properties load(File dir) {
        Properties p = new Properties();
        File f = new File(dir, "state.properties");
        if (f.isFile()) {
            try (FileInputStream in = new FileInputStream(f)) {
                p.load(in);
            } catch (Throwable ignored) {}
        }
        return p;
    }

    static void save(File dir, Properties p) {
        File tmp = new File(dir, "state.tmp");
        try (FileOutputStream os = new FileOutputStream(tmp)) {
            p.store(os, null);
        } catch (Throwable t) {
            return;
        }
        tmp.renameTo(new File(dir, "state.properties"));
    }

    public static String sha256(File f) {
        try (InputStream in = new FileInputStream(f)) {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] buf = new byte[65536];
            int n;
            while ((n = in.read(buf)) > 0) md.update(buf, 0, n);
            return hex(md.digest());
        } catch (Throwable t) {
            return null;
        }
    }

    public static String hex(byte[] b) {
        StringBuilder sb = new StringBuilder(b.length * 2);
        for (byte x : b) sb.append(Character.forDigit((x >> 4) & 15, 16)).append(Character.forDigit(x & 15, 16));
        return sb.toString();
    }

    public static String readText(File f) {
        try (InputStream in = new FileInputStream(f)) {
            byte[] buf = new byte[256];
            int n = in.read(buf);
            return n > 0 ? new String(buf, 0, n, "UTF-8").trim() : "";
        } catch (Throwable t) {
            return "";
        }
    }

    static void copy(InputStream in, OutputStream os) throws java.io.IOException {
        byte[] buf = new byte[65536];
        int n;
        while ((n = in.read(buf)) > 0) os.write(buf, 0, n);
    }
}
