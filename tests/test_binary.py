"""Container safety tests using independently constructed binary fixtures."""

from __future__ import annotations

from pathlib import Path
import random
import struct
import sys
import unittest
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fnv_binary import COMPRESSED_FLAG, ParseError, Plugin


def sub(tag: str, data: bytes, *, extended: bool = False, ignored_size: int = 0) -> bytes:
    if extended:
        return b"XXXX\x04\x00" + struct.pack("<I", len(data)) + tag.encode("ascii") + struct.pack("<H", ignored_size) + data
    return tag.encode("ascii") + struct.pack("<H", len(data)) + data


def record(tag: str, payload: bytes, *, form: int = 0x01000001, flags: int = 0,
           compress: bool = False) -> bytes:
    if compress:
        flags |= COMPRESSED_FLAG
        payload = struct.pack("<I", len(payload)) + zlib.compress(payload, level=9)
    return struct.pack("<4sIIIIHH", tag.encode("ascii"), len(payload), flags,
                       form, 0xA1B2C3D4, 15, 0x5678) + payload


def group(payload: bytes, label: bytes = b"MISC", group_type: int = 0) -> bytes:
    return struct.pack("<4sI4si8s", b"GRUP", len(payload) + 24, label, group_type,
                       b"\xDE\xAD\xBE\xEF\x00\x11\x22\x33") + payload


def header(num: int = 0, masters: tuple[str, ...] = ("FalloutNV.esm",)) -> bytes:
    payload = sub("HEDR", struct.pack("<fII", 1.34, num, 0xABCDEF))
    for master in masters:
        payload += sub("MAST", master.encode("cp1252") + b"\0") + sub("DATA", b"\0" * 8)
    payload += sub("ZZZZ", b"\x01\xFF\x00\xAA")
    return record("TES4", payload, form=0, flags=1)


class BinaryTests(unittest.TestCase):
    def test_lossless_noop_and_unchanged_compression(self):
        a = record("MISC", sub("FULL", b"Name\0") + sub("ZZZZ", b"\x00\xFF\x01"), compress=True)
        raw = header(2) + group(a)
        plugin = Plugin.from_bytes(raw)
        self.assertIs(plugin.to_bytes(), raw)
        self.assertIs(plugin.to_bytes({(1, 0): b"Name\0"}), raw)
        self.assertEqual(plugin.masters(), ["FalloutNV.esm"])
        self.assertIsNone(plugin.header_count_warning())
        self.assertEqual(plugin.verify_changed(raw, {})["unchanged_records_byte_identical"], 2)

    def test_nested_groups_compressed_record_and_nontext_preserved(self):
        script = b"\x10\x22Do not change script\x00\xFF"
        payload = sub("EDID", b"TechnicalName\0") + sub("FULL", b"Tiny\0") + sub("SCDA", script)
        changed_record = record("MISC", payload, compress=True)
        untouched = record("BOOK", sub("DESC", b"Unaffected\0"), form=0x01000002, compress=True)
        raw = header(4) + group(group(changed_record, b"\x01\x00\x00\x01", 6) + untouched)
        original = Plugin.from_bytes(raw)
        changes = {(1, 1): "Название подлиннее\0".encode("cp1251")}
        output = original.to_bytes(changes)
        parsed = Plugin.from_bytes(output)
        self.assertEqual(parsed.records[1].subrecords[2].data, script)
        self.assertEqual(parsed.records[2].raw, untouched)
        self.assertEqual(parsed.records[1].header[8:], original.records[1].header[8:])
        self.assertEqual(parsed.records[1].group_path, ("0:4d495343", "6:01000001"))
        evidence = original.verify_changed(output, changes)
        self.assertTrue(evidence["script_subrecords_unchanged"])
        self.assertTrue(evidence["masters_unchanged"])
        self.assertEqual(evidence["changed_records"], 1)

    def test_extended_promote_and_reparse(self):
        original = Plugin.from_bytes(header(2) + group(record("BOOK", sub("DESC", b"A\0"))))
        text = b"B" * 70_000 + b"\0"
        output = original.to_bytes({(1, 0): text})
        parsed = Plugin.from_bytes(output)
        self.assertTrue(parsed.records[1].subrecords[0].extended)
        self.assertEqual(parsed.records[1].subrecords[0].data, text)
        original.verify_changed(output, {(1, 0): text})

    def test_extended_noncanonical_ignored_size_preserved(self):
        original = Plugin.from_bytes(header() + record("BOOK", sub("DESC", b"Original\0", extended=True, ignored_size=27)))
        self.assertEqual(original.to_bytes(), original.raw)
        output = original.to_bytes({(1, 0): b"X\0"})
        parsed_sub = Plugin.from_bytes(output).records[1].subrecords[0]
        self.assertTrue(parsed_sub.extended)
        self.assertEqual(parsed_sub.raw[14:16], struct.pack("<H", 27))
        self.assertEqual(parsed_sub.raw[6:10], struct.pack("<I", 2))
        original.verify_changed(output, {(1, 0): b"X\0"})

    def test_compressed_empty_payload(self):
        raw = header() + record("MISC", b"", compress=True)
        self.assertEqual(Plugin.from_bytes(raw).to_bytes(), raw)

    def test_duplicate_subrecord_identifiers_remain_distinct(self):
        raw = header() + record("MESG", sub("ITXT", b"First\0") + sub("ITXT", b"Second\0"))
        original = Plugin.from_bytes(raw)
        output = original.to_bytes({(1, 1): b"Last\0"})
        self.assertEqual([s.data for s in Plugin.from_bytes(output).records[1].subrecords], [b"First\0", b"Last\0"])
        original.verify_changed(output, {(1, 1): b"Last\0"})

    def test_existing_header_count_mismatch_reported_not_repaired(self):
        raw = header(123)
        original = Plugin.from_bytes(raw)
        self.assertIn("123", original.header_count_warning())
        self.assertEqual(original.to_bytes(), raw)

    def test_unknown_record_and_subrecord_preserved(self):
        raw = header() + record("ZZ_1", sub("X?@!", b"\x00\x01\x80\xFF"))
        self.assertEqual(Plugin.from_bytes(raw).to_bytes(), raw)

    def test_corrupt_headers_rejected(self):
        valid = header()
        invalid = [b"", b"TES4", b"NOPE" + valid[4:], valid + b"\0", valid + header(),
                   record("TES4", b"", form=0), record("TES4", sub("HEDR", b"\0" * 11), form=0),
                   record("TES4", sub("HEDR", struct.pack("<fII", 1.34, 0, 0)), form=1),
                   header() + group(b"", group_type=0)[:20]]
        for raw in invalid:
            with self.subTest(length=len(raw)):
                with self.assertRaises(ParseError):
                    Plugin.from_bytes(raw)

    def test_group_and_record_bounds_rejected(self):
        malformed_group = b"GRUP" + struct.pack("<I", 23) + b"\0" * 16
        overflow_group = b"GRUP" + struct.pack("<I", 200) + b"\0" * 16
        overflowing_record = record("MISC", b"")[:4] + struct.pack("<I", 10) + record("MISC", b"")[8:]
        for node in [malformed_group, overflow_group, overflowing_record]:
            with self.subTest(node=node[:8]):
                with self.assertRaises(ParseError):
                    Plugin.from_bytes(header() + node)

    def test_subrecord_corruption_rejected(self):
        cases = [b"FUL", b"FULL\xFF\xFFx", b"XXXX\x03\x00xxx",
                 b"XXXX\x04\x00\x01\x00\x00\x00", b"XXXX\x04\x00\x00\x00\x00\x00XXXX\x00\x00",
                 b"\x00\x01\x02\x03\x00\x00"]
        for payload in cases:
            with self.subTest(payload=payload):
                with self.assertRaises(ParseError):
                    Plugin.from_bytes(header() + record("MISC", payload))

    def test_zlib_size_trailing_truncation_and_bomb_rejected(self):
        payload = sub("FULL", b"Example\0")
        cases = [b"abc", struct.pack("<I", len(payload)) + b"garbage",
                 struct.pack("<I", len(payload) + 1) + zlib.compress(payload),
                 struct.pack("<I", len(payload) - 1) + zlib.compress(payload),
                 struct.pack("<I", len(payload)) + zlib.compress(payload) + b"extra",
                 struct.pack("<I", len(payload)) + zlib.compress(payload)[:-2],
                 struct.pack("<I", 0xFFFFFFFF) + zlib.compress(payload)]
        for packed in cases:
            with self.subTest(packed=packed[:4]):
                with self.assertRaises(ParseError):
                    Plugin.from_bytes(header() + record("MISC", packed, flags=COMPRESSED_FLAG))

    def test_resource_limits(self):
        raw = header() + record("MISC", sub("FULL", b"A" * 100), compress=True)
        with self.assertRaises(ParseError):
            Plugin.from_bytes(raw, max_record_bytes=64)
        with self.assertRaises(ParseError):
            Plugin.from_bytes(header(), max_file_bytes=10)
        nested = group(group(group(record("MISC", b""))))
        with self.assertRaises(ParseError):
            Plugin.from_bytes(header() + nested, max_depth=2)

    def test_incompressible_record_overhead_and_output_file_limit(self):
        rng = random.Random(38)
        opaque = bytes(rng.randrange(256) for _ in range(500))
        raw = header() + record("MISC", sub("ZZZZ", opaque), compress=True)
        parsed = Plugin.from_bytes(raw, max_record_bytes=506)
        self.assertEqual(parsed.to_bytes(), raw)
        limited = Plugin.from_bytes(header() + record("BOOK", sub("DESC", b"A\0")))
        limited = Plugin.from_bytes(limited.raw, max_file_bytes=len(limited.raw) + 1)
        with self.assertRaises(ParseError):
            limited.to_bytes({(1, 0): b"A much longer description\0"})

    def test_bad_change_coordinates_values_and_limits(self):
        plugin = Plugin.from_bytes(header() + record("MISC", sub("FULL", b"Name\0")))
        for mapping in [{(-1, 0): b""}, {(100, 0): b""}, {(1, 8): b""}, {(True, 0): b""}, {"1:0": b""}]:
            with self.subTest(mapping=mapping):
                with self.assertRaises(ParseError):
                    plugin.to_bytes(mapping)
        with self.assertRaises(TypeError):
            plugin.to_bytes({(1, 0): "not bytes"})

    def test_verifier_rejects_protected_headers_and_unknown_bytes(self):
        original = Plugin.from_bytes(header() + group(record("MISC", sub("FULL", b"Name\0") + sub("SCDA", b"abc"))))
        changes = {(1, 0): b"Translated\0"}
        good = original.to_bytes(changes)
        parsed_good = Plugin.from_bytes(good)
        # FormID, flags, revision, version, opaque record header bytes.
        for relative in [8, 12, 16, 20, 22]:
            bad = bytearray(good)
            bad[parsed_good.records[1].offset + relative] ^= 1
            with self.subTest(relative=relative):
                with self.assertRaises(ParseError):
                    original.verify_changed(bytes(bad), changes)
        bad = parsed_good.to_bytes({(1, 1): b"xyz"})
        with self.assertRaises(ParseError):
            original.verify_changed(bad, changes)
        bad = bytearray(good)
        bad[len(original.records[0].raw) + 16] ^= 1  # group stamp
        with self.assertRaises(ParseError):
            original.verify_changed(bytes(bad), changes)

    def test_verifier_rejects_unrequested_recompression(self):
        body = sub("FULL", b"A" * 1000 + b"\0")
        raw = header() + record("MISC", body, compress=True)
        original = Plugin.from_bytes(raw)
        packed = struct.pack("<I", len(body)) + zlib.compress(body, level=1)
        repacked = original.records[1].header[:4] + struct.pack("<I", len(packed)) + original.records[1].header[8:] + packed
        self.assertNotEqual(original.records[1].raw, repacked)
        with self.assertRaises(ParseError):
            original.verify_changed(original.records[0].raw + repacked, {})

    def test_explicit_script_change_is_reported(self):
        original = Plugin.from_bytes(header() + record("SCPT", sub("SCDA", b"original")))
        changes = {(1, 0): b"changed"}
        result = original.verify_changed(original.to_bytes(changes), changes)
        self.assertFalse(result["script_subrecords_unchanged"])

    def test_malformed_master_and_selectable_encoding(self):
        original = Plugin.from_bytes(header(masters=()))
        self.assertEqual(original.masters(), [])
        payload = sub("HEDR", struct.pack("<fII", 1.34, 0, 0))
        russian = "Мастер.esm".encode("cp1251") + b"\0"
        plugin = Plugin.from_bytes(record("TES4", payload + sub("MAST", russian), form=0))
        self.assertEqual(plugin.masters("cp1251"), ["Мастер.esm"])
        plugin = Plugin.from_bytes(record("TES4", payload + sub("MAST", b"NoTerminator.esm"), form=0))
        with self.assertRaises(ParseError):
            plugin.masters()

    def test_seeded_mixed_roundtrips(self):
        rng = random.Random(20261202)
        for case in range(60):
            nodes = []
            changes = {}
            for ri in range(1, 7):
                text = ("Text " + str(rng.randrange(100_000))).encode("ascii") + b"\0"
                opaque = bytes(rng.randrange(256) for _ in range(rng.randrange(40)))
                payload = sub("FULL", text, extended=(case + ri) % 4 == 0, ignored_size=7)
                payload += sub("ZZZZ", opaque)
                node = record("MISC", payload, form=0x01000000 + ri, compress=bool(rng.randrange(2)))
                nodes.append(group(node, struct.pack("<I", ri), 6) if ri % 2 else node)
                if rng.randrange(2):
                    changes[(ri, 0)] = ("Перевод " + str(rng.randrange(100_000))).encode("cp1251") + b"\0"
            raw = header() + group(b"".join(nodes))
            original = Plugin.from_bytes(raw)
            output = original.to_bytes(changes)
            original.verify_changed(output, changes)
            parsed = Plugin.from_bytes(output)
            self.assertEqual(parsed.to_bytes(), output)
            for ri in range(1, 7):
                self.assertEqual(original.records[ri].subrecords[1].raw, parsed.records[ri].subrecords[1].raw)


if __name__ == "__main__":
    unittest.main()
