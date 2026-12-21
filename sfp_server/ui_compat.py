"""Adaptive UI capability detection for legacy iOS/Android vs modern browsers."""

from __future__ import annotations

import re
from typing import Any

_IOS_RE = re.compile(r"(?:iPhone|iPad|iPod|CPU (?:iPhone )?OS)", re.I)
_IOS_VER_RE = re.compile(r"OS\s+(\d+)_", re.I)
_ANDROID_RE = re.compile(r"Android", re.I)
_ANDROID_VER_RE = re.compile(r"Android\s+(\d+)", re.I)
_CHROME_VER_RE = re.compile(r"(?:Chrome|CriOS)/(\d+)", re.I)
_FIREFOX_VER_RE = re.compile(r"Firefox/(\d+)", re.I)
_SAFARI_VER_RE = re.compile(r"Version/(\d+)", re.I)
_TRIDENT_RE = re.compile(r"(?:MSIE\s|Trident/)", re.I)

# Pure-ES5 <head> bootstrap for /tweak. /admin (ui.html) and /vpn (portal.html) carry their own copies.
UI_HEAD_BOOTSTRAP_SCRIPT = """<script>
(function() {
  var doc = document.documentElement;
  var mode = doc.getAttribute("data-ui-mode") || "modern";
  var plat = doc.getAttribute("data-platform") || "desktop";
  var forced = "";
  try {
    var m = /[?&]ui=(classic|modern)(?:&|$)/i.exec(window.location.search || "");
    if (m) {
      forced = m[1].toLowerCase();
      try { window.localStorage.setItem("sfp_ui_mode", forced); } catch (e1) {}
    } else {
      try {
        var saved = window.localStorage.getItem("sfp_ui_mode");
        if (saved === "classic" || saved === "modern") forced = saved;
      } catch (e2) {}
    }
  } catch (e0) {}

  if (forced) {
    mode = forced;
  } else if (mode !== "classic") {
    var hasModern = !!(
      window.CSS &&
      typeof window.CSS.supports === "function" &&
      window.CSS.supports("display", "grid") &&
      window.CSS.supports("color", "var(--x)") &&
      window.CSS.supports("gap", "1px") &&
      typeof window.fetch === "function"
    );
    if (!hasModern) mode = "classic";
  }

  doc.setAttribute("data-ui-mode", mode);
  doc.setAttribute("data-platform", plat);
  doc.className = "ui-" + mode + " plat-" + plat;

  window.sfpGetUiMode = function() {
    return doc.getAttribute("data-ui-mode") || "modern";
  };

  window.sfpToggleUiMode = function() {
    var next = (window.sfpGetUiMode() === "classic") ? "modern" : "classic";
    try { window.localStorage.setItem("sfp_ui_mode", next); } catch (e3) {}
    doc.setAttribute("data-ui-mode", next);
    doc.className = "ui-" + next + " plat-" + plat;
    if (typeof window.sfpSyncUiToggleButton === "function") {
      window.sfpSyncUiToggleButton();
    }
  };

  window.sfpSyncUiToggleButton = function() {
    var btn = document.getElementById("ui-mode-toggle");
    if (!btn) return;
    var cur = window.sfpGetUiMode();
    btn.textContent = (cur === "classic") ? "Switch to Modern UI" : "Switch to Classic UI";
  };

  window.sfpCopyText = function(text, label) {
    var val = String(text == null ? "" : text);
    var notify = function(ok) {
      var msg = ok ? ("Copied " + (label || "value")) : ("Copy failed — select manually: " + val);
      if (typeof window.toast === "function") window.toast(msg, !ok);
      else if (typeof window.showToast === "function") window.showToast(msg, !ok);
    };
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function" && window.isSecureContext) {
      navigator.clipboard.writeText(val).then(function() { notify(true); }, function() { fallback(); });
      return;
    }
    fallback();
    function fallback() {
      var ta = document.createElement("textarea");
      ta.value = val;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.top = "0";
      ta.style.left = "-9999px";
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      try { ta.setSelectionRange(0, val.length); } catch (e4) {}
      var ok = false;
      try { ok = document.execCommand("copy"); } catch (e5) { ok = false; }
      document.body.removeChild(ta);
      notify(ok);
    }
  };
})();
</script>"""


def detect_client_profile(user_agent: str, ui_override: str | None = None) -> dict[str, Any]:
    """Classify browser platform and whether to serve Classic (legacy) or Modern UI."""
    ua = user_agent or ""
    if _ANDROID_RE.search(ua):
        platform = "android"
    elif _IOS_RE.search(ua):
        platform = "ios"
    else:
        platform = "desktop"

    legacy = False
    if _TRIDENT_RE.search(ua):
        legacy = True
    elif platform == "ios":
        m = _IOS_VER_RE.search(ua)
        if m and int(m.group(1)) < 13:
            legacy = True
    elif platform == "android":
        m = _ANDROID_VER_RE.search(ua)
        if m and int(m.group(1)) < 9:
            legacy = True

    if not legacy:
        cm = _CHROME_VER_RE.search(ua)
        if cm and int(cm.group(1)) < 66:
            legacy = True
        else:
            fm = _FIREFOX_VER_RE.search(ua)
            if fm and int(fm.group(1)) < 63:
                legacy = True
            elif not cm and "Edg" not in ua and platform != "android":
                sm = _SAFARI_VER_RE.search(ua)
                if sm and int(sm.group(1)) < 12:
                    legacy = True

    ov = (ui_override or "").strip().lower()
    if ov == "classic":
        legacy = True
    elif ov == "modern":
        legacy = False

    mode = "classic" if legacy else "modern"
    return {
        "platform": platform,
        "mode": mode,
        "legacy": legacy,
        "html_class": f"ui-{mode} plat-{platform}",
    }


def apply_ui_classes(
    html_text: str,
    user_agent: str,
    ui_override: str | None = None,
) -> str:
    """Inject server-detected UI mode and platform attributes onto `<html lang="en">`."""
    prof = detect_client_profile(user_agent, ui_override)
    attrs = (
        f'<html lang="en" class="{prof["html_class"]}" '
        f'data-ui-mode="{prof["mode"]}" data-platform="{prof["platform"]}">'
    )
    if '<html lang="en">' in html_text:
        return html_text.replace('<html lang="en">', attrs, 1)
    return re.sub(r"<html\b[^>]*>", attrs, html_text, count=1)
