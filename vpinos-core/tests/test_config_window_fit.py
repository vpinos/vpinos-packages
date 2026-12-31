"""Tests for the Window Size setting (Backglass and DMD screens): the
vpinos-window-fit block in hyprland.conf, the sizes seeded in
VPinballX.ini, and Capture Media reading the visible area. Uses the
shipped default hyprland.conf. No GPU or Hyprland needed.

    cd vpinos-core && PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s tests
"""

import importlib.machinery
import importlib.util
import os
import shutil
import tempfile
import unittest
from unittest import mock

from test_config_prerendered_frames import load_tool

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src", "usr")
DEFAULT_CONF = os.path.join(SRC, "share", "vpinos", "defaults", "etc", "vpinos", "hyprland.conf")
AREA = {"mode": "area", "margins": [20, 100, 0, 40]}
VPX = {"mode": "vpx", "margins": [0, 0, 0, 0]}
THREE = {"Table": "DP-1", "Backglass": "DP-2", "DMD": "HDMI-A-1"}


def load_capture():
    loader = importlib.machinery.SourceFileLoader(
        "vpinos_capture_under_test", os.path.join(SRC, "libexec", "vpinos", "vpinos-capture-media"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class WindowFit(unittest.TestCase):
    def setUp(self):
        self.cfg = load_tool()
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.conf = os.path.join(self.tmp, "hyprland.conf")
        shutil.copy(DEFAULT_CONF, self.conf)
        self.cfg.HYPRLAND_CONF = self.conf
        self.cfg.VPX_INI_PATH = os.path.join(self.tmp, "VPinballX.ini")

    def read(self, path=None):
        with open(path or self.conf) as f:
            return f.read()

    def test_fullscreen_everywhere_leaves_the_file_alone(self):
        self.cfg.save_window_fit(THREE, {})
        self.assertEqual(self.read(), self.read(DEFAULT_CONF))
        self.assertEqual(self.cfg.parse_window_fit(), {})

    def test_round_trip_and_back_to_fullscreen(self):
        self.cfg.save_window_fit(THREE, {"DP-2": VPX, "HDMI-A-1": AREA})
        self.assertEqual(self.cfg.parse_window_fit(), {"DP-2": VPX, "HDMI-A-1": AREA})
        self.cfg.save_window_fit(THREE, {"HDMI-A-1": AREA})
        self.assertEqual(self.cfg.parse_window_fit(), {"HDMI-A-1": AREA})
        self.assertEqual(self.read().count(self.cfg.FIT_BEGIN_MARKER), 1)
        self.cfg.save_window_fit(THREE, {})
        self.assertEqual(self.cfg.parse_window_fit(), {})
        self.assertNotIn("vpinos-fit-", self.read())

    def test_rules_come_after_the_shipped_ones(self):
        self.cfg.save_window_fit(THREE, {"DP-2": AREA})
        content = self.read()
        self.assertGreater(content.index("vpinos-fit-"), content.index("name = table-vpinball-screen"))
        self.assertIn("size = (monitor_w-120) (monitor_h-40)", content)
        self.assertIn("move = 20 0", content)

    def test_area_covers_vpinfe_and_vpx_size_does_not(self):
        lines = "\n".join(self.cfg.build_window_fit_lines(THREE, {"DP-2": AREA}))
        self.assertIn("Visual Pinball Backglass", lines)
        self.assertIn("__app_backglass-Default", lines)
        self.assertNotIn("Score View", lines)
        lines = "\n".join(self.cfg.build_window_fit_lines(THREE, {"DP-2": VPX}))
        self.assertNotIn("chrome", lines)
        self.assertNotIn("size =", lines)

    def test_score_view_follows_the_backglass_screen_without_a_dmd(self):
        lines = "\n".join(self.cfg.build_window_fit_lines({"Table": "DP-1", "Backglass": "DP-2"}, {"DP-2": AREA}))
        self.assertIn("Visual Pinball Score View", lines)

    def test_rule_names_are_unique(self):
        lines = self.cfg.build_window_fit_lines(THREE, {"DP-2": AREA, "HDMI-A-1": AREA})
        names = [line for line in lines if "name = " in line]
        self.assertEqual(len(names), 4)
        self.assertEqual(len(names), len(set(names)))

    def test_check(self):
        check = self.cfg.check_window_fit
        self.assertEqual(check(None, 1920, 1080)["mode"], "full")
        self.assertEqual(check({"mode": "area", "margins": ["20", "100", "", 40]}, 1920, 1080), AREA)
        self.assertEqual(check({"mode": "area", "margins": [0, 0, 0, 0]}, 1920, 1080)["mode"], "full")
        for bad in (["x", 0, 0, 0], [-1, 0, 0, 0], [1000, 900, 0, 0], [0, 0, 0]):
            with self.assertRaises(ValueError):
                check({"mode": "area", "margins": bad}, 1920, 1080)
        with self.assertRaises(ValueError):
            check({"mode": "huge"}, 1920, 1080)

    def test_vpx_sizes_are_seeded_only_when_unset(self):
        ini = self.cfg.VPX_INI_PATH
        with open(ini, "w") as f:
            f.write("[Backglass]\nBackglassWidth = 16384\nBackglassHeight = \n\n"
                    "[ScoreView]\nScoreViewWidth = 1024\nScoreViewHeight = 256\n")
        self.cfg.save_vpx_window_sizes(THREE, {"DP-2": VPX, "HDMI-A-1": VPX},
                                       {"DP-2": (1920, 1080), "HDMI-A-1": (1280, 800)})
        self.assertEqual(self.read(ini), "[Backglass]\nBackglassWidth = 1920\nBackglassHeight = 1080\n\n"
                                         "[ScoreView]\nScoreViewWidth = 1024\nScoreViewHeight = 256\n")

    def test_bad_margins_are_refused_before_anything_is_written(self):
        mon = {"name": "DP-2", "id": 0, "width": 1920, "height": 1080, "refreshRate": 60.0,
               "availableModes": ["1920x1080@60.00Hz"]}
        app = self.cfg.App([mon], "DP-2")
        result = app.save({"roles": {"DP-2": "Backglass"}, "modes": {"DP-2": "1920x1080@60.00"},
                           "windowFit": {"DP-2": {"mode": "area", "margins": [1900, 0, 0, 0]}}})
        self.assertIn("Window Size, DP-2", result["error"])
        self.assertEqual(self.read(), self.read(DEFAULT_CONF))

    def test_capture_media_uses_the_visible_area(self):
        self.cfg.save_workspace_lines(self.cfg.build_workspace_lines(THREE))
        self.cfg.save_window_fit(THREE, {"DP-2": AREA, "HDMI-A-1": VPX})
        cap = load_capture()
        cap.HYPR_CONF = self.conf
        live = {"DP-1": (3840, 2160), "DP-2": (1920, 1080), "HDMI-A-1": (1280, 800)}
        with mock.patch.object(cap, "hyprctl_monitors", lambda: live):
            sizes = cap.screen_sizes({}, [("backglass", 1), ("scoreview", 1)])
        self.assertEqual(sizes["backglass"][:2], (1800, 1040))
        self.assertEqual(sizes["scoreview"][:2], (1280, 800))


if __name__ == "__main__":
    unittest.main()
