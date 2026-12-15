#!/usr/bin/env bash
set -euo pipefail
version=${1:?Blender version required}
dest=${2:?Destination required}
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
series=${version%.*}
archive="blender-${version}-linux-x64.tar.xz"
url="https://download.blender.org/release/Blender${series}/${archive}"
mkdir -p "$dest"
curl --fail --location --retry 3 --connect-timeout 30 "$url" -o "$dest/$archive"
tar -xJf "$dest/$archive" --strip-components=1 -C "$dest"
rm "$dest/$archive"
"$dest/blender" --version
