"""Run with: py -3 -m unittest -v test_string_tools (in Rusifier directory)."""
import json
import tempfile
import unittest
from pathlib import Path

from export_strings import (
    MAP_NAME, build_groups, escape_line, export, physical_lines, save_json,
    technical_reason, text_bytes, unescape_line,
)
from import_strings import import_strings


def row(i, text, typ='WEAP', field='FULL', edid='Other', **kw):
    return {'id': str(i), 'source': text, 'translation': '', 'record_type': typ,
            'field': field, 'editor_id': edid, 'plugin': 'Test.esp', 'form_id': f'{i:08X}', **kw}


class StringTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.rows = [row(1, 'Leather Armor'), row(2, 'Leather Armor'),
                     row(3, 'GOLFNCRTrooperLineA', 'DIAL', edid='GOLFNCRTrooperLineA'),
                     row(4, 'Look!\r\nHello %s\t"friend"\\n', 'INFO', 'NAM1'),
                     row(5, 'Stimpak'), row(6, 'NCR'), row(7, 'McCarran'), row(8, '10mm'),
                     row(9, 'FOLFNCRTop02', 'DIAL'), row(10, 'GOLFNCRTrooperLineB', 'DIAL'),
                     row(11, 'GOLFInhabitantLineC', 'DIAL'), row(12, 'Russian Слово')]
        self.doc = {'format': 'fnv-rusifier-v1', 'export_id': 'a' * 32, 'strings': self.rows, 'other': {'keep': 1}}
        self.write_source()

    def write_source(self):
        save_json(self.root / 'untranslated.json', self.doc)

    def run_export(self, **kw):
        return export(self.root, **kw)

    def write_part(self, n, lines):
        path = self.root / 'translated_batches' / f'part_{n:04d}.txt'
        path.write_bytes(text_bytes(lines))
        return path

    def write_full(self, lines):
        (self.root / 'translated_string.txt').write_bytes(text_bytes(lines))

    def out(self):
        return json.loads((self.root / 'translated.json').read_text(encoding='utf-8'))

    def test_examples(self):
        for s in ('GOLFNCRTrooperLineA', 'GOLFNCRTrooperLineB', 'GOLFNCRTrooperLineC',
                  'GOLFInhabitantLineA', 'GOLFInhabitantLineB', 'GOLFInhabitantLineC',
                  'GOLFNCRTop01', 'FOLFNCRTop02'):
            with self.subTest(s=s):
                self.assertIsNotNone(technical_reason(row(1, s, 'DIAL', edid='Different')))
                self.assertIsNotNone(technical_reason(row(1, s)))

    def test_names(self):
        for s in ('Stimpak', 'McCarran', 'McDonald', 'NCR', 'ED-E', '10mm', 'R91', 'NukaCola', 'Power Armor', 'Hello', '[Looks sheepish]', 'USA', '5.56mm'):
            with self.subTest(s=s):
                self.assertIsNone(technical_reason(row(1, s, edid=s)))

    def test_plain_format_and_sizes(self):
        r = self.run_export()
        lines = physical_lines(self.root / 'untranslated_string.txt')
        self.assertEqual(lines, ['Leather Armor', escape_line(self.rows[3]['source']), 'Stimpak', 'NCR', 'McCarran', '10mm'])
        self.assertEqual(r['unique_exported'], 6)
        self.assertEqual(r['filtered_records'], 5)
        self.assertGreater(r['previous_format_same_strings_bytes'], r['text_bytes'])
        self.assertTrue((self.root / MAP_NAME).is_file())

    def test_reversible(self):
        for s in ('\r\n\\n\t"quoted"', '\\', 'literal \\x12', ' a ', '\n\n', 'hello'):
            self.assertEqual(unescape_line(escape_line(s)), s)

    def test_roundtrip(self):
        self.run_export()
        before = (self.root / 'untranslated.json').read_bytes()
        self.write_full(['Кожаная броня', escape_line('Смотри!\r\nПривет %s\t"друг"\\n'), 'Стимулятор', 'НКР', 'Маккарран', '10mm'])
        report = import_strings(self.root)
        out = self.out()
        self.assertEqual(out['strings'][0]['translation'], 'Кожаная броня')
        self.assertEqual(out['strings'][1]['translation'], 'Кожаная броня')
        self.assertEqual(out['strings'][2]['translation'], '')
        self.assertEqual(out['strings'][3]['translation'], 'Смотри!\r\nПривет %s\t"друг"\\n')
        self.assertEqual(out['strings'][7]['translation'], '')
        self.assertEqual(report['unique_unchanged'], 1)
        self.assertEqual((self.root / 'untranslated.json').read_bytes(), before)
        for a,b in zip(self.rows, out['strings']):
            self.assertEqual({k:v for k,v in a.items() if k != 'translation'}, {k:v for k,v in b.items() if k != 'translation'})
        self.assertEqual(out['other'], self.doc['other'])
        # Actual base import contract: validate generated file against original state.
        from fnv_rusifier import FORMAT, load_translations
        out['format'] = FORMAT
        state = {'format': FORMAT, 'export_id': self.doc['export_id'], 'strings': self.rows}
        save_json(self.root / '.fnv_state' / (self.doc['export_id'] + '.json'), state)
        _, changes = load_translations(self.root / 'translated.json', self.root)
        self.assertEqual(changes['1'], 'Кожаная броня')
        self.assertNotIn('3', changes)

    def test_partial_and_complete(self):
        self.run_export(max_lines=2)
        self.write_part(2, ['Стимулятор', 'НКР'])
        r = import_strings(self.root)
        self.assertEqual(r['unique_missing'], 4)
        self.assertEqual(self.out()['strings'][4]['translation'], 'Стимулятор')
        before = (self.root / 'translated.json').read_bytes()
        with self.assertRaises(ValueError):
            import_strings(self.root, require_complete=True)
        self.assertEqual((self.root / 'translated.json').read_bytes(), before)
        self.write_part(1, ['Кожаная броня', escape_line(self.rows[3]['source'])])
        self.write_part(3, ['Маккарран', '10mm'])
        self.assertEqual(import_strings(self.root, require_complete=True)['unique_missing'], 0)
        self.assertEqual((self.root / '.fnv_strings/translated.previous.json').read_bytes(), before)

    def test_missing_line(self):
        self.run_export(max_lines=2)
        self.write_part(1, ['Кожаная броня'])
        with self.assertRaisesRegex(ValueError, 'Ошибок'):
            import_strings(self.root)
        self.assertFalse((self.root / 'translated.json').exists())
        self.assertIn('ожидалось 2 строк, получено 1', (self.root / 'strings_import_errors.txt').read_text())

    def test_blank_line(self):
        self.run_export(max_lines=2)
        self.write_part(1, ['Кожаная броня', ''])
        with self.assertRaises(ValueError):
            import_strings(self.root)

    def test_placeholder(self):
        self.run_export(max_lines=2)
        self.write_part(1, ['Кожаная броня', 'Смотри!'])
        with self.assertRaises(ValueError):
            import_strings(self.root)

    def test_encoding(self):
        self.run_export(max_lines=1)
        self.write_part(1, ['Кожаная броня 😀'])
        with self.assertRaises(ValueError):
            import_strings(self.root)

    def test_old_id(self):
        self.run_export(max_lines=1)
        self.write_part(1, ['0'*20 + '\t"Кожаная броня"'])
        with self.assertRaises(ValueError):
            import_strings(self.root)

    def test_bom_crlf(self):
        self.run_export(max_lines=2)
        p = self.write_part(1, ['Кожаная броня', escape_line(self.rows[3]['source'])])
        p.write_bytes(b'\xef\xbb\xbf' + p.read_bytes().replace(b'\n', b'\r\n'))
        self.assertEqual(import_strings(self.root)['records_changed'], 2)

    def test_map_stale(self):
        self.run_export(max_lines=1)
        self.write_part(1, ['Кожаная броня'])
        self.rows[0]['source'] = 'Something else'
        self.write_source()
        with self.assertRaises(ValueError):
            import_strings(self.root)
        with self.assertRaisesRegex(ValueError, 'старые'):
            self.run_export(max_lines=1)

    def test_changed_source_part(self):
        self.run_export(max_lines=1)
        self.write_part(1, ['Кожаная броня'])
        (self.root / 'string_batches/part_0001.txt').write_text('A different source\n')
        with self.assertRaises(ValueError):
            import_strings(self.root)

    def test_bad_map(self):
        self.run_export(max_lines=1)
        self.write_part(1, ['Кожаная броня'])
        m = json.loads((self.root / MAP_NAME).read_text())
        m['groups'][0]['ids'] = ['3']
        save_json(self.root / MAP_NAME, m)
        with self.assertRaises(ValueError):
            import_strings(self.root)

    def test_keep_skip(self):
        (self.root / 'keep_strings.txt').write_text('GOLFNCRTrooperLineA\n')
        (self.root / 'skip_strings.txt').write_text('Stimpak\n')
        self.run_export()
        lines = physical_lines(self.root / 'untranslated_string.txt')
        self.assertIn('GOLFNCRTrooperLineA', lines)
        self.assertNotIn('Stimpak', lines)

    def test_same_text_filtered_before_dedupe(self):
        d = {'strings': [row(1, 'ABCD123', 'DIAL', edid='ABCD123'), row(2, 'ABCD123', 'WEAP')]}
        g, skipped = build_groups(d, set(), set())
        self.assertEqual(g, [{'source': 'ABCD123', 'ids': ['2']}])
        self.assertEqual(skipped[0]['id'], '1')

    def test_source_unchanged_retry(self):
        self.run_export(max_lines=1)
        p = self.write_part(1, ['Кожаная броня'])
        self.run_export(max_lines=1)
        self.assertTrue(p.exists())

    def test_long_line(self):
        self.rows.append(row(13, 'a long line ' * 200))
        self.write_source()
        r = self.run_export(chars=100, max_lines=10)
        self.assertEqual(r['oversize_strings'], 1)
        m = json.loads((self.root / MAP_NAME).read_text())
        self.assertEqual(m['batches'][-1]['end'] - m['batches'][-1]['start'], 1)

    def test_unknown_part(self):
        self.run_export()
        self.write_part(999, ['Кожаная броня'])
        with self.assertRaises(ValueError):
            import_strings(self.root)

    def test_both_modes(self):
        self.run_export()
        self.write_full(['Кожаная броня'])
        self.write_part(1, ['Кожаная броня'])
        with self.assertRaises(ValueError):
            import_strings(self.root)

    def test_numbering(self):
        self.run_export(max_lines=1)
        self.write_part(1, ['1. Кожаная броня'])
        with self.assertRaises(ValueError):
            import_strings(self.root)


if __name__ == '__main__':
    unittest.main()
