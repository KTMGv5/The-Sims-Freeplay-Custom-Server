#!/usr/bin/env bash
# Compile the arm64 client for current iOS: tweak/modern/build.sh [out.dylib]
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="${1:-$HERE/../../data/ios/SFPModern.dylib}"
VER="${SFP_MODERN_VERSION:-0.1.0}"
THEOS="${THEOS:-$HOME/theos}"
TC="$THEOS/toolchain/linux/iphone"
SDK="$THEOS/sdks/iPhoneOS10.3.sdk"
export LD_LIBRARY_PATH="$TC/compat_lib:$TC/lib:${LD_LIBRARY_PATH:-}"
export PATH="$TC/bin:$PATH"
mkdir -p "$(dirname "$OUT")"
"$TC/bin/clang" -target arm64-apple-ios14.0 -isysroot "$SDK" -B "$TC/bin" -dynamiclib \
  -fobjc-arc -fblocks -O2 -Wall -Wno-deprecated-declarations -Wno-unguarded-availability-new -Wno-objc-property-no-attribute \
  -install_name @executable_path/Frameworks/SFPModern.dylib -DSFP_VERSION="\"$VER\"" \
  -framework Foundation -framework UIKit -framework CoreGraphics -framework QuartzCore \
  -framework GameKit -framework StoreKit -o "$OUT" "$HERE/SFPModern.m"
"$THEOS/bin/ldid" -S "$OUT"
echo "$OUT ($VER)"
