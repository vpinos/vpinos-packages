#!/bin/sh
# Installs or removes an optional VPX plugin package -- called via `sudo`
# from vpinos-menu's Setup/Configuration > VPX > VPX Addon Plugins (vpinos-menu-actions'
# action_vpx_plugin). The plugins aren't in the ISO and aren't
# vpinos-core dependencies. Each is a vpx-plugin-<id> package from the
# VPinOS deb-repo, repacked from the plugin's GitHub release by
# github.com/vpinos/deb-package-builder. This script only does the apt
# part: copying the plugin into the user's VPX folder and editing
# VPinballX.ini is vpinos-vpx-plugins' job, as the user. Design:
# notes/vpx-plugins.md. Needs internet; on the live USB an install is lost
# on reboot, same as any other apt install into the overlay.
#
# root-only: apt needs root -- see /etc/sudoers.d/vpinos-core, scoped to
# this one script. That rule allows any arguments, so <id> must name a
# catalog entry (/usr/share/vpinos/vpx-plugins/<id>.conf, root-owned) and
# the package comes from that file, never from the arguments: the rule
# can only install or remove a package a catalog entry names.
#
# Usage: vpinos-vpx-plugin-setup.sh install|remove|status <id>
set -e

CATALOG=/usr/share/vpinos/vpx-plugins

log() {
    echo "$(date -Is): vpinos-vpx-plugin-setup: $*" >>/var/log/vpinos-menu.log
}

usage() {
    echo "usage: vpinos-vpx-plugin-setup.sh install|remove|status <id>" >&2
    exit 1
}

[ $# -eq 2 ] || usage
cmd=$1
id=$2
case "$id" in
    "" | *[!a-z0-9-]*) echo "vpinos-vpx-plugin-setup: bad plugin id '$id'" >&2; exit 1 ;;
esac
[ -f "$CATALOG/$id.conf" ] || { echo "vpinos-vpx-plugin-setup: no plugin '$id' in $CATALOG" >&2; exit 1; }

ID="" NAME="" PACKAGE="" ARCHS="" SIZE=""
. "$CATALOG/$id.conf"
[ -n "$PACKAGE" ] || { echo "vpinos-vpx-plugin-setup: $id.conf has no PACKAGE" >&2; exit 1; }

installed() {
    dpkg-query -W -f='${Status}' "$PACKAGE" 2>/dev/null | grep -q 'install ok installed'
}

case "$cmd" in
    status)
        if installed; then echo installed; else echo "not installed"; fi
        ;;
    install)
        arch=$(dpkg --print-architecture)
        case " $ARCHS " in
            *" $arch "*) ;;
            *) echo "$NAME is only available for $ARCHS (this is $arch)."; exit 1 ;;
        esac
        log "install $PACKAGE started ($arch)"

        echo "Updating package lists..."
        apt-get update || {
            log "apt-get update failed"
            echo "apt-get update failed -- is the network up? (Setup/Configuration > VPinOS > Network Settings)"
            exit 1
        }

        echo "Installing $NAME (${SIZE:-small} download)..."
        DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "$PACKAGE" || {
            log "apt-get install $PACKAGE failed"
            echo "Install failed -- see the output above."
            exit 1
        }

        log "install finished, $PACKAGE $(dpkg-query -W -f='${Version}' "$PACKAGE" 2>/dev/null)"
        ;;
    remove)
        if ! installed; then
            echo "$NAME isn't installed."
            exit 0
        fi
        log "remove $PACKAGE started"
        DEBIAN_FRONTEND=noninteractive apt-get remove -y "$PACKAGE" || {
            log "apt-get remove $PACKAGE failed"
            echo "Remove failed -- see the output above."
            exit 1
        }
        log "remove $PACKAGE finished"
        ;;
    *)
        usage
        ;;
esac
