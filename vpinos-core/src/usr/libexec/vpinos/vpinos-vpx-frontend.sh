#!/bin/sh
# Frontends > VPX Mini-Frontend: Visual Pinball's own table browser, which
# VPinballX_BGFX opens when it's started with no table. It lists the
# tables in VPinballX.ini's [Frontend] TableFolders, so this runs before
# every launch (from the menu, and from Boot on startup) and makes sure
# the key is set: missing or empty, it becomes /home/vpinos/tables, the
# same folder VPinFE uses (its tablerootdir). A value that's already
# there is the user's and is left alone.
#
# Runs as the user, like vpinos-vpx-plugins. Never fatal for the launch:
# the callers start the frontend whatever this returns.
#
# Never creates the prefdir itself (see vpinos-vpx-prefdir): if VPX hasn't
# made it yet, VPinballX_BGFX -h does, as in vpinos-vpx-plugins.

VPX_BINARY=/opt/vpinball/VPinballX_BGFX
TABLES=/home/vpinos/tables

log() {
    echo "$(date -Is): vpinos-vpx-frontend: $*" >>/var/log/vpinos-menu.log
}

dir=$(/usr/libexec/vpinos/vpinos-vpx-prefdir)
VPX_INI="$dir/VPinballX.ini"
if [ ! -f "$VPX_INI" ]; then
    # VPX writes a complete default VPinballX.ini (and its folder) the
    # first time it runs; -h is the quickest run.
    log "no VPinballX.ini yet, generating defaults with -h"
    timeout 30 "$VPX_BINARY" -h >/dev/null 2>&1
fi
if [ ! -d "$dir" ]; then
    log "VPinballX_BGFX -h didn't create $dir, TableFolders not set"
    exit 1
fi
if [ ! -f "$VPX_INI" ]; then
    log "VPinballX_BGFX -h didn't create $VPX_INI, creating it"
    : >"$VPX_INI" || exit 1
fi

. /usr/libexec/vpinos/vpinos-ini.sh

if [ -n "$(ini_get Frontend TableFolders)" ]; then
    exit 0
fi
if ini_put Frontend TableFolders "$TABLES"; then
    log "set [Frontend] TableFolders = $TABLES in $VPX_INI"
else
    log "couldn't set [Frontend] TableFolders in $VPX_INI"
    exit 1
fi
