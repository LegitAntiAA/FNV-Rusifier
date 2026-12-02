import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fnv_exclusions import discover_translation_exclusions


class ExclusionsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.data = self.base / "Data"
        self.data.mkdir()
        self.inventory = {"translation_packages": [{"modId": "Example RU-123", "name": "Example RU", "enabled": True}]}

    def tearDown(self):
        self.tmp.cleanup()

    def manifest(self, files, **extra):
        obj = {"version": 1, "files": files, "gameId": "falloutnv", **extra}
        (self.data / "vortex.deployment.json").write_text(json.dumps(obj), encoding="utf-8")

    def run_discovery(self, names=None):
        return discover_translation_exclusions(self.data, names or ["Example.esp"], self.inventory)

    def test_exact_source_excludes_active_only(self):
        self.manifest([{"relPath": "Example.esp", "source": "Example RU-123"},
                       {"relPath": "Inactive.esm", "source": "Example RU-123"}])
        found, warnings = self.run_discovery()
        self.assertEqual(set(found), {"example.esp"})
        self.assertEqual(warnings, [])

    def test_casefold_matching(self):
        self.manifest([{"relPath": "EXAMPLE.ESP", "source": "EXAMPLE ru-123"}])
        self.assertIn("example.esp", self.run_discovery()[0])

    def test_no_substring_source_match(self):
        self.manifest([{"relPath": "Example.esp", "source": "Example RU-123-malicious"}])
        found, warnings = self.run_discovery()
        self.assertEqual(found, {})
        self.assertTrue(warnings)

    def test_source_full_path_is_identifier_only(self):
        self.manifest([{"relPath": "Example.esp", "source": r"C:\Mods\Example RU-123"}])
        self.assertIn("example.esp", self.run_discovery()[0])

    def test_reject_source_traversal(self):
        self.manifest([{"relPath": "Example.esp", "source": "../Example RU-123"}])
        self.assertEqual(self.run_discovery()[0], {})

    def test_reject_nonroot_plugin_paths(self):
        for rel in ["../Example.esp", "optional/Example.esp", r"C:\Example.esp", "/Example.esp"]:
            with self.subTest(rel=rel):
                self.manifest([{"relPath": rel, "source": "Example RU-123"}])
                self.assertEqual(self.run_discovery()[0], {})

    def test_staging_finds_replaced_translation_even_if_not_deployed(self):
        stage = self.base / "staging"
        folder = stage / "Example RU-123"
        folder.mkdir(parents=True)
        (folder / "Example.esp").write_bytes(b"mock")
        self.manifest([{"relPath": "Example.esp", "source": "Original English-999"}], stagingPath=str(stage))
        found, warnings = self.run_discovery()
        self.assertIn("example.esp", found)
        self.assertEqual(warnings, [])

    def test_staging_data_directory_supported(self):
        stage = self.base / "staging"
        folder = stage / "Example RU-123" / "Data"
        folder.mkdir(parents=True)
        (folder / "Example.esp").write_bytes(b"mock")
        self.manifest([], stagingPath=str(stage))
        self.assertIn("example.esp", self.run_discovery()[0])

    def test_fomod_optional_subfolder_not_inferred(self):
        stage = self.base / "staging"
        folder = stage / "Example RU-123" / "optional"
        folder.mkdir(parents=True)
        (folder / "Example.esp").write_bytes(b"mock")
        self.manifest([], stagingPath=str(stage))
        self.assertEqual(self.run_discovery()[0], {})

    def test_symlink_escape_is_not_scanned(self):
        stage = self.base / "staging"
        stage.mkdir()
        other = self.base / "outside"
        other.mkdir()
        (other / "Example.esp").write_bytes(b"mock")
        try:
            (stage / "Example RU-123").symlink_to(other, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation unavailable")
        self.manifest([], stagingPath=str(stage))
        found, warnings = self.run_discovery()
        self.assertEqual(found, {})
        self.assertTrue(warnings)

    def test_known_confirmed_fallback_only(self):
        self.inventory["translation_packages"][0]["confirmed_plugin_files"] = ["Example.esp"]
        found, warnings = self.run_discovery()
        self.assertIn("example.esp", found)
        self.assertTrue(warnings)

    def test_unconfirmed_plugin_list_never_used(self):
        self.inventory["translation_packages"][0]["plugin_files"] = ["Example.esp"]
        self.assertEqual(self.run_discovery()[0], {})

    def test_disabled_translation_is_ignored(self):
        self.inventory["translation_packages"][0]["enabled"] = False
        self.manifest([{"relPath": "Example.esp", "source": "Example RU-123"}])
        self.assertEqual(self.run_discovery(), ({}, []))

    def test_malformed_manifest_uses_confirmed_only(self):
        (self.data / "vortex.deployment.json").write_text("broken", encoding="utf-8")
        found, warnings = self.run_discovery()
        self.assertEqual(found, {})
        self.assertTrue(warnings)

    def test_other_game_manifest_is_rejected(self):
        self.manifest([{"relPath": "Example.esp", "source": "Example RU-123"}], gameId="skyrimse")
        self.assertEqual(self.run_discovery()[0], {})

    def test_snapshot_unsafe_mod_id_is_not_opened(self):
        self.inventory["translation_packages"][0]["modId"] = "../outside"
        self.manifest([])
        self.assertEqual(self.run_discovery()[0], {})


if __name__ == "__main__":
    unittest.main()
