#!/usr/bin/env bash
# Experimental legacy iOS 5.1.1-7.1.2 all-in-one tweak builder (`armv7-apple-ios5.1`).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
OUT_DIR="${1:-$PROJECT_ROOT/data/tweak}"
LEGACY_VER="1.9.2"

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

LEGACY_DYLIB="$OUT_DIR/SFPPrivateLegacy.dylib"
LEGACY_PLIST="$OUT_DIR/SFPPrivateLegacy.plist"
LEGACY_DEB="$OUT_DIR/sfp-private-ios5-7-legacy.deb"

# iOS 5 exports NSObject from CoreFoundation, iOS 6+ from libobjc (CoreFoundation still re-exports
# it). The 9.3 SDK only lists libobjc, and a library linked that way does not load on iOS 5 at all.
# Link against a CoreFoundation stub that lists NSObject, placed first, like the game binary does.
CF_STUB="$BUILD_TMP/stub/CoreFoundation.framework"
mkdir -p "$CF_STUB"
ln -s "$SDK/System/Library/Frameworks/CoreFoundation.framework/Headers" "$CF_STUB/Headers"
sed -E '0,/objc-classes: *\[ /s//&_NSObject, /' \
  "$SDK/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation.tbd" > "$CF_STUB/CoreFoundation.tbd"

echo "[Legacy] Compiling SFPPrivateLegacy.m -> armv7 iOS 5.1+ dylib ($LEGACY_VER)..."
"$TOOLCHAIN/bin/clang" \
  -target armv7-apple-ios5.1 \
  -isysroot "$SDK" \
  -B "$TOOLCHAIN/bin" \
  -dynamiclib \
  -fno-objc-arc \
  -ObjC \
  -O2 \
  -fno-optimize-sibling-calls \
  -Wall -Wno-deprecated-declarations \
  -install_name /Library/MobileSubstrate/DynamicLibraries/SFPPrivateLegacy.dylib \
  -compatibility_version 1.0.0 \
  -current_version "$LEGACY_VER" \
  -F "$BUILD_TMP/stub" \
  -framework CoreFoundation \
  -framework Foundation \
  -framework UIKit \
  -framework CoreGraphics \
  -framework QuartzCore \
  -framework StoreKit \
  -framework GameKit \
  -framework OpenGLES \
  -o "$LEGACY_DYLIB" \
  "$SCRIPT_DIR/SFPPrivateLegacy.m"

if [ "$("$TOOLCHAIN/bin/nm" -um "$LEGACY_DYLIB" | grep -cE 'CLASS_\$_NSObject \(from CoreFoundation\)')" != 2 ]; then
  echo "ERROR: NSObject is not bound to CoreFoundation; the tweak would not load on iOS 5" >&2
  exit 1
fi

"$LDID" -S "$LEGACY_DYLIB"
cp "$SCRIPT_DIR/SFPPrivateLegacy.plist" "$LEGACY_PLIST"

STAGE="$BUILD_TMP/legacy"
mkdir -p "$STAGE/DEBIAN" "$STAGE/Library/MobileSubstrate/DynamicLibraries"
cp "$LEGACY_DYLIB" "$STAGE/Library/MobileSubstrate/DynamicLibraries/SFPPrivateLegacy.dylib"
cp "$LEGACY_PLIST" "$STAGE/Library/MobileSubstrate/DynamicLibraries/SFPPrivateLegacy.plist"
chmod 0755 "$STAGE/Library/MobileSubstrate/DynamicLibraries/SFPPrivateLegacy.dylib"
chmod 0644 "$STAGE/Library/MobileSubstrate/DynamicLibraries/SFPPrivateLegacy.plist"

cat > "$STAGE/DEBIAN/control" <<EOF
Package: com.sfp.private.legacy
Name: Sims FreePlay Private Server (Legacy iOS 5.1.1-7.x Experimental)
Version: $LEGACY_VER
Architecture: iphoneos-arm
Description: Lightweight all-in-one tweak for iOS 5.1.1-7.1.2 (iPhone 3GS/4/4S, iPad 1/2/3): Private Login, Playtime Store, Party Boat, DataPush DLC unlock, Server Weather, fast buy-mode catalog, 30/60 FPS pacer, VRAM Saver, Turbo, GL Scale, and Crash Reporter.
Maintainer: SFP Private Server
Author: SFP Private Server
Section: Tweaks
Conflicts: com.sfp.private.core, com.sfp.private.addons, com.sfp.private
Depends: mobilesubstrate, firmware (>= 5.1.1)
EOF

dpkg-deb -Zgzip --root-owner-group -b "$STAGE" "$LEGACY_DEB"

echo "=== Legacy iOS 5.1+ build complete ($LEGACY_VER) ==="
ls -lh "$LEGACY_DYLIB" "$LEGACY_DEB"
file "$LEGACY_DYLIB"
"$TOOLCHAIN/bin/otool" -L "$LEGACY_DYLIB"
"$TOOLCHAIN/bin/otool" -l "$LEGACY_DYLIB" | grep -A3 LC_VERSION_MIN
