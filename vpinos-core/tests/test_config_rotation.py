"""Tests for the ROTATION setting of each monitor: ROTATION_CONF, a whole
Save, the Window Size margins on a turned screen, and Capture Media. Uses
the shipped default hyprland.conf and vpinos-launch's own sed. No GPU or
Hyprland needed.

    cd vpinos-core && PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s tests
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from test_config_prerendered_frames import load_tool
from test_config_window_fit import DEFAULT_CONF, SRC, load_capture

INI = ("[Player]\nBGSet = 1\n\n[TableOverride]\nViewCabRotation = 270\n\n"
       "[Backglass]\nBackglassRotation = 180\nBackglassWidth = 1920\nBackglassHeight = 1080\n\n"
       "[ScoreView]\nScoreViewRotation = 90\n")
ROLES = {"DP-1": "Table", "DP-2": "Backglass", "DP-3": "DMD"}


def monitor(name, number, **extra):
    return {"name": name, "id": number, "description": name, "width": 1920, "height": 1080, "x": 0, "y": 0,
            "refreshRate": 60.0, "transform": 0, "availableModes": ["1920x1080@60.00Hz"], **extra}


class Rotation(unittest.TestCase):
    def setUp(self):
        self.cfg = load_tool()
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        for attr, name in (("HYPRLAND_CONF", "hyprland.conf"), ("ROTATION_CONF", "table-rotation.conf"),
                           ("VPX_INI_PATH", "VPinballX.ini"), ("VPINFE_JSON_PATH", "vpinfe.json"),
                           ("VPINFE_INI_PATH", "vpinfe.ini"), ("MAX_PRERENDERED_FRAMES_STAMP", "stamp")):
            setattr(self.cfg, attr, os.path.join(self.tmp, name))
        shutil.copy(DEFAULT_CONF, self.cfg.HYPRLAND_CONF)
        self.write(self.cfg.VPX_INI_PATH, INI)
        self.write(self.cfg.VPINFE_JSON_PATH, json.dumps(
            {"settings": {"windows": {"playfield": {"orientation": "portrait", "rotation": "270"}}}}))
        self.calls = []
        self.cfg.hyprctl = lambda *args: self.calls.append(args)
        self.cfg.hyprctl_result = lambda *args: (True, "")
        self.cfg.read_vpx_display_ids = lambda: {}
        self.app = self.cfg.App([monitor("DP-1", 0), monitor("DP-2", 1), monitor("DP-3", 2)], "DP-1")

    def write(self, path, text):
        with open(path, "w") as f:
            f.write(text)

    def read(self, path):
        with open(path) as f:
            return f.read()

    def save(self, rotations, roles=ROLES, **extra):
        result = self.app.save({"roles": roles, "rotations": rotations, **extra,
                                "modes": {name: "1920x1080@60.00" for name in ROLES}})
        self.assertNotIn("error", result)

    def ini(self, section, key):
        return self.cfg.ini_value_in_section(self.read(self.cfg.VPX_INI_PATH), section, key)

    def shown(self):
        return {m["name"]: m["rotation"] for m in self.app.state()["monitors"]}

    def test_each_monitor_keeps_its_own(self):
        chosen = {"DP-1": 1, "DP-2": 2, "DP-3": 0}
        self.save(chosen)
        self.assertEqual(self.shown(), chosen)
        self.assertEqual(self.cfg.read_rotation_lines(), [
            "DP-1, 1920x1080@60.00, auto, 1, transform, 1", "DP-2, 1920x1080@60.00, auto, 1, transform, 2"])
        self.assertNotIn(", transform, ", self.read(self.cfg.HYPRLAND_CONF).split("BEGIN vpinos-monitor-modes")[1])
        self.assertIn(("keyword", "monitor", "DP-2,1920x1080@60.00,auto,1,transform,2"), self.calls)
        self.save({})
        self.assertEqual(self.shown(), {"DP-1": 0, "DP-2": 0, "DP-3": 0})
        self.assertEqual(self.cfg.read_rotation_lines(), [])

    def test_monitor_without_a_role(self):
        self.save({"DP-3": 3}, roles={"DP-1": "Table"})
        self.assertEqual(self.shown()["DP-3"], 3)

    def test_upside_down_backglass_leaves_the_playfield_alone(self):
        self.save({"DP-2": 2})
        self.assertEqual(self.ini("TableOverride", "ViewCabRotation"), "270")
        self.assertEqual(self.ini("Backglass", "BackglassRotation"), "0")
        self.assertEqual(self.ini("ScoreView", "ScoreViewRotation"), "90")
        playfield = json.loads(self.read(self.cfg.VPINFE_JSON_PATH))["settings"]["windows"]["playfield"]
        self.assertEqual(playfield["rotation"], "270")

    def test_score_view_on_a_turned_backglass_screen(self):
        self.save({"DP-2": 2}, roles={"DP-1": "Table", "DP-2": "Backglass"})
        self.assertEqual(self.ini("ScoreView", "ScoreViewRotation"), "0")

    def test_nothing_turned_keeps_vpx_settings(self):
        self.save({})
        self.assertEqual(self.ini("Backglass", "BackglassRotation"), "180")
        self.assertEqual(self.ini("TableOverride", "ViewCabRotation"), "270")

    def test_table_quarter_turn_and_back(self):
        self.save({"DP-1": 1, "DP-2": 2})
        self.assertEqual(self.ini("TableOverride", "ViewCabRotation"), "0")
        self.save({"DP-2": 2})
        self.assertEqual(self.ini("TableOverride", "ViewCabRotation"), "270")

    def test_table_line_is_found_by_name(self):
        # The Backglass line comes first and must not pass for the Table's.
        self.app.monitors.reverse()
        self.save({"DP-1": 3, "DP-2": 2})
        self.save({})
        self.assertEqual(self.ini("TableOverride", "ViewCabRotation"), "90")

    def test_file_from_before_this_setting(self):
        self.cfg.save_workspace_lines(self.cfg.build_workspace_lines({v: k for k, v in ROLES.items()}))
        self.write(self.cfg.ROTATION_CONF, "# old header\nmonitor = DP-1, 1920x1080@60.00, auto, 1, transform, 3\n")
        self.assertEqual(self.shown(), {"DP-1": 3, "DP-2": 0, "DP-3": 0})
        self.save({})
        self.assertEqual(self.ini("TableOverride", "ViewCabRotation"), "90")

    def test_transform_in_hyprland_conf(self):
        # Added by hand there: shown, and Off really turns it off.
        self.app.monitors[1]["transform"] = 2
        self.assertEqual(self.shown()["DP-2"], 2)
        self.save({})
        self.assertEqual(self.shown()["DP-2"], 0)
        self.assertEqual(self.cfg.read_rotation_lines(), ["DP-2, 1920x1080@60.00, auto, 1, transform, 0"])

    def test_invalid_rotation_writes_nothing(self):
        for bad in (4, "1", 90):
            self.assertIn("error", self.app.save({"roles": ROLES, "rotations": {"DP-2": bad}}))
        self.assertEqual(self.read(self.cfg.HYPRLAND_CONF), self.read(DEFAULT_CONF))
        self.assertFalse(os.path.exists(self.cfg.ROTATION_CONF))

    def test_margins_turn_with_the_screen(self):
        turn = self.cfg.turn_margins
        margins = [1, 2, 3, 4]  # left, right, top, bottom
        self.assertEqual(turn(margins, 0, 1), [4, 3, 1, 2])
        self.assertEqual(turn(margins, 0, 2), [2, 1, 4, 3])
        self.assertEqual(turn(turn(margins, 0, 3), 3, 0), margins)
        self.assertEqual(turn(margins, 2, 2), margins)

    def test_window_size_is_checked_against_the_turned_screen(self):
        fit = {"DP-2": {"mode": "area", "margins": [0, 0, 1200, 0]}}
        self.save({"DP-2": 1}, windowFit=fit)
        result = self.app.save({"roles": ROLES, "rotations": {}, "windowFit": fit})
        self.assertIn("1920x1080", result["error"])

    def test_whole_screen_window_size_turns_too(self):
        vpx = {"DP-2": {"mode": "vpx"}}
        for rotation, size in ((1, ("1080", "1920")), (0, ("1920", "1080"))):
            self.save({"DP-2": rotation}, windowFit=vpx)
            self.assertEqual((self.ini("Backglass", "BackglassWidth"), self.ini("Backglass", "BackglassHeight")), size)

    def test_show_previews_an_unsaved_rotation(self):
        shown = []
        self.cfg.show_visible_area = lambda mon, size, margins, *_: shown.append((size, margins))
        self.app.show("DP-2", {"mode": "area", "margins": [4, 3, 1, 2]}, 1)
        self.app.identifying = False
        self.save({"DP-2": 1})
        self.app.show("DP-2", {"mode": "area", "margins": [4, 3, 1, 2]}, 1)
        self.assertEqual(shown, [((1920, 1080), [1, 2, 3, 4]), ((1080, 1920), [4, 3, 1, 2])])

    def test_vpinos_launch_applies_every_line(self):
        self.save({"DP-1": 1, "DP-2": 2})
        with open(os.path.join(SRC, "bin", "vpinos-launch")) as f:
            function = re.search(r"^apply_rotations\(\) \{.*?^\}", f.read(), re.MULTILINE | re.DOTALL)[0]
        function = function.replace("/etc/vpinos/table-rotation.conf", self.cfg.ROTATION_CONF)
        out = subprocess.run(["sh", "-c", 'find_hypr_instance() { echo x; }\nlog_file=/dev/null\n'
                              'hyprctl() { echo "$3" >&3; }\n' + function + "\napply_rotations 3>&1"],
                             capture_output=True, text=True, check=True).stdout
        self.assertEqual(out.split(), ["DP-1,1920x1080@60.00,auto,1,transform,1",
                                       "DP-2,1920x1080@60.00,auto,1,transform,2"])

    def test_capture_media_without_hyprctl(self):
        self.save({"DP-2": 1})
        cap = load_capture()
        cap.HYPR_CONF, cap.ROTATION_CONF = self.cfg.HYPRLAND_CONF, self.cfg.ROTATION_CONF
        with mock.patch.object(cap, "hyprctl_monitors", dict):
            sizes = cap.screen_sizes({}, [("backglass", 1), ("scoreview", 1)])
        self.assertEqual(sizes["backglass"][:2], (1080, 1920))
        self.assertEqual(sizes["scoreview"][:2], (1920, 1080))


if __name__ == "__main__":
    unittest.main()
