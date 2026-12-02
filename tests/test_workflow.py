"""End-to-end import/export tests against temporary synthetic FNV plugins.

No installed game, user plugin, Vortex state or external process is accessed.
Fixtures are constructed independently from the production serializer.
"""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest import mock
import zipfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fnv_rusifier as tool
from fnv_binary import Plugin


def field(tag: str, payload: bytes) -> bytes:
    return tag.encode("ascii") + struct.pack("<H", len(payload)) + payload


def text_field(tag: str, text: str) -> bytes:
    return field(tag, text.encode("cp1251") + b"\x00")


def record(tag: str, form: int, payload: bytes, flags: int = 0, compressed: bool = False) -> bytes:
    if compressed:
        flags |= 0x40000
        payload = struct.pack("<I", len(payload)) + zlib.compress(payload, 9)
    return struct.pack("<4sIIIIHH", tag.encode("ascii"), len(payload), flags,
                       form, 0x87654321, 15, 0x2468) + payload


def group(body: bytes, label: bytes, kind: int = 0) -> bytes:
    return struct.pack("<4sI4si8s", b"GRUP", len(body) + 24, label, kind,
                       b"\x10\x20\x30\x40\x50\x60\x70\x80") + body


def plugin(body: bytes, masters: tuple[str, ...], count: int, master: bool = False) -> bytes:
    header = field("HEDR", struct.pack("<fII", 1.34, count, 0x00800000))
    header += text_field("CNAM", "Workflow fixture")
    for name in masters:
        header += text_field("MAST", name) + field("DATA", b"\0" * 8)
    return record("TES4", 0, header, 1 if master else 0) + body


def master_fixture() -> bytes:
    body = text_field("EDID", "wfSupplyBox") + text_field("FULL", "Supply box")
    body += field("DATA", struct.pack("<If", 42, 3.25))
    body += text_field("MODL", "meshes\\workflow\\supply.nif")
    body += field("ZZZZ", b"\x00\xFF\x80\x11Protected bytes")
    return plugin(group(record("MISC", 0x01000010, body), b"MISC"),
                  ("FalloutNV.esm",), 2, master=True)


def addon_fixture() -> bytes:
    cell_id = 0x02000001
    cell = record("CELL", cell_id, text_field("EDID", "wfRoom")
                  + text_field("FULL", "Training room") + field("DATA", b"\x01\x00"))
    ref = record("REFR", 0x02000002, field("NAME", struct.pack("<I", 0x01000010))
                 + text_field("XATO", "Open container")
                 + field("DATA", struct.pack("<6f", 1, 2, 3, 0, 0, 0)), compressed=True)
    cell_children = group(group(ref, struct.pack("<I", cell_id), 9),
                          struct.pack("<I", cell_id), 6)
    cells = group(cell + cell_children, b"CELL")
    message = record("MESG", 0x02000003,
                     text_field("EDID", "wfNotice") + text_field("FULL", "Inventory notice")
                     + text_field("DESC", "Stored %d items.\nContinue?")
                     + text_field("ITXT", "Continue") + text_field("ITXT", "Cancel")
                     + field("DNAM", struct.pack("<I", 1)), compressed=True)
    script_bytes = b"\x1C\x00\x04\x00\x11\x22\x33\x44"
    script = record("SCPT", 0x02000004,
                    text_field("EDID", "wfScript")
                    + field("SCHR", b"\0" * 20) + field("SCDA", script_bytes)
                    + text_field("SCTX", 'scn wfScript\nBegin GameMode\nMessageBox "Use the switch"\nEnd'))
    unknown = record("ZZ_1", 0x02000005, field("X?@!", b"Unknown binary field\0\xFF"), compressed=True)
    body = cells + group(message, b"MESG") + group(script, b"SCPT") + group(unknown, b"ZZ_1")
    return plugin(body, ("FalloutNV.esm", "MyMaster.esm"), 11)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fnv-workflow-")
        self.base = Path(self.tmp.name)
        self.work = self.base / "tool"
        self.game = self.base / "game"
        self.data = self.game / "Data"
        self.work.mkdir()
        self.data.mkdir(parents=True)
        self.originals = {
            "FalloutNV.esm": plugin(b"", (), 0, master=True),
            "MyMaster.esm": master_fixture(),
            "Addon.esp": addon_fixture(),
        }
        self.mtimes = {}
        for i, (name, raw) in enumerate(self.originals.items()):
            path = self.data / name
            path.write_bytes(raw)
            ns = 1_700_000_000_000_000_000 + i * 10_000_000_000
            os.utime(path, ns=(ns, ns))
            self.mtimes[name] = path.stat().st_mtime_ns
        self.plugins = self.base / "plugins.txt"
        # A required master absent from this list must still be loaded.
        self.plugins.write_text("Addon.esp\n", encoding="utf-8")
        self.exclusions = self.work / "excluded_plugins.txt"
        self.exclusions.write_text("# no user exclusions\n", encoding="utf-8")
        self.config_path = self.work / "config.json"
        self.config_path.write_text(json.dumps({
            "game_path": str(self.game), "plugins_file": str(self.plugins),
            "load_order_mode": "timestamps", "exclude_official_plugins": True,
            "excluded_plugins_file": "excluded_plugins.txt", "source_encoding": "cp1251",
            "winning_records_only": True, "auto_exclude_detected_translations": False,
            "skip_technical_looking_text": True,
        }), encoding="utf-8")
        # These tests operate only in temp directories; do not query host apps.
        self.closed_patch = mock.patch.object(tool, "ensure_closed", return_value=None)
        self.closed_patch.start()
        self.addCleanup(self.closed_patch.stop)
        self.addCleanup(self.tmp.cleanup)

    def command(self, *args):
        stream = io.StringIO()
        argv = list(args)
        if argv[0] in {"export", "import"}:
            argv += ["--config", str(self.config_path)]
        with mock.patch.object(tool, "ROOT", self.work), redirect_stdout(stream), redirect_stderr(stream):
            code = tool.cli(argv)
        return code, stream.getvalue()

    def export(self):
        code, output = self.command("export")
        self.assertEqual(code, 0, output)
        document = json.loads((self.work / "untranslated.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(document["strings"]), 6)
        return document

    def translated(self, document, *, only_plugin=None):
        result = {"export_id": document["export_id"], "strings": []}
        for row in document["strings"]:
            translation = ("Перевод: " + row["source"]) if not only_plugin or row["plugin"] == only_plugin else ""
            result["strings"].append({"id": row["id"], "source": row["source"], "translation": translation})
        self.write_translation(result)
        return result

    def write_translation(self, document):
        (self.work / "translated.json").write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")

    def snapshot(self):
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns)
                for p in self.data.iterdir() if p.suffix.lower() in {".esp", ".esm"}}

    def assert_originals(self):
        for name, raw in self.originals.items():
            path = self.data / name
            self.assertEqual(path.read_bytes(), raw, name)
            self.assertEqual(path.stat().st_mtime_ns, self.mtimes[name], name)

    def assert_only_requested_fields_changed(self, exported, translated):
        values = {row["id"]: row["translation"] for row in translated["strings"] if row["translation"]}
        expected = {}
        for row in exported["strings"]:
            if row["id"] in values:
                expected[(row["plugin"], row["record_index"], row["field_index"])] = values[row["id"]].encode("cp1251") + b"\0"
        for name, original in self.originals.items():
            before = Plugin.from_bytes(original)
            after = Plugin.from_bytes((self.data / name).read_bytes())
            self.assertEqual(before.masters(), after.masters())
            self.assertEqual(len(before.records), len(after.records))
            for ri, (a, b) in enumerate(zip(before.records, after.records)):
                self.assertEqual(a.header[:4], b.header[:4])
                self.assertEqual(a.header[8:], b.header[8:], (name, ri))
                self.assertEqual(a.group_path, b.group_path)
                self.assertEqual(len(a.subrecords), len(b.subrecords))
                for si, (x, y) in enumerate(zip(a.subrecords, b.subrecords)):
                    self.assertEqual(x.signature, y.signature)
                    self.assertEqual(y.data, expected.get((name, ri, si), x.data), (name, ri, si))
                if not any(k[0] == name and k[1] == ri for k in expected):
                    self.assertEqual(a.raw, b.raw, (name, ri, "untouched record changed"))

    def test_complete_export_dry_run_apply_and_restore(self):
        doc = self.export()
        self.assertEqual(len({r["id"] for r in doc["strings"]}), len(doc["strings"]))
        self.assertNotIn("Use the switch", {r["source"] for r in doc["strings"]})
        unsupported = json.loads((self.work / "unhandled_script_text.json").read_text(encoding="utf-8"))
        self.assertIn("Use the switch", {r["source"] for r in unsupported["strings"]})
        trans = self.translated(doc)
        code, output = self.command("import", "--apply", "--dry-run")
        self.assertEqual(code, 0, output)
        self.assert_originals()
        self.assertFalse((self.work / "backups").exists())
        self.assertFalse((self.work / "output").exists())
        code, output = self.command("import", "--apply")
        self.assertEqual(code, 0, output)
        self.assert_only_requested_fields_changed(doc, trans)
        report = json.loads((self.work / "import_report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["changed_plugins"], 2)
        backup = Path(report["backup"])
        manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["status"], "applied")
        with zipfile.ZipFile(report["vortex_zip"]) as archive:
            self.assertEqual(set(archive.namelist()), {"MyMaster.esm", "Addon.esp"})
            self.assertIsNone(archive.testzip())
            for name in archive.namelist():
                self.assertEqual(archive.read(name), (self.data / name).read_bytes())
                self.assertEqual((backup / "Data" / name).read_bytes(), self.originals[name])
                self.assertEqual((Path(report["output"]) / "Data" / name).read_bytes(), (self.data / name).read_bytes())
        for name in self.originals:
            self.assertEqual((self.data / name).stat().st_mtime_ns, self.mtimes[name])
            code, output = self.command("validate", str(self.data / name))
            self.assertEqual(code, 0, output)
        code, output = self.command("restore", "--backup", str(backup))
        self.assertEqual(code, 0, output)
        self.assert_originals()
        self.assertEqual(json.loads((backup / "manifest.json").read_text())["status"], "restored")

    def test_apply_does_not_modify_vortex_hardlink_source(self):
        stage = self.base / "staging"
        stage.mkdir()
        source = stage / "Addon.esp"
        try:
            os.link(self.data / "Addon.esp", source)
        except (OSError, NotImplementedError):
            self.skipTest("hard links unavailable")
        self.assertTrue(os.path.samefile(source, self.data / "Addon.esp"))
        doc = self.export()
        self.translated(doc)
        code, output = self.command("import", "--apply")
        self.assertEqual(code, 0, output)
        self.assertEqual(source.read_bytes(), self.originals["Addon.esp"])
        self.assertFalse(os.path.samefile(source, self.data / "Addon.esp"))
        self.assertEqual(source.stat().st_mtime_ns, self.mtimes["Addon.esp"])

    def test_rollback_on_second_file_failure_before_and_after_replace(self):
        doc = self.export()
        self.translated(doc)
        real_replace = tool.replace_checked
        for fail_after_write in (False, True):
            with self.subTest(fail_after_write=fail_after_write):
                calls = 0

                def failing_replace(*args, **kwargs):
                    nonlocal calls
                    calls += 1
                    if calls == 2 and not fail_after_write:
                        raise OSError("injected second-file failure")
                    result = real_replace(*args, **kwargs)
                    if calls == 2:
                        raise OSError("injected post-write failure")
                    return result

                with mock.patch.object(tool, "replace_checked", side_effect=failing_replace):
                    code, output = self.command("import", "--apply")
                self.assertNotEqual(code, 0, output)
                self.assertEqual(calls, 2)
                self.assert_originals()
                for path in (self.work / "backups").glob("*/manifest.json"):
                    self.assertEqual(json.loads(path.read_text())["status"], "rolled_back")

    def test_repeat_import_rejects_stale_originals(self):
        doc = self.export()
        self.translated(doc)
        self.assertEqual(self.command("import", "--apply")[0], 0)
        before = self.snapshot()
        code, output = self.command("import", "--apply")
        self.assertNotEqual(code, 0, output)
        self.assertEqual(self.snapshot(), before)

    def test_partial_translations_leave_empty_plugin_byte_identical(self):
        doc = self.export()
        trans = self.translated(doc, only_plugin="MyMaster.esm")
        code, output = self.command("import", "--apply")
        self.assertEqual(code, 0, output)
        self.assertEqual((self.data / "Addon.esp").read_bytes(), self.originals["Addon.esp"])
        self.assert_only_requested_fields_changed(doc, trans)
        report = json.loads((self.work / "import_report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["changed_plugins"], 1)

    def test_all_empty_translations_make_no_backup_or_output(self):
        doc = self.export()
        self.write_translation({"export_id": doc["export_id"], "strings": [
            {"id": r["id"], "translation": ""} for r in doc["strings"]]})
        code, output = self.command("import", "--apply")
        self.assertEqual(code, 0, output)
        self.assert_originals()
        self.assertFalse((self.work / "backups").exists())
        self.assertFalse((self.work / "output").exists())

    def test_bad_json_translation_values_refused_before_any_plugin_write(self):
        doc = self.export()
        original_translation = self.translated(doc)
        token_row = next(i for i, r in enumerate(original_translation["strings"]) if "%d" in r["source"])
        variants = {}
        bad = deepcopy(original_translation)
        bad["strings"].append(deepcopy(bad["strings"][0]))
        variants["duplicate id"] = bad
        bad = deepcopy(original_translation)
        bad["strings"][0]["id"] = "0" * 64
        variants["unknown id"] = bad
        bad = deepcopy(original_translation)
        bad["strings"][0]["source"] = "Changed source"
        variants["changed source"] = bad
        bad = deepcopy(original_translation)
        bad["strings"][token_row]["translation"] = "Сохранены предметы.\nПродолжить?"
        variants["lost placeholder"] = bad
        bad = deepcopy(original_translation)
        bad["strings"][0]["translation"] = "Перевод 😀"
        variants["not cp1251"] = bad
        bad = deepcopy(original_translation)
        bad["export_id"] = "../not-a-state-file"
        variants["path traversal export id"] = bad
        before = self.snapshot()
        for name, candidate in variants.items():
            with self.subTest(name=name):
                self.write_translation(candidate)
                code, output = self.command("import", "--apply")
                self.assertNotEqual(code, 0, output)
                self.assertEqual(self.snapshot(), before)
                self.assertFalse((self.work / "backups").exists())
        (self.work / "translated.json").write_text('{"broken":', encoding="utf-8")
        self.assertNotEqual(self.command("import", "--apply")[0], 0)
        self.assertEqual(self.snapshot(), before)

    def test_changed_plugin_refused_even_when_translation_target_unchanged(self):
        doc = self.export()
        self.translated(doc)
        path = self.data / "MyMaster.esm"
        raw = path.read_bytes().replace(struct.pack("<If", 42, 3.25), struct.pack("<If", 43, 3.25))
        self.assertNotEqual(raw, self.originals[path.name])
        path.write_bytes(raw)
        os.utime(path, ns=(self.mtimes[path.name], self.mtimes[path.name]))
        before = self.snapshot()
        code, output = self.command("import", "--apply")
        self.assertNotEqual(code, 0, output)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.work / "backups").exists())

    def test_plugin_changed_between_snapshot_and_preparation_is_rejected(self):
        doc = self.export()
        self.translated(doc)
        real_check = tool.check_snapshot
        modified = None

        def change_after_snapshot(*args, **kwargs):
            nonlocal modified
            real_check(*args, **kwargs)
            path = self.data / "MyMaster.esm"
            raw = path.read_bytes().replace(struct.pack("<If", 42, 3.25), struct.pack("<If", 43, 3.25))
            path.write_bytes(raw)
            os.utime(path, ns=(self.mtimes[path.name], self.mtimes[path.name]))
            modified = self.snapshot()

        with mock.patch.object(tool, "check_snapshot", side_effect=change_after_snapshot):
            code, output = self.command("import", "--apply")
        self.assertNotEqual(code, 0, output)
        self.assertEqual(self.snapshot(), modified)
        self.assertFalse((self.work / "backups").exists())

    def test_corrupt_plugin_is_never_rewritten(self):
        doc = self.export()
        self.translated(doc)
        path = self.data / "Addon.esp"
        path.write_bytes(path.read_bytes()[:-3])
        before = self.snapshot()
        code, output = self.command("import", "--apply")
        self.assertNotEqual(code, 0, output)
        self.assertEqual(self.snapshot(), before)

    def test_new_exclusion_refuses_existing_translation(self):
        doc = self.export()
        self.translated(doc)
        self.exclusions.write_text("MyMaster.esm\n", encoding="utf-8")
        before = self.snapshot()
        code, output = self.command("import", "--apply")
        self.assertNotEqual(code, 0, output)
        self.assertEqual(self.snapshot(), before)

    def test_excluded_russian_override_suppresses_english_master(self):
        translated_record = record("MISC", 0x01000010,
                                   text_field("EDID", "wfSupplyBox") + text_field("FULL", "Ящик припасов")
                                   + field("DATA", struct.pack("<If", 42, 3.25)))
        path = self.data / "TranslationRU.esp"
        path.write_bytes(plugin(group(translated_record, b"MISC"),
                                ("FalloutNV.esm", "MyMaster.esm"), 2))
        ns = max(self.mtimes.values()) + 10_000_000_000
        os.utime(path, ns=(ns, ns))
        self.plugins.write_text("Addon.esp\nTranslationRU.esp\n", encoding="utf-8")
        self.exclusions.write_text("TranslationRU.esp\n", encoding="utf-8")
        code, output = self.command("export")
        self.assertEqual(code, 0, output)
        doc = json.loads((self.work / "untranslated.json").read_text(encoding="utf-8"))
        self.assertNotIn("Supply box", {r["source"] for r in doc["strings"]})
        self.assertNotIn("TranslationRU.esp", {r["plugin"] for r in doc["strings"]})
        report = json.loads((self.work / "export_report.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(report["counts"]["overridden_fields_skipped"], 1)

    def test_restore_refuses_tampered_backup_before_any_changes(self):
        doc = self.export()
        self.translated(doc)
        self.assertEqual(self.command("import", "--apply")[0], 0)
        report = json.loads((self.work / "import_report.json").read_text())
        backup = Path(report["backup"])
        file = backup / "Data" / "Addon.esp"
        file.write_bytes(file.read_bytes() + b"corrupt")
        before = self.snapshot()
        code, output = self.command("restore", "--backup", str(backup))
        self.assertNotEqual(code, 0, output)
        self.assertEqual(self.snapshot(), before)

    def test_restore_rolls_back_its_own_partial_work(self):
        doc = self.export()
        self.translated(doc)
        self.assertEqual(self.command("import", "--apply")[0], 0)
        report = json.loads((self.work / "import_report.json").read_text())
        before = self.snapshot()
        real_replace = tool.replace_checked
        calls = 0

        def fail_second_after_write(*args, **kwargs):
            nonlocal calls
            calls += 1
            result = real_replace(*args, **kwargs)
            if calls == 2:
                raise OSError("injected restore failure")
            return result

        with mock.patch.object(tool, "replace_checked", side_effect=fail_second_after_write):
            code, output = self.command("restore", "--backup", report["backup"])
        self.assertNotEqual(code, 0, output)
        self.assertEqual(self.snapshot(), before)

    def configure_known_translation(self):
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        config["auto_exclude_detected_translations"] = True
        config["require_resolved_translations"] = True
        self.config_path.write_text(json.dumps(config), encoding="utf-8")
        (self.work / "known_translations.json").write_text(json.dumps({
            "translation_packages": [{
                "modId": "Known RU-123", "name": "Known Russian translation",
                "enabled": True, "confirmed_plugin_files": [],
            }]
        }), encoding="utf-8")

    def test_unresolved_known_translation_blocks_export_without_mutating_data(self):
        self.configure_known_translation()
        before = self.snapshot()
        code, output = self.command("export")
        self.assertNotEqual(code, 0, output)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.work / "untranslated.json").exists())
        self.assertFalse((self.work / ".fnv_state").exists())
        self.assertTrue((self.work / "exclusion_review.json").is_file())

    def test_manifest_resolves_known_translation_and_excludes_its_exact_plugin(self):
        self.configure_known_translation()
        (self.data / "vortex.deployment.json").write_text(json.dumps({
            "version": 1, "gameId": "falloutnv", "files": [
                {"source": "Known RU-123", "relPath": "Addon.esp"}
            ],
        }), encoding="utf-8")
        before = self.snapshot()
        code, output = self.command("export")
        self.assertEqual(code, 0, output)
        doc = json.loads((self.work / "untranslated.json").read_text(encoding="utf-8"))
        self.assertEqual({row["plugin"] for row in doc["strings"]}, {"MyMaster.esm"})
        self.assertEqual(self.snapshot(), before)
        report = json.loads((self.work / "export_report.json").read_text(encoding="utf-8"))
        item = next(p for p in report["plugins"] if p["plugin"] == "Addon.esp")
        self.assertTrue(item["excluded"])

    def test_explicit_manual_exclusion_mode_respects_user_list(self):
        self.configure_known_translation()
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        config["auto_exclude_detected_translations"] = False
        self.config_path.write_text(json.dumps(config), encoding="utf-8")
        self.exclusions.write_text("Addon.esp\n", encoding="utf-8")
        before = self.snapshot()
        code, output = self.command("export")
        self.assertEqual(code, 0, output)
        doc = json.loads((self.work / "untranslated.json").read_text(encoding="utf-8"))
        self.assertEqual({row["plugin"] for row in doc["strings"]}, {"MyMaster.esm"})
        self.assertEqual(self.snapshot(), before)

    def test_ignored_russian_override_does_not_shadow_earlier_english_record(self):
        ignored_record = record("MISC", 0x01000010,
                                text_field("EDID", "wfSupplyBox") + text_field("FULL", "Ящик припасов")
                                + field("DATA", struct.pack("<If", 42, 3.25)), flags=0x1000)
        path = self.data / "TranslationRU.esp"
        path.write_bytes(plugin(group(ignored_record, b"MISC"),
                                ("FalloutNV.esm", "MyMaster.esm"), 2))
        ns = max(self.mtimes.values()) + 10_000_000_000
        os.utime(path, ns=(ns, ns))
        self.plugins.write_text("Addon.esp\nTranslationRU.esp\n", encoding="utf-8")
        before = self.snapshot()
        for excluded in (False, True):
            with self.subTest(override_plugin_excluded=excluded):
                self.exclusions.write_text("TranslationRU.esp\n" if excluded else "# none\n", encoding="utf-8")
                code, output = self.command("export")
                self.assertEqual(code, 0, output)
                doc = json.loads((self.work / "untranslated.json").read_text(encoding="utf-8"))
                self.assertIn("Supply box", {r["source"] for r in doc["strings"]})
                self.assertNotIn("TranslationRU.esp", {r["plugin"] for r in doc["strings"]})
                self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
