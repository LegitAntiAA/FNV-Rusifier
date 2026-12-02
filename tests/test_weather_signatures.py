"""Regression tests for documented binary IAD subrecord signatures.

These are synthetic container fixtures, not a copy or validation of domecity.esm.
The WTHR fixture places the exact reported 00 49 41 44 bytes at payload offset 22.
xEdit permits 00..05 IAD in WTHR and 00..14 / 40..54 IAD in IMAD.
"""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fnv_rusifier as tool
from fnv_binary import ParseError, Plugin
from test_binary import group, header, record, sub


def binary_field(tag: bytes, data: bytes, *, extended: bool = False) -> bytes:
    """Independent fixture construction, without the production serializer."""
    assert len(tag) == 4
    if extended:
        return (b"XXXX\x04\x00" + struct.pack("<I", len(data))
                + tag + b"\x19\x00" + data)
    return tag + struct.pack("<H", len(data)) + data


def weather_payload(*, extended: bool = False) -> bytes:
    body = sub("EDID", b"WeatherFixture0\0")  # six-byte header + 16 bytes = 22
    for index in range(6):
        body += binary_field(bytes([index]) + b"IAD", struct.pack("<I", 0x01000802),
                             extended=extended)
    body += sub("00TX", b"Sky\\SyntheticCloud.dds\0")
    body += sub(":0TX", b"Sky\\SyntheticLayer10.dds\0")
    body += sub("LNAM", struct.pack("<I", 4))
    return body


def imad_payload(*, extended: bool = False) -> bytes:
    body = sub("EDID", b"WeatherAdapterFixture\0")
    for index in (*range(0x15), *range(0x40, 0x55)):
        body += binary_field(bytes([index]) + b"IAD", struct.pack("<ff", 0.0, 1.0),
                             extended=extended)
    return body


def mixed_fixture() -> bytes:
    weather = group(record("WTHR", weather_payload(), form=0x01000801, compress=True), b"WTHR")
    adapter = group(record("IMAD", imad_payload(extended=True), form=0x01000802), b"IMAD")
    item = group(record("MISC", sub("EDID", b"WeatherTestItem\0")
                        + sub("FULL", b"Weather test object\0")
                        + sub("DATA", struct.pack("<If", 9, 2.5))
                        + sub("MODL", b"meshes\\synthetic\\object.nif\0")
                        + sub("SCRI", struct.pack("<I", 0x01000804)),
                        form=0x01000803, compress=True), b"MISC")
    script = group(record("SCPT", sub("EDID", b"WeatherTestScript\0")
                          + sub("SCHR", b"\0" * 20)
                          + sub("SCDA", b"\x1c\x00\x04\x00\x11\x22\x33\x44")
                          + sub("SCTX", b"scn WeatherTestScript\nBegin GameMode\nEnd\0"),
                          form=0x01000804), b"SCPT")
    return header(8) + weather + adapter + item + script


class WeatherSignatureTests(unittest.TestCase):
    def test_exact_reported_signature_at_payload_offset_22(self):
        payload = weather_payload()
        self.assertEqual(payload[22:26].hex(), "00494144")
        raw = header(2) + group(record("WTHR", payload), b"WTHR")
        parsed = Plugin.from_bytes(raw)
        self.assertEqual(parsed.records[1].subrecords[1].signature, "\x00IAD")
        self.assertEqual(parsed.records[1].subrecords[1].data, struct.pack("<I", 0x01000802))
        self.assertEqual(parsed.to_bytes(), raw)
        self.assertIsNone(parsed.header_count_warning())

    def test_all_six_weather_slots_compressed_and_extended(self):
        for compressed in (False, True):
            for extended in (False, True):
                with self.subTest(compressed=compressed, extended=extended):
                    raw = header() + record("WTHR", weather_payload(extended=extended),
                                             compress=compressed)
                    parsed = Plugin.from_bytes(raw)
                    slots = parsed.records[1].subrecords[1:7]
                    self.assertEqual([s.signature.encode("ascii") for s in slots],
                                     [bytes([i]) + b"IAD" for i in range(6)])
                    self.assertTrue(all(s.extended == extended for s in slots))
                    self.assertEqual(parsed.to_bytes(), raw)
                    self.assertEqual(parsed.verify_changed(raw, {})["unchanged_records_byte_identical"], 2)

    def test_all_imad_multiplier_and_addend_slots(self):
        expected = [bytes([i]) + b"IAD" for i in (*range(0x15), *range(0x40, 0x55))]
        for compressed in (False, True):
            for extended in (False, True):
                with self.subTest(compressed=compressed, extended=extended):
                    raw = header() + record("IMAD", imad_payload(extended=extended),
                                             compress=compressed)
                    parsed = Plugin.from_bytes(raw)
                    self.assertEqual([s.signature.encode("ascii") for s in parsed.records[1].subrecords[1:]],
                                     expected)
                    self.assertEqual(parsed.to_bytes(), raw)

    def test_translation_keeps_weather_adapters_paths_scripts_and_formids_identical(self):
        raw = mixed_fixture()
        before = Plugin.from_bytes(raw)
        changes = {(3, 1): "Проверочный предмет с более длинным названием\0".encode("cp1251")}
        output = before.to_bytes(changes)
        after = Plugin.from_bytes(output)
        for index in (0, 1, 2, 4):
            self.assertEqual(after.records[index].raw, before.records[index].raw, index)
        for index in (0, 2, 3, 4):
            self.assertEqual(after.records[3].subrecords[index].raw,
                             before.records[3].subrecords[index].raw)
        self.assertEqual([r.form_id for r in before.records], [r.form_id for r in after.records])
        evidence = before.verify_changed(output, changes)
        self.assertEqual(evidence["changed_records"], 1)
        self.assertTrue(evidence["form_ids_unchanged"])
        self.assertTrue(evidence["masters_unchanged"])
        self.assertTrue(evidence["script_subrecords_unchanged"])

    def test_binary_signatures_remain_rejected_outside_documented_contexts(self):
        cases = [("MISC", b"\x00IAD"), ("TES4", b"\x00IAD"),
                 ("WTHR", b"\x06IAD"), ("WTHR", b"\x14IAD"),
                 ("IMAD", b"\x15IAD"), ("IMAD", b"\x00BAD"),
                 ("WTHR", b"\x00\x00\x00\x00"), ("IMAD", b"\x80IAD")]
        for owner, signature in cases:
            for extended in (False, True):
                with self.subTest(owner=owner, signature=signature.hex(), extended=extended):
                    payload = binary_field(signature, b"\0" * 4, extended=extended)
                    if owner == "TES4":
                        payload = sub("HEDR", struct.pack("<fII", 1.34, 0, 0)) + payload
                        raw = record("TES4", payload, form=0)
                    else:
                        raw = header() + record(owner, payload)
                    with self.assertRaises(ParseError):
                        Plugin.from_bytes(raw)

    def test_binary_record_signature_is_still_rejected(self):
        node = record("WTHR", weather_payload())
        for signature in (b"\x00IAD", b"\x05IAD", b"\x14IAD"):
            with self.subTest(signature=signature.hex()):
                with self.assertRaises(ParseError):
                    Plugin.from_bytes(header() + signature + node[4:])

    def test_known_binary_signature_does_not_bypass_length_validation(self):
        cases = [b"\x00IAD\xff\xffx", b"\x00IAD\x04\x00\x01\x02\x03",
                 b"XXXX\x04\x00\xff\xff\xff\x7f\x00IAD\x00\x00x",
                 b"XXXX\x04\x00\x04\x00\x00\x00\x00IAD\x00\x00\x01\x02\x03"]
        for payload in cases:
            with self.subTest(payload=payload.hex()):
                with self.assertRaisesRegex(ParseError, "outside its record"):
                    Plugin.from_bytes(header() + record("WTHR", payload))

    def test_corruption_after_weather_slot_retains_precise_diagnostics(self):
        # A valid slot followed by an invalid signature must not trigger resync/skip.
        prefix = sub("EDID", b"WeatherFixture0\0")
        prefix += binary_field(b"\x00IAD", struct.pack("<I", 0x01000802))
        with self.assertRaises(ParseError) as caught:
            Plugin.from_bytes(header() + record("WTHR", prefix + b"\x00BAD\x00\x00"))
        self.assertIn("WTHR", str(caught.exception))
        self.assertIn("payload offset 32", str(caught.exception))
        self.assertIn("00424144", str(caught.exception))

    def test_cli_export_dry_run_apply_and_restore_with_weather(self):
        with tempfile.TemporaryDirectory(prefix="fnv-weather-regression-") as temporary:
            base = Path(temporary)
            work = base / "tool"
            data = base / "game" / "Data"
            work.mkdir()
            data.mkdir(parents=True)
            master = header(0, masters=())
            raw = mixed_fixture()
            (data / "FalloutNV.esm").write_bytes(master)
            target = data / "WeatherFixture.esm"
            target.write_bytes(raw)
            ns = 1_700_000_000_000_000_000
            os.utime(data / "FalloutNV.esm", ns=(ns, ns))
            os.utime(target, ns=(ns + 10_000_000_000, ns + 10_000_000_000))
            original_mtime = target.stat().st_mtime_ns
            active = base / "plugins.txt"
            active.write_text("WeatherFixture.esm\n", encoding="utf-8")
            ini = base / "Fallout.ini"
            ini.write_text("[General]\nsTestFile1=FalloutNV.esm\n", encoding="utf-8")
            (work / "excluded_plugins.txt").write_text("# exclusions\n", encoding="utf-8")
            config = work / "config.json"
            config.write_text(json.dumps({
                "game_path": str(data.parent), "plugins_file": str(active), "ini_file": str(ini),
                "exclude_official_plugins": True, "auto_exclude_detected_translations": False,
            }), encoding="utf-8")

            def command(*args):
                argv = list(args)
                if argv[0] in {"export", "import"}:
                    argv += ["--config", str(config)]
                output = io.StringIO()
                with mock.patch.object(tool, "ROOT", work), mock.patch.object(tool, "ensure_closed"), \
                        redirect_stdout(output), redirect_stderr(output):
                    result = tool.cli(argv)
                self.assertEqual(result, 0, output.getvalue())

            command("export")
            self.assertEqual(target.read_bytes(), raw)
            document = json.loads((work / "untranslated.json").read_text(encoding="utf-8"))
            self.assertEqual(len(document["strings"]), 1)
            row = document["strings"][0]
            self.assertEqual((row["record_type"], row["field"], row["source"]),
                             ("MISC", "FULL", "Weather test object"))
            translation = "Проверочный предмет"
            (work / "translated.json").write_text(json.dumps({
                "export_id": document["export_id"],
                "strings": [{"id": row["id"], "translation": translation}],
            }, ensure_ascii=False), encoding="utf-8")
            command("import", "--dry-run")
            self.assertEqual(target.read_bytes(), raw)
            self.assertFalse((work / "backups").exists())
            command("import", "--apply")
            before, after = Plugin.from_bytes(raw), Plugin.from_bytes(target.read_bytes())
            self.assertEqual(after.records[3].subrecords[1].data, translation.encode("cp1251") + b"\0")
            for index in (0, 1, 2, 4):
                self.assertEqual(after.records[index].raw, before.records[index].raw, index)
            before.verify_changed(target.read_bytes(), {(3, 1): translation.encode("cp1251") + b"\0"})
            self.assertEqual(target.stat().st_mtime_ns, original_mtime)
            report = json.loads((work / "import_report.json").read_text(encoding="utf-8"))
            backup = Path(report["backup"])
            self.assertEqual((backup / "Data" / target.name).read_bytes(), raw)
            command("validate", str(target))
            command("restore", "--backup", str(backup))
            self.assertEqual(target.read_bytes(), raw)
            self.assertEqual(target.stat().st_mtime_ns, original_mtime)
            self.assertEqual((data / "FalloutNV.esm").read_bytes(), master)


if __name__ == "__main__":
    unittest.main()
