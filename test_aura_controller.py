from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import os
from unittest.mock import Mock, patch

from aura_controller import capture, main
from power_sync import AuraProfiles


class CaptureTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.aura = Mock()
        self.aura.folder = Path(temp.name)
        self.aura._is_lit_profile = AuraProfiles._is_lit_profile
        self.query = self.aura._mediator.return_value.get_QueryAllDeviceStatus
        self.script = self.aura.folder / "input.xml"
        self.script.write_text("<root><header>AURA_3.0</header></root>", encoding="utf-8")

    def profile(self, enabled, mode):
        return (f'<root><header>ASUS_AURA</header><device key="Group"><isenabled>{enabled}</isenabled>'
                f'<scene key="S0"><mode key="{mode}"/></scene></device></root>')

    def test_captures_current_machine_presets(self):
        self.query.return_value = self.profile(1, 5)
        capture("on", self.aura, self.script)
        self.assertEqual((self.aura.folder / "on-profile.xml").read_text(), self.query.return_value)
        self.query.return_value = self.profile(0, 1)
        capture("off", self.aura, self.script)
        self.assertEqual((self.aura.folder / "off-profile.xml").read_text(), self.query.return_value)

    def test_invalid_capture_preserves_saved_preset(self):
        self.query.return_value = self.profile(1, 5)
        target = self.aura.folder / "off-profile.xml"
        target.write_text("saved", encoding="utf-8")
        with self.assertRaises(ValueError):
            capture("off", self.aura, self.script)
        self.assertEqual(target.read_text(), "saved")

    def test_watch_checks_presets_and_starts_listener(self):
        (self.aura.folder / "off-profile.xml").touch()
        with patch("sys.argv", ["aura_controller", "watch"]), patch("power_sync.AuraProfiles", return_value=self.aura), patch("power_sync.run_background") as watch:
            main()
            watch.assert_called_once_with()

    def test_watch_explicitly_enables_keep_lit(self):
        (self.aura.folder / 'off-profile.xml').touch()
        with patch('sys.argv',['aura_controller','watch','--keep-lit']), \
             patch('power_sync.AuraProfiles',return_value=self.aura), \
             patch('power_sync.run_background') as watch:
            main()
            watch.assert_called_once_with(keep_lit=True)

    def test_manual_restore_reapplies_the_lit_preset(self):
        with patch("sys.argv", ["aura_controller", "restore"]), patch("power_sync.AuraProfiles", return_value=self.aura):
            main()
        self.aura.restore.assert_called_once_with(force=True)

    def test_presets_use_the_standalone_data_folder(self):
        from power_sync import app_data
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.aura.folder)}, clear=True):
            self.assertEqual(app_data(), self.aura.folder / "AuraDisplaySync")
