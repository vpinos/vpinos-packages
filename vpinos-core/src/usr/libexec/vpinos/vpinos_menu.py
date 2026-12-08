#!/usr/bin/python3
"""The VPinOS console menu, in Textual.

Started by /usr/bin/vpinos-menu wherever Textual can draw: kmscon on
tty1, or any other real terminal. The Linux text console (TERM=linux,
the getty@tty1 fallback on fbcon) gets vpinos-menu-classic instead.

This file only draws menus and asks questions. What an item does --
launching through vpinos-launch, apt, nmtui, the settings and their log
lines -- is in vpinos-menu-actions, shared with the classic menu, and
runs in the real terminal: the menu suspends itself while an action
runs, so Hyprland, apt output, nmtui and the "Press Enter" pauses work
exactly as they do in the classic menu.

Same items and numbers as the classic menu, so the number keys and the
docs carry over. Settings with a few fixed values (Console Rotation, GPU
Driver, Boot on startup, SSH Password Authentication) get a choice
screen and run without the terminal; their messages come back as
notifications.
"""

import asyncio
import glob
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Optional

from rich.table import Table
from rich.terminal_theme import TerminalTheme
from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Center, Horizontal, Vertical
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, OptionList, Static
from textual.widgets.option_list import Option

ACTIONS = os.environ.get("VPINOS_MENU_ACTIONS", "/usr/libexec/vpinos/vpinos-menu-actions")
# Next to this file's own usr/: /usr/share/vpinos/logo.ans when
# installed, the checkout's copy when run from vpinos-core/src (with a
# dry-run VPINOS_MENU_ACTIONS, see the manage-boot-programs skill,
# "Testing before building").
LOGO = os.environ.get(
    "VPINOS_MENU_LOGO",
    os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "share", "vpinos", "logo.ans"),
)
MENU_LOG = "/var/log/vpinos-menu.log"
SSH_TESTING_CONF = "/etc/ssh/sshd_config.d/99-vpinos-live-testing.conf"

# The logo was drawn for the console's own 16 colours, so map them the
# way xterm (and kmscon's default palette) does rather than through
# Textual's theme.
XTERM_COLOURS = TerminalTheme(
    (0, 0, 0),
    (229, 229, 229),
    [
        (0, 0, 0), (205, 0, 0), (0, 205, 0), (205, 205, 0),
        (0, 0, 238), (205, 0, 205), (0, 205, 205), (229, 229, 229),
    ],
    [
        (127, 127, 127), (255, 0, 0), (0, 255, 0), (255, 255, 0),
        (92, 92, 255), (255, 0, 255), (0, 255, 255), (255, 255, 255),
    ],
)


# --- What the menus show ---------------------------------------------------

def read(path: str, default: str = "") -> str:
    try:
        with open(path) as f:
            return f.read().strip() or default
    except OSError:
        return default


def is_installed() -> bool:
    """Live vs installed, the same test as the actions' is_installed."""
    return "boot=live" not in read("/proc/cmdline")


def is_persistent() -> bool:
    """A live session whose settings survive a reboot, the same test as
    the actions' is_persistent."""
    return " /run/live/persistence/" in read("/proc/mounts")


def settings_kept() -> bool:
    """Where Boot on startup means something (the actions' settings_kept)."""
    return is_installed() or is_persistent()


def output(*cmd: str) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def persistence() -> tuple[str, str]:
    """vpinos-persistence.sh status: the state (saving, other, off,
    failed, or none without the "save settings" boot entry) and the
    sentence to show."""
    lines = output("/usr/libexec/vpinos/vpinos-persistence.sh", "status").splitlines()
    return (lines[0] if lines else "none", lines[1] if len(lines) > 1 else "")


def gpu_driver() -> str:
    return read("/etc/vpinos/gpu-driver", "default")


def boot_mode() -> str:
    return read("/etc/vpinos/boot-mode", "menu")


ROTATIONS = {"0": "Normal", "3": "90 Left", "1": "90 Right"}


def console_rotation() -> str:
    """fbcon's numbering (see vpinos-console-rotation.sh)."""
    value = read("/etc/vpinos/console-rotation", "0")
    return value if value in ROTATIONS else "0"


def ssh_password_auth() -> str:
    return "on" if os.path.exists(SSH_TESTING_CONF) else "off"


@dataclass
class Monitor:
    name: str    # DRM connector name (DP-1), the same name Hyprland uses
    width: int
    height: int
    model: str   # from the EDID, "" when it has none


def edid_model(edid: bytes) -> str:
    """The monitor name descriptor (tag 0xFC) from an EDID base block."""
    for start in (54, 72, 90, 108):
        block = edid[start:start + 18]
        if len(block) == 18 and block[:3] == b"\0\0\0" and block[3] == 0xFC:
            return block[5:].decode("ascii", "replace").split("\n")[0].strip()
    return ""


def connected_monitors() -> list[Monitor]:
    """Connected screens straight from DRM, so this works on the console
    before Hyprland runs. Sorted by connector name; one entry per name
    (two GPUs can both have a DP-1)."""
    found: dict[str, Monitor] = {}
    for path in sorted(glob.glob("/sys/class/drm/card*-*")):
        if read(os.path.join(path, "status")) != "connected":
            continue
        name = os.path.basename(path).split("-", 1)[1]
        mode = re.match(r"(\d+)x(\d+)", read(os.path.join(path, "modes")))
        try:
            with open(os.path.join(path, "edid"), "rb") as f:
                model = edid_model(f.read(128))
        except OSError:
            model = ""
        if name not in found:
            found[name] = Monitor(name, int(mode[1]) if mode else 0, int(mode[2]) if mode else 0, model)
    return sorted(found.values(), key=lambda m: m.name)


def saved_table() -> str:
    """The Table screen saved by vpinos-config (workspace 1 in its block
    of /etc/vpinos/hyprland.conf), or ""."""
    conf = read("/etc/vpinos/hyprland.conf")
    block = re.search(r"# BEGIN vpinos-workspace-monitors(.*?)# END vpinos-workspace-monitors", conf, re.S)
    found = re.search(r"^\s*workspace\s*=\s*1\s*,\s*monitor:([^\s,]+)", block[1], re.M) if block else None
    return found[1] if found else ""


def vr_installed() -> bool:
    return output("/usr/libexec/vpinos/vpinos-vr-setup.sh", "status") == "installed"


def is_amd64() -> bool:
    return output("dpkg", "--print-architecture") == "amd64"


def vpx_editor_state() -> str:
    if not is_amd64():
        return "amd64 only"
    if output("/usr/libexec/vpinos/vpinos-vpx-editor-setup.sh", "status") == "installed":
        return ""
    return "not installed"


def vpinfe_beta_state() -> str:
    """joined or off (vpinos-vpinfe-beta-setup.sh status)."""
    return output("/usr/libexec/vpinos/vpinos-vpinfe-beta-setup.sh", "status") or "off"


def vpxtool_state() -> str:
    if output("/usr/libexec/vpinos/vpinos-vpxtool-setup.sh", "status") == "installed":
        return ""
    return "not installed"


def pinscape_cross_state() -> str:
    if not is_amd64():
        return "amd64 only"
    if output("/usr/libexec/vpinos/vpinos-pinscape-cross-setup.sh", "status") == "installed":
        return ""
    return "not installed"


def ssf_test_table_state() -> str:
    if output("/usr/libexec/vpinos/vpinos-ssf-test-table-setup.sh", "status") == "installed":
        return ""
    return "not installed"


def dof_test_table_state() -> str:
    if output("/usr/libexec/vpinos/vpinos-dof-test-table-setup.sh", "status") == "installed":
        return ""
    return "not installed"


CAPTURE_MEDIA = "/usr/libexec/vpinos/vpinos-capture-media"


def capture_media_status() -> tuple[int, int]:
    """(tables, tables missing some media), from vpinos-capture-media."""
    parts = output(CAPTURE_MEDIA, "status").split()
    try:
        return int(parts[0]), int(parts[1])
    except (IndexError, ValueError):
        return 0, 0


VPX_PLUGINS = "/usr/libexec/vpinos/vpinos-vpx-plugins"
VPX_PLUGIN_CATALOG = "/usr/share/vpinos/vpx-plugins"


def vpx_plugins() -> list[dict[str, str]]:
    """Setup/Configuration > VPX > VPX Addon Plugins' catalog (notes/vpx-plugins.md): one
    KEY="value" file per plugin, the same files the shell side sources.
    "id" is the file name, which the actions take. Sorted by NAME."""
    found = []
    for path in glob.glob(os.path.join(VPX_PLUGIN_CATALOG, "*.conf")):
        fields = dict(re.findall(r'^([A-Z_]+)="([^"]*)"', read(path), re.M))
        fields["id"] = os.path.basename(path)[:-len(".conf")]
        if fields.get("ID") and fields.get("NAME") and fields.get("PACKAGE"):
            found.append(fields)
    return sorted(found, key=lambda p: p["NAME"].lower())


def vpx_plugin_state(plugin_id: str) -> str:
    """installed, not installed, or e.g. "amd64 only"."""
    return output(VPX_PLUGINS, "state", plugin_id) or "unknown"


def version() -> str:
    """vpinos-core's version is the VPinOS version (it moves with every
    update); os-release's VERSION_ID only names the ISO the system was
    installed from, so it's just the fallback."""
    ver = output("dpkg-query", "-W", "-f=${Version}", "vpinos-core")
    if not ver:
        for line in read("/etc/os-release").splitlines():
            if line.startswith("VERSION_ID="):
                ver = line.split("=", 1)[1].strip('"')
    return ver or "unknown"


def ip_address() -> str:
    """First address from `hostname -I`; empty before DHCP has finished
    or with nothing connected."""
    addrs = output("hostname", "-I").split()
    return addrs[0] if addrs else "not connected"


def log(message: str) -> None:
    try:
        with open(MENU_LOG, "a") as f:
            # The same timestamp as the actions' `date -Is`.
            f.write(f"{datetime.now().astimezone().isoformat(timespec='seconds')}: menu: {message}\n")
    except OSError:
        pass


# --- The logo ----------------------------------------------------------------

class Logo(Static):
    """The ANSI art from /usr/share/vpinos/logo.ans, with the version and
    IP drawn over its second-to-last row -- the same place the classic
    menu puts them (its print_logo), at the same columns. The IP is
    re-read every few seconds, so it appears once DHCP finishes."""

    def on_mount(self) -> None:
        self.ver = version()
        self.update_logo()
        self.set_interval(5, self.update_logo)

    def update_logo(self) -> None:
        try:
            with open(LOGO, encoding="utf-8") as f:
                lines = [Text.from_ansi(line) for line in f.read().splitlines()]
        except OSError:
            self.update(Text("VPinOS", style="bold bright_cyan"))
            return
        if len(lines) >= 2:
            left = Text.assemble(("Version: ", "red"), (self.ver, "bright_white"))
            right = Text.assemble(("IP: ", "red"), (ip_address(), "bright_white"))
            row = lines[-2]
            row = self.overlay(row, 7, left)
            row = self.overlay(row, 52 - right.cell_len, right)
            lines[-2] = row
        self.update(Text("\n").join(lines))

    @staticmethod
    def overlay(row: Text, start: int, piece: Text) -> Text:
        start = max(0, start)
        return Text.assemble(row[:start], piece, row[start + piece.cell_len:])


# --- Menu items ------------------------------------------------------------

@dataclass
class Item:
    key: str
    label: str
    run: Callable[[], None]
    value: str = ""
    help: str = ""
    marked: Optional[bool] = None  # choice screens: True = the current value


SEPARATOR = None


class MenuScreen(Screen):
    """One menu: the logo, a panel titled with where you are, the items,
    and a line describing the highlighted one. Subclasses list their
    items in items(); they're rebuilt every time the screen comes back,
    so values changed by an action or a choice screen show up."""

    BINDINGS = [
        Binding("escape", "back", "Back", show=False),
        Binding("backspace", "back", "Back", show=False),
    ]

    title_text = ""
    info_text = ""

    def __init__(self, path: tuple[str, ...] = ()) -> None:
        super().__init__()
        self.path = path + (self.title_text,)
        self.current: list[Optional[Item]] = []

    def compose(self) -> ComposeResult:
        with Center(id="logo-row"):
            yield Logo(id="logo")
        with Center(id="panel-row"):
            with Vertical(id="panel"):
                yield Static(id="info")
                yield OptionList(id="menu")
                yield Static(id="help")
        yield Static(
            "↑↓ Move   Enter Select   Esc Back   1-9 / letters: shortcut",
            id="keys",
        )

    def on_mount(self) -> None:
        self.query_one("#panel").border_title = " › ".join(self.path)
        self.rebuild()

    def on_screen_resume(self) -> None:
        self.rebuild()

    def items(self) -> list[Optional[Item]]:
        return []

    def info(self) -> str:
        return self.info_text

    def rebuild(self) -> None:
        menu = self.query_one("#menu", OptionList)
        keep = menu.highlighted
        self.current = self.items()
        menu.clear_options()
        for item in self.current:
            if item is SEPARATOR:
                menu.add_option(None)
            else:
                menu.add_option(Option(self.prompt(item), id=item.key))
        info = self.info()
        info_widget = self.query_one("#info", Static)
        # Plain text, not markup: plugin catalog text has "[Plugin.QR]"
        # in it, which Textual would try to read as a style.
        info_widget.update(Text(info))
        info_widget.display = bool(info)
        options = [i for i in self.current if i is not SEPARATOR]
        if options:
            menu.highlighted = keep if keep is not None and keep < menu.option_count else 0
        menu.focus()

    @staticmethod
    def prompt(item: Item) -> Table:
        grid = Table.grid(expand=True, padding=(0, 1))
        grid.add_column(width=2, style="bold #7fd8e6")
        grid.add_column(ratio=1)
        grid.add_column(justify="right", style="#9fb3c8")
        label = item.label
        if item.marked is not None:
            label = ("● " if item.marked else "○ ") + label
        grid.add_row(item.key, label, item.value)
        return grid

    def item_for(self, key: str) -> Optional[Item]:
        for item in self.current:
            if item is not SEPARATOR and item.key == key:
                return item
        return None

    @on(OptionList.OptionHighlighted)
    def show_help(self, event: OptionList.OptionHighlighted) -> None:
        item = self.item_for(event.option_id or "")
        self.query_one("#help", Static).update(Text(item.help if item else ""))

    @on(OptionList.OptionSelected)
    def select(self, event: OptionList.OptionSelected) -> None:
        item = self.item_for(event.option_id or "")
        if item:
            item.run()

    def on_key(self, event) -> None:
        """Number and letter shortcuts, as in the classic menu."""
        key = event.character.lower() if event.character else ""
        item = self.item_for(key) if key else None
        if item:
            event.stop()
            menu = self.query_one("#menu", OptionList)
            menu.highlighted = menu.get_option_index(item.key)
            item.run()

    def action_back(self) -> None:
        if len(self.app.screen_stack) > 2:
            self.app.pop_screen()

    def back_item(self) -> Item:
        return Item("q", "Back", self.action_back, help="Back to the previous menu.")

    # Helpers for subclasses

    def open(self, screen_class: type["MenuScreen"]) -> Callable[[], None]:
        return lambda: self.app.push_screen(screen_class(self.path))

    def terminal(self, *action: str, restart: bool = False) -> Callable[[], None]:
        return lambda: self.app.run_action_in_terminal(action, restart=restart)


class ChoiceScreen(MenuScreen):
    """A setting with a few fixed values. Selecting one runs the setter
    action (captured, not in the terminal) and goes back."""

    setter = ""
    choices: list[tuple[str, str, str]] = []  # (value, label, help)

    def current_value(self) -> str:
        return ""

    def items(self) -> list[Optional[Item]]:
        cur = self.current_value()
        items: list[Optional[Item]] = []
        for n, (value, label, help_text) in enumerate(self.choices, 1):
            items.append(Item(str(n), label, self.chooser(value, label), help=help_text, marked=value == cur))
        items += [SEPARATOR, Item("q", "Cancel, no change", self.action_back, help="Keep the current setting.")]
        return items

    def chooser(self, value: str, label: str) -> Callable[[], None]:
        def choose() -> None:
            if value == self.current_value():
                self.action_back()
                return
            self.app.run_worker(self.apply(value, label), exclusive=True)
        return choose

    async def apply(self, value: str, label: str) -> None:
        busy = BusyScreen(f"{self.title_text}: {label}…")
        await self.app.push_screen(busy)
        rc, text = await self.app.run_action_captured(self.setter, value)
        self.app.pop_screen()
        if rc == 0:
            if text:
                self.app.notify(" ".join(text.split()), timeout=5)
            self.app.pop_screen()
        else:
            # The actions' messages are wrapped for an 80-column console;
            # the dialog wraps them itself.
            text = " ".join(text.split())
            self.app.push_screen(MessageScreen(text or f"{self.title_text} failed (exit {rc})."))


# --- Dialogs ---------------------------------------------------------------

class ConfirmScreen(ModalScreen[bool]):
    BINDINGS = [
        Binding("y", "answer(True)", show=False),
        Binding("n", "answer(False)", show=False),
        Binding("escape", "answer(False)", show=False),
        Binding("left", "app.focus_previous", show=False),
        Binding("right", "app.focus_next", show=False),
    ]

    def __init__(self, question: str) -> None:
        super().__init__()
        self.question = question

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static(self.question, classes="question")
            with Horizontal(classes="buttons"):
                yield Button("Yes", id="yes", variant="error")
                yield Button("No", id="no", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#no", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_answer(self, answer: bool) -> None:
        self.dismiss(answer)


class MessageScreen(ModalScreen[None]):
    BINDINGS = [Binding("escape,enter,space,q", "close", show=False)]

    def __init__(self, message: str) -> None:
        super().__init__()
        self.message = message

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static(self.message, classes="question")
            with Horizontal(classes="buttons"):
                yield Button("OK", id="ok", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#ok", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss()

    def action_close(self) -> None:
        self.dismiss()


class BusyScreen(ModalScreen[None]):
    """Up while a setter runs. On kmscon a Console Rotation or GPU Driver
    change restarts the console, which ends this menu while this is still
    showing; autologin brings a fresh menu back."""

    def __init__(self, message: str) -> None:
        super().__init__()
        self.message = message

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static(self.message, classes="question")


# --- The menus ---------------------------------------------------------------

class MainScreen(MenuScreen):
    title_text = "Main"

    def __init__(self) -> None:
        super().__init__(())

    def items(self) -> list[Optional[Item]]:
        if is_installed():
            last = Item("5", "Update VPinOS", self.terminal("update", restart=True),
                         help="Install the latest VPinOS updates (needs internet).")
        else:
            last = Item("5", "Install VPinOS", self.install,
                         help="Install VPinOS from this USB stick to a disk.")
        items: list[Optional[Item]] = [
            Item("1", "Setup/Configuration", self.open(SetupScreen),
                 help="VPinOS, VPX (VR included) and VPinFE settings, and the beta channel."),
            Item("2", "Frontends", self.open(FrontendsScreen), help="VPinFE, or Visual Pinball's own mini-frontend."),
            Item("3", "Tools", self.open(ToolsScreen), help="System info, VPX Editor, vpxtool and Pinscape-Cross."),
            Item("4", "Testing", self.open(TestingScreen), help="Try the cabinet out."),
            last,
            SEPARATOR,
            Item("q", "Quit to shell", self.quit, help="Leave the menu for a command prompt (type vpinos-menu to come back)."),
            Item("s", "Shutdown", self.confirm("Shut down now?", "shutdown"), help="Turn the cabinet off."),
            Item("r", "Reboot", self.confirm("Reboot now?", "reboot"), help="Restart the cabinet."),
        ]
        return items

    def install(self) -> None:
        """With more than one screen, ask which one the installer opens
        on first, the same as VPinOS Configuration."""
        monitors = connected_monitors()
        if len(monitors) > 1:
            self.app.push_screen(InstallMonitorPickScreen(self.path, monitors))
        else:
            self.app.run_action_in_terminal(("install",))

    def info(self) -> str:
        """On a live session, whether its settings survive a reboot."""
        if is_installed():
            return ""
        state, message = persistence()
        if state == "none":
            return 'Settings are lost on reboot. To keep them, pick "save settings to USB" at the boot menu.'
        return message

    def quit(self) -> None:
        self.app.exit()

    def confirm(self, question: str, action: str) -> Callable[[], None]:
        return confirm(self, question, action, action)

    def action_back(self) -> None:
        pass


def confirm(screen: MenuScreen, question: str, action: str, name: str) -> Callable[[], None]:
    """Asks first, then runs the action in the terminal. A No is logged
    as "selected <name>, cancelled", the action itself logs a Yes."""
    def ask() -> None:
        def answered(yes: Optional[bool]) -> None:
            if yes:
                screen.app.run_action_in_terminal((action,))
            else:
                log(f"selected {name}, cancelled")
        screen.app.push_screen(ConfirmScreen(question), answered)
    return ask


class SetupScreen(MenuScreen):
    """Everything that configures the cabinet, in four groups, each its
    own submenu."""

    title_text = "Setup/Configuration"

    def items(self) -> list[Optional[Item]]:
        return [
            Item("1", "VPinOS", self.open(SetupVpinosScreen),
                 help="Screens, console rotation, GPU driver, network, what starts at boot."),
            Item("2", "VPX", self.open(SetupVpxScreen),
                 help="Visual Pinball: VPXConfig, the optional addon plugins, VR, Capture Media."),
            Item("3", "VPinFE", self.open(SetupVpinfeScreen),
                 help="VPinFE's button and controller mapping."),
            Item("4", "Beta Channel", self.open(SetupBetaScreen),
                 help="Try beta versions before they're released, such as VPinFE 3.0."),
            SEPARATOR,
            self.back_item(),
        ]


class SetupVpinosScreen(MenuScreen):
    title_text = "VPinOS"

    def items(self) -> list[Optional[Item]]:
        items: list[Optional[Item]] = [
            Item("1", "Console Rotation", self.open(ConsoleRotationScreen),
                 value=ROTATIONS[console_rotation()],
                 help="Turn this menu for a Table screen mounted in portrait."),
            Item("2", "GPU Driver", self.open(GpuDriverScreen), value=gpu_driver(),
                 help="Open-source Mesa/NVK, or the NVIDIA proprietary or legacy driver."),
            Item("3", "VPinOS Configuration", self.vpinos_config,
                 help="Screens, refresh rates, table rotation, VPinball and VPinFE options."),
            Item("4", "Network Settings", self.terminal("network"),
                 help="Wired and Wi-Fi connections, and the hostname."),
        ]
        if settings_kept():
            items.append(Item("5", "Boot on startup", self.open(BootModeScreen), value=boot_mode(),
                              help="What starts when the cabinet is switched on."))
        return items + [SEPARATOR, self.back_item()]

    def vpinos_config(self) -> None:
        """With more than one screen, ask which one to open on first:
        this menu shows on every screen, but vpinos-config opens on one,
        and that one may be a small or partly covered DMD."""
        monitors = connected_monitors()
        if len(monitors) > 1:
            self.app.push_screen(MonitorPickScreen(self.path, monitors))
        else:
            self.app.run_action_in_terminal(("vpinos-config",))


class SetupVpxScreen(MenuScreen):
    title_text = "VPX"

    def items(self) -> list[Optional[Item]]:
        return [
            Item("1", "VPXConfig", self.terminal("vpxconfig"),
                 help="Advanced VPinball configuration (VPinballX.ini)."),
            Item("2", "VPX Addon Plugins", self.open(VpxPluginsScreen),
                 help="Optional Visual Pinball plugins, such as the QR scanner plugin."),
            Item("3", "VR", self.open(VrScreen), help="Play in a VR headset over WiVRn."),
            Item("4", "Capture Media", self.open(CaptureMediaScreen),
                 help="Record each table's attract mode as frontend videos and stills."),
            SEPARATOR,
            self.back_item(),
        ]


class CaptureMediaScreen(MenuScreen):
    """Setup/Configuration > VPX > Capture Media (vpinos-capture-media):
    only what's missing, or everything again (asked first). Both run in
    the terminal (action capture-media), which says what it will do and
    shows the summary afterwards."""

    title_text = "Capture Media"
    info_text = ("Records each table's attract mode as a video and a still for every "
                 "screen in use, at that screen's resolution, into the table's medias/ folder.")

    def items(self) -> list[Optional[Item]]:
        tables, missing = capture_media_status()
        return [
            Item("1", "Capture missing media", self.terminal("capture-media", "missing"),
                 value=f"{missing} of {tables} tables",
                 help="What a table doesn't have yet, and all of it for a table whose .vpx or .directb2s changed since its last capture."),
            Item("2", "Recapture everything", self.recapture, value=f"{tables} tables",
                 help="Every table again. The files replaced are moved to medias.replaced/."),
            SEPARATOR,
            Item("q", "Back", self.action_back, help="Back to VPX."),
        ]

    def recapture(self) -> None:
        def answered(yes: Optional[bool]) -> None:
            if yes:
                self.app.run_action_in_terminal(("capture-media", "all"))
            else:
                log("selected setup/vpx/capture-media all, cancelled")
        self.app.push_screen(
            ConfirmScreen("Capture every table's media again? The current files are moved to medias.replaced/."),
            answered)


class SetupVpinfeScreen(MenuScreen):
    title_text = "VPinFE"

    def items(self) -> list[Optional[Item]]:
        return [
            Item("1", "VPinFE Map Controls", self.terminal("vpinfe-map-controls"),
                 help="Map your buttons and controller in VPinFE."),
            SEPARATOR,
            self.back_item(),
        ]


class SetupBetaScreen(MenuScreen):
    title_text = "Beta Channel"

    def items(self) -> list[Optional[Item]]:
        return [
            Item("1", "VPinFE 3.0 Beta", self.open(VpinfeBetaScreen), value=vpinfe_beta_state(),
                 help="Try the VPinFE 3.0 beta, or go back to VPinFE 2.x."),
            SEPARATOR,
            self.back_item(),
        ]


class MonitorPickScreen(MenuScreen):
    """Which screen a windowed program opens on. The picked connector name
    is passed to `action` in vpinos-menu-actions."""
    title_text = "VPinOS Configuration"
    info_text = "Which screen should VPinOS Configuration open on? Pick one you can see all of."
    action = "vpinos-config"
    program = "VPinOS Configuration"
    back_help = "Back to VPinOS."

    def __init__(self, path: tuple[str, ...], monitors: list[Monitor]) -> None:
        super().__init__(path)
        self.monitors = monitors
        self.table = saved_table()

    def default(self) -> str:
        """The saved Table, else the screen with the most pixels."""
        names = [m.name for m in self.monitors]
        if self.table in names:
            return self.table
        return max(self.monitors, key=lambda m: m.width * m.height).name

    def items(self) -> list[Optional[Item]]:
        items: list[Optional[Item]] = []
        self.key_of: dict[str, str] = {}
        for n, mon in enumerate(self.monitors[:9], 1):
            self.key_of[mon.name] = str(n)
            label = f"{mon.name}  {mon.model}" if mon.model else mon.name
            value = f"{mon.width}x{mon.height}" if mon.width else ""
            if mon.name == self.table:
                value += "  Table"
            items.append(Item(str(n), label, self.chooser(mon.name), value=value,
                              help=f"Open {self.program} on {mon.name}."))
        return items + [SEPARATOR, Item("q", "Cancel", self.action_back, help=self.back_help)]

    def on_mount(self) -> None:
        super().on_mount()
        key = self.key_of.get(self.default())
        if key:
            menu = self.query_one("#menu", OptionList)
            menu.highlighted = menu.get_option_index(key)

    def chooser(self, name: str) -> Callable[[], None]:
        def choose() -> None:
            app = self.app
            app.pop_screen()
            app.run_action_in_terminal((self.action, name))
        return choose


class InstallMonitorPickScreen(MonitorPickScreen):
    title_text = "Install VPinOS"
    info_text = "Which screen should the installer open on? Pick one you can see all of."
    action = "install"
    program = "the installer"
    back_help = "Back to the main menu."


class ConsoleRotationScreen(ChoiceScreen):
    title_text = "Console Rotation"
    setter = "set-console-rotation"
    choices = [
        ("0", "Normal", "Landscape (the default)."),
        ("3", "90 Left", "Portrait, turned 90° to the left."),
        ("1", "90 Right", "Portrait, turned 90° to the right."),
    ]

    def current_value(self) -> str:
        return console_rotation()


class GpuDriverScreen(ChoiceScreen):
    title_text = "GPU Driver"
    setter = "set-gpu-driver"
    choices = [
        ("default", "Default", "The open-source Mesa/NVK driver."),
        ("nvidia", "NVIDIA proprietary", "NVIDIA's own driver (RTX 20/GTX 16 and newer; Secure Boot must be off)."),
        ("nvidia-legacy", "NVIDIA legacy", "NVIDIA's 580 driver for GTX 750 to 10-series and Titan V (Secure Boot must be off; no VR hardware encoding)."),
    ]

    def current_value(self) -> str:
        return gpu_driver()


class BootModeScreen(ChoiceScreen):
    # To add a program here, see the `manage-boot-programs` skill in
    # notes/skills/: this list, the classic menu's, the action, the
    # profile script, the audit check and the docs move together.
    title_text = "Boot on startup"
    setter = "set-boot-mode"
    choices = [
        ("menu", "VPinOS menu", "Start in this menu (the default)."),
        ("vpinfe", "VPinFE", "Start straight in VPinFE."),
        ("vpx-frontend", "VPX Mini-Frontend", "Start straight in Visual Pinball's own mini-frontend."),
    ]

    def current_value(self) -> str:
        return boot_mode()


class VpinfeBetaScreen(MenuScreen):
    """Join or Leave, each run in the terminal: they install through apt,
    whose output has to stay visible (vpinos-vpinfe-beta-setup.sh). The
    action asks before it changes anything."""

    title_text = "VPinFE 3.0 Beta"

    def items(self) -> list[Optional[Item]]:
        joined = vpinfe_beta_state() == "joined"
        return [
            Item("1", "Join", self.terminal("vpinfe-beta", "join"), marked=joined,
                 help="Install the VPinFE 3.0 beta; Update VPinOS keeps it on the newest beta."),
            Item("2", "Leave", self.terminal("vpinfe-beta", "leave"), marked=not joined,
                 help="Go back to VPinFE 2.x with your settings from before the beta."),
            SEPARATOR,
            self.back_item(),
        ]


class VpxPluginsScreen(MenuScreen):
    """The plugins Setup/Configuration > VPX > VPX Addon Plugins offers, one row each, from
    the catalog (vpx_plugins)."""

    title_text = "VPX Addon Plugins"

    def info(self) -> str:
        return "" if vpx_plugins() else "No plugins available."

    def items(self) -> list[Optional[Item]]:
        items: list[Optional[Item]] = []
        for n, plugin in enumerate(vpx_plugins()[:9], 1):
            items.append(Item(str(n), plugin["NAME"], self.plugin_screen(plugin),
                              value=vpx_plugin_state(plugin["id"]), help=plugin.get("HELP", "")))
        return items + [SEPARATOR, self.back_item()]

    def plugin_screen(self, plugin: dict[str, str]) -> Callable[[], None]:
        return lambda: self.app.push_screen(VpxPluginScreen(self.path, plugin))


class VpxPluginScreen(MenuScreen):
    """One plugin: what it is, and Install or Remove, each run in the
    terminal (action vpx-plugin, which asks first). Updates come with
    Update VPinOS, so there's no item for them."""

    def __init__(self, path: tuple[str, ...], plugin: dict[str, str]) -> None:
        self.title_text = plugin["NAME"]
        self.plugin = plugin
        super().__init__(path)

    def info(self) -> str:
        lines = [self.plugin.get("INFO", "")]
        state = vpx_plugin_state(self.plugin["id"])
        if state == "installed":
            ver = output("dpkg-query", "-W", "-f=${Version}", self.plugin["PACKAGE"])
            lines.append(f"Installed: {ver}")
        else:
            lines.append(state[:1].upper() + state[1:] + ".")
            if state == "not installed" and not is_installed():
                lines.append("Live USB: an install is lost on reboot.")
        if self.plugin.get("LINK"):
            lines.append(self.plugin["LINK"])
        return "\n".join(line for line in lines if line)

    def items(self) -> list[Optional[Item]]:
        state = vpx_plugin_state(self.plugin["id"])
        size = self.plugin.get("SIZE", "")
        items: list[Optional[Item]] = []
        if state == "installed":
            items.append(Item("1", "Remove", self.terminal("vpx-plugin", "remove", self.plugin["id"]),
                              help="Remove the plugin and turn it off; its settings are kept."))
        elif state == "not installed":
            items.append(Item("1", "Install", self.terminal("vpx-plugin", "install", self.plugin["id"]),
                              help=f"Install it ({size + ', ' if size else ''}needs internet) and turn it on in VPinballX.ini."))
        return items + [SEPARATOR, Item("q", "Back", self.action_back, help="Back to VPX Addon Plugins.")]


class SshPasswordAuthScreen(ChoiceScreen):
    title_text = "SSH Password Authentication"
    setter = "set-ssh-password-auth"
    choices = [
        ("on", "Enable", "Allow SSH logins with a password (live USB testing)."),
        ("off", "Disable", "Keys only (the default)."),
    ]

    def current_value(self) -> str:
        return ssh_password_auth()


class FrontendsScreen(MenuScreen):
    """The table browsers, main menu item 2."""

    title_text = "Frontends"

    def items(self) -> list[Optional[Item]]:
        return [
            Item("1", "VPinFE", self.terminal("vpinfe"), help="Start the VPinFE frontend."),
            Item("2", "VPX Mini-Frontend", self.terminal("vpx-frontend"),
                 help="Start Visual Pinball's own table browser (TableFolders in VPinballX.ini)."),
            SEPARATOR,
            self.back_item(),
        ]


class TestingScreen(MenuScreen):
    title_text = "Testing"

    def items(self) -> list[Optional[Item]]:
        items: list[Optional[Item]] = [
            Item("1", "VPX Tables", self.open(TestingVpxTablesScreen),
                 help="The example table, and tables that test the speakers and DOF toys."),
        ]
        if not is_installed():
            items += [
                Item("2", "SSH Password Authentication", self.open(SshPasswordAuthScreen),
                     value=ssh_password_auth(), help="Allow SSH logins with a password while testing."),
            ]
        return items + [SEPARATOR, self.back_item()]


class TestingVpxTablesScreen(MenuScreen):
    title_text = "VPX Tables"

    def items(self) -> list[Optional[Item]]:
        return [
            Item("1", "Example Table", self.terminal("example-table"),
                 help="Play VPinball's bundled example table."),
            Item("2", "SSF Speaker Test", self.terminal("ssf-test-table"), value=ssf_test_table_state(),
                 help="Check a 7.1 SSF cabinet's speakers one at a time (installs on first use, ~9 MB)."),
            Item("3", "DOF Test", self.terminal("dof-test-table"), value=dof_test_table_state(),
                 help="Step through DOF events E901-E990 to test each toy (installs on first use, ~8 MB)."),
            SEPARATOR,
            self.back_item(),
        ]


class ToolsScreen(MenuScreen):
    title_text = "Tools"

    def items(self) -> list[Optional[Item]]:
        return [
            Item("1", "System", self.open(ToolsSystemScreen),
                 help="System info, and resetting a live USB's saved settings."),
            Item("2", "VPX", self.open(ToolsVpxScreen), help="VPX Editor and vpxtool."),
            Item("3", "DOF", self.open(ToolsDofScreen), help="Pinscape-Cross, for Pinscape Pico boards."),
            SEPARATOR,
            self.back_item(),
        ]


class ToolsVpxScreen(MenuScreen):
    title_text = "VPX"

    def items(self) -> list[Optional[Item]]:
        return [
            Item("1", "VPX Editor", self.terminal("vpx-editor"), value=vpx_editor_state(),
                 help="Edit tables (installs on first use, ~530 MB)."),
            Item("2", "vpxtool", self.terminal("vpxtool"), value=vpxtool_state(),
                 help="Command-line table tools in a shell (installs on first use, ~6 MB)."),
            SEPARATOR,
            self.back_item(),
        ]


class ToolsDofScreen(MenuScreen):
    title_text = "DOF"

    def items(self) -> list[Optional[Item]]:
        return [
            Item("1", "Pinscape-Cross", self.terminal("pinscape-cross"), value=pinscape_cross_state(),
                 help="Configure a Pinscape Pico board (installs on first use, up to ~180 MB)."),
            SEPARATOR,
            self.back_item(),
        ]


class ToolsSystemScreen(MenuScreen):
    title_text = "System"

    def items(self) -> list[Optional[Item]]:
        items: list[Optional[Item]] = [
            Item("1", "System Info (Debug)", self.terminal("sysinfo"),
                 help="Hardware, drivers, screens and sound devices."),
        ]
        if persistence()[0] == "saving":
            items.append(Item("2", "Reset Saved Settings",
                              confirm(self, "Clear all saved settings on this USB stick and reboot?",
                                      "reset-saved-settings", "tools/reset-saved-settings"),
                              help="Start fresh: clears what's saved on this USB stick, then reboots."))
        return items + [SEPARATOR, self.back_item()]


class VrScreen(MenuScreen):
    title_text = "VR"

    def info(self) -> str:
        if not vr_installed():
            return "Components: not installed (see Setup)"
        status = output("/usr/libexec/vpinos/vpinos-vr.sh", "status")
        return "Components: installed" + (f"\n{status}" if status else "")

    def items(self) -> list[Optional[Item]]:
        return [
            Item("1", "Setup", self.open(VrSetupScreen), help="GPU driver and installing the VR components."),
            Item("2", "Start VR server", self.vr("vr-start"), help="Start WiVRn and turn VR on in VPinball."),
            Item("3", "Stop VR server", self.vr("vr-stop"), help="Stop WiVRn and put VPinball's VR setting back."),
            Item("4", "WiVRn Dashboard", self.vr("vr-dashboard"), help="WiVRn's own settings window."),
            Item("5", "Connect headset over USB", self.vr("vr-connect-usb"), help="Use a headset plugged in by USB."),
            Item("6", "Pair new headset", self.vr("vr-pair"), help="Pair a new headset (USB or Wi-Fi) with a PIN."),
            Item("7", "Launch VPinball Example Table", self.vr("vr-example-table"),
                 help="Play the example table in the headset."),
            Item("8", "Show server log", self.vr("vr-log"), help="Follow the WiVRn log (Ctrl+C to stop)."),
            SEPARATOR,
            self.back_item(),
        ]

    def vr(self, action: str) -> Callable[[], None]:
        def run() -> None:
            if not vr_installed():
                self.app.notify("VR components not installed, run Setup in this menu first.", severity="warning")
                return
            self.app.run_action_in_terminal((action,))
        return run


class VrSetupScreen(MenuScreen):
    title_text = "Setup"

    def info(self) -> str:
        lines = []
        if not is_installed():
            lines.append("Live USB: VR components are lost on reboot.")
        if vr_installed():
            ver = output("dpkg-query", "-W", "-f=${Version}", "wivrn")
            lines.append(f"WiVRn {ver} -- the headset's WiVRn app must be this same version.")
        return "\n".join(lines)

    def items(self) -> list[Optional[Item]]:
        # GPU Driver is the same screen as Setup/Configuration > VPinOS > GPU Driver -- a second
        # way in for VR-only users (NVENC needs the proprietary driver).
        return [
            Item("1", "GPU Driver", self.open(GpuDriverScreen), value=gpu_driver(),
                 help="NVIDIA's encoder (NVENC) needs the proprietary driver."),
            Item("2", "Install VR components", self.terminal("vr-install"),
                 value="installed" if vr_installed() else "not installed",
                 help="Install WiVRn, adb and the encoder libraries (needs internet)."),
            SEPARATOR,
            self.back_item(),
        ]


# --- The app ---------------------------------------------------------------

class VpinosMenu(App):
    CSS = """
    Screen {
        background: #000000;
        layout: vertical;
    }
    #logo-row {
        height: auto;
        margin-top: 1;
    }
    #logo {
        width: auto;
        height: auto;
    }
    #panel-row {
        height: 1fr;
        margin-top: 1;
    }
    #panel {
        width: 66;
        max-width: 100%;
        height: auto;
        max-height: 100%;
        border: round #2ab7ca;
        border-title-color: #ffffff;
        border-title-style: bold;
        background: transparent;
        padding: 0 1;
    }
    #info {
        color: #c8d3dc;
        padding: 0 1;
        margin-bottom: 1;
        height: auto;
    }
    #menu {
        background: transparent;
        border: none;
        height: auto;
        padding: 0;
    }
    #menu:focus {
        border: none;
    }
    #menu > .option-list--option-highlighted,
    #menu:focus > .option-list--option-highlighted {
        background: #1d6f87;
        color: #ffffff;
        text-style: bold;
    }
    #menu > .option-list--separator {
        color: #2a4552;
    }
    #help {
        color: #8fa3b3;
        padding: 0 1;
        margin-top: 1;
        height: auto;
        min-height: 1;
    }
    #keys {
        dock: bottom;
        height: 1;
        background: #0b2230;
        color: #8fa3b3;
        content-align: center middle;
    }
    ModalScreen {
        background: #000000 60%;
        align: center middle;
    }
    .dialog {
        width: 52;
        max-width: 100%;
        height: auto;
        border: round #2ab7ca;
        background: #06121a;
        padding: 1 2;
    }
    .question {
        width: 100%;
        content-align: center middle;
        text-align: center;
    }
    .buttons {
        width: 100%;
        height: auto;
        align: center middle;
        margin-top: 1;
    }
    .buttons Button {
        margin: 0 2;
        min-width: 10;
    }
    """

    ENABLE_COMMAND_PALETTE = False

    def __init__(self) -> None:
        super().__init__()
        self.ansi_theme_dark = XTERM_COLOURS

    def on_mount(self) -> None:
        self.push_screen(MainScreen())

    def run_action_in_terminal(self, action: tuple[str, ...], restart: bool = False) -> None:
        """Runs a vpinos-menu-actions action in the real terminal, with
        this menu suspended -- Hyprland launches, apt and nmtui need the
        terminal to themselves."""
        with self.suspend():
            sys.stdout.write("\033[H\033[2J")
            sys.stdout.flush()
            try:
                subprocess.run([ACTIONS, *action])
            except OSError as e:
                print(f"vpinos-menu: can't run {ACTIONS}: {e}")
                input("Press Enter to continue...")
        if restart:
            # The update may have replaced this menu (vpinos-core): start
            # the new one rather than keep running the old code.
            self.exit("restart")
            return
        # Coming back from suspend() doesn't fire on_screen_resume, so
        # re-read the values the action may have changed (e.g. "installed").
        if isinstance(self.screen, MenuScreen):
            self.screen.rebuild()

    async def run_action_captured(self, *action: str) -> tuple[int, str]:
        """Runs an action that only prints a message (the setters)."""
        try:
            proc = await asyncio.create_subprocess_exec(
                ACTIONS, *action,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
        except OSError as e:
            return 1, f"Can't run {ACTIONS}: {e}"
        out, _ = await proc.communicate()
        return proc.returncode or 0, out.decode(errors="replace").strip()


def main() -> None:
    result = VpinosMenu().run()
    if result == "restart":
        os.execv("/usr/bin/vpinos-menu", ["vpinos-menu"])


if __name__ == "__main__":
    main()
