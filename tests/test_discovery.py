"""Discovery tests use real minimal TES4/MAST headers, not parser mocks."""

from __future__ import annotations

import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fnv_discovery import (DiscoveryError, canonical_form, discover, list_lines,
                           read_header, record_index)


def sub(tag: str, data: bytes) -> bytes:
    return tag.encode('ascii') + struct.pack('<H', len(data)) + data


def rec(tag: str, data: bytes, flags: int = 0, form_id: int = 0) -> bytes:
    return struct.pack('<4sIIIIHH', tag.encode('ascii'), len(data), flags, form_id, 0, 15, 0) + data


def header(masters=(), master=False) -> bytes:
    data = sub('HEDR', struct.pack('<fII', 1.34, 0, 0x800))
    for name in masters:
        data += sub('MAST', name.encode('cp1251') + b'\0') + sub('DATA', b'\0' * 8)
    return rec('TES4', data, int(master))


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.game = Path(self.tmp.name)
        self.data = self.game / 'Data'
        self.data.mkdir()
        self.plugins = self.game / 'plugins.txt'
        self.ini = self.game / 'Fallout.ini'
        self.ini.write_text('[General]\nsTestFile1=\n', encoding='utf-8')

    def write_plugin(self, name, masters=(), master=False, timestamp=1_000_000_000):
        path = self.data / name
        path.write_bytes(header(masters, master))
        os.utime(path, ns=(timestamp, timestamp))
        return path

    def active(self, names):
        self.plugins.write_text('\n'.join(names) + '\n', encoding='utf-8')

    def discover(self, **kwargs):
        return discover(self.game, self.plugins, ini_file=self.ini, **kwargs)

    def names(self, **kwargs):
        return [p['name'] for p in self.discover(**kwargs)['plugins']]

    def test_timestamps_not_plugins_file_order_and_inactive_not_exported(self):
        self.write_plugin('Late.esp', timestamp=5_000_000_000)
        self.write_plugin('Early.esp', timestamp=2_000_000_000)
        self.write_plugin('Unused.esp', timestamp=1_000_000_000)
        self.active(['Late.esp', 'Early.esp'])
        self.assertEqual(self.names(), ['Early.esp', 'Late.esp'])

    def test_equal_timestamps_sort_descending_uppercased_filename(self):
        for name in ['Apple.esp', 'banana.esp', 'Cherry.esp']:
            self.write_plugin(name)
        self.active(['Apple.esp', 'banana.esp', 'Cherry.esp'])
        self.assertEqual(self.names(), ['Cherry.esp', 'banana.esp', 'Apple.esp'])

    def test_master_flag_not_extension_controls_order(self):
        self.write_plugin('ActualMaster.esp', master=True, timestamp=9_000_000_000)
        self.write_plugin('NotMaster.esm', master=False, timestamp=1_000_000_000)
        self.active(['NotMaster.esm', 'ActualMaster.esp'])
        self.assertEqual(self.names(), ['ActualMaster.esp', 'NotMaster.esm'])

    def test_master_dependencies_become_active(self):
        self.write_plugin('Base.esm', master=True)
        self.write_plugin('Dependent.esp', masters=['Base.esm'], timestamp=2_000_000_000)
        self.active(['Dependent.esp'])
        self.assertEqual(self.names(), ['Base.esm', 'Dependent.esp'])
        self.assertTrue(any('master' in w for w in self.discover()['warnings']))

    def test_missing_and_cyclic_masters_fail(self):
        self.write_plugin('A.esm', masters=['B.esm'], master=True)
        self.active(['A.esm'])
        with self.assertRaises(DiscoveryError):
            self.discover()
        self.write_plugin('B.esm', masters=['A.esm'], master=True)
        with self.assertRaises(DiscoveryError):
            self.discover()

    def test_nam_activates_existing_matching_esp_and_esm_case_insensitively(self):
        self.write_plugin('Pack.esm', master=True)
        self.write_plugin('Pack.esp', timestamp=2_000_000_000)
        self.write_plugin('Unused.esp')
        (self.data / 'PACK.NAM').write_bytes(b'')
        self.active([])
        self.assertEqual(self.names(), ['Pack.esm', 'Pack.esp'])

    def test_native_test_files_use_only_general_and_one_through_ten(self):
        for name in ['TestOne.esp', 'TestTen.esp', 'WrongSection.esp', 'Eleven.esp']:
            self.write_plugin(name)
        self.ini.write_text('[gEnErAl]\nsTestFile1="TestOne.esp"\n'
                            'sTestFile10=TestTen.esp\nsTestFile11=Eleven.esp\n'
                            '[Other]\nsTestFile2=WrongSection.esp\n', encoding='utf-8')
        self.active([])
        self.assertEqual(set(self.names()), {'TestOne.esp', 'TestTen.esp'})

    def test_empty_list_does_not_activate_all_data(self):
        self.write_plugin('Disabled.esp')
        self.active([])
        with self.assertRaises(DiscoveryError):
            self.discover()

    def test_explicit_missing_ini_fails(self):
        self.write_plugin('A.esp')
        self.active(['A.esp'])
        self.ini.unlink()
        with self.assertRaises(DiscoveryError):
            self.discover()

    def test_missing_default_ini_uses_only_standard_core_fallback(self):
        self.write_plugin('FalloutNV.esm', master=True)
        self.write_plugin('A.esp')
        self.write_plugin('Disabled.esm', master=True)
        self.active(['A.esp'])
        with patch('fnv_discovery._documents_path', return_value=self.game / 'MissingDocuments'):
            result = discover(self.game, self.plugins)
        self.assertEqual([p['name'] for p in result['plugins']], ['FalloutNV.esm', 'A.esp'])
        self.assertTrue(result['warnings'])

    def test_ini_override_path_is_preserved_in_result(self):
        self.write_plugin('A.esp')
        self.active(['A.esp'])
        self.assertEqual(self.discover()['ini_file'], self.ini.resolve())

    def test_repeated_conflicting_test_file_is_not_guessed(self):
        self.write_plugin('A.esp')
        self.active(['A.esp'])
        self.ini.write_text('[General]\nsTestFile1=A.esp\nsTestFile1=B.esp\n', encoding='utf-8')
        with self.assertRaises(DiscoveryError):
            self.discover()

    def test_master_hoist_is_transitive(self):
        self.write_plugin('A.esm', masters=['B.esm'], master=True, timestamp=1_000_000_000)
        self.write_plugin('B.esm', masters=['C.esm'], master=True, timestamp=2_000_000_000)
        self.write_plugin('C.esm', master=True, timestamp=3_000_000_000)
        self.active(['A.esm'])
        self.assertEqual(self.names(), ['C.esm', 'B.esm', 'A.esm'])

    def test_inactive_master_can_hoist_active_dependency_but_stays_inactive(self):
        self.write_plugin('Inactive.esm', masters=['B.esm'], master=True, timestamp=1_000_000_000)
        self.write_plugin('A.esm', master=True, timestamp=2_000_000_000)
        self.write_plugin('B.esm', master=True, timestamp=3_000_000_000)
        self.active(['A.esm', 'B.esm'])
        self.assertEqual(self.names(), ['B.esm', 'A.esm'])

    def test_ordinary_esp_dependency_does_not_silently_change_timestamp_order(self):
        self.write_plugin('Dependent.esp', masters=['Base.esp'], timestamp=1_000_000_000)
        self.write_plugin('Base.esp', timestamp=2_000_000_000)
        self.active(['Dependent.esp', 'Base.esp'])
        with self.assertRaises(DiscoveryError):
            self.discover()

    def test_file_mode_honors_explicit_valid_order_and_rejects_reversed_masters(self):
        self.write_plugin('Dependent.esp', masters=['Base.esp'], timestamp=1_000_000_000)
        self.write_plugin('Base.esp', timestamp=2_000_000_000)
        self.active(['Dependent.esp', 'Base.esp'])
        order = self.game / 'loadorder.txt'
        order.write_text('Base.esp\nDependent.esp\n', encoding='utf-8')
        self.assertEqual(self.names(order_mode='file', loadorder_file=order), ['Base.esp', 'Dependent.esp'])
        order.write_text('Dependent.esp\nBase.esp\n', encoding='utf-8')
        with self.assertRaises(DiscoveryError):
            self.discover(order_mode='file', loadorder_file=order)

    def test_file_mode_missing_active_plugin_fails(self):
        self.write_plugin('A.esp')
        self.active(['A.esp'])
        order = self.game / 'loadorder.txt'
        order.write_text('Different.esp\n', encoding='utf-8')
        with self.assertRaises(DiscoveryError):
            self.discover(order_mode='file', loadorder_file=order)

    def test_cp1251_master_filename_and_list_are_preserved(self):
        self.write_plugin('Мастер.esm', master=True)
        child = self.write_plugin('Плагин.esp', masters=['Мастер.esm'])
        self.plugins.write_bytes('Плагин.esp\r\n'.encode('cp1251'))
        self.assertEqual(read_header(child)['masters'], ['Мастер.esm'])
        self.assertEqual(self.names(), ['Мастер.esm', 'Плагин.esp'])

    def test_plugin_list_formats_and_path_traversal(self):
        self.plugins.write_text('\ufeff# header\n*Active.esp\nInactive.esp\n', encoding='utf-8')
        self.assertEqual(list_lines(self.plugins), ['Active.esp'])
        self.plugins.write_text('../Escape.esp\n', encoding='utf-8')
        with self.assertRaises(DiscoveryError):
            list_lines(self.plugins)

    def test_duplicate_master_header_fails(self):
        path = self.write_plugin('A.esp', masters=['Base.esm', 'BASE.ESM'])
        with self.assertRaises(DiscoveryError):
            read_header(path)

    def test_canonical_forms_use_per_plugin_master_indices(self):
        left = canonical_form('A.esp', ['FalloutNV.esm', 'Shared.esm'], 0x01001234)
        right = canonical_form('B.esp', ['FalloutNV.esm', 'Other.esm', 'Shared.esm'], 0x02001234)
        self.assertEqual(left, right)
        self.assertEqual(canonical_form('A.esp', ['Base.esm'], 0x01001234), 'a.esp:001234')
        self.assertEqual(canonical_form('A.esp', ['Base.esm'], 0x02000801), 'a.esp:000801')
        for bad in [-1, 0x100000000, True, 1.5]:
            with self.subTest(bad=bad), self.assertRaises(DiscoveryError):
                canonical_form('A.esp', ['Base.esm'], bad)

    def test_record_index_reads_nested_and_compressed_envelopes(self):
        payload = sub('FULL', b'Visible\0')
        packed = struct.pack('<I', len(payload)) + zlib.compress(payload)
        body = rec('MISC', packed, 0x40000, 0x01000042)
        nested = struct.pack('<4sI4si8s', b'GRUP', len(body) + 24, b'MISC', 0, b'\0' * 8) + body
        path = self.data / 'A.esp'
        path.write_bytes(header() + nested)
        self.assertEqual(record_index(path), [('TES4', 0, 0), ('MISC', 0x01000042, 0x40000)])
        path.write_bytes(path.read_bytes()[:-1])
        with self.assertRaises(DiscoveryError):
            record_index(path)

    def test_no_files_or_timestamps_are_modified(self):
        path = self.write_plugin('A.esp')
        self.active(['A.esp'])
        before = (path.read_bytes(), path.stat().st_mtime_ns, self.plugins.read_bytes())
        self.discover()
        after = (path.read_bytes(), path.stat().st_mtime_ns, self.plugins.read_bytes())
        self.assertEqual(before, after)


if __name__ == '__main__':
    unittest.main()
