package com.sfp.privateclient;

import java.nio.charset.StandardCharsets;
import java.util.Locale;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/**
 * The login hash sent in place of the password (sfp_server.storage.login_prehash):
 * PBKDF2-HMAC-SHA1(password, "sfp-login-v1:" + lowercased username, 10000 rounds, 32 bytes), hex.
 * Implemented by hand so the password is always UTF-8 encoded (the platform PBKDF2 key spec takes chars).
 */
public final class SFPLoginHash {
    public static final String SALT_PREFIX = "sfp-login-v1:";
    public static final int ROUNDS = 10000;

    private SFPLoginHash() {}

    public static String prehash(String username, String password) {
        try {
            String user = username == null ? "" : username.trim().toLowerCase(Locale.ROOT);
            byte[] salt = (SALT_PREFIX + user).getBytes(StandardCharsets.UTF_8);
            byte[] pw = (password == null ? "" : password).getBytes(StandardCharsets.UTF_8);
            Mac mac = Mac.getInstance("HmacSHA1");
            // SecretKeySpec rejects an empty key; HMAC zero-pads keys, so one zero byte is the same key.
            mac.init(new SecretKeySpec(pw.length == 0 ? new byte[1] : pw, "HmacSHA1"));
            byte[] out = new byte[32];
            int pos = 0;
            for (int block = 1; pos < out.length; block++) {
                mac.update(salt);
                mac.update(new byte[] {(byte) (block >>> 24), (byte) (block >>> 16), (byte) (block >>> 8), (byte) block});
                byte[] u = mac.doFinal();
                byte[] t = u.clone();
                for (int i = 1; i < ROUNDS; i++) {
                    u = mac.doFinal(u);
                    for (int k = 0; k < t.length; k++) t[k] ^= u[k];
                }
                int n = Math.min(t.length, out.length - pos);
                System.arraycopy(t, 0, out, pos, n);
                pos += n;
            }
            StringBuilder sb = new StringBuilder(64);
            for (byte b : out) sb.append(Character.forDigit((b >> 4) & 15, 16)).append(Character.forDigit(b & 15, 16));
            return sb.toString();
        } catch (Exception e) {
            throw new IllegalStateException("login hash failed", e);
        }
    }
}
