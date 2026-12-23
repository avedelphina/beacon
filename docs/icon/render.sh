#!/bin/sh
# Renders every PNG icon from the two SVGs. Needs rsvg-convert and ImageMagick (brew install librsvg imagemagick).
# Icons are flattened without alpha: the App Store refuses an iOS icon with an alpha channel.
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
png $small 16 $set_/mac-16@1x.png
png $small 32 $set_/mac-16@2x.png
png $small 32 $set_/mac-32@1x.png
png $small 64 $set_/mac-32@2x.png
png $big 128 $set_/mac-128@1x.png
png $big 256 $set_/mac-128@2x.png
png $big 256 $set_/mac-256@1x.png
png $big 512 $set_/mac-256@2x.png
png $big 512 $set_/mac-512@1x.png
png $big 1024 $set_/mac-512@2x.png
