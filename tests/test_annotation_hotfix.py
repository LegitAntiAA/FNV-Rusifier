"""Regression tests for the literal annotation and decimal-name hotfix."""
import tempfile
import unittest
from pathlib import Path
from fnv_text import encode_translation, TextError, _DIALOGUE_NOTES
from export_strings import export, save_json, text_bytes, escape_line
from import_strings import import_strings
import json


def enc(s, t):
    return encode_translation(s, t, s.encode('utf-8') + b'\0')


class AnnotationTests(unittest.TestCase):
    def test_known_angle_notes(self):
        for t in ('<Атака> Привет.', '[Атака] Привет.', 'Привет.', '<Attack> Привет.'):
            self.assertEqual(enc('<Attack> Hello.', t), t.encode('cp1251') + b'\0')

    def test_all_known_notes(self):
        for note in _DIALOGUE_NOTES:
            for t in ('Привет.', note + ' Привет.', note[0] + 'Текст ремарки' + note[-1] + ' Привет.'):
                with self.subTest(note=note, t=t):
                    self.assertEqual(enc(note + ' Hello.', t), t.encode('cp1251') + b'\0')

    def test_preserve_all_real_tokens(self):
        s = '<Attack> %s &PCName;\r\n<font=1>{name}</font>'
        t = '[Атака] %s &PCName;\r\n<font=1>{name}</font>'
        self.assertEqual(enc(s, t), t.encode('cp1251') + b'\0')
        for wrong in ('[Атака] &PCName;\r\n<font=1>{name}</font>',
                      '[Атака] %s Имя\r\n<font=1>{name}</font>',
                      '[Атака] %s &PCName;\n<font=1>{name}</font>',
                      '[Атака] %s &PCName;\r\n<font=2>{name}</font>',
                      '[Атака] %s &PCName;\r\n<font=1>{имя}</font>',
                      '[Атака] %s &PCName;\r\n<font=1>{name}</font>%g'):
            with self.subTest(t=wrong), self.assertRaises(TextError):
                enc(s, wrong)

    def test_brace_prose(self):
        s = 'Hello.\r\n\r\n{Repair skill of 80 or higher required}'
        t = 'Привет.\r\n\r\n{Требуется навык Ремонт 80 или выше}'
        self.assertEqual(enc(s, t), t.encode('cp1251') + b'\0')
        for wrong in ('Привет.\r\n\r\n{Требуется %s}',
                      'Привет.\r\n\r\n{Требуется &PCName;}',
                      'Привет.\n\n{Требуется навык}',
                      'Привет.\r\n\r\n{{name}}'):
            with self.subTest(t=wrong), self.assertRaises(TextError):
                enc(s, wrong)

    def test_unknown_tokens_unchanged(self):
        for s in ('<custom> Hello', '{player_name} Hello', '{unknown natural phrase} Hello',
                  '<Attack> <custom> Hello', '<Attack> {player_name} Hello'):
            with self.subTest(s=s), self.assertRaises(TextError):
                enc(s, 'Привет')

    def test_does_not_allow_unencodable_characters(self):
        with self.assertRaises(TextError):
            enc('<Attack> Hello', 'Атака 😀')

    def test_json_roundtrip_and_decimal_names(self):
        sources = ['<Attack> Hello.', 'Lever-Action 5.56mm Rifle',
                   'Hello.\r\n\r\n{Repair skill of 80 or higher required}']
        translations = ['[Атака] Привет.', '5.56-мм рычажная винтовка',
                        'Привет.\r\n\r\n{Требуется навык Ремонт 80 или выше}']
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = [{'id': str(i), 'source': s, 'translation': '', 'record_type': 'INFO',
                     'field': 'NAM1', 'editor_id': 'Other', 'plugin': 'Test.esp'}
                    for i, s in enumerate(sources)]
            save_json(root/'untranslated.json', {'export_id': 'a'*32, 'strings': rows})
            export(root)
            before = (root/'untranslated.json').read_bytes()
            tfile = root/'translated_string.txt'
            tfile.write_bytes(text_bytes([escape_line(t) for t in translations]))
            t_before = tfile.read_bytes()
            r = import_strings(root, True)
            self.assertEqual(r['annotations_for_review'], 2)
            out = json.loads((root/'translated.json').read_text(encoding='utf-8'))
            self.assertEqual([x['translation'] for x in out['strings']], translations)
            self.assertEqual((root/'untranslated.json').read_bytes(), before)
            self.assertEqual(tfile.read_bytes(), t_before)
            self.assertEqual(len(json.loads((root/'strings_annotation_review.json').read_text(encoding='utf-8'))), 2)
            for bad in ('1. Винтовка', '1) Винтовка', '1: Винтовка', '- Винтовка'):
                tfile.write_bytes(text_bytes([escape_line(translations[0]), bad, escape_line(translations[2])]))
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    import_strings(root, True)

if __name__ == '__main__':
    unittest.main()
