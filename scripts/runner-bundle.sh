#!/bin/bash
set -euo pipefail
d="$PLATFORM_DIR/Developer"
cc="$DEVELOPER_DIR/Toolchains/XcodeDefault.xctoolchain/usr/bin"
src="$SRCROOT/../../runner"
cd "$TARGET_BUILD_DIR"
bundle=Runner.app/PlugIns/ControlTests.xctest
mkdir -p "$bundle"
cp "$d/Library/Xcode/Agents/XCTRunner.app/Info.plist" "$bundle/Info.plist"
plutil -replace CFBundleExecutable -string ControlTests "$bundle/Info.plist"
plutil -replace CFBundleName -string ControlTests "$bundle/Info.plist"
plutil -replace CFBundleIdentifier -string "${PRODUCT_BUNDLE_IDENTIFIER%.xctrunner}" "$bundle/Info.plist"
plutil -replace CFBundlePackageType -string BNDL "$bundle/Info.plist"
plutil -replace XCTContainsUITests -bool YES "$bundle/Info.plist"
common=(-target arm64-apple-ios17.0 -F "$d/Library/Frameworks" -F "$d/Library/PrivateFrameworks")
if [[ "${ATTENDED_PROFILE:-}" == YES ]]; then
  common+=(-D ATTENDED_PROFILE -D OUTBOUND)
fi
"$cc/clang" -isysroot "$SDKROOT" "${common[@]}" -fobjc-arc -fmodules -c "$src/Foreground.m" -o Foreground.o
"$cc/swiftc" -swift-version 5 -sdk "$SDKROOT" "${common[@]}" -I "$d/usr/lib" -L "$d/usr/lib" -Xcc "-DATTENDED_PROFILE=$([[ ${ATTENDED_PROFILE:-} == YES ]] && echo 1 || echo 0)" -import-objc-header "$src/Foreground.h" -module-name ControlTests -emit-library -o "$bundle/ControlTests" "$src"/*.swift Foreground.o
if [[ "$CODE_SIGNING_ALLOWED" == YES ]]; then
  codesign --force --sign "$EXPANDED_CODE_SIGN_IDENTITY" "$bundle"
fi
