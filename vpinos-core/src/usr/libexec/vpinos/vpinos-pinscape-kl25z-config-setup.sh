#!/bin/sh
# Installs Pinscape Config (KL25Z) on demand -- called via `sudo` from
# vpinos-menu's Tools > DOF > Pinscape Config (KL25Z) when it isn't
# installed yet. Not in the ISO and not a vpinos-core dependency, same as
# Pinscape-Cross: it's the configuration and firmware tool for a Pinscape
# Controller on a KL25Z board (the original Pinscape; Pinscape-Cross is the
# Pico's), which only some cabinets have. Upstream builds it for amd64 and
# arm64.
# Comes from the VPinOS deb-repo: upstream's own .deb
# (francisdb/pinscape-kl25z-config), republished as-is by
# github.com/vpinos/deb-package-builder. Everything it uses is already in
# the image (Wayland, EGL/Vulkan, libdbus, xdg-desktop-portal for the file
# dialogs). USB access needs nothing more: its udev rule only adds uaccess,
# which a seatd cabinet ignores, but 70-vpinos-usb-open.rules already opens
# hidraw to plugdev. Its firmware install mounts the KL25Z's boot loader
# drive with udisksctl, which the image doesn't carry. Needs internet; on
# the live USB it's lost on reboot, same as any other apt install into the
# overlay.
#
# root-only: apt needs root -- see /etc/sudoers.d/vpinos-core, scoped
# to this one script specifically, same narrow-scope reasoning as every
# other rule there.
#
# Usage: vpinos-pinscape-kl25z-config-setup.sh install|status
set -e

log() {
    echo "$(date -Is): vpinos-pinscape-kl25z-config-setup: $*" >>/var/log/vpinos-menu.log
}

case "$1" in
    status)
        if dpkg-query -W -f='${Status}' pinscape-kl25z-config 2>/dev/null | grep -q 'install ok installed'; then
            echo installed
        else
            echo "not installed"
        fi
        ;;
    install)
        log "install started ($(dpkg --print-architecture))"

        echo "Updating package lists..."
        apt-get update || {
            log "apt-get update failed"
            echo "apt-get update failed -- is the network up? (Setup/Configuration > VPinOS > Network Settings)"
            exit 1
        }

        echo "Installing Pinscape Config (KL25Z)..."
        DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends pinscape-kl25z-config || {
            log "apt-get install failed"
            echo "Install failed -- see the output above."
            exit 1
        }

        log "install finished, pinscape-kl25z-config $(dpkg-query -W -f='${Version}' pinscape-kl25z-config 2>/dev/null)"
        echo "Pinscape Config (KL25Z) installed."
        ;;
    *)
        echo "usage: vpinos-pinscape-kl25z-config-setup.sh install|status" >&2
        exit 1
        ;;
esac
