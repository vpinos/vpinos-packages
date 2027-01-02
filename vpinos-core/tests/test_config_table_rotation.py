"""Tests for vpinos-config's rotation sync: VPX's and VPinFE's own
playfield rotation follow the Table screen's rotation (core 1.1.57). No GPU or
Hyprland needed.

    cd vpinos-core && PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s tests
"""

import json
import os
import shutil
import tempfile
import unittest

from test_config_prerendered_frames import load_tool

VPX_INI = (
    "[Player]\nBGSet = 1\n\n"
    "[TableOverride]\nViewCabMode = \nViewCabRotation = {}\n\n"
    "[DMD]\nDMDOutput = 0\n"
)
VPINFE_INI = "[Displays]\ntablescreenid = 0\ntableorientation = landscape\ntablerotation = 0\ncabmode = false\n"


class TableRotationSync(unittest.TestCase):
    def setUp(self):
        self.cfg = load_tool()
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.cfg.VPX_INI_PATH = os.path.join(self.tmp, "VPinballX.ini")
        self.cfg.VPINFE_JSON_PATH = os.path.join(self.tmp, "vpinfe.json")
        self.cfg.VPINFE_INI_PATH = os.path.join(self.tmp, "vpinfe.ini")

    def write(self, path, text):
        with open(path, "w") as f:
            f.write(text)

    def read(self, path):
        with open(path) as f:
            return f.read()

    def vpx_rotation(self):
        section = None
        for line in self.read(self.cfg.VPX_INI_PATH).splitlines():
            if line.startswith("["):
                section = line
            elif section == "[TableOverride]" and line.startswith("ViewCabRotation"):
                return line.split("=", 1)[1].strip()
        return None

    def write_json(self, rotation):
        self.write(self.cfg.VPINFE_JSON_PATH, json.dumps({
            "schema": 3,
            "settings": {"windows": {"playfield": {"screen_id": 2, "orientation": "portrait",
                                                   "rotation": rotation}},
                         "general": {"game_root_dir": ""}},
        }))

    def playfield(self):
        return json.loads(self.read(self.cfg.VPINFE_JSON_PATH))["settings"]["windows"]["playfield"]

    def test_rotated_zeroes_vpx_and_vpinfe(self):
        self.write(self.cfg.VPX_INI_PATH, VPX_INI.format(""))
        self.write_json("270")
        written = self.cfg.sync_app_rotation(1, 0)
        self.assertEqual(written, ["VPinballX.ini", "vpinfe.json"])
        self.assertEqual(self.vpx_rotation(), "0")
        self.assertEqual(self.playfield(), {"screen_id": 2, "orientation": "portrait", "rotation": "0"})
        # Nothing else in either file changes.
        self.assertIn("ViewCabMode = \n", self.read(self.cfg.VPX_INI_PATH))
        self.assertIn("DMDOutput = 0", self.read(self.cfg.VPX_INI_PATH))
        self.assertEqual(json.loads(self.read(self.cfg.VPINFE_JSON_PATH))["settings"]["general"],
                         {"game_root_dir": ""})

    def test_turned_off_hands_rotation_back(self):
        for previous, degrees in ((1, "270"), (3, "90")):
            self.write(self.cfg.VPX_INI_PATH, VPX_INI.format("0"))
            self.write_json("0")
            self.cfg.sync_app_rotation(0, previous)
            self.assertEqual(self.vpx_rotation(), degrees)
            self.assertEqual(self.playfield()["rotation"], degrees)

    def test_off_before_and_after_touches_nothing(self):
        self.write(self.cfg.VPX_INI_PATH, VPX_INI.format("90"))
        self.write_json("90")
        self.assertEqual(self.cfg.sync_app_rotation(0, 0), [])
        self.assertEqual(self.vpx_rotation(), "90")
        self.assertEqual(self.playfield()["rotation"], "90")

    def test_half_turn_is_landscape(self):
        # 180° leaves their own rotation alone, and after a quarter turn
        # hands back what keeps the picture as it was.
        value = self.cfg.app_rotation_value
        self.assertEqual([value(2, 0), value(0, 2), value(2, 2)], [None, None, None])
        self.assertEqual([value(1, 2), value(3, 2)], ["0", "0"])
        self.assertEqual([value(2, 1), value(2, 3)], ["90", "270"])

    def test_seeded_vpinfe_ini_before_first_start(self):
        self.write(self.cfg.VPINFE_INI_PATH, VPINFE_INI)
        written = self.cfg.sync_app_rotation(3, 0)
        self.assertEqual(written, ["vpinfe.ini"])  # no VPinballX.ini yet: left to VPX
        ini = self.read(self.cfg.VPINFE_INI_PATH)
        self.assertIn("tableorientation = portrait\n", ini)
        self.assertIn("tablerotation = 0\n", ini)
        self.assertFalse(os.path.exists(self.cfg.VPX_INI_PATH))

    def test_missing_viewcabrotation_key_goes_into_tableoverride(self):
        self.write(self.cfg.VPX_INI_PATH, "[Player]\nBGSet = 1\n\n[TableOverride]\nViewCabMode = \n\n[DMD]\n")
        self.cfg.sync_app_rotation(1, 0)
        self.assertEqual(self.vpx_rotation(), "0")


if __name__ == "__main__":
    unittest.main()
