#!/bin/sh
# Renders every PNG icon from the two SVGs. Needs rsvg-convert and ImageMagick (brew install librsvg imagemagick).
# The web and iOS icons are flattened without alpha: the App Store refuses an iOS icon with an alpha channel.
# The Mac icons are the framed drawings (beacon-mac*.svg: a rounded square with a margin and a shadow, as macOS
# expects) and keep their alpha. The menu bar glyph is a template image: black, and macOS tints it.
set -e
cd "$(dirname "$0")/../.."
big=docs/icon/beacon.svg
small=frontend/favicon.svg
set_=apps/apple/Beacon/Assets.xcassets/AppIcon.appiconset
png() { rsvg-convert -w "$2" -h "$2" "$1" | magick - -background "#07071A" -alpha remove -alpha off "PNG24:$3"; }
png $big 512 frontend/icon-512.png
png $big 192 frontend/icon-192.png
png $big 180 frontend/apple-touch-icon.png
png $big 1024 $set_/icon-1024.png
mac() { rsvg-convert -w "$2" -h "$2" "$1" -o "$3"; }
bigmac=docs/icon/beacon-mac.svg
smallmac=docs/icon/beacon-mac-small.svg
mac $smallmac 16 $set_/mac-16@1x.png
mac $smallmac 32 $set_/mac-16@2x.png
mac $smallmac 32 $set_/mac-32@1x.png
mac $smallmac 64 $set_/mac-32@2x.png
mac $bigmac 128 $set_/mac-128@1x.png
mac $bigmac 256 $set_/mac-128@2x.png
mac $bigmac 256 $set_/mac-256@1x.png
mac $bigmac 512 $set_/mac-256@2x.png
mac $bigmac 512 $set_/mac-512@1x.png
mac $bigmac 1024 $set_/mac-512@2x.png
glyph=apps/apple/Beacon/Assets.xcassets/MenuBarIcon.imageset
mac docs/icon/menubar.svg 18 $glyph/menubar@1x.png
mac docs/icon/menubar.svg 36 $glyph/menubar@2x.png
