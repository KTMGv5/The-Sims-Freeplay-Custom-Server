package com.sfp.privateclient;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.DialogInterface;
import android.view.Gravity;
import android.widget.CompoundButton;
import android.widget.LinearLayout;
import android.widget.Switch;
import android.widget.TextView;

import org.json.JSONObject;

import java.io.File;

/**
 * Opt-in crash reports, like iOS Core: off until the player agrees (asked once after sign-in, or
 * the switch in the SFP panel). Turning it off tells the server, which deletes what was sent.
 * The choice is a flag file so SFPCrashReporter's upload thread can read it without a Context.
 */
public final class SFPDiagnostics {
    static final String FLAG_ON = "sfp_diag_consent";
    static final String FLAG_ASKED = "sfp_diag_asked";
    static final String PENDING_CRASH = "sfp_crash_pending.txt";
    private static volatile boolean sAsking;

    private SFPDiagnostics() {}

    /** Read by SFPCrashReporter before uploading. */
    public static boolean isEnabled(File filesDir) {
        return filesDir != null && new File(filesDir, FLAG_ON).isFile();
    }

    public static void setEnabled(Context ctx, final boolean on) {
        final File dir = ctx.getApplicationContext().getFilesDir();
        touch(new File(dir, FLAG_ASKED), true);
        touch(new File(dir, FLAG_ON), on);
        if (!on) new File(dir, PENDING_CRASH).delete();
        final String base = SFPClientBridge.serverUrl();
        final String token = SFPClientBridge.authToken();
        if (base.isEmpty() || token.isEmpty()) return;
        new Thread(new Runnable() {
            @Override public void run() {
                try {
                    JSONObject body = new JSONObject();
                    body.put("enabled", on);
                    body.put("tweak_version", "android-" + SFPBuildInfo.BUILD_LABEL);
                    SFPClientBridge.httpJson("POST", base + "/private/diagnostics/consent", body, token);
                } catch (Throwable ignored) {
                }
            }
        }, "sfp-consent").start();
    }

    /** Called from onActivityResume: asks once, after the player has signed in. */
    public static void maybeAsk(final Activity a) {
        if (a == null || sAsking || a.isFinishing()) return;
        File dir = a.getFilesDir();
        if (new File(dir, FLAG_ASKED).isFile() || SFPClientBridge.authToken().isEmpty()) return;
        sAsking = true;
        try {
            new AlertDialog.Builder(a)
                    .setTitle("Help fix crashes?")
                    .setMessage("Send crash reports to the SFP server when the game crashes. They are linked to "
                            + "your account, kept up to 30 days and only used to fix bugs. You can turn this off "
                            + "any time in the SFP panel, which deletes what was sent.")
                    .setPositiveButton("Send Reports", new DialogInterface.OnClickListener() {
                        @Override public void onClick(DialogInterface d, int w) { setEnabled(a, true); }
                    })
                    .setNegativeButton("No Thanks", new DialogInterface.OnClickListener() {
                        @Override public void onClick(DialogInterface d, int w) { setEnabled(a, false); }
                    })
                    .setOnDismissListener(new DialogInterface.OnDismissListener() {
                        @Override public void onDismiss(DialogInterface d) { sAsking = false; }
                    })
                    .setCancelable(false)
                    .show();
        } catch (Throwable t) {
            sAsking = false;
        }
    }

    /** Appended to the SFP panel body by SFPPrivateClient.showControlPanel. */
    public static void addPanelSection(final Context ctx, LinearLayout body) {
        try {
            Object label = SFPClientBridge.call("makeSectionLabel", new Class<?>[] {Context.class, String.class},
                    ctx, "DIAGNOSTICS");
            if (label instanceof TextView) body.addView((TextView) label);

            LinearLayout row = new LinearLayout(ctx);
            row.setOrientation(LinearLayout.HORIZONTAL);
            row.setGravity(Gravity.CENTER_VERTICAL);

            LinearLayout texts = new LinearLayout(ctx);
            texts.setOrientation(LinearLayout.VERTICAL);
            TextView title = new TextView(ctx);
            title.setText("Send crash reports");
            title.setTextColor(0xFFE2E8F0);
            title.setTextSize(13f);
            texts.addView(title);
            TextView sub = new TextView(ctx);
            sub.setText("Linked to your account, kept up to 30 days. Turning it off deletes what was sent.");
            sub.setTextColor(0xFF94A3B8);
            sub.setTextSize(11f);
            texts.addView(sub);
            row.addView(texts, new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));

            Switch sw = new Switch(ctx);
            sw.setChecked(isEnabled(ctx.getFilesDir()));
            sw.setOnCheckedChangeListener(new CompoundButton.OnCheckedChangeListener() {
                @Override public void onCheckedChanged(CompoundButton b, boolean on) { setEnabled(ctx, on); }
            });
            row.addView(sw, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT));
            body.addView(row);

            TextView build = new TextView(ctx);
            build.setText(SFPUpdater.describe());
            build.setTextColor(0xFF64748B);
            build.setTextSize(10f);
            build.setPadding(0, 12, 0, 0);
            body.addView(build);
        } catch (Throwable ignored) {
        }
    }

    private static void touch(File f, boolean present) {
        try {
            if (present) {
                if (!f.isFile()) new java.io.FileOutputStream(f).close();
            } else {
                f.delete();
            }
        } catch (Throwable ignored) {
        }
    }
}
