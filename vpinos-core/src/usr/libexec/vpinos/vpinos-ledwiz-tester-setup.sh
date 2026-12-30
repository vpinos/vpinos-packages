#!/bin/sh
# Installs LED-Wiz Tester on demand -- called via `sudo` from vpinos-menu's
# Tools > DOF > LED-Wiz Tester when it isn't installed yet. Not in the ISO
# and not a vpinos-core dependency, same as Pinscape-Cross: it switches the
# outputs of an LED-Wiz on for a moment to see what they do, and only some
# cabinets have that board. Upstream builds it for amd64 and arm64.
# Comes from the VPinOS deb-repo: upstream's own .deb
# (francisdb/ledwiz-tester), republished as-is by
# github.com/vpinos/deb-package-builder. Everything it uses is already in
# the image (Wayland, EGL/Vulkan). USB access needs nothing more: its udev
# rule only adds uaccess, which a seatd cabinet ignores, but
# 70-vpinos-usb-open.rules already opens hidraw to plugdev. Needs internet;
# on the live USB it's lost on reboot, same as any other apt install into
# the overlay.
#
# root-only: apt needs root -- see /etc/sudoers.d/vpinos-core, scoped
# to this one script specifically, same narrow-scope reasoning as every
# other rule there.
#
# Usage: vpinos-ledwiz-tester-setup.sh install|status
set -e

log() {
    echo "$(date -Is): vpinos-ledwiz-tester-setup: $*" >>/var/log/vpinos-menu.log
}

case "$1" in
    status)
        if dpkg-query -W -f='${Status}' ledwiz-tester 2>/dev/null | grep -q 'install ok installed'; then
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

        echo "Installing LED-Wiz Tester..."
        DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ledwiz-tester || {
            log "apt-get install failed"
            echo "Install failed -- see the output above."
            exit 1
        }

        log "install finished, ledwiz-tester $(dpkg-query -W -f='${Version}' ledwiz-tester 2>/dev/null)"
        echo "LED-Wiz Tester installed."
        ;;
    *)
        echo "usage: vpinos-ledwiz-tester-setup.sh install|status" >&2
        exit 1
        ;;
esac
