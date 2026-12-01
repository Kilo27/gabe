#!/bin/sh
# Render packaging/icon.svg into the macOS .icns and the Windows .ico.
# Sources go by point size: 16 pt (16 px and its @2x) and the 16/24 px Windows frames come from
# icon-small.svg (the g alone, heavier); 32 pt and up from icon.svg.
# Windows frames are cropped to the tile and drop the macOS grid margin and baked shadow.
# Each size is rendered straight from the vector. rsvg-convert is preferred; ImageMagick is the fallback.
# The committed copies (packaging/macos/Gabe.icns, packaging/windows/Gabe.ico) are these renders:
# after changing either SVG, run this and copy build/icons/Gabe.icns and Gabe.ico over them.
set -e
cd "$(dirname "$0")"
OUT=build/icons; rm -rf "$OUT"; mkdir -p "$OUT/Gabe.iconset"

render() {  # <svg> <px> <out.png>
  if command -v rsvg-convert >/dev/null 2>&1; then
    rsvg-convert -w "$2" -h "$2" "$1" -o "$3"
  else
    magick -background none -density 384 "$1" -resize "$2x$2" "$3"
  fi
}
# macOS iconset: <file> <source> <px>
for row in "icon_16x16 icon-small.svg 16" "icon_16x16@2x icon-small.svg 32" \
           "icon_32x32 icon.svg 32" "icon_32x32@2x icon.svg 64" \
           "icon_128x128 icon.svg 128" "icon_128x128@2x icon.svg 256" \
           "icon_256x256 icon.svg 256" "icon_256x256@2x icon.svg 512" \
           "icon_512x512 icon.svg 512" "icon_512x512@2x icon.svg 1024"; do
  set -- $row; render "$2" "$3" "$OUT/Gabe.iconset/$1.png"
done
render icon.svg 1024 "$OUT/icon_1024.png"
iconutil -c icns "$OUT/Gabe.iconset" -o "$OUT/Gabe.icns"

if command -v magick >/dev/null 2>&1; then
  tile() { sed -e 's/viewBox="0 0 1024 1024"/viewBox="100 100 824 824"/' -e 's/ filter="url(#shadow)"//' "$1" > "$2"; }
  tile icon.svg "$OUT/win.svg"; tile icon-small.svg "$OUT/win-small.svg"
  for s in 16 24; do render "$OUT/win-small.svg" "$s" "$OUT/ico_$s.png"; done
  for s in 32 48 64 128 256; do render "$OUT/win.svg" "$s" "$OUT/ico_$s.png"; done
  magick "$OUT"/ico_16.png "$OUT"/ico_24.png "$OUT"/ico_32.png "$OUT"/ico_48.png \
    "$OUT"/ico_64.png "$OUT"/ico_128.png "$OUT"/ico_256.png "$OUT/Gabe.ico"
fi
echo "$OUT/Gabe.icns"
