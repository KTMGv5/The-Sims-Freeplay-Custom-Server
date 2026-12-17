#!/usr/bin/env bash
# Cross-compile the iOS 8.0+ / armv7 tweaks (`SFPPrivateCore.dylib` + `SFPPrivateAddons.dylib`)
# and package Cydia Substrate `.deb` bundles.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
OUT_DIR="${1:-$PROJECT_ROOT/data/tweak}"
VER="2.6.14"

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

mkdir -p "$OUT_DIR"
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

echo "[1/4] Compiling SFPPrivateCore.m -> armv7 iOS 8.0+ dylib ($VER)..."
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
  -DSFP_TWEAK_VERSION="\"$VER\"" \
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

echo "[2/4] Packaging Core Cydia Substrate .deb..."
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

echo "[3/4] Compiling SFPPrivateAddons.m -> armv7 iOS 8.0+ dylib ($VER)..."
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
  -DSFP_TWEAK_VERSION="\"$VER\"" \
  -framework Foundation \
  -framework UIKit \
  -framework CoreGraphics \
  -framework QuartzCore \
  -framework CoreFoundation \
  -framework CFNetwork \
  -framework OpenGLES \
  -o "$ADDONS_DYLIB" \
  "$SCRIPT_DIR/SFPPrivateAddons.m"

"$LDID" -S "$ADDONS_DYLIB"
cp "$SCRIPT_DIR/SFPPrivateAddons.plist" "$ADDONS_PLIST"

echo "[4/4] Packaging Addons Cydia Substrate .deb + compatibility aliases..."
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
Description: Essential game fixes for SFP Private Core (iOS 8.0+): train station / town map crash fix, park animation crash guard, server world weather, and weather skies on the town map.
Maintainer: SFP Private Server
Author: SFP Private Server
Section: Tweaks
Depends: mobilesubstrate, com.sfp.private.core (>= $VER), firmware (>= 8.0)
Conflicts: com.sfp.plugin.quicktown, com.sfp.plugin.freecam, com.sfp.plugin.atmosphere, com.sfp.plugin.buildqol, com.sfp.plugin.soundpack
EOF

dpkg-deb -Zgzip --root-owner-group -b "$ADDONS_STAGE" "$ADDONS_DEB"

# Legacy path aliases so existing /tweak/sfp-private.deb links keep working cleanly
cp "$CORE_DEB" "$COMPAT_DEB"
cp "$CORE_DYLIB" "$COMPAT_DYLIB"
cp "$CORE_PLIST" "$COMPAT_PLIST"

# Also build experimental iOS 5.1.1-7.1.2 all-in-one legacy .deb when present
if [ -x "$SCRIPT_DIR/legacy/build_legacy.sh" ]; then
  bash "$SCRIPT_DIR/legacy/build_legacy.sh" "$OUT_DIR"
fi

echo "=== Build complete ($VER) ==="
ls -lh "$CORE_DYLIB" "$CORE_DEB" "$ADDONS_DYLIB" "$ADDONS_DEB" "$COMPAT_DEB"
for dy in "$CORE_DYLIB" "$ADDONS_DYLIB"; do
  file "$dy"
  "$TOOLCHAIN/bin/otool" -L "$dy"
  "$TOOLCHAIN/bin/otool" -l "$dy" | grep -A3 LC_VERSION_MIN
done
