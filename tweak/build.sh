#!/usr/bin/env bash
# Cross-compile modular iOS 8.0+ / armv7 tweaks (`SFPPrivateCore.dylib` + `SFPPrivateAddons.dylib` + dynamic plugins)
# and package Cydia Substrate `.deb` bundles.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
OUT_DIR="${1:-$PROJECT_ROOT/data/tweak}"
PLUGINS_OUT_DIR="${2:-$PROJECT_ROOT/data/plugins}"
VER="2.5.4"

THEOS="${THEOS:-$HOME/theos}"
TOOLCHAIN="$THEOS/toolchain/linux/iphone"
SDK="$THEOS/sdks/iPhoneOS9.3.sdk"
LDID="$THEOS/bin/ldid"

if [ ! -x "$TOOLCHAIN/bin/clang" ]; then
  echo "ERROR: iOS clang toolchain not found at $TOOLCHAIN/bin/clang" >&2
  exit 1
fi
if [ ! -d "$SDK" ]; then
  echo "ERROR: iPhoneOS9.3.sdk not found at $SDK" >&2
  exit 1
fi

export LD_LIBRARY_PATH="$TOOLCHAIN/compat_lib:$TOOLCHAIN/lib:${LD_LIBRARY_PATH:-}"
export PATH="$TOOLCHAIN/bin:$THEOS/bin:$PATH"

mkdir -p "$OUT_DIR" "$PLUGINS_OUT_DIR" "$PLUGINS_OUT_DIR/music"
BUILD_TMP="$(mktemp -d)"
trap 'rm -rf "$BUILD_TMP"' EXIT

CORE_DYLIB="$OUT_DIR/SFPPrivateCore.dylib"
CORE_PLIST="$OUT_DIR/SFPPrivateCore.plist"
CORE_DEB="$OUT_DIR/sfp-private-core.deb"

ADDONS_DYLIB="$OUT_DIR/SFPPrivateAddons.dylib"
ADDONS_PLIST="$OUT_DIR/SFPPrivateAddons.plist"
ADDONS_DEB="$OUT_DIR/sfp-private-addons.deb"

COMPAT_DYLIB="$OUT_DIR/SFPPrivate.dylib"
COMPAT_PLIST="$OUT_DIR/SFPPrivate.plist"
COMPAT_DEB="$OUT_DIR/sfp-private.deb"

echo "[1/5] Compiling SFPPrivateCore.m -> armv7 iOS 8.0+ dylib ($VER)..."
"$TOOLCHAIN/bin/clang" \
  -target armv7-apple-ios8.0 \
  -isysroot "$SDK" \
  -B "$TOOLCHAIN/bin" \
  -dynamiclib \
  -fno-objc-arc \
  -ObjC \
  -O2 \
  -fno-optimize-sibling-calls \
  -Wall -Wno-deprecated-declarations \
  -install_name /Library/MobileSubstrate/DynamicLibraries/SFPPrivateCore.dylib \
  -compatibility_version 1.0.0 \
  -current_version "$VER" \
  -framework Foundation \
  -framework UIKit \
  -framework CoreGraphics \
  -framework QuartzCore \
  -framework CFNetwork \
  -framework StoreKit \
  -framework GameKit \
  -o "$CORE_DYLIB" \
  "$SCRIPT_DIR/SFPPrivateCore.m"

"$LDID" -S "$CORE_DYLIB"
cp "$SCRIPT_DIR/SFPPrivateCore.plist" "$CORE_PLIST"

echo "[2/5] Packaging Core Cydia Substrate .deb..."
CORE_STAGE="$BUILD_TMP/core"
mkdir -p "$CORE_STAGE/DEBIAN" "$CORE_STAGE/Library/MobileSubstrate/DynamicLibraries"
cp "$CORE_DYLIB" "$CORE_STAGE/Library/MobileSubstrate/DynamicLibraries/SFPPrivateCore.dylib"
cp "$CORE_PLIST" "$CORE_STAGE/Library/MobileSubstrate/DynamicLibraries/SFPPrivateCore.plist"
chmod 0755 "$CORE_STAGE/Library/MobileSubstrate/DynamicLibraries/SFPPrivateCore.dylib"
chmod 0644 "$CORE_STAGE/Library/MobileSubstrate/DynamicLibraries/SFPPrivateCore.plist"

cat > "$CORE_STAGE/DEBIAN/control" <<EOF
Package: com.sfp.private.core
Name: Sims FreePlay Private Core
Version: $VER
Architecture: iphoneos-arm
Description: Stable Core for The Sims FreePlay v5.26.1 Private Server (iOS 8.0+): Private Login, RBAC, In-Game Mod Catalog, Dynamic Plugin Loader, Playtime Store, Party Boat neighbors, DataPush Full-DLC unlock, Crash Reporter, and Addon Host API v4.
Maintainer: SFP Private Server
Author: SFP Private Server
Section: Tweaks
Replaces: com.sfp.private
Conflicts: com.sfp.private
Depends: mobilesubstrate, firmware (>= 8.0)
EOF

dpkg-deb -Zgzip --root-owner-group -b "$CORE_STAGE" "$CORE_DEB"

echo "[3/5] Compiling SFPPrivateAddons.m -> armv7 iOS 8.0+ dylib ($VER)..."
"$TOOLCHAIN/bin/clang" \
  -target armv7-apple-ios8.0 \
  -isysroot "$SDK" \
  -B "$TOOLCHAIN/bin" \
  -dynamiclib \
  -fno-objc-arc \
  -ObjC \
  -O2 \
  -fno-optimize-sibling-calls \
  -Wall -Wno-deprecated-declarations \
  -install_name /Library/MobileSubstrate/DynamicLibraries/SFPPrivateAddons.dylib \
  -compatibility_version 1.0.0 \
  -current_version "$VER" \
  -framework Foundation \
  -framework UIKit \
  -framework CoreGraphics \
  -framework QuartzCore \
  -framework CoreFoundation \
  -o "$ADDONS_DYLIB" \
  "$SCRIPT_DIR/SFPPrivateAddons.m"

"$LDID" -S "$ADDONS_DYLIB"
cp "$SCRIPT_DIR/SFPPrivateAddons.plist" "$ADDONS_PLIST"

echo "[4/5] Packaging Addons Cydia Substrate .deb + compatibility aliases..."
ADDONS_STAGE="$BUILD_TMP/addons"
mkdir -p "$ADDONS_STAGE/DEBIAN" "$ADDONS_STAGE/Library/MobileSubstrate/DynamicLibraries"
cp "$ADDONS_DYLIB" "$ADDONS_STAGE/Library/MobileSubstrate/DynamicLibraries/SFPPrivateAddons.dylib"
cp "$ADDONS_PLIST" "$ADDONS_STAGE/Library/MobileSubstrate/DynamicLibraries/SFPPrivateAddons.plist"
chmod 0755 "$ADDONS_STAGE/Library/MobileSubstrate/DynamicLibraries/SFPPrivateAddons.dylib"
chmod 0644 "$ADDONS_STAGE/Library/MobileSubstrate/DynamicLibraries/SFPPrivateAddons.plist"

cat > "$ADDONS_STAGE/DEBIAN/control" <<EOF
Package: com.sfp.private.addons
Name: Sims FreePlay Private Addons
Version: $VER
Architecture: iphoneos-arm
Description: Modular Addons for SFP Private Core (iOS 8.0+): Server Weather sync, 60 FPS unlock, Live Perf Graph, Engine Bridge API v4, Opt-in GL Scale/Turbo/VRAM Saver, and Dev Lab I/O & Engine Manipulator (Dev/Admin).
Maintainer: SFP Private Server
Author: SFP Private Server
Section: Tweaks
Depends: mobilesubstrate, com.sfp.private.core (>= $VER), firmware (>= 8.0)
EOF

dpkg-deb -Zgzip --root-owner-group -b "$ADDONS_STAGE" "$ADDONS_DEB"

build_dynamic_plugin() {
  local base="$1"
  local pkg_id="$2"
  local pkg_name="$3"
  local deb_name="$4"
  local extra_fw="$5"
  local desc="$6"

  local src_m="$SCRIPT_DIR/plugins/${base}.m"
  local src_plist="$SCRIPT_DIR/plugins/${base}.plist"
  local out_dylib="$PLUGINS_OUT_DIR/${base}.dylib"
  local out_plist="$PLUGINS_OUT_DIR/${base}.plist"
  local out_deb="$PLUGINS_OUT_DIR/${deb_name}"
  local fw_flags=()
  if [ -n "$extra_fw" ]; then
    for fw in $extra_fw; do
      fw_flags+=(-framework "$fw")
    done
  fi

  "$TOOLCHAIN/bin/clang" \
    -target armv7-apple-ios8.0 \
    -isysroot "$SDK" \
    -B "$TOOLCHAIN/bin" \
    -dynamiclib \
    -fno-objc-arc \
    -ObjC \
    -O2 \
    -fno-optimize-sibling-calls \
    -Wall -Wno-deprecated-declarations \
    -install_name "/Library/Application Support/SFPPlugins/${base}.dylib" \
    -compatibility_version 1.0.0 \
    -current_version "$VER" \
    -framework Foundation \
    -framework UIKit \
    -framework CoreGraphics \
    -framework QuartzCore \
    "${fw_flags[@]}" \
    -o "$out_dylib" \
    "$src_m"

  "$LDID" -S "$out_dylib"
  cp "$src_plist" "$out_plist"

  local stage="$BUILD_TMP/$base"
  mkdir -p "$stage/DEBIAN" "$stage/Library/Application Support/SFPPlugins"
  cp "$out_dylib" "$stage/Library/Application Support/SFPPlugins/${base}.dylib"
  cp "$out_plist" "$stage/Library/Application Support/SFPPlugins/${base}.plist"
  chmod 0755 "$stage/Library/Application Support/SFPPlugins/${base}.dylib"
  chmod 0644 "$stage/Library/Application Support/SFPPlugins/${base}.plist"

  cat > "$stage/DEBIAN/control" <<EOF
Package: $pkg_id
Name: $pkg_name
Version: $VER
Architecture: iphoneos-arm
Description: $desc
Maintainer: SFP Private Server
Author: SFP Private Server
Section: Tweaks
Depends: com.sfp.private.core (>= $VER), firmware (>= 8.0)
EOF

  dpkg-deb -Zgzip --root-owner-group -b "$stage" "$out_deb"
}

echo "[5/5] Compiling & packaging 5 dynamic iOS plugins..."
build_dynamic_plugin "SFPQuickTownPlugin" "com.sfp.plugin.quicktown" "Quick Town Utilities" "sfp-plugin-quicktown.deb" "" "1-tap World Sync and Role/Server HUD in Mods & Perf."
build_dynamic_plugin "SFPFreeCamPlugin" "com.sfp.plugin.freecam" "FreeCam & Street-Level Camera" "sfp-plugin-freecam.deb" "" "Unlocks street-level zoom, drone town overview, cinematic FOV presets, and live zoom/FOV steppers."
build_dynamic_plugin "SFPAtmospherePlugin" "com.sfp.plugin.atmosphere" "Atmosphere & Shader Styler" "sfp-plugin-atmosphere.deb" "" "8 v119-inspired lighting/weather presets, colorblind filters, and shader reload."
build_dynamic_plugin "SFPBuildQoLPlugin" "com.sfp.plugin.buildqol" "Build Mode & Town QoL" "sfp-plugin-buildqol.deb" "" "Build-mode ultra-zoom, Lucky Spin Auto-Spin, 1-tap Clear New Badges & Tutorials (+ Dev CAS override for Dev/Admin)."
build_dynamic_plugin "SFPSoundPackPlugin" "com.sfp.plugin.soundpack" "Live Server Stream & Jukebox" "sfp-plugin-soundpack.deb" "AVFoundation CoreMedia CFNetwork" "Live HTTP 206 CoreAudio streaming of 39 exported v119 tracks + local jukebox and Game Music Override."

# Legacy path aliases so existing /tweak/sfp-private.deb links keep working cleanly
cp "$CORE_DEB" "$COMPAT_DEB"
cp "$CORE_DYLIB" "$COMPAT_DYLIB"
cp "$CORE_PLIST" "$COMPAT_PLIST"

# Also build experimental iOS 5.1.1-7.1.2 all-in-one legacy .deb when present
if [ -x "$SCRIPT_DIR/legacy/build_legacy.sh" ]; then
  bash "$SCRIPT_DIR/legacy/build_legacy.sh" "$OUT_DIR"
fi

echo "=== Build complete ($VER) ==="
ls -lh "$CORE_DYLIB" "$CORE_DEB" "$ADDONS_DYLIB" "$ADDONS_DEB" "$COMPAT_DEB" "$PLUGINS_OUT_DIR"/*.deb "$PLUGINS_OUT_DIR"/*.dylib
for dy in "$CORE_DYLIB" "$ADDONS_DYLIB" "$PLUGINS_OUT_DIR"/*.dylib; do
  file "$dy"
  "$TOOLCHAIN/bin/otool" -L "$dy"
  "$TOOLCHAIN/bin/otool" -l "$dy" | grep -A3 LC_VERSION_MIN
done
