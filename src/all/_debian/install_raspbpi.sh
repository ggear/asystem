#!/bin/bash

SERVICE_HOME=/home/asystem/${SERVICE_NAME}/${SERVICE_VERSION_ABSOLUTE}
SERVICE_INSTALL=/var/lib/asystem/install/${SERVICE_NAME}/${SERVICE_VERSION_ABSOLUTE}

set -ex

################################################################################
# System
################################################################################
echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/turbowarp.gpg] https://releases.turbowarp.org/deb stable main" >/etc/apt/sources.list.d/turbowarp.list && wget -qO- https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor --yes -o /usr/share/keyrings/microsoft.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/microsoft.gpg] https://packages.microsoft.com/repos/code stable main" >/etc/apt/sources.list.d/vscode.list && wget -qO- https://desktop.turbowarp.org/release-signing-key.gpg | gpg --dearmor --yes -o /usr/share/keyrings/turbowarp.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/prismlauncher.gpg] https://prism-launcher-for-debian.github.io/repo $(
  . /etc/os-release
  echo "${UBUNTU_CODENAME:-${DEBIAN_CODENAME:-${VERSION_CODENAME}}}"
) main" >/etc/apt/sources.list.d/prismlauncher.list && wget -qO- https://prism-launcher-for-debian.github.io/repo/prismlauncher.gpg | gpg --dearmor --yes -o /usr/share/keyrings/prismlauncher.gpg
apt update && apt upgrade -y && apt autoremove -y
apt install -y \
  git \
  gpg \
  wget \
  btop \
  code \
  snapd \
  iotop \
  flatpak \
  make \
  curl \
  turbowarp-desktop \
  ca-certificates \
  build-essential
systemctl enable --now snapd.socket
flatpak remote-add --if-not-exists --system flathub https://dl.flathub.org/repo/flathub.flatpakrepo
flatpak update --system -y

################################################################################
# Games
################################################################################
snap install hedgewars
snap install openra --channel=latest/beta
apt install -y fheroes2

################################################################################
# Minecraft
################################################################################
apt update && apt install -y prismlauncher
U="${1:-$(getent passwd 1000 | cut -d: -f1)}"
V="${2:-26.3}"
H="$(getent passwd "$U" | cut -d: -f6)"
P="$H/.local/share/PrismLauncher"
I="$P/instances/$V"
W='"env -u WAYLAND_DISPLAY XDG_SESSION_TYPE=x11 MESA_GL_VERSION_OVERRIDE=3.3 MESA_GLSL_VERSION_OVERRIDE=330"'
u() { sudo -u "$U" "$@"; }
cfg() {
  u mkdir -p "$(dirname "$1")"
  [ -f "$1" ] || u sh -c "echo '[General]' > '$1'"
  if grep -q "^$2=" "$1"; then u sed -i "s|^$2=.*|$2=$3|" "$1"; else u sed -i "/^\[General\]/a $2=$3" "$1"; fi
}
opt() { if grep -q "^$2:" "$1"; then u sed -i "s|^$2:.*|$2:$3|" "$1"; else echo "$2:$3" | u tee -a "$1" >/dev/null; fi; }
pkill -u "$U" -f prismlauncher && sleep 2 || true
cfg "$P/prismlauncher.cfg" WrapperCommand "$W"
cfg "$P/prismlauncher.cfg" MinMemAlloc 2048
cfg "$P/prismlauncher.cfg" MaxMemAlloc 4096
if [ ! -f "$I/instance.cfg" ]; then
  u mkdir -p "$I/minecraft"
  cfg "$I/instance.cfg" InstanceType OneSix
  cfg "$I/instance.cfg" name "$V"
  printf '{"components":[{"important":true,"uid":"net.minecraft","version":"%s"}],"formatVersion":1}\n' "$V" | u tee "$I/mmc-pack.json" >/dev/null
fi
for d in "$P"/instances/*/; do
  [ -f "$d/instance.cfg" ] || continue
  O="$d/minecraft/options.txt"
  u mkdir -p "$d/minecraft"
  u touch "$O"
  while read -r k v; do opt "$O" "$k" "$v"; done <<'EOF'
preferredGraphicsBackend "opengl"
fullscreen true
renderDistance 5
simulationDistance 5
ao false
renderClouds "false"
entityShadows false
enableVsync false
maxFps 60
particles 2
biomeBlendRadius 0
mipmapLevels 0
entityDistanceScaling 0.5
improvedTransparency false
menuBackgroundBlurriness 0
bobView false
screenEffectScale 0.0
fovEffectScale 0.0
EOF
done
[ -f "$H/.config/labwc/environment" ] && u sed -i '/^mesa_glthread=/d' "$H/.config/labwc/environment" || true
