# Auto-launch the console menu on a fresh interactive console login,
# instead of dropping straight to a bare shell prompt -- both the live
# session and an installed system autolog in as `vpinos` on tty1 (see
# notes/vpinos.md step 5), and /etc/profile sources every *.sh file here
# for every login shell, so one file covers both.
#
# Deliberately NOT exec'd: vpinos-menu's own "q" (Quit to shell) option
# just returns here, and this script then falls through to a normal
# interactive shell rather than relooping -- console shell access (used
# constantly for debugging: journalctl, apt, editing config by hand) is
# never actually lost, just one keypress away, not permanently replaced.
#
# Guards: SSH sessions (SSH_CONNECTION is set by sshd) must stay a plain
# shell -- remote admin access auto-launching a blocking menu would be
# actively unhelpful. `$-` / `[ -t 0 ]` skip non-interactive or non-tty
# invocations (e.g. anything that happens to source /etc/profile as part
# of a script, rather than a real console login).
case $- in
    *i*) ;;
    *) return 2>/dev/null || exit 0 ;;
esac
if [ -z "$SSH_CONNECTION" ] && [ -t 0 ]; then
    # /etc/vpinos/boot-mode ("menu" by default, baked into the image, or
    # the name of a program below) picks what launches automatically
    # before falling through to vpinos-menu -- same non-exec philosophy
    # as this whole file: whatever runs here, control still falls through
    # to the menu (and from there, "q", to a real shell) afterward, never
    # a dead end. Set from vpinos-menu's own "Boot on startup" submenu
    # (installed systems only -- see that script's is_installed check).
    #
    # To add a new boot-on-startup program: see the
    # `manage-boot-programs` skill in notes/skills/ -- it walks through
    # this case arm, the matching submenu entry in vpinos-menu, the
    # audit check, and the docs together, so they can't drift out of
    # sync with each other.
    boot_mode=$(cat /etc/vpinos/boot-mode 2>/dev/null)
    # vpinos-launch run over SSH stops the console for the run and
    # starts it again afterwards (see the SSH block in vpinos-launch),
    # leaving this marker so that one login comes back to the menu
    # instead of starting the boot-on-startup program again.
    skip_marker="/run/user/$(id -u)/vpinos-skip-boot-mode"
    if [ -e "$skip_marker" ]; then
        rm -f "$skip_marker"
        boot_mode=menu
    fi
    # kmscon has only just started when this runs at boot, and is still
    # bringing up the screens. kmscon-launch-gui gives it a fixed 0.2s to
    # let go of the display before Hyprland starts, which isn't enough
    # then: on a three-screen cabinet (4K table) kmscon kept the table
    # screen and the other two stayed black, while VPinFE ran normally
    # behind them. Launching the same thing from the menu later always
    # worked. Confirmed fixed on that cabinet by waiting 3s first.
    case "$boot_mode" in
        menu | "") ;;
        *) [ "$TERM" = kmscon ] && sleep 3 ;;
    esac
    case "$boot_mode" in
        vpinfe)
            /usr/bin/vpinos-launch vpinfe /opt/vpinfe/vpinfe
            ;;
        vpx-frontend)
            /usr/libexec/vpinos/vpinos-vpx-frontend.sh
            /usr/bin/vpinos-launch vpinball /opt/vpinball/VPinballX_BGFX
            ;;
        menu | "")
            ;;
        *)
            # Unrecognized value (corrupted file, or a mode a newer
            # vpinos-menu wrote that this older profile script doesn't
            # know yet) -- fail safe to just the menu, don't guess.
            echo "$(date -Is): profile: unknown boot-mode '$boot_mode', falling back to menu" >>/var/log/vpinos-menu.log
            ;;
    esac
    vpinos-menu
fi
