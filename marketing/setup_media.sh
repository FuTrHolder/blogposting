#!/usr/bin/env bash
# Run in a fresh Ubuntu runner. Bound downloads, never interrupt dpkg to switch mirrors.
set -euo pipefail
started=$SECONDS
fonts=/usr/share/fonts/opentype/noto
packages=()
has_fonts() {
  [[ -s "$fonts/NotoSansCJK-Regular.ttc" && -s "$fonts/NotoSansCJK-Bold.ttc" ]]
}
has_media() {
  ffmpeg -version >/dev/null 2>&1 && ffprobe -version >/dev/null 2>&1
}
has_media || packages+=(ffmpeg)
has_fonts || packages+=(fonts-noto-cjk)
if (( ${#packages[@]} )); then
  . /etc/os-release
  [[ "$ID" == ubuntu && "$VERSION_CODENAME" =~ ^[a-z]+$ ]]
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  chmod 755 "$tmp"
  source_file="$tmp/ubuntu.list"
  options=(-o "Dir::Etc::sourcelist=$source_file" -o Dir::Etc::sourceparts=-
           -o Acquire::Retries=1 -o Acquire::https::Timeout=15
           -o APT::Update::Error-Mode=any -o Acquire::Languages=none
           -o APT::Keep-Downloaded-Packages=true)
  ready=0
  for host in archive.ubuntu.com azure.archive.ubuntu.com; do
    echo "Preparing ${packages[*]} via $host (+${SECONDS}s)"
    for suite in "$VERSION_CODENAME" "$VERSION_CODENAME-updates" "$VERSION_CODENAME-security"; do
      echo "deb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] https://$host/ubuntu $suite main universe restricted multiverse"
    done > "$source_file"
    if sudo timeout -k 10s 60s apt-get "${options[@]}" update -qq &&
       sudo timeout -k 10s 150s apt-get "${options[@]}" install -y --download-only --no-install-recommends "${packages[@]}"; then
      ready=1
      break
    fi
    echo "::warning::Ubuntu download failed or timed out on $host (+${SECONDS}s)"
  done
  if (( !ready )); then
    echo "::error::Media dependency downloads exhausted both mirrors before publishing"
    exit 1
  fi
  sudo apt-get "${options[@]}" install -y --no-download --no-install-recommends "${packages[@]}"
fi
has_fonts && has_media || { echo "::error::Missing FFmpeg, ffprobe or Noto CJK"; exit 1; }
echo "Media setup verified in $((SECONDS-started))s"
