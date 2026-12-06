#!/bin/sh
# Sourced, not run: section-aware INI helpers for VPinballX.ini, shared by
# vpinos-vr.sh and vpinos-vpx-plugins. The caller sets VPX_INI to the
# file's path first (see vpinos-vpx-prefdir).
#
#   . /usr/libexec/vpinos/vpinos-ini.sh
#   ini_get <section> <key>            prints the value; fails if the key isn't there
#   ini_put <section> <key> <value>    sets it (adds the key or section if needed)
#   ini_put <section> <key>            deletes the key

# Minimal section-aware INI access for VPinballX.ini -- edits only the
# one key line, keeping every comment and every other setting as-is
# (python's configparser would drop the comments). Section and key
# names match case-insensitively.
ini_get() {
    [ -f "$VPX_INI" ] || return 1
    awk -v sec="$1" -v key="$2" '
        function trim(s) { gsub(/^[ \t]+|[ \t\r]+$/, "", s); return s }
        /^[ \t]*\[/ { cur = trim($0); gsub(/^\[|\]$/, "", cur); insec = (tolower(cur) == tolower(sec)); next }
        insec && /^[ \t]*[^;# \t]/ {
            i = index($0, "=")
            if (i && tolower(trim(substr($0, 1, i - 1))) == tolower(key)) { print trim(substr($0, i + 1)); found = 1; exit }
        }
        END { exit !found }
    ' "$VPX_INI"
}

# ini_put <section> <key> <value>, or ini_put <section> <key> to delete
# the key. Adds the key at the end of its section (or the section at the
# end of the file) if it isn't there yet.
ini_put() {
    del=0
    [ $# -lt 3 ] && del=1
    tmp="$VPX_INI.vpinos-tmp"
    awk -v sec="$1" -v key="$2" -v val="$3" -v del="$del" '
        function trim(s) { gsub(/^[ \t]+|[ \t\r]+$/, "", s); return s }
        # Blank lines are held back until the next real line, so a key
        # added at the end of a section lands before its trailing blank
        # line, not after it.
        function out(line) { for (; blanks > 0; blanks--) print ""; print line }
        function add() { if (!done && !del) { print key " = " val; done = 1 } }
        /^[ \t\r]*$/ { blanks++; next }
        /^[ \t]*\[/ {
            if (insec) add()
            cur = trim($0); gsub(/^\[|\]$/, "", cur); insec = (tolower(cur) == tolower(sec))
            out($0); next
        }
        insec && /^[ \t]*[^;# \t]/ {
            i = index($0, "=")
            if (i && tolower(trim(substr($0, 1, i - 1))) == tolower(key)) {
                if (!del) out(key " = " val)
                done = 1; next
            }
        }
        { out($0) }
        END {
            if (insec) add()
            if (!done && !del) { if (NR) { blanks = 1 }; out("[" sec "]"); out(key " = " val) }
            for (; blanks > 0; blanks--) print ""
        }
    ' "$VPX_INI" >"$tmp" 2>/dev/null && mv "$tmp" "$VPX_INI"
}
