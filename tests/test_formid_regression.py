"""Regression tests for FNV full-plugin self IDs beyond the MAST count.

The exact reported GRA ID is reproduced in synthetic plugin bytes. No installed
game, proprietary DLC content or canonical_form monkeypatch is involved.
Only ordinary object IDs >= 0x800 are covered; low reserved IDs are outside this
hotfix's scope. Imported files must retain their original raw FormID bytes.
"""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from collections import defaultdict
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
from fnv_binary import Plugin
from fnv_discovery import DiscoveryError, canonical_form
from test_workflow import field, group, plugin, record, text_field


def item_payload(editor: str, title: str) -> bytes:
    return (text_field('EDID', editor) + text_field('FULL', title)
            + field('DATA', struct.pack('<If', 41, 2.5))
            + text_field('MODL', 'meshes\\formid_fixture\\item.nif')
            + field('ZZZZ', b'\x00\xFE\x01opaque bytes'))


def fixture(records: list[tuple[str, int, bytes]], masters: tuple[str, ...],
            master: bool = False) -> bytes:
    grouped = defaultdict(list)
    for tag, form_id, payload in records:
        grouped[tag].append(record(tag, form_id, payload, compressed=tag == 'MISC'))
    body = b''.join(group(b''.join(items), tag.encode('ascii'))
                    for tag, items in grouped.items())
    return plugin(body, masters, len(records) + len(grouped), master=master)


class FormIDRegressionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='fnv-formid-regression-')
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.work = self.base / 'tool'
        self.game = self.base / 'game'
        self.data = self.game / 'Data'
        self.work.mkdir()
        self.data.mkdir(parents=True)
        self.plugins_file = self.base / 'plugins.txt'
        self.plugins_file.write_text('', encoding='utf-8')
        self.ini_file = self.base / 'Fallout.ini'
        self.ini_file.write_text('[General]\nsTestFile1=FalloutNV.esm\n', encoding='utf-8')
        self.exclude_file = self.work / 'excluded_plugins.txt'
        self.exclude_file.write_text('# user exclusions\n', encoding='utf-8')
        self.config_file = self.work / 'config.json'
        self.config_file.write_text(json.dumps({
            'game_path': str(self.game), 'plugins_file': str(self.plugins_file),
            'ini_file': str(self.ini_file), 'load_order_mode': 'timestamps',
            'auto_exclude_detected_translations': False,
            'exclude_official_plugins': True, 'winning_records_only': True,
        }), encoding='utf-8')
        self.originals = {}
        self.file_number = 0
        self.add_plugin('FalloutNV.esm', [], (), master=True)
        self.closed = mock.patch.object(tool, 'ensure_closed', return_value=None)
        self.closed.start()
        self.addCleanup(self.closed.stop)

    def add_plugin(self, name, records, masters=('FalloutNV.esm',), master=False):
        raw = fixture(records, masters, master)
        path = self.data / name
        path.write_bytes(raw)
        self.file_number += 1
        ns = 1_700_000_000_000_000_000 + self.file_number * 10_000_000_000
        os.utime(path, ns=(ns, ns))
        self.originals[name] = (raw, path.stat().st_mtime_ns)
        return path

    def activate(self, *names):
        self.plugins_file.write_text(''.join(name + '\n' for name in names), encoding='utf-8')

    def command(self, *args):
        argv = list(args)
        if argv[0] in {'export', 'import'}:
            argv += ['--config', str(self.config_file)]
        stream = io.StringIO()
        with mock.patch.object(tool, 'ROOT', self.work), redirect_stdout(stream), redirect_stderr(stream):
            code = tool.cli(argv)
        return code, stream.getvalue()

    def export(self):
        code, output = self.command('export')
        self.assertEqual(code, 0, output)
        return json.loads((self.work / 'untranslated.json').read_text(encoding='utf-8'))

    def assert_originals(self):
        for name, (raw, mtime_ns) in self.originals.items():
            self.assertEqual((self.data / name).read_bytes(), raw, name)
            self.assertEqual((self.data / name).stat().st_mtime_ns, mtime_ns, name)

    def test_exact_gra_id_and_following_excluded_dlc_do_not_stop_export(self):
        self.add_plugin('GunRunnersArsenal.esm', [
            ('MISC', 0x02000801, item_payload('graFixture', 'Excluded DLC item')),
        ], master=True)
        self.add_plugin('ClassicPack.esm', [
            ('MISC', 0x03000802, item_payload('nextDlcFixture', 'Another excluded DLC item')),
        ], master=True)
        self.add_plugin('TailMod.esp', [
            ('MISC', 0x01000900, item_payload('tailFixture', 'Visible mod item')),
        ])
        self.activate('GunRunnersArsenal.esm', 'ClassicPack.esm', 'TailMod.esp')
        document = self.export()
        self.assertEqual([row['plugin'] for row in document['strings']], ['TailMod.esp'])
        self.assertEqual(document['strings'][0]['source'], 'Visible mod item')
        report = json.loads((self.work / 'export_report.json').read_text(encoding='utf-8'))
        excluded = {item['plugin'] for item in report['plugins'] if item['excluded']}
        self.assertTrue({'GunRunnersArsenal.esm', 'ClassicPack.esm'}.issubset(excluded))
        self.assert_originals()

    def test_nonexcluded_self_id_is_imported_without_renumbering_then_restored(self):
        payload = item_payload('oddSelfItem', 'Experimental item')
        payload += field('SCRI', struct.pack('<I', 0x02000802))
        script = (text_field('EDID', 'oddSelfScript')
                  + field('SCHR', b'\0' * 20)
                  + field('SCDA', b'\x1C\0\x04\0\x11\x22\x33\x44')
                  + text_field('SCTX', 'scn oddSelfScript\nBegin GameMode\nEnd'))
        path = self.add_plugin('OddMaster.esm', [
            ('MISC', 0x02000801, payload), ('SCPT', 0x02000802, script),
        ], master=True)
        self.activate('OddMaster.esm')
        document = self.export()
        self.assertEqual(len(document['strings']), 1)
        row = document['strings'][0]
        self.assertEqual(row['form_id'], '02000801')
        self.assertEqual(row['canonical_form'], 'oddmaster.esm:000801')
        translated_text = 'Проверочный предмет'
        (self.work / 'translated.json').write_text(json.dumps({
            'export_id': document['export_id'],
            'strings': [{'id': row['id'], 'source': row['source'], 'translation': translated_text}],
        }, ensure_ascii=False), encoding='utf-8')
        code, output = self.command('import', '--apply')
        self.assertEqual(code, 0, output)
        before = Plugin.from_bytes(self.originals['OddMaster.esm'][0])
        after = Plugin.from_bytes(path.read_bytes())
        self.assertEqual(len(before.records), len(after.records))
        self.assertEqual(before.masters(), after.masters())
        for ri, (old, new) in enumerate(zip(before.records, after.records)):
            self.assertEqual(old.form_id, new.form_id)
            self.assertEqual(old.header[:4], new.header[:4])
            self.assertEqual(old.header[8:], new.header[8:])
            self.assertEqual(old.group_path, new.group_path)
            self.assertEqual(len(old.subrecords), len(new.subrecords))
            for si, (old_sub, new_sub) in enumerate(zip(old.subrecords, new.subrecords)):
                self.assertEqual(old_sub.signature, new_sub.signature)
                if (ri, si) == (row['record_index'], row['field_index']):
                    self.assertEqual(new_sub.data, translated_text.encode('cp1251') + b'\0')
                else:
                    self.assertEqual(old_sub.raw, new_sub.raw)
            if ri != row['record_index']:
                self.assertEqual(old.raw, new.raw)
        self.assertEqual(after.records[row['record_index']].form_id, 0x02000801)
        self.assertEqual(path.stat().st_mtime_ns, self.originals['OddMaster.esm'][1])
        report = json.loads((self.work / 'import_report.json').read_text(encoding='utf-8'))
        backup = Path(report['backup'])
        self.assertEqual((backup / 'Data' / 'OddMaster.esm').read_bytes(), self.originals['OddMaster.esm'][0])
        code, output = self.command('restore', '--backup', str(backup))
        self.assertEqual(code, 0, output)
        self.assert_originals()

    def test_russian_override_matches_normalized_master_identity(self):
        self.add_plugin('OddMaster.esm', [
            ('MISC', 0x02000801, item_payload('oddSourceOne', 'English base item')),
            ('MISC', 0x02000802, item_payload('oddSourceTwo', 'Still English')),
        ], master=True)
        self.add_plugin('PatchRU.esp', [
            ('MISC', 0x01000801, item_payload('oddSourceOne', 'Русское название')),
        ], masters=('FalloutNV.esm', 'OddMaster.esm'))
        self.activate('OddMaster.esm', 'PatchRU.esp')
        for excluded in (False, True):
            with self.subTest(override_excluded=excluded):
                self.exclude_file.write_text('PatchRU.esp\n' if excluded else '', encoding='utf-8')
                document = self.export()
                self.assertEqual([row['source'] for row in document['strings']], ['Still English'])
                self.assertEqual(document['strings'][0]['canonical_form'], 'oddmaster.esm:000802')
                self.assert_originals()

    def test_ordinary_master_indices_and_self_range_remain_distinct(self):
        masters = ['FalloutNV.esm', 'Shared.esm']
        self.assertEqual(canonical_form('Owner.esp', masters, 0x00000890), 'falloutnv.esm:000890')
        self.assertEqual(canonical_form('Owner.esp', masters, 0x01000890), 'shared.esm:000890')
        for index in (2, 3, 7):
            with self.subTest(index=index):
                self.assertEqual(canonical_form('Owner.esp', masters, (index << 24) | 0x890),
                                 'owner.esp:000890')
        self.assertNotEqual(canonical_form('Owner.esp', masters, 0x00000890),
                            canonical_form('Owner.esp', masters, 0x02000890))

    def test_normalized_alias_collision_in_editable_plugin_still_fails_closed(self):
        self.add_plugin('Aliases.esm', [
            ('MISC', 0x01000801, item_payload('aliasOne', 'First object')),
            ('MISC', 0x02000801, item_payload('aliasTwo', 'Second object')),
        ], master=True)
        self.activate('Aliases.esm')
        code, output = self.command('export')
        self.assertNotEqual(code, 0, output)
        self.assertFalse((self.work / 'untranslated.json').exists())
        self.assertFalse((self.work / '.fnv_state').exists())
        self.assert_originals()

    def test_invalid_uint32_inputs_remain_rejected(self):
        for value in (-1, 0x100000000, True, False, 1.5, '02000801', None):
            with self.subTest(value=value), self.assertRaises(DiscoveryError):
                canonical_form('Owner.esp', ['FalloutNV.esm'], value)


if __name__ == '__main__':
    unittest.main()
