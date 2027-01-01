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
import concurrent.futures
import glob
import json
import os
import re
import socket
import subprocess
import sys
import threading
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
# VPinOS Remote (vpinos-remote, the phone remote) talks to this menu
# over a socket in the user's runtime dir, see RemoteSocket. The fixed
# /run/user/<uid>, not $XDG_RUNTIME_DIR: vpinos-remote is a system
# service and has no session to take it from.
REMOTE_PORT = 7777
REMOTE_SOCKET = f"/run/user/{os.getuid()}/vpinos-menu.sock"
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


# Written once the menu has opened GPU Driver by itself at startup, so it
# only does that once. Lost on reboot with a live session that doesn't
# save settings, like the driver choice itself.
GPU_DRIVER_ASKED = os.path.expanduser("~/.local/state/vpinos/gpu-driver-asked")


def has_nvidia_gpu() -> bool:
    """An NVIDIA display controller (PCI class 0x03), not just its HDMI
    audio function."""
    for dev in glob.glob("/sys/bus/pci/devices/*"):
        if read(os.path.join(dev, "vendor")) == "0x10de" and read(os.path.join(dev, "class")).startswith("0x03"):
            return True
    return False


def ask_gpu_driver_first() -> bool:
    """An NVIDIA card still on the default open-source driver, not asked
    before: the screens can stay black or go blank (the installer, a
    console restart) until the NVIDIA driver is picked."""
    if gpu_driver() != "default" or os.path.exists(GPU_DRIVER_ASKED) or not has_nvidia_gpu():
        return False
    try:
        os.makedirs(os.path.dirname(GPU_DRIVER_ASKED), exist_ok=True)
        with open(GPU_DRIVER_ASKED, "w"):
            pass
    except OSError:
        pass
    return True


def boot_mode() -> str:
    return read("/etc/vpinos/boot-mode", "menu")


def boot_shutdown() -> str:
    """Shutdown on exit, on or off (the actions' boot_shutdown_label)."""
    return "on" if read("/etc/vpinos/boot-shutdown") == "on" else "off"


# Shutdown on exit's countdown, in seconds.
BOOT_SHUTDOWN_SECONDS = 15


ROTATIONS = {"0": "Normal", "3": "90 Left", "1": "90 Right"}


def console_rotation() -> str:
    """fbcon's numbering (see vpinos-console-rotation.sh)."""
    value = read("/etc/vpinos/console-rotation", "0")
    return value if value in ROTATIONS else "0"


def ssh_password_auth() -> str:
    return "on" if os.path.exists(SSH_TESTING_CONF) else "off"


@dataclass
class SoundCard:
    state: str  # default, fallback, on or off
    name: str
    desc: str
    setup: str  # its speaker setup, empty when it has none
    setups: str  # how many it has: "0" when it can't play, empty when not known (off)

    @property
    def can_play(self) -> bool:
        return self.setups != "0"


def sound_cards() -> list[SoundCard]:
    """Each sound card, in ALSA card order, PipeWire's own, so a card
    keeps its row when it's switched (vpinos-sound-cards.sh list)."""
    cards = []
    for line in output("/usr/libexec/vpinos/vpinos-sound-cards.sh", "list").split("\n"):
        fields = line.split("\t")
        if len(fields) >= 3:
            state, name, desc, setup, setups = (fields + ["", ""])[:5]
            cards.append(SoundCard(state, name, desc or name, setup, setups))
    return cards


def speaker_setups(card: str) -> list[tuple[bool, bool, str, str]]:
    """(current, connected, profile, description) of each speaker setup
    of a sound card (vpinos-sound-cards.sh setups)."""
    setups = []
    # Not stripped as a whole: the first field is empty but for the
    # current one.
    for line in output("/usr/libexec/vpinos/vpinos-sound-cards.sh", "setups", card).split("\n"):
        fields = line.split("\t")
        if len(fields) < 4:
            fields.insert(0, "")
        if len(fields) == 4:
            setups.append((fields[0] == "*", fields[1] == "yes", fields[2], fields[3]))
    return setups


def remote_control() -> str:
    """VPinOS Remote's state, on or off (vpinos-remote-control.sh status)."""
    value = output("/usr/libexec/vpinos/vpinos-remote-control.sh", "status")
    return value if value in ("on", "off") else "off"


VPINFE_JSON = os.path.expanduser("~/.config/vpinfe/vpinfe.json")


def vpinfe_port() -> int:
    try:
        with open(VPINFE_JSON) as f:
            return int(json.load(f).get("settings", {}).get("network", {}).get("http_port") or 8001)
    except (OSError, ValueError, AttributeError, TypeError):
        return 8001


def vpinfe_running() -> bool:
    """VPinFE serves its Manager itself, so it's there only while VPinFE runs."""
    try:
        with socket.create_connection(("127.0.0.1", vpinfe_port()), timeout=1):
            return True
    except OSError:
        return False


def vpinfe_manager_urls() -> tuple[list[str], str]:
    """Where another device opens VPinFE's web Manager while VPinFE runs:
    (urls, problem). The cabinet's mDNS name first when avahi answers for
    it, then every IPv4 address. Port and reach from vpinfe.json's
    settings.network (VPinFE's defaults when it's missing)."""
    try:
        with open(VPINFE_JSON) as f:
            network = json.load(f).get("settings", {}).get("network", {})
    except (OSError, ValueError, AttributeError):
        network = {}
    if network.get("http_bind") == "127.0.0.1":
        return [], "VPinFE only accepts connections from this cabinet (Reachable From: This Device Only)."
    urls = cabinet_urls(network.get("http_port") or 8001)
    return urls, "" if urls else "No network connection yet."


def cabinet_urls(port) -> list[str]:
    """http://<cabinet>:<port> for another device on the network: the
    mDNS name first when avahi answers for it, then every IPv4 address.
    Empty without a network connection."""
    ips = [ip for ip in output("hostname", "-I").split()
           if re.fullmatch(r"\d+(\.\d+){3}", ip) and not ip.startswith("127.")]
    if not ips:
        return []
    name = mdns_name()
    urls = [f"http://{name}:{port}"] if name else []
    return urls + [f"http://{ip}:{port}" for ip in ips]


def mdns_name() -> str:
    """The .local name avahi answers to, "" without avahi. Asked from
    avahi itself, not made from the hostname: every cabinet is named
    vpinos, and with two on one network avahi renames the second
    (vpinos-2.local), so vpinos.local there would open the other one."""
    if not os.path.exists("/run/avahi-daemon/socket"):
        return ""
    m = re.fullmatch(r's "([^"\s]+\.local)"', output(
        "busctl", "--system", "call", "org.freedesktop.Avahi", "/",
        "org.freedesktop.Avahi.Server", "GetHostNameFqdn"))
    return m[1] if m else ""


def show_address(app: App, message: str, urls: list[str]) -> None:
    """The message, the addresses and a QR code of the first one. The
    .local name when there is one: some phone cameras (Nothing Phone 2)
    offer to open only addresses with a name, and show a bare IP address
    as plain text."""
    message += "\n\n" + "\n".join(urls)
    qr = qr_text(urls[0])
    app.push_screen(QrMessageScreen(message, qr) if qr else MessageScreen(message))


def qr_text(data: str) -> Optional[Text]:
    """A QR code drawn with half blocks, dark on light with the quiet zone
    the standard asks for, so phone cameras read it on any terminal
    colours. None without python3-segno."""
    try:
        import segno
    except ImportError:
        return None
    quiet = 2
    matrix = segno.make(data, error="m", micro=False).matrix
    rows = ([bytearray(len(matrix[0]) + 2 * quiet)] * quiet
            + [bytearray(quiet) + bytearray(r) + bytearray(quiet) for r in matrix]
            + [bytearray(len(matrix[0]) + 2 * quiet)] * quiet)
    if len(rows) % 2:
        rows.append(bytearray(len(rows[0])))
    lines = []
    for top, bottom in zip(rows[0::2], rows[1::2]):
        line = Text()
        for t, b in zip(top, bottom):
            line.append("▀", style=f"{'black' if t else 'white'} on {'black' if b else 'white'}")
        lines.append(line)
    return Text("\n").join(lines)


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


def vpxtool_state() -> str:
    if output("/usr/libexec/vpinos/vpinos-vpxtool-setup.sh", "status") == "installed":
        return ""
    return "not installed"


def pup_layer_editor_state() -> str:
    if output("/usr/libexec/vpinos/vpinos-pup-layer-editor-setup.sh", "status") == "installed":
        return ""
    return "not installed"


def pinscape_cross_state() -> str:
    if not is_amd64():
        return "amd64 only"
    if output("/usr/libexec/vpinos/vpinos-pinscape-cross-setup.sh", "status") == "installed":
        return ""
    return "not installed"


def pinone_config_tool_state() -> str:
    if not is_amd64():
        return "amd64 only"
    if output("/usr/libexec/vpinos/vpinos-pinone-config-tool-setup.sh", "status") == "installed":
        return ""
    return "not installed"


def pinscape_kl25z_config_state() -> str:
    if output("/usr/libexec/vpinos/vpinos-pinscape-kl25z-config-setup.sh", "status") == "installed":
        return ""
    return "not installed"


def ledwiz_tester_state() -> str:
    if output("/usr/libexec/vpinos/vpinos-ledwiz-tester-setup.sh", "status") == "installed":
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
    "id" is the file name, which the actions take. Sorted by ORDER (a
    number, default 50, lower first), then NAME; vpinos-vpx-plugins list
    uses the same order."""
    found = []
    for path in glob.glob(os.path.join(VPX_PLUGIN_CATALOG, "*.conf")):
        fields = dict(re.findall(r'^([A-Z_]+)="([^"]*)"', read(path), re.M))
        fields["id"] = os.path.basename(path)[:-len(".conf")]
        if fields.get("ID") and fields.get("NAME") and fields.get("PACKAGE"):
            found.append(fields)
    def order(p: dict[str, str]) -> int:
        value = p.get("ORDER", "")
        return int(value) if value.isdigit() else 50

    return sorted(found, key=lambda p: (order(p), p["NAME"].lower()))


def vpx_plugin_state(plugin_id: str) -> str:
    """installed, not installed, or e.g. "amd64 only"."""
    return output(VPX_PLUGINS, "state", plugin_id) or "unknown"


def vpmu_app_state() -> str:
    """The VPMU App comes with the VPMUnleashed plugin's package."""
    state = vpx_plugin_state("vpmu")
    return "" if state == "installed" else state


# Next to this file: /usr/libexec/vpinos/ when installed, the checkout's
# copy when run from vpinos-core/src.
CUSTOM_MENU = os.path.join(os.path.dirname(os.path.realpath(__file__)), "vpinos-custom-menu")


@dataclass
class CustomEntry:
    id: str
    name: str
    help: str


def custom_entries(*args: str) -> list[CustomEntry]:
    """The cabinet owner's own entries from ~/.config/vpinos/menu.d/,
    as vpinos-custom-menu reads and checks them (the only reader, shared
    with the classic menu, the actions and the boot-on-startup login):
    `list <section>` or `boot-list`. Sorted by NAME."""
    found = []
    for line in output(CUSTOM_MENU, *args).splitlines():
        fields = line.split("\t")
        if len(fields) >= 2 and fields[0] and fields[1]:
            found.append(CustomEntry(fields[0], fields[1], fields[2] if len(fields) > 2 else ""))
    return found


def boot_mode_label() -> str:
    """Boot on startup's value as the menus show it: a custom entry
    (custom:<id>) by its NAME."""
    mode = boot_mode()
    if mode.startswith("custom:"):
        return output(CUSTOM_MENU, "name", mode[len("custom:"):]) or mode
    return mode


TEST_BUILDS = "/usr/libexec/vpinos/vpinos-test-builds"
TEST_BUILDS_STATE = "/var/lib/vpinos-core/test-builds"


def active_tests() -> dict[str, dict]:
    """The installed test builds (vpinos-test-builds), by package. Read
    here rather than through the tool: the main menu asks every time it
    shows. The same rule as the tool's active_tests: a state file counts
    only while its version is the installed one."""
    found = {}
    for path in sorted(glob.glob(os.path.join(TEST_BUILDS_STATE, "*.json"))):
        try:
            test = json.loads(read(path))
            if output("dpkg-query", "-W", "-f=${Version}", test["package"]) == test["version"]:
                found[test["package"]] = test
        except (ValueError, KeyError, TypeError):
            continue
    return found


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
    # The option's id when key isn't one: items past 9 (custom entries,
    # Boot on startup's custom choices) have no shortcut key, "".
    id: str = ""

    @property
    def option_id(self) -> str:
        return self.id or self.key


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
        self.info_shown = ""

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
                menu.add_option(Option(self.prompt(item), id=item.option_id))
        info = self.info()
        self.info_shown = info  # for the remote (RemoteSocket)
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
        # Plain text, not markup: "[default]" would be read as a style.
        grid.add_row(item.key, Text(label), Text(item.value))
        return grid

    def item_for(self, key: str) -> Optional[Item]:
        for item in self.current:
            if item is not SEPARATOR and item.key and item.key == key:
                return item
        return None

    def item_with_id(self, option_id: str) -> Optional[Item]:
        for item in self.current:
            if item is not SEPARATOR and item.option_id == option_id:
                return item
        return None

    @on(OptionList.OptionHighlighted)
    def show_help(self, event: OptionList.OptionHighlighted) -> None:
        item = self.item_with_id(event.option_id or "")
        self.query_one("#help", Static).update(Text(item.help if item else ""))

    @on(OptionList.OptionSelected)
    def select(self, event: OptionList.OptionSelected) -> None:
        item = self.item_with_id(event.option_id or "")
        if item:
            self.activate(item)

    def activate(self, item: Item) -> None:
        """Runs an item, keeping its name for the remote to show while
        the action it starts runs (VpinosMenu.running)."""
        self.app.selected = self.activity_name(item)
        item.run()

    def activity_name(self, item: Item) -> str:
        return item.label

    def on_key(self, event) -> None:
        """Number and letter shortcuts, as in the classic menu."""
        key = event.character.lower() if event.character else ""
        item = self.item_for(key) if key else None
        if item:
            event.stop()
            menu = self.query_one("#menu", OptionList)
            menu.highlighted = menu.get_option_index(item.option_id)
            self.activate(item)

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

    def custom_items(self, section: str, first: int) -> list[Optional[Item]]:
        """The custom entries for this screen (SECTION in their file),
        after its own items and numbered on from them, the same numbers
        as the classic menu. Past 9 there's no shortcut key: they're
        reached with the arrows, like any other item."""
        return [
            Item(str(n) if n <= 9 else "", entry.name, self.terminal("custom", entry.id),
                 help=entry.help, id=f"custom:{entry.id}")
            for n, entry in enumerate(custom_entries("list", section), first)
        ]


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
            items.append(Item(str(n) if n <= 9 else "", label, self.chooser(value, label),
                              help=help_text, marked=value == cur, id=f"choice:{value}"))
        items += [SEPARATOR, Item("q", "Cancel, no change", self.action_back, help="Keep the current setting.")]
        return items

    def chooser(self, value: str, label: str) -> Callable[[], None]:
        def choose() -> None:
            if value == self.current_value():
                self.action_back()
                return
            self.app.run_worker(self.apply(value, label), exclusive=True)
        return choose

    def setter_command(self, value: str) -> tuple[str, ...]:
        return self.setter, value

    async def apply(self, value: str, label: str) -> None:
        busy = BusyScreen(f"{self.title_text}: {label}…")
        await self.app.push_screen(busy)
        rc, text = await self.app.run_action_captured(*self.setter_command(value))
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


class QrMessageScreen(MessageScreen):
    """A message with a QR code under it, for an address to open on a
    phone. The remote shows the message alone."""

    def __init__(self, message: str, qr: Text) -> None:
        super().__init__(message)
        self.qr = qr

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static(self.message, classes="question")
            with Center():
                yield Static(self.qr, classes="qr")
            with Horizontal(classes="buttons"):
                yield Button("OK", id="ok", variant="primary")


class ShutdownCountdownScreen(MessageScreen):
    """Shutdown on exit's countdown, over the main menu when the profile
    script starts it with VPINOS_BOOT_SHUTDOWN=1. Dismissed with True at 0
    (shut down), False on any key, Cancel or the remote's OK. A
    MessageScreen, so the remote shows it as a message, with the text
    updated every second."""

    def __init__(self, seconds: int) -> None:
        self.left = seconds
        self.closed = False
        super().__init__(self.text())

    def text(self) -> str:
        unit = "second" if self.left == 1 else "seconds"
        return f"Shutting down in {self.left} {unit}.\nPress any key to cancel."

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Static(self.message, id="countdown", classes="question")
            with Horizontal(classes="buttons"):
                yield Button("Cancel", id="ok", variant="primary")

    def on_mount(self) -> None:
        super().on_mount()
        self.set_interval(1, self.tick)

    def tick(self) -> None:
        if self.closed:
            return
        self.left -= 1
        if self.left <= 0:
            self.finish(True)
            return
        self.message = self.text()
        self.query_one("#countdown", Static).update(self.message)

    def on_key(self, event) -> None:
        event.stop()
        event.prevent_default()
        self.finish(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.finish(False)

    def action_close(self) -> None:
        self.finish(False)

    def finish(self, shut_down: bool) -> None:
        # A key, the button and the timer can all land at once.
        if self.closed:
            return
        self.closed = True
        self.dismiss(shut_down)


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
                 help="VPinOS, VPX (VR included) and VPinFE settings."),
            Item("2", "Frontends", self.open(FrontendsScreen), help="VPinFE, or Visual Pinball's own mini-frontend."),
            Item("3", "Tools", self.open(ToolsScreen), help="System info, VPX Editor, vpxtool, PuP Layer Editor, the Pinscape and PinOne tools, the volume, and the VPMU App."),
            Item("4", "Testing", self.open(TestingScreen), help="Try the cabinet out, and test versions of its programs."),
            last,
        ]
        # Only with custom entries that aren't on Frontends or Tools.
        if custom_entries("list", "custom"):
            items.append(Item("6", "Custom", self.open(CustomScreen),
                              help="Your own programs, from ~/.config/vpinos/menu.d/."))
        items += [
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
        """Any installed test build and, on a live session, whether its
        settings survive a reboot."""
        lines = [f"Test build installed: {test['name']}" for test in active_tests().values()]
        return "\n".join(lines + [note for note in [self.live_note()] if note])

    def live_note(self) -> str:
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
                 help="Visual Pinball: the optional addon plugins, VR, Capture Media, VPXMedia."),
            Item("3", "VPinFE", self.open(SetupVpinfeScreen),
                 help="VPinFE's button and controller mapping."),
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
            Item("5", "Remote Control", self.open(RemoteControlScreen), value=remote_control(),
                 help=f"Use a phone as a remote for this menu (a web page on port {REMOTE_PORT})."),
            Item("6", "Sound Cards", self.open(SoundCardsScreen),
                 help="Pick the default sound card and the speaker setups, or switch off a card "
                      "nothing plays through, such as a graphics card's HDMI audio."),
        ]
        if settings_kept():
            items.append(Item("7", "Boot on startup", self.open(BootModeScreen), value=boot_mode_label(),
                              help="What starts when the cabinet is switched on."))
            items.append(Item("8", "Shutdown on exit", self.open(BootShutdownScreen), value=boot_shutdown(),
                              help="Shut down when the Boot on startup program is first exited after power-on."))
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
            Item("1", "VPX Addon Plugins", self.open(VpxPluginsScreen),
                 help="Optional Visual Pinball plugins, such as the QR scanner plugin."),
            Item("2", "VR", self.open(VrScreen), help="Play in a VR headset over WiVRn."),
            Item("3", "Capture Media", self.open(CaptureMediaScreen),
                 help="Record each table's attract mode as frontend videos and stills."),
            Item("4", "VPXMedia", self.open(VpxMediaScreen),
                 help="Wheels, logos, game info and more from the VPXMedia library (media.vpinplay.com)."),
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


class VpxMediaScreen(MenuScreen):
    """Setup/Configuration > VPX > VPXMedia (vpinos-vpxmedia,
    notes/vpxmedia-plan.md): both steps are manual. Send table list
    uploads the scan and shows the review link; the person picks media on
    the website; Download media fetches what they sent to the cabinet.
    Cabinet profile names the cabinet, so one account can sync several
    (spec 1.3); the first Send table list asks for it. All of them run in
    the terminal (action vpxmedia), which asks for the account's login
    when there's no key yet."""

    title_text = "VPXMedia"
    info_text = ("Send your table list, pick media for each table on media.vpinplay.com "
                 "(on a phone or PC), click \"Send to cabinet\", then download it here.")

    def items(self) -> list[Optional[Item]]:
        return [
            Item("1", "Send table list", self.terminal("vpxmedia", "send"),
                 help="Scan the tables and send the list; shows the link to pick media with."),
            Item("2", "Download media", self.terminal("vpxmedia", "download"),
                 help="Download what you sent to the cabinet on the website. Shows it first and asks."),
            Item("3", "Undo last download", self.undo,
                 help="Remove the last download's files and put back the ones it replaced."),
            Item("4", "Cabinet profile", self.terminal("vpxmedia", "profile"),
                 help="The name this cabinet syncs under, so one account can sync several cabinets."),
            SEPARATOR,
            Item("q", "Back", self.action_back, help="Back to VPX."),
        ]

    def undo(self) -> None:
        def answered(yes: Optional[bool]) -> None:
            if yes:
                self.app.run_action_in_terminal(("vpxmedia", "undo"))
            else:
                log("selected setup/vpx/vpxmedia undo, cancelled")
        self.app.push_screen(
            ConfirmScreen("Undo the last VPXMedia download? Its files are removed and the replaced ones put back."),
            answered)


class SetupVpinfeScreen(MenuScreen):
    title_text = "VPinFE"

    def items(self) -> list[Optional[Item]]:
        return [
            Item("1", "VPinFE Map Controls", self.terminal("vpinfe-map-controls"),
                 help="Map your buttons and controller in VPinFE."),
            Item("2", "VPinFE Manager", self.show_manager,
                 help="The address of VPinFE's settings and table manager, to open on a phone or computer."),
            SEPARATOR,
            self.back_item(),
        ]

    def show_manager(self) -> None:
        urls, problem = vpinfe_manager_urls()
        if not urls:
            self.app.push_screen(MessageScreen(problem))
            return
        if vpinfe_running():
            message = "Open VPinFE's Manager on a phone or computer on the same network:"
        else:
            message = ("VPinFE isn't running, and its Manager only opens while it is.\n"
                       "1. Scan the code or note the address below.\n"
                       "2. Start VPinFE (Frontends > VPinFE).\n"
                       "3. Open or reload the page on your phone or computer. "
                       "The first time, type the sign-in code VPinFE shows on the cabinet.")
        show_address(self.app, message, urls)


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

    def activity_name(self, item: Item) -> str:
        # The items are screens; what runs is the program.
        return self.program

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


class RemoteControlScreen(ChoiceScreen):
    """VPinOS Remote, the phone remote (vpinos-remote). While it's on,
    shows the address to open on the phone."""

    title_text = "Remote Control"
    setter = "set-remote-control"
    choices = [
        ("on", "On", f"Start the remote now and at every boot. Open http://<cabinet address>:{REMOTE_PORT} on a phone on the same network."),
        ("off", "Off", "No remote (the default)."),
    ]

    def current_value(self) -> str:
        return remote_control()

    def info(self) -> str:
        if self.current_value() != "on":
            return "A phone on the same network can work this menu, and shut down or reboot the cabinet. No password: anyone on the network can use it."
        urls = cabinet_urls(REMOTE_PORT)
        if not urls:
            return "On. No network connection yet."
        return "On. Open on your phone: " + "  ".join(urls)

    def items(self) -> list[Optional[Item]]:
        items = super().items()
        urls = cabinet_urls(REMOTE_PORT) if self.current_value() == "on" else []
        if urls:
            items[len(self.choices):len(self.choices)] = [
                SEPARATOR,
                Item("c", "Show QR code", lambda: show_address(self.app, "Open the remote on your phone:", urls),
                     help="The remote's address as a QR code, to scan with the phone."),
            ]
        return items


class SoundCardsScreen(MenuScreen):
    """Every sound card with its speaker setup, on or off, and which is
    the default. Selecting one opens what can be done with it."""

    title_text = "Sound Cards"
    cards: list[SoundCard] = []
    # fallback: stands in for a default that isn't connected or was
    # never picked.
    labels = {"default": "on [default]", "fallback": "on [default for now]"}

    def info(self) -> str:
        if not self.cards:
            return "No sound cards found."
        return ("The default card plays everything that isn't set to another one. "
                "A card that is off is gone for VPinball, VPinFE and everything else, "
                "after a reboot too.")

    def items(self) -> list[Optional[Item]]:
        self.cards = sound_cards()
        items: list[Optional[Item]] = []
        for n, card in enumerate(self.cards, 1):
            setup = card.setup
            if not setup and card.state != "off":
                setup = "no speaker setup" if card.can_play else "no output"
            items.append(Item(str(n) if n <= 9 else "", f"{card.desc} - {setup}" if setup else card.desc,
                              self.opener(card), value=self.labels.get(card.state, card.state),
                              id=f"card:{card.name}",
                              help="Its speaker setup, whether it is the default, and on or off."))
        return items + [SEPARATOR, self.back_item()]

    def opener(self, card: SoundCard) -> Callable[[], None]:
        return lambda: self.app.push_screen(SoundCardScreen(self.path, card))


class SoundCardScreen(MenuScreen):
    """One sound card: make it the default, pick its speaker setup, or
    switch it on or off (set-sound-card, captured). Stays here, so the
    new state shows. The default card can't be switched off, as the
    default only moves by giving it to another card."""

    def __init__(self, path: tuple[str, ...], card: SoundCard) -> None:
        self.title_text = card.desc
        super().__init__(path)
        self.card: Optional[SoundCard] = card
        self.card_name, self.desc = card.name, card.desc

    def info(self) -> str:
        if self.card is None:
            return "This sound card isn't connected any more."
        if self.card.state == "default":
            return "This is the default sound card. To change that, make another card the default."
        if self.card.state == "fallback":
            return "It stands in for the default sound card, which isn't connected or was never picked."
        if not self.card.can_play:
            return "This sound card can't play sound, so it can't be the default."
        return ""

    def items(self) -> list[Optional[Item]]:
        self.card = card = next((c for c in sound_cards() if c.name == self.card_name), None)
        items: list[Optional[Item]] = []

        def add(label: str, run: Callable[[], None], help_text: str, value: str = "") -> None:
            items.append(Item(str(len(items) + 1), label, run, help=help_text, value=value))

        if card and card.state != "default" and card.can_play:
            add("Make default", self.setter("default", f"Making {self.desc} the default"),
                "Play everything that isn't set to another card through this one."
                + (" Switches it on first." if card.state == "off" else ""))
        if card and card.state != "off" and card.can_play:
            add("Speaker setup", self.pick_setup, "Stereo, surround 7.1 and what else this card has.",
                card.setup or "none")
        if card and card.state == "off":
            add("Switch on", self.setter("on", f"Switching {self.desc} on"), "Make this card available again.")
        elif card and card.state != "default":
            add("Switch off", self.setter("off", f"Switching {self.desc} off"),
                "Hide this card from VPinball, VPinFE and everything else.")
        return items + [SEPARATOR, self.back_item()]

    def pick_setup(self) -> None:
        self.app.push_screen(SpeakerSetupScreen(self.path, self.card_name, "setup"))

    def setter(self, value: str, doing: str) -> Callable[[], None]:
        def choose() -> None:
            self.app.run_worker(self.apply(value, doing), exclusive=True)
        return choose

    async def apply(self, value: str, doing: str) -> None:
        await self.app.push_screen(BusyScreen(f"{doing}…"))
        rc, text = await self.app.run_action_captured("set-sound-card", value, self.card_name)
        self.app.pop_screen()
        text = " ".join(text.split())
        if rc == 4:  # it has no speaker setup yet, and several to pick from
            self.app.push_screen(SpeakerSetupScreen(self.path, self.card_name, "default"))
        elif rc:
            self.app.push_screen(MessageScreen(text or f"{doing} failed (exit {rc})."))
        elif text:
            self.app.notify(text, timeout=5)


class SpeakerSetupScreen(ChoiceScreen):
    """A sound card's speaker setups, its PipeWire profiles with an
    output. purpose is setup to only set the one picked, or default to make
    the card the default with it."""

    title_text = "Speaker Setup"

    def __init__(self, path: tuple[str, ...], card: str, purpose: str) -> None:
        super().__init__(path)
        self.card_name, self.purpose = card, purpose
        self.current_setup = ""
        self.choices = []
        for current, connected, profile, desc in speaker_setups(card):
            self.choices.append((profile, desc if connected else f"{desc} (not connected)", ""))
            if current:
                self.current_setup = profile

    def info(self) -> str:
        return "Pick what is connected to this card to make it the default." if self.purpose == "default" else ""

    def current_value(self) -> str:
        return self.current_setup

    def setter_command(self, value: str) -> tuple[str, ...]:
        return "set-sound-card", self.purpose, self.card_name, value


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


class FirstGpuDriverScreen(GpuDriverScreen):
    """GPU Driver, opened by the menu itself at startup (ask_gpu_driver_first)."""
    info_text = ("This computer has an NVIDIA graphics card. Pick its driver before anything else: "
                 "with the open-source default, most NVIDIA cards show a black or blank screen "
                 "in the installer and the other programs.")


class BootModeScreen(ChoiceScreen):
    # To add a program here, see the `manage-boot-programs` skill in
    # notes/skills/: this list, the classic menu's, the action, the
    # profile script, the audit check and the docs move together.
    title_text = "Boot on startup"
    setter = "set-boot-mode"
    builtin = [
        ("menu", "VPinOS menu", "Start in this menu (the default)."),
        ("vpinfe", "VPinFE", "Start straight in VPinFE."),
        ("vpx-frontend", "VPX Mini-Frontend", "Start straight in Visual Pinball's own mini-frontend."),
    ]

    def items(self) -> list[Optional[Item]]:
        # Then the custom entries with BOOT="yes", as custom:<id>.
        self.choices = self.builtin + [
            (f"custom:{entry.id}", entry.name, f"Start straight in {entry.name} (a custom entry).")
            for entry in custom_entries("boot-list")
        ]
        return super().items()

    def current_value(self) -> str:
        return boot_mode()


class BootShutdownScreen(ChoiceScreen):
    """Shutdown on exit (see action_set_boot_shutdown and the profile
    script): the first exit of the Boot on startup program after power-on
    counts down, then shuts down (ShutdownCountdownScreen)."""

    title_text = "Shutdown on exit"
    setter = "set-boot-shutdown"
    info_text = (f"The first time the Boot on startup program is exited after power-on, "
                 f"shut down after {BOOT_SHUTDOWN_SECONDS} seconds. Any key cancels it.")
    choices = [
        ("on", "On", "Shut down after the Boot on startup program's first exit."),
        ("off", "Off", "Stay in the menu (the default)."),
    ]

    def current_value(self) -> str:
        return boot_shutdown()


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


class TestBuildsScreen(MenuScreen):
    """Testing > Test Builds: the tests on offer, and
    any installed one that's no longer offered (notes/test-builds.md)."""

    title_text = "Test Builds"

    def __init__(self, path: tuple[str, ...], tests: list[dict], problem: str) -> None:
        self.tests = tests
        self.problem = problem
        super().__init__(path)

    def info(self) -> str:
        if self.problem:
            return self.problem
        return "" if self.items_shown() else "No test builds right now."

    def items_shown(self) -> list[dict]:
        active = list(active_tests().values())
        offered = [test["version"] for test in self.tests]
        return [test for test in active if test["version"] not in offered] + self.tests

    def items(self) -> list[Optional[Item]]:
        active = [test["version"] for test in active_tests().values()]
        items: list[Optional[Item]] = []
        for n, test in enumerate(self.items_shown(), 1):
            items.append(Item(str(n) if n <= 9 else "", test["name"], self.test_screen(test),
                              value="installed" if test["version"] in active else "",
                              help=test["description"], id=f"test:{test['version']}"))
        return items + [SEPARATOR, self.back_item()]

    def test_screen(self, test: dict) -> Callable[[], None]:
        return lambda: self.app.push_screen(TestBuildScreen(self.path, test))


class TestBuildScreen(MenuScreen):
    """One test build: what it is, and Install or Back to stable, each run
    in the terminal (action test-build, which asks first)."""

    def __init__(self, path: tuple[str, ...], test: dict) -> None:
        self.title_text = test["name"]
        self.test = test
        super().__init__(path)

    def active(self) -> Optional[dict]:
        return active_tests().get(self.test["package"])

    def info(self) -> str:
        active = self.active()
        lines = [self.test["description"], f"Version: {self.test['version']}"]
        if self.test.get("source"):
            lines.append(self.test["source"])
        if active and active["version"] == self.test["version"]:
            lines.append("Installed. Update VPinOS leaves it alone until you go back to stable.")
        else:
            lines.append(f"Available until {self.test['expires']}.")
            if active:
                lines.append(f"Installing it replaces the test build {active['name']}.")
            if not is_installed():
                lines.append("Live USB: an install is lost on reboot.")
        return "\n".join(lines)

    def items(self) -> list[Optional[Item]]:
        active = self.active()
        if active and active["version"] == self.test["version"]:
            item = Item("1", "Back to stable", self.terminal("test-build", "leave", self.test["package"]),
                        help="Install the stable version again (needs internet).")
        else:
            item = Item("1", "Install", self.terminal("test-build", "install", self.test["id"]),
                        help="Install this test version in place of the one you have (needs internet).")
        return [item, SEPARATOR, Item("q", "Back", self.action_back, help="Back to Test Builds.")]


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
            *self.custom_items("frontends", 3),
            SEPARATOR,
            self.back_item(),
        ]


class TestingScreen(MenuScreen):
    title_text = "Testing"

    def items(self) -> list[Optional[Item]]:
        items: list[Optional[Item]] = [
            Item("1", "VPX Tables", self.open(TestingVpxTablesScreen),
                 help="The example table, and tables that test the speakers and DOF toys."),
            Item("2", "Sound", self.open(TestingSoundScreen),
                 help="Speaker Test and Rattle Test, on one sound output."),
            Item("3", "Monitor Test", self.terminal("monitor-test"),
                 help="Show a test pattern on every screen, with its role, connector and mode."),
            Item("4", "Test Builds", self.test_builds,
                 value=", ".join(test["name"] for test in active_tests().values()),
                 help="Try a test version of a program, and go back to stable (needs internet)."),
        ]
        if not is_installed():
            items += [
                Item("5", "SSH Password Authentication", self.open(SshPasswordAuthScreen),
                     value=ssh_password_auth(), help="Allow SSH logins with a password while testing."),
            ]
        return items + [SEPARATOR, self.back_item()]

    def test_builds(self) -> None:
        self.app.run_worker(self.open_test_builds(), exclusive=True)

    async def open_test_builds(self) -> None:
        """Gets the list first: it's on the network. Without one, the
        screen still opens for Back to stable when a test is installed."""
        await self.app.push_screen(BusyScreen("Getting the list of test builds…"))
        tests: list[dict] = []
        problem = ""
        try:
            proc = await asyncio.create_subprocess_exec(
                TEST_BUILDS, "list", stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            out, err = await proc.communicate()
            if proc.returncode:
                problem = " ".join(err.decode(errors="replace").split()) or "Couldn't get the list of test builds."
            else:
                tests = json.loads(out)
        except (OSError, ValueError) as e:
            problem = f"Couldn't get the list of test builds: {e}"
        self.app.pop_screen()
        self.app.push_screen(TestBuildsScreen(self.path, tests, problem))


class TestingSoundScreen(MenuScreen):
    title_text = "Sound"

    def items(self) -> list[Optional[Item]]:
        return [
            Item("1", "Speaker Test", self.terminal("speaker-test"),
                 help="Play noise or a tone on one speaker at a time, to check the wiring and the sound."),
            Item("2", "Rattle Test", self.terminal("rattle-test"),
                 help="Sweep a low tone, and hold it where something in the cabinet buzzes."),
            SEPARATOR,
            self.back_item(),
        ]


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
                 help="System info, monitor brightness and colors, the volume, and resetting a live USB's saved settings."),
            Item("2", "VPX", self.open(ToolsVpxScreen), help="VPX Editor, vpxtool and the PuP Layer Editor."),
            Item("3", "DOF", self.open(ToolsDofScreen), help="Pinscape-Cross, the PinOne Config Tool, Pinscape Config (KL25Z) and LED-Wiz Tester, for cabinet boards."),
            Item("4", "VPMU App", self.terminal("vpmu-app"), value=vpmu_app_state(),
                 help="Add games for the VPMUnleashed plugin and check its setup (installs the plugin on first use)."),
            *self.custom_items("tools", 5),
            SEPARATOR,
            self.back_item(),
        ]


class CustomScreen(MenuScreen):
    """Main menu item 6: the custom entries with no SECTION (or
    SECTION="custom"). The main menu only shows it when there's one."""

    title_text = "Custom"

    def info(self) -> str:
        if custom_entries("list", "custom"):
            return ""
        return "No custom entries. Add one in ~/.config/vpinos/menu.d/ (see vpinos-custom-menu check)."

    def items(self) -> list[Optional[Item]]:
        return [*self.custom_items("custom", 1), SEPARATOR, self.back_item()]


class ToolsVpxScreen(MenuScreen):
    title_text = "VPX"

    def items(self) -> list[Optional[Item]]:
        return [
            Item("1", "VPX Editor", self.terminal("vpx-editor"), value=vpx_editor_state(),
                 help="Edit tables (installs on first use, ~530 MB)."),
            Item("2", "vpxtool", self.terminal("vpxtool"), value=vpxtool_state(),
                 help="Command-line table tools in a shell (installs on first use, ~6 MB)."),
            Item("3", "PuP Layer Editor", self.terminal("pup-layer-editor"), value=pup_layer_editor_state(),
                 help="Move and resize the layers of a PuP pack's screens.pup (installs on first use)."),
            SEPARATOR,
            self.back_item(),
        ]


class ToolsDofScreen(MenuScreen):
    title_text = "DOF"

    def items(self) -> list[Optional[Item]]:
        return [
            Item("1", "Pinscape-Cross", self.terminal("pinscape-cross"), value=pinscape_cross_state(),
                 help="Configure a Pinscape Pico board (installs on first use, up to ~180 MB)."),
            Item("2", "PinOne Config Tool", self.terminal("pinone-config-tool"), value=pinone_config_tool_state(),
                 help="Configure a PinOne board (installs on first use, ~200 MB)."),
            Item("3", "Pinscape Config (KL25Z)", self.terminal("pinscape-kl25z-config"), value=pinscape_kl25z_config_state(),
                 help="Configure a Pinscape Controller on a KL25Z board (installs on first use, ~5 MB)."),
            Item("4", "LED-Wiz Tester", self.terminal("ledwiz-tester"), value=ledwiz_tester_state(),
                 help="Switch the outputs of an LED-Wiz on for a moment, one at a time (installs on first use, ~5 MB)."),
            SEPARATOR,
            self.back_item(),
        ]


class ToolsSystemScreen(MenuScreen):
    title_text = "System"

    def items(self) -> list[Optional[Item]]:
        items: list[Optional[Item]] = [
            Item("1", "System Info (Debug)", self.terminal("sysinfo"),
                 help="Hardware, drivers, screens and sound devices."),
            Item("2", "Monitor Adjustments (DDC/CI)", self.terminal("monitor-settings"),
                 help="Brightness, contrast and colors of built-in monitors, without their buttons."),
            Item("3", "Volume", self.terminal("volume"),
                 help="Volume of the current sound output, per channel, in alsamixer: Up/Down changes it, m mutes, Esc leaves."),
        ]
        if persistence()[0] == "saving":
            items.append(Item("4", "Reset Saved Settings",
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

# --- VPinOS Remote -------------------------------------------------------------

class RemoteSocket:
    """The menu's side of VPinOS Remote (vpinos-remote, the phone remote):
    a Unix socket in the user's runtime dir that vpinos-remote asks what
    the menu shows, and sends keys through. One JSON request a
    connection, one JSON reply, each a line:

      {"cmd": "state"}                         what's on screen
      {"cmd": "key", "key": "up|down|select|back"}
      {"cmd": "select", "id": "<option id>"}   run that item
      {"cmd": "answer", "yes": true|false}     the open dialog

    Every reply is the state (VpinosMenu.remote_state). Only the console
    menu opens it, never one run over SSH, so there's one menu to drive.

    The requests are answered on the menu's own event loop
    (call_soon_threadsafe), so a remote press is the same as a key on the
    cabinet. While an action runs in
    the terminal (a table, VPinFE, nmtui) that loop is blocked in
    run_action_in_terminal: the reply then just names what's running,
    from VpinosMenu.running, without touching the loop. A request that
    gets queued anyway (the action started a moment after the check) is
    cancelled after 2s, so a press doesn't fire when the program ends."""

    def __init__(self, app: "VpinosMenu") -> None:
        self.app = app
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.sock: Optional[socket.socket] = None

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        try:
            os.unlink(REMOTE_SOCKET)  # left by a menu that ended without closing it
        except FileNotFoundError:
            pass
        except OSError as e:
            log(f"remote: can't remove the old {REMOTE_SOCKET}: {e}")
            return
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        umask = os.umask(0o177)  # the socket is the menu user's only
        try:
            sock.bind(REMOTE_SOCKET)
            sock.listen(8)
        except OSError as e:
            log(f"remote: can't open {REMOTE_SOCKET}: {e}")
            sock.close()
            return
        finally:
            os.umask(umask)
        self.sock = sock
        threading.Thread(target=self.serve, daemon=True).start()

    def close(self) -> None:
        if self.sock:
            self.sock.close()
            self.sock = None
            try:
                os.unlink(REMOTE_SOCKET)
            except OSError:
                pass

    def serve(self) -> None:
        while self.sock:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.handle, args=(conn,), daemon=True).start()

    def handle(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(3)
            try:
                data = b""
                while not data.endswith(b"\n") and len(data) < 4096:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                request = json.loads(data or b"{}")
                if not isinstance(request, dict):
                    raise ValueError("not a JSON object")
                reply = self.answer(request)
            except (OSError, ValueError) as e:
                reply = {"error": str(e)}
            try:
                conn.sendall(json.dumps(reply).encode() + b"\n")
            except OSError:
                pass

    def answer(self, request: dict) -> dict:
        running = self.app.running
        if running or self.loop is None:
            return {"menu": True, "running": running or "…"}
        # A plain callback, not a coroutine: one that's cancelled before
        # it runs then just doesn't run, and leaves no "never awaited"
        # warning to be printed on the console.
        future: concurrent.futures.Future = concurrent.futures.Future()

        def on_loop() -> None:
            if not future.set_running_or_notify_cancel():
                return  # cancelled: the 2s ran out while the loop was blocked
            try:
                future.set_result(self.app.remote_request(request))
            except Exception as e:
                future.set_exception(e)

        try:
            self.loop.call_soon_threadsafe(on_loop)
            return future.result(timeout=2)
        except TimeoutError:
            future.cancel()
            return {"menu": True, "running": self.app.running or "…"}
        except Exception as e:  # the menu is ending (loop closed), or a bug
            log(f"remote: {request!r} failed: {e!r}")
            return {"error": str(e)}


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
    .qr {
        width: auto;
        margin-top: 1;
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

    def __init__(self, boot_shutdown: bool = False) -> None:
        super().__init__()
        self.boot_shutdown = boot_shutdown
        self.ansi_theme_dark = XTERM_COLOURS
        # For VPinOS Remote: the last item selected, what's running in
        # the terminal now (None when the menu is up), the last
        # notification.
        self.selected = ""
        self.running: Optional[str] = None
        self.toast: Optional[dict] = None
        self.remote = RemoteSocket(self)

    def on_mount(self) -> None:
        main = MainScreen()
        self.push_screen(main)
        if ask_gpu_driver_first():
            log("NVIDIA card on the default driver: opening GPU Driver")
            self.push_screen(FirstGpuDriverScreen(main.path))
        if not os.environ.get("SSH_CONNECTION"):
            self.remote.start(asyncio.get_running_loop())
        if self.boot_shutdown:
            log("shutdown on exit: counting down")
            self.push_screen(ShutdownCountdownScreen(BOOT_SHUTDOWN_SECONDS), self.boot_shutdown_done)

    def boot_shutdown_done(self, shut_down: Optional[bool]) -> None:
        if shut_down:
            self.selected = "Shutdown"
            self.run_action_in_terminal(("boot-shutdown",))
        else:
            log("shutdown on exit: cancelled")
            self.notify("Shutdown cancelled.", timeout=5)

    def notify(self, message: str, **kwargs) -> None:
        """Also kept for the remote, which shows it on the phone."""
        n = self.toast["n"] + 1 if self.toast else 1
        self.toast = {"n": n, "text": message}
        super().notify(message, **kwargs)

    # VPinOS Remote's requests (RemoteSocket), on the event loop.

    def remote_request(self, request: dict) -> dict:
        cmd = request.get("cmd")
        # Later, not now: a selected item may start an action in the
        # terminal, which blocks this loop until it ends, and this reply
        # has to go out first.
        if cmd == "key":
            self.call_later(self.remote_key, str(request.get("key", "")))
        elif cmd == "select":
            self.call_later(self.remote_select, str(request.get("id", "")))
        elif cmd == "answer":
            self.call_later(self.remote_answer, bool(request.get("yes")))
        elif cmd != "state":
            return {"error": f"unknown command {cmd!r}"}
        return self.remote_state()

    def remote_key(self, key: str) -> None:
        screen = self.screen
        if isinstance(screen, ConfirmScreen):
            if key in ("up", "down", "left", "right"):
                yes = screen.query_one("#yes", Button)
                (screen.query_one("#no", Button) if yes.has_focus else yes).focus()
            elif key == "select":
                screen.dismiss(isinstance(self.focused, Button) and self.focused.id == "yes")
            elif key == "back":
                screen.dismiss(False)
        elif isinstance(screen, MessageScreen):
            # Any key cancels Shutdown on exit's countdown.
            if key in ("select", "back") or isinstance(screen, ShutdownCountdownScreen):
                screen.action_close()
        elif isinstance(screen, MenuScreen):
            menu = screen.query_one("#menu", OptionList)
            if key == "up":
                menu.action_cursor_up()
            elif key == "down":
                menu.action_cursor_down()
            elif key == "select":
                menu.action_select()
            elif key == "back":
                screen.action_back()

    def remote_select(self, option_id: str) -> None:
        screen = self.screen
        if isinstance(screen, MenuScreen):
            item = screen.item_with_id(option_id)
            if item:
                screen.query_one("#menu", OptionList).highlighted = \
                    screen.query_one("#menu", OptionList).get_option_index(item.option_id)
                screen.activate(item)

    def remote_answer(self, yes: bool) -> None:
        screen = self.screen
        if isinstance(screen, ConfirmScreen):
            screen.dismiss(yes)
        elif isinstance(screen, MessageScreen):
            screen.action_close()

    def remote_state(self) -> dict:
        state: dict = {"menu": True, "running": None, "toast": self.toast,
                       "path": [], "info": "", "items": [], "highlighted": None,
                       "help": "", "dialog": None}
        top = self.screen
        if isinstance(top, ConfirmScreen):
            focus = "yes" if isinstance(self.focused, Button) and self.focused.id == "yes" else "no"
            state["dialog"] = {"type": "confirm", "text": top.question, "focus": focus}
        elif isinstance(top, MessageScreen):
            state["dialog"] = {"type": "message", "text": top.message}
        elif isinstance(top, BusyScreen):
            state["dialog"] = {"type": "busy", "text": top.message}
        # The menu under any dialog.
        screen = next((s for s in reversed(self.screen_stack) if isinstance(s, MenuScreen)), None)
        if screen is None or not screen.is_mounted:
            return state
        menu = screen.query_one("#menu", OptionList)
        highlighted = None
        if menu.highlighted is not None and menu.highlighted < menu.option_count:
            highlighted = menu.get_option_at_index(menu.highlighted).id
        items = []
        for item in screen.current:
            if item is SEPARATOR:
                items.append({"sep": True})
            else:
                items.append({"id": item.option_id, "key": item.key, "label": item.label,
                              "value": item.value, "marked": item.marked})
                if item.option_id == highlighted:
                    state["help"] = item.help
        state.update(path=list(screen.path), info=screen.info_shown, items=items,
                     highlighted=highlighted)
        return state

    def run_action_in_terminal(self, action: tuple[str, ...], restart: bool = False) -> None:
        """Runs a vpinos-menu-actions action in the real terminal, with
        this menu suspended -- Hyprland launches, apt and nmtui need the
        terminal to themselves."""
        # The remote shows this instead of the menu until it's back.
        self.running = self.selected or action[0]
        try:
            with self.suspend():
                sys.stdout.write("\033[H\033[2J")
                sys.stdout.flush()
                try:
                    subprocess.run([ACTIONS, *action])
                except OSError as e:
                    print(f"vpinos-menu: can't run {ACTIONS}: {e}")
                    input("Press Enter to continue...")
        finally:
            self.running = None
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
    # Taken out of the environment first: Update VPinOS restarts this
    # menu (execv below), which mustn't count down again.
    boot_shutdown = os.environ.pop("VPINOS_BOOT_SHUTDOWN", "") == "1"
    app = VpinosMenu(boot_shutdown)
    try:
        result = app.run()
    finally:
        app.remote.close()
    if result == "restart":
        os.execv("/usr/bin/vpinos-menu", ["vpinos-menu"])


if __name__ == "__main__":
    main()
