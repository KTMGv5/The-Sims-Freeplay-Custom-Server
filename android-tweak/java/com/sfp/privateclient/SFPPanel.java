package com.sfp.privateclient;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.Dialog;
import android.content.DialogInterface;
import android.content.res.ColorStateList;
import android.graphics.Typeface;
import android.graphics.drawable.ColorDrawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.text.InputType;
import android.util.DisplayMetrics;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowManager;
import android.widget.EditText;
import android.widget.HorizontalScrollView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/**
 * The SFP panel: Home, Towns, Rewards (dev/admin), Account, Admin (admin) and Settings tabs.
 *
 * Opened by SFPPrivateClient.showControlPanel. Which tabs show is only cosmetic: the server checks
 * the account's role on every request. All of it runs on the main thread except run().
 */
public final class SFPPanel {
    private static final int BG = 0xFF0F172A, CARD = 0xFF1E293B, LINE = 0xFF334155;
    private static final int TEXT = 0xFFF1F5F9, DIM = 0xFF94A3B8;
    private static final int ACCENT = 0xFF0284C7, GOOD = 0xFF15803D, BAD = 0xFFB91C1C;
    private static final int OK_TEXT = 0xFF86EFAC, ERR_TEXT = 0xFFFCA5A5;
    private static final int ACT_TEST = 0, ACT_LOGIN = 1, ACT_REGISTER = 2, ACT_REDEEM = 3, ACT_REFRESH = 5;

    private static volatile String sRole = "";
    private static SFPPanel sOpen;
    private static String sTab = "Home";

    private final Activity act;
    private final Dialog dialog;
    private final TextView status;
    private final LinearLayout tabs;
    private final ScrollView scroll;
    private final LinearLayout body;
    private String builtFor = "";
    private JSONObject admin, towns;
    private boolean busy;

    /** Every account response passes through here (SFPPrivateClient.applyAccountJson). */
    public static void noteAccount(JSONObject res) {
        if (res == null) return;
        JSONObject acct = res.optJSONObject("account");
        String role = res.optString("role", acct == null ? "" : acct.optString("role", ""));
        if (role.isEmpty()) return;
        sRole = role;
        SFPClientBridge.MAIN.post(new Runnable() {
            @Override public void run() {
                if (sOpen != null && !sOpen.stateKey().equals(sOpen.builtFor)) sOpen.render();
            }
        });
    }

    public static void show(Activity a) {
        // A dialog on a closing screen throws BadTokenException
        if (a == null || a.isFinishing() || a.isDestroyed()) return;
        try {
            new SFPPanel(a);
        } catch (Throwable t) {
            android.util.Log.e("SFPPrivate", "panel", t);
        }
    }

    private SFPPanel(Activity a) {
        act = a;
        LinearLayout root = col();
        root.setPadding(dp(14), dp(12), dp(14), dp(12));
        root.setBackground(box(BG, 0xFF38BDF8, 16));
        // Takes the focus, so opening the panel doesn't raise the keyboard
        root.setFocusableInTouchMode(true);

        LinearLayout head = row();
        TextView title = text("SFP", 17, TEXT);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        head.addView(title);
        tabs = row();
        HorizontalScrollView tabScroll = new HorizontalScrollView(a);
        tabScroll.setHorizontalScrollBarEnabled(false);
        tabScroll.addView(tabs);
        LinearLayout.LayoutParams tlp = weight();
        tlp.leftMargin = dp(10);
        head.addView(tabScroll, tlp);
        head.addView(button("\u2715", LINE, new Runnable() {
            @Override public void run() { dialog.dismiss(); }
        }), new LinearLayout.LayoutParams(dp(40), dp(36)));
        root.addView(head);

        status = text("", 12.5f, OK_TEXT);
        status.setPadding(dp(10), dp(7), dp(10), dp(7));
        status.setBackground(box(CARD, 0, 9));
        root.addView(status, gap(8));

        body = col();
        scroll = new ScrollView(a);
        scroll.addView(body);
        root.addView(scroll, gap(4));

        dialog = new Dialog(a);
        dialog.requestWindowFeature(Window.FEATURE_NO_TITLE);
        dialog.setContentView(root);
        dialog.setCanceledOnTouchOutside(true);
        dialog.setOnDismissListener(new DialogInterface.OnDismissListener() {
            @Override public void onDismiss(DialogInterface d) {
                if (sOpen == SFPPanel.this) {
                    sOpen = null;
                    SFPClientBridge.setStatic("sActiveDialog", null);
                    SFPClientBridge.setStatic("sActiveServerInput", null);
                }
                // The game is waiting for a login it will not get
                if (!loggedIn()) SFPClientBridge.call("cancelPendingLogins", new Class<?>[0]);
            }
        });
        SFPClientBridge.setStatic("sActiveDialog", dialog);
        sOpen = this;
        if (!loggedIn()) sTab = "Account";
        render();
        dialog.show();
        Window w = dialog.getWindow();
        if (w != null) {
            DisplayMetrics m = a.getResources().getDisplayMetrics();
            w.setBackgroundDrawable(new ColorDrawable(0));
            w.setLayout(Math.min((int) (m.widthPixels * 0.9f), dp(600)), (int) (m.heightPixels * 0.92f));
            w.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE
                    | WindowManager.LayoutParams.SOFT_INPUT_STATE_HIDDEN);
        }
    }

    // ---- state -------------------------------------------------------------------------------

    private static boolean loggedIn() { return !SFPClientBridge.authToken().isEmpty(); }
    private static boolean isAdmin() { return loggedIn() && "admin".equals(sRole); }
    private static boolean isDev() { return isAdmin() || (loggedIn() && "dev".equals(sRole)); }
    private String stateKey() { return SFPClientBridge.authToken() + "|" + sRole; }

    private void say(String msg, boolean ok) {
        status.setTextColor(ok ? OK_TEXT : ERR_TEXT);
        status.setText(msg);
    }

    private void saySummary() {
        Object s = SFPClientBridge.call("buildSummaryText", new Class<?>[0]);
        say(s == null ? "" : s.toString().replace("snow_xmas", "Xmas snow").replace("daynight", "Day + night"), true);
    }

    private void render() {
        builtFor = stateKey();
        List<String> names = new ArrayList<>();
        names.add("Home");
        if (loggedIn()) names.add("Towns");
        if (isDev()) names.add("Rewards");
        names.add("Account");
        if (isAdmin()) names.add("Admin");
        names.add("Settings");
        if (!names.contains(sTab)) sTab = "Home";
        tabs.removeAllViews();
        for (final String n : names) {
            TextView b = button(n, n.equals(sTab) ? ACCENT : CARD, new Runnable() {
                @Override public void run() {
                    sTab = n;
                    towns = null; // the game may have uploaded since
                    render();
                }
            });
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, dp(36));
            lp.rightMargin = dp(6);
            tabs.addView(b, lp);
        }
        SFPClientBridge.setStatic("sActiveServerInput", null);
        body.removeAllViews();
        scroll.scrollTo(0, 0);
        saySummary();
        switch (sTab) {
            case "Towns": towns(); break;
            case "Rewards": rewards(); break;
            case "Account": account(); break;
            case "Admin": admin(); break;
            case "Settings": settings(); break;
            default: home();
        }
    }

    // ---- tabs --------------------------------------------------------------------------------

    private void home() {
        if (!loggedIn()) {
            note("Sign in to save your town online, earn Playtime Points and visit other players.");
            body.addView(buttons(button("Sign in", ACCENT, new Runnable() {
                @Override public void run() { sTab = "Account"; render(); }
            })), gap(8));
            return;
        }
        section("YOUR TOWN");
        stat("Signed in as", "@" + SFPClientBridge.staticString("sUsername"));
        stat("Playtime Points", SFPClientBridge.staticString("sPoints") + " PT  (+"
                + SFPClientBridge.staticString("sPpm") + " a minute)");
        stat("Players on your Party Boat", SFPClientBridge.staticString("sFriendCount"));
        String w = SFPClientBridge.staticString("sServerWeatherLabel");
        stat("Weather", w.isEmpty() ? "your local day and night" : pretty(w));
        body.addView(buttons(action("Refresh", ACCENT, ACT_REFRESH, null)), gap(10));
    }

    private void towns() {
        if (towns == null) {
            note("Loading\u2026");
            run("/private/towns", null, new Done() {
                @Override public void ok(JSONObject res) { }
            });
            return;
        }
        JSONObject mine = null, old = null;
        JSONArray cur = towns.optJSONArray("current");
        for (int i = 0; cur != null && i < cur.length(); i++) {
            JSONObject c = cur.optJSONObject(i);
            if (c != null && "v119".equals(c.optString("slot"))) mine = c;
            else if (c != null) old = c;
        }
        section("IN THE CLOUD FOR THIS GAME");
        if (mine == null) {
            note("No town yet. In the game, open Settings, then The Cloud, to upload it.");
        } else {
            body.addView(text(about(mine), 13.5f, TEXT), gap(4));
            if (mine.optBoolean("waiting")) {
                note("Ready to load: in the game, open Settings, then The Cloud, choose Resume Saved Game, and pick Cloud Save.");
            }
            final EditText name = input("Name for a copy", "", false);
            body.addView(name, gap(8));
            body.addView(buttons(button("Keep a copy of this town", GOOD, new Runnable() {
                @Override public void run() {
                    post("/private/towns/keep", json("slot", "v119", "name", name.getText().toString()));
                }
            })), gap(8));
        }
        if (old != null) {
            section("YOUR TOWN IN THE OLD GAME (5.26.1)");
            body.addView(text(about(old), 13.5f, TEXT), gap(4));
            body.addView(buttons(button("Use this town here", ACCENT, new Runnable() {
                @Override public void run() { useTown("your old-game town", json("slot", "v119", "from_slot", "ios")); }
            })), gap(8));
        }
        JSONArray list = towns.optJSONArray("towns");
        section("SAVED TOWNS");
        if (list == null || list.length() == 0) note("Copies you keep show up here. Playing never changes them.");
        for (int i = 0; list != null && i < list.length(); i++) {
            final JSONObject t = list.optJSONObject(i);
            if (t == null) continue;
            final String name = t.optString("name");
            LinearLayout r = row(), words = col();
            TextView title = text(name + (t.optBoolean("auto") ? "  (automatic copy)" : ""), 13.5f, TEXT);
            title.setTypeface(Typeface.DEFAULT_BOLD);
            words.addView(title);
            words.addView(text(about(t), 12, DIM));
            r.addView(words, weight());
            r.addView(button("Use", ACCENT, new Runnable() {
                @Override public void run() { useTown(name, json("slot", "v119", "town_id", t.optInt("id"))); }
            }), small());
            r.addView(button("Delete", LINE, new Runnable() {
                @Override public void run() {
                    confirm("Delete " + name + "?", "This copy can't be brought back.", "Delete", new Runnable() {
                        @Override public void run() { post("/private/towns/delete", json("town_id", t.optInt("id"))); }
                    });
                }
            }), small());
            body.addView(r, gap(10));
        }
    }

    private void useTown(String name, final JSONObject payload) {
        confirm("Switch to " + name + "?", "The town now in the Cloud is kept as a saved town. If you played since your last upload, "
                + "upload first (Settings, then The Cloud), or that progress is lost when you load the other town.",
                "Switch", new Runnable() {
                    @Override public void run() { post("/private/towns/load", payload); }
                });
    }

    private static String about(JSONObject t) {
        StringBuilder s = new StringBuilder();
        if (t.has("level")) {
            s.append("Level ").append(t.optInt("level")).append("  \u00b7  ").append(t.optInt("sim_count")).append(" Sims  \u00b7  \u00a7")
                    .append(String.format(java.util.Locale.US, "%,d", t.optLong("simoleons"))).append("  \u00b7  ");
        }
        long now = System.currentTimeMillis(), at = (long) (t.optDouble("created_at", t.optDouble("updated_at", 0)) * 1000);
        return s.append("ios".equals(t.optString("game")) ? "from the old game" : "from the current game").append("  \u00b7  ")
                // The phone's clock can be behind the server's
                .append(now - at < 60000 ? "just now" : android.text.format.DateUtils.getRelativeTimeSpanString(at)).toString();
    }

    private void rewards() {
        section("SPEND PLAYTIME POINTS");
        note("Delivered as an in-game gift. Reopen the game or the Store to collect it.");
        body.addView(buttons(action("\u00a7250K\n50 PT", GOOD, ACT_REDEEM, "simoleons_250k"),
                action("\u00a71M\n120 PT", GOOD, ACT_REDEEM, "simoleons_1m"),
                action("100 LP\n50 PT", GOOD, ACT_REDEEM, "lp_100")), gap(8));
        body.addView(buttons(action("500 LP\n150 PT", GOOD, ACT_REDEEM, "lp_500"),
                action("100 SP\n50 PT", GOOD, ACT_REDEEM, "sp_100"),
                action("500 SP\n150 PT", GOOD, ACT_REDEEM, "sp_500")), gap(8));
        body.addView(buttons(action("Mega Pack\n150 PT", ACCENT, ACT_REDEEM, "mega_pack"),
                action("Builder Vault\n250 PT", ACCENT, ACT_REDEEM, "builder_vault")), gap(8));
    }

    private void account() {
        if (!loggedIn()) {
            section("SIGN IN OR CREATE AN ACCOUNT");
            final EditText user = input("Username", SFPClientBridge.staticString("sUsername"), false);
            final EditText pass = input("Password", "", true);
            body.addView(user, gap(6));
            body.addView(pass, gap(8));
            body.addView(buttons(button("Sign in", ACCENT, new Runnable() {
                @Override public void run() { credentials(ACT_LOGIN, user, pass); }
            }), button("Create account", GOOD, new Runnable() {
                @Override public void run() { credentials(ACT_REGISTER, user, pass); }
            })), gap(10));
            return;
        }
        section("CHANGE PASSWORD");
        note("Signs you out on your other devices.");
        final EditText cur = input("Current password", "", true);
        final EditText next = input("New password", "", true);
        final EditText again = input("New password again", "", true);
        body.addView(cur, gap(6));
        body.addView(next, gap(8));
        body.addView(again, gap(8));
        body.addView(buttons(button("Change password", ACCENT, new Runnable() {
            @Override public void run() { changePassword(cur, next, again); }
        })), gap(10));
        section("SESSION");
        body.addView(buttons(button("Sign out", BAD, new Runnable() {
            @Override public void run() {
                confirm("Sign out?", "Your town stays on this device. Cloud saving stops until you sign in again.",
                        "Sign out", new Runnable() {
                            @Override public void run() {
                                sRole = "";
                                SFPClientBridge.call("clearSession", new Class<?>[0]);
                                render();
                            }
                        });
            }
        })), gap(6));
    }

    private void credentials(int action, EditText user, EditText pass) {
        String u = user.getText().toString().trim(), p = pass.getText().toString();
        if (u.isEmpty() || p.isEmpty()) {
            say("Enter a username and password.", false);
        } else if (action == ACT_REGISTER && p.length() < 4) {
            say("Use a password of at least 4 characters.", false);
        } else {
            start(action, u, p);
        }
    }

    private void changePassword(EditText cur, EditText next, EditText again) {
        final String c = cur.getText().toString(), n = next.getText().toString();
        if (c.isEmpty() || n.isEmpty()) {
            say("Fill in all three boxes.", false);
            return;
        }
        if (!n.equals(again.getText().toString())) {
            say("The new passwords don't match.", false);
            return;
        }
        if (n.length() < 6) {
            say("Use a new password of at least 6 characters.", false);
            return;
        }
        final String user = SFPClientBridge.staticString("sUsername");
        run("/private/password", new Body() {
            @Override public JSONObject make() throws Exception {
                return new JSONObject().put("current_password_prehash", SFPLoginHash.prehash(user, c))
                        .put("new_password_prehash", SFPLoginHash.prehash(user, n));
            }
        }, new Done() {
            @Override public void ok(JSONObject res) {
                // Stores the replacement session token
                SFPClientBridge.call("applyAccountJson", new Class<?>[] {JSONObject.class}, res);
                render();
                say(res.optString("message"), true);
            }
        });
    }

    private void settings() {
        section("SERVER");
        EditText url = input("http://fp.idobyte.com", SFPClientBridge.staticString("sServerUrl"), false);
        // startAction's "test" reads this box
        SFPClientBridge.setStatic("sActiveServerInput", url);
        body.addView(url, gap(6));
        body.addView(buttons(button("Save and test", ACCENT, new Runnable() {
            @Override public void run() {
                SFPClientBridge.call("syncServerUrlFromActiveInput", new Class<?>[0]);
                // Newer Android versions block home servers until the player allows local network access
                if (!SFPClientBridge.serverUrl().startsWith("https://" + SFPClientBridge.PUBLIC_HOST)) {
                    SFPClientBridge.call("requestLocalNetworkPermission",
                            new Class<?>[] {android.app.Activity.class, boolean.class}, act, true);
                }
                start(ACT_TEST, null, null);
            }
        }), button("Reset SFP button position", LINE, new Runnable() {
            @Override public void run() {
                SFPClientBridge.call("resetHudPosition", new Class<?>[0]);
                say("The SFP button is back in its default place.", true);
            }
        })), gap(8));
        SFPDiagnostics.addPanelSection(act, body);
    }

    // ---- admin -------------------------------------------------------------------------------

    private void admin() {
        if (admin == null) {
            note("Loading\u2026");
            run("/private/admin/state", null, new Done() {
                @Override public void ok(JSONObject res) { }
            });
            return;
        }
        JSONObject ww = obj(admin, "world_weather");
        final boolean on = ww.optBoolean("enabled");
        final String weather = ww.optString("weather", "auto"), time = ww.optString("time_of_day", "auto");

        section("WEATHER FOR EVERYONE");
        note("Players see a change the next time the game loads or checks in. Choosing one stops auto-rotate.");
        body.addView(choices(admin.optJSONArray("weather_modes"), on ? weather : "", new Pick() {
            @Override public void pick(String v) { setWeather(true, v, time); }
        }), gap(6));
        body.addView(choices(admin.optJSONArray("time_modes"), on ? time : "", new Pick() {
            @Override public void pick(String v) { setWeather(true, weather, v); }
        }), gap(6));
        final boolean rot = obj(admin, "rotate").optBoolean("enabled");
        body.addView(buttons(
                button("Server weather: " + (on ? "on" : "off"), on ? GOOD : LINE, new Runnable() {
                    @Override public void run() { setWeather(!on, weather, time); }
                }),
                button("Auto-rotate: " + (rot ? "on" : "off"), rot ? GOOD : LINE, new Runnable() {
                    @Override public void run() { post("/private/admin/rotate", json("enabled", !rot)); }
                }),
                button("Skip to next", LINE, new Runnable() {
                    @Override public void run() { post("/private/admin/rotate", json("skip", true)); }
                })), gap(8));

        section("EVENTS");
        JSONObject ev = admin.optJSONObject("active_event");
        if (ev != null) {
            final String title = ev.optString("title");
            stat("Running now", title + "  (" + ev.optString("pt_multiplier") + "x points)");
            body.addView(buttons(button("End event", BAD, new Runnable() {
                @Override public void run() {
                    confirm("End " + title + "?", "Bonus points stop and server weather turns off.", "End event", new Runnable() {
                        @Override public void run() { post("/private/admin/event", json("end", true)); }
                    });
                }
            })), gap(6));
        } else {
            JSONArray tpl = admin.optJSONArray("event_templates");
            for (int i = 0; tpl != null && i < tpl.length(); i++) {
                final JSONObject t = tpl.optJSONObject(i);
                if (t == null) continue;
                final String about = t.optString("pt_multiplier") + "x points for " + (int) t.optDouble("hours") + " hours";
                body.addView(buttons(button(t.optString("title") + "  \u00b7  " + about, CARD, new Runnable() {
                    @Override public void run() {
                        confirm("Start " + t.optString("title") + "?", about + ". Every player gets an announcement.",
                                "Start", new Runnable() {
                                    @Override public void run() { post("/private/admin/event", json("template", t.optString("id"))); }
                                });
                    }
                })), gap(6));
            }
        }

        section("ANNOUNCEMENT");
        final EditText msg = input("Message to every player", "", false);
        body.addView(msg, gap(6));
        body.addView(buttons(button("Send to everyone", ACCENT, new Runnable() {
            @Override public void run() {
                final String m = msg.getText().toString().trim();
                if (m.isEmpty()) {
                    say("Type a message first.", false);
                    return;
                }
                confirm("Send to everyone?", m, "Send", new Runnable() {
                    @Override public void run() { post("/private/admin/announce", json("body", m)); }
                });
            }
        })), gap(8));

        section("GIFT TO EVERYONE");
        body.addView(buttons(giftAll("\u00a7100K", "simoleons", 100000), giftAll("25 LP", "lifepoints", 25),
                giftAll("25 SP", "socialpoints", 25)), gap(6));

        JSONArray players = admin.optJSONArray("players");
        section("PLAYERS  \u00b7  " + admin.optInt("online") + " ONLINE");
        for (int i = 0; players != null && i < players.length(); i++) {
            final JSONObject p = players.optJSONObject(i);
            if (p == null) continue;
            LinearLayout r = row();
            TextView who = text((p.optBoolean("online") ? "\u25CF  " : "\u25CB  ") + "@" + p.optString("username")
                    + "   " + p.optInt("playtime_points") + " PT", 13, p.optBoolean("online") ? OK_TEXT : TEXT);
            r.addView(who, weight());
            r.addView(button("+100 PT", LINE, new Runnable() {
                @Override public void run() { post("/private/admin/points", json("account_id", p.optInt("account_id"), "delta", 100)); }
            }), small());
            if (p.optBoolean("has_town")) {
                r.addView(button("Gift \u00a7100K", LINE, new Runnable() {
                    @Override public void run() { post("/private/admin/gift", json("account_id", p.optInt("account_id"), "simoleons", 100000)); }
                }), small());
            }
            body.addView(r, gap(6));
        }
    }

    private TextView giftAll(final String label, final String key, final int amount) {
        return button(label, GOOD, new Runnable() {
            @Override public void run() {
                confirm("Send " + label + " to everyone?", "Every registered town gets this gift. It can't be taken back once collected.",
                        "Send gift", new Runnable() {
                            @Override public void run() { post("/private/admin/gift", json(key, amount)); }
                        });
            }
        });
    }

    private void setWeather(boolean on, String weather, String time) {
        post("/private/admin/weather", json("enabled", on, "weather", weather, "time_of_day", time));
    }

    private void post(String path, final JSONObject payload) {
        run(path, new Body() {
            @Override public JSONObject make() { return payload; }
        }, new Done() {
            @Override public void ok(JSONObject res) { }
        });
    }

    // ---- requests ----------------------------------------------------------------------------

    private interface Body { JSONObject make() throws Exception; }
    private interface Done { void ok(JSONObject res); }
    private interface Pick { void pick(String value); }

    private void start(int action, String a, String b) {
        say("Working\u2026", true);
        SFPClientBridge.call("startAction",
                new Class<?>[] {int.class, String.class, String.class, String.class, TextView.class}, action, a, b, null, status);
    }

    /** One request at a time, off the main thread; GET when `make` is null. */
    private void run(final String path, final Body make, final Done done) {
        if (busy) return;
        busy = true;
        say("Working\u2026", true);
        final String token = SFPClientBridge.authToken();
        new Thread(new Runnable() {
            @Override public void run() {
                JSONObject r;
                try {
                    r = SFPClientBridge.request(make == null ? "GET" : "POST", SFPClientBridge.serverUrl() + path,
                            make == null ? null : make.make(), token);
                } catch (Throwable t) {
                    r = null;
                }
                final JSONObject res = r;
                SFPClientBridge.MAIN.post(new Runnable() {
                    @Override public void run() {
                        busy = false;
                        // Closed, or signed out or in as someone else meanwhile
                        if (sOpen != SFPPanel.this || !token.equals(SFPClientBridge.authToken())) {
                            if (res != null && res.optBoolean("ok") && path.equals("/private/password")) done.ok(res);
                            return;
                        }
                        if (res == null || !res.optBoolean("ok")) {
                            String m = res == null ? "Couldn't reach the server." : res.optString("message", res.optString("error"));
                            say(m.isEmpty() ? "The server refused that." : m, false);
                            return;
                        }
                        if (res.has("event_templates")) {
                            admin = res;
                            if ("Admin".equals(sTab)) {
                                int y = scroll.getScrollY();
                                render();
                                scrollBack(y);
                            }
                        }
                        if (res.has("towns")) {
                            towns = res;
                            if ("Towns".equals(sTab)) {
                                int y = scroll.getScrollY();
                                render();
                                scrollBack(y);
                            }
                        }
                        String m = res.optString("message");
                        if (m.isEmpty()) saySummary(); else say(m, true);
                        done.ok(res);
                    }
                });
            }
        }, "sfp-panel").start();
    }

    private void scrollBack(final int y) {
        scroll.post(new Runnable() {
            @Override public void run() { scroll.scrollTo(0, y); }
        });
    }

    private static JSONObject json(Object... kv) {
        JSONObject o = new JSONObject();
        try {
            for (int i = 0; i + 1 < kv.length; i += 2) o.put((String) kv[i], kv[i + 1]);
        } catch (Exception ignored) {
        }
        return o;
    }

    private static JSONObject obj(JSONObject o, String k) {
        JSONObject v = o.optJSONObject(k);
        return v == null ? new JSONObject() : v;
    }

    // ---- views -------------------------------------------------------------------------------

    private int dp(float v) { return (int) (v * act.getResources().getDisplayMetrics().density + 0.5f); }

    private LinearLayout col() {
        LinearLayout l = new LinearLayout(act);
        l.setOrientation(LinearLayout.VERTICAL);
        return l;
    }

    private LinearLayout row() {
        LinearLayout l = new LinearLayout(act);
        l.setGravity(Gravity.CENTER_VERTICAL);
        return l;
    }

    private GradientDrawable box(int color, int stroke, float radius) {
        GradientDrawable g = new GradientDrawable();
        g.setColor(color);
        g.setCornerRadius(dp(radius));
        if (stroke != 0) g.setStroke(Math.max(1, dp(1)), stroke);
        return g;
    }

    private LinearLayout.LayoutParams gap(int top) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.topMargin = dp(top);
        return lp;
    }

    private LinearLayout.LayoutParams weight() {
        return new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
    }

    private LinearLayout.LayoutParams small() {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.leftMargin = dp(6);
        return lp;
    }

    private TextView text(String s, float size, int color) {
        TextView t = new TextView(act);
        t.setText(s);
        t.setTextSize(size);
        t.setTextColor(color);
        return t;
    }

    private void section(String s) {
        TextView t = text(s, 11, 0xFF38BDF8);
        t.setTypeface(Typeface.DEFAULT_BOLD);
        body.addView(t, gap(14));
    }

    private void note(String s) { body.addView(text(s, 12, DIM), gap(4)); }

    private void stat(String k, String v) {
        LinearLayout r = row();
        r.addView(text(k, 13, DIM), weight());
        TextView t = text(v, 13.5f, TEXT);
        t.setTypeface(Typeface.DEFAULT_BOLD);
        r.addView(t);
        body.addView(r, gap(6));
    }

    private EditText input(String hint, String value, boolean secret) {
        EditText e = new EditText(act);
        e.setHint(hint);
        e.setText(value);
        e.setTextSize(14);
        e.setTextColor(TEXT);
        e.setHintTextColor(0xFF64748B);
        e.setSingleLine(true);
        e.setInputType(InputType.TYPE_CLASS_TEXT | (secret ? InputType.TYPE_TEXT_VARIATION_PASSWORD
                : "Message to every player".equals(hint) ? InputType.TYPE_TEXT_FLAG_CAP_SENTENCES
                : InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS));
        // Landscape keyboards otherwise cover the whole screen with their own text box
        e.setImeOptions(android.view.inputmethod.EditorInfo.IME_FLAG_NO_EXTRACT_UI);
        e.setPadding(dp(12), dp(9), dp(12), dp(9));
        e.setBackground(box(CARD, LINE, 9));
        return e;
    }

    private TextView button(String label, int color, final Runnable onTap) {
        TextView b = text(label, 13, TEXT);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setGravity(Gravity.CENTER);
        b.setPadding(dp(12), dp(8), dp(12), dp(8));
        b.setMinHeight(dp(36));
        b.setBackground(new RippleDrawable(ColorStateList.valueOf(0x40FFFFFF), box(color, 0, 9), null));
        b.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { onTap.run(); }
        });
        return b;
    }

    private TextView action(String label, int color, final int action, final String key) {
        return button(label, color, new Runnable() {
            @Override public void run() { start(action, key, null); }
        });
    }

    private LinearLayout buttons(TextView... bs) {
        LinearLayout r = row();
        for (int i = 0; i < bs.length; i++) {
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 1f);
            if (i > 0) lp.leftMargin = dp(8);
            r.addView(bs[i], lp);
        }
        return r;
    }

    private LinearLayout choices(JSONArray values, String selected, final Pick pick) {
        List<TextView> out = new ArrayList<>();
        for (int i = 0; values != null && i < values.length(); i++) {
            final String v = values.optString(i);
            TextView b = button(pretty(v), v.equals(selected) ? ACCENT : CARD, new Runnable() {
                @Override public void run() { pick.pick(v); }
            });
            b.setPadding(dp(4), dp(8), dp(4), dp(8));
            out.add(b);
        }
        return buttons(out.toArray(new TextView[0]));
    }

    static String pretty(String v) {
        String s = v.replace("snow_xmas", "Xmas snow").replace("daynight", "Day + night").replace('_', ' ');
        return s.isEmpty() ? s : Character.toUpperCase(s.charAt(0)) + s.substring(1);
    }

    private void confirm(String title, String message, String yes, final Runnable onYes) {
        new AlertDialog.Builder(act).setTitle(title).setMessage(message)
                .setNegativeButton("Cancel", null)
                .setPositiveButton(yes, new DialogInterface.OnClickListener() {
                    @Override public void onClick(DialogInterface d, int w) { onYes.run(); }
                }).show();
    }
}
