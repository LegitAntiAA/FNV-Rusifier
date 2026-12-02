"""Encoding and format-string regression tests."""

from __future__ import annotations

import unittest

from fnv_text import (
    LANGUAGE_DETECTION_LIMITATION, TextError, classify_source,
    decode_cstring, encode_translation, protected_tokens,
)


def original(text: str, encoding: str = "cp1251") -> bytes:
    return text.encode(encoding) + b"\0"


class CStringTests(unittest.TestCase):
    def test_strict_windows1251_roundtrip(self):
        text = "Имя: Ёж\r\nСтрока\t42"
        self.assertEqual(decode_cstring(original(text), "cp1251"), text)

    def test_empty_string_is_valid(self):
        self.assertEqual(decode_cstring(b"\0", "cp1251"), "")

    def test_requires_exactly_one_terminal_nul(self):
        for value in (b"", b"Name", b"Name\0\0", b"One\0Two\0"):
            with self.subTest(value=value), self.assertRaises(TextError):
                decode_cstring(value, "cp1251")

    def test_invalid_codec_and_bytes_raise_text_error(self):
        for value, encoding in ((b"\x98\0", "cp1251"), (b"\xff\0", "utf-8"),
                                (b"Name\0", "not-a-real-encoding")):
            with self.subTest(encoding=encoding), self.assertRaises(TextError):
                decode_cstring(value, encoding)

    def test_source_encoding_can_be_explicitly_overridden(self):
        self.assertEqual(decode_cstring(original("Café", "cp1252"), "cp1252"), "Café")
        self.assertEqual(decode_cstring(original("Русский", "utf-8"), "utf-8"), "Русский")

    def test_rejects_controls_but_preserves_newline_and_tab(self):
        for character in ("\x01", "\x0b", "\x0c", "\x1b", "\x7f", "\x85", "\u200e", "\ufeff"):
            with self.subTest(character=repr(character)), self.assertRaises(TextError):
                decode_cstring(original("A" + character, "utf-8"), "utf-8")
        self.assertEqual(decode_cstring(b"A\r\n\tB\nC\rD\0", "cp1251"), "A\r\n\tB\nC\rD")

    def test_does_not_trim_or_normalize_text(self):
        self.assertEqual(decode_cstring(b"  Name \r\n \0", "cp1251"), "  Name \r\n ")


class ClassificationTests(unittest.TestCase):
    def test_any_cyrillic_including_mixed_text_is_skipped(self):
        for value in ("Русское название", "English Ж", "Ё", "Ї", "Ѣ", "POWER БРОНЯ"):
            with self.subTest(value=value):
                self.assertEqual(classify_source(value), "russian")

    def test_uppercase_natural_names_are_not_technical(self):
        for value in ("POWER ARMOR", "HELLO", "WARNING!", "ED-E", "B.O.S.", "Yes/No"):
            with self.subTest(value=value):
                self.assertEqual(classify_source(value), "english")

    def test_identifiers_and_complete_resources_are_technical(self):
        values = (
            "MY_INTERNAL_ID", "_helper42", "My_Mod.esp", "mod.esp", "0x01001234", "00AB1234",
            r"textures\armor\body.dds", "meshes/weapons/rifle.nif", "sound/voices/My Voice.ogg",
            r"C:\Fallout New Vegas\Data\Some Mod.esp", r"\\server\share\file.dat",
            "../folder/resource", "./resource", "https://example.invalid/path",
            '"icon.dds"', "folder/My File.xml",
        )
        for value in values:
            with self.subTest(value=value):
                self.assertEqual(classify_source(value), "technical")

    def test_resource_words_inside_prose_are_not_whole_paths(self):
        values = (
            "Open settings.ini", "Open textures/armor.dds to inspect it.",
            "The variable SOME_FLAG is enabled.", "Find My_Mod.esp in the list.",
            "Use folder/file.dds", "You have a 10% chance of success.",
        )
        for value in values:
            with self.subTest(value=value):
                self.assertEqual(classify_source(value), "english")

    def test_disabling_technical_filter_is_explicit(self):
        self.assertEqual(classify_source("INTERNAL_ID", skip_technical=False), "english")
        self.assertEqual(classify_source(r"textures\file.dds", skip_technical=False), "english")

    def test_empty_and_no_ascii_latin(self):
        for value in ("", " ", "\t\r\n"):
            self.assertEqual(classify_source(value), "empty")
        for value in ("123", "...", "10%", "日本語", "é"):
            self.assertEqual(classify_source(value), "no_latin")

    def test_language_detection_does_not_claim_to_identify_english_perfectly(self):
        self.assertEqual(classify_source("Bonjour"), "english")
        self.assertIn("эвристически", LANGUAGE_DETECTION_LIMITATION)

    def test_markup_or_placeholders_alone_have_no_translatable_latin(self):
        for text in ('<font=1>123</font>', '<font face="1">42 &amp;</font>',
                     '%s', '{player_name}', '&sUActnActivate;'):
            with self.subTest(text=text):
                self.assertEqual(classify_source(text), "no_latin")
        for text in ('<font=1>Hello</font>', 'Hello {player_name}', 'Press &sUActnActivate;',
                     '%g items remain'):
            with self.subTest(text=text):
                self.assertEqual(classify_source(text), "english")


class ProtectedTokenTests(unittest.TestCase):
    def test_fnv_and_nvse_tokens(self):
        tokens = ["%s", "%g", "%n", "%r", "%z", "%q", "%a", "%c", "%p", "%po", "%pp", "%ps",
                  "%i", "%k", "%v", "%e", "%B", "%b", "%{", "%}", "%%", "%x8", "%X4", "%PS"]
        self.assertEqual(protected_tokens(" / ".join(tokens)), tokens)

    def test_printf_precision_width_and_positional_tokens(self):
        tokens = ["%.2f", "%5.0f", "%+05.2f", "%03d", "%-12s", "%1$s", "%2$d",
                  "%lld", "%I64d", "%*.*f", "%1$*2$.*3$f", "%.3e"]
        self.assertEqual(protected_tokens(" ".join(tokens)), tokens)

    def test_normal_percent_prose_is_not_printf_space_flag(self):
        self.assertEqual(protected_tokens("10% chance, 20% off, 100% complete"), [])
        self.assertEqual(protected_tokens("Chance: 10%. Cost: %g. Chance: 20%"), ["%g"])

    def test_conditional_percent_braces_do_not_swallow_translatable_text(self):
        self.assertEqual(protected_tokens("Start %{optional %n text%} end"), ["%{", "%n", "%}"])

    def test_brace_placeholders_are_preserved_exactly(self):
        tokens = ["{name}", "{0}", "{0:03d}", "{player.name}", "${count}",
                  "{{name}}", "{{{html}}}", "{value:{width}}", "{}"]
        self.assertEqual(protected_tokens(" ".join(tokens)), tokens)

    def test_xml_tags_entities_and_quotes(self):
        text = '<font face="1" color="#AAFF00">Hello &amp; &#10; &#xA0;<br/><img src="a>b.dds"></font>'
        self.assertEqual(protected_tokens(text), [
            '<font face="1" color="#AAFF00">', '&amp;', '&#10;', '&#xA0;',
            '<br/>', '<img src="a>b.dds">', '</font>',
        ])

    def test_literal_escape_sequences_are_distinct_from_actual_controls(self):
        text = r"one\n two\r\n tab\t quote\" slash\\ octal\123 hex\x41 utf\u0041" + "\r\n\t\n"
        self.assertEqual(protected_tokens(text), [
            r"\n", r"\r", r"\n", r"\t", r'\"', r"\\", r"\123", r"\x41", r"\u0041",
            "\r\n", "\t", "\n",
        ])

    def test_control_codes_and_markup_keep_shared_order(self):
        self.assertEqual(protected_tokens("<b>%s</b>\n{count}\t&amp;"),
                         ["<b>", "%s", "</b>", "\n", "{count}", "\t", "&amp;"])

    def test_game_control_entity_is_protected(self):
        self.assertEqual(protected_tokens("Press &sUActnActivate; to activate."), ["&sUActnActivate;"])


class TranslationTests(unittest.TestCase):
    def test_translation_roundtrip_is_windows1251_with_one_terminator(self):
        source = "Hello %s!\r\nPrice: %g"
        translated = "Привет, %s!\r\nЦена: %g"
        self.assertEqual(encode_translation(source, translated, original(source)), original(translated))

    def test_unencodable_character_is_rejected_without_replacement(self):
        for text in ("Готово 😀", "é", "→", "漢字", "A\ud800"):
            with self.subTest(text=repr(text)), self.assertRaises(TextError):
                encode_translation("Ready", text, original("Ready"))

    def test_translation_may_be_non_cyrillic_and_empty(self):
        self.assertEqual(encode_translation("Name", "NCR", original("Name")), b"NCR\0")
        self.assertEqual(encode_translation("Name", "", original("Name"), 1), b"\0")

    def test_nul_and_control_injection_are_rejected(self):
        for character in ("\0", "\x01", "\x0b", "\x0c", "\x1b", "\x7f", "\u200e"):
            with self.subTest(character=repr(character)), self.assertRaises(TextError):
                encode_translation("Name", "Имя" + character, original("Name"))

    def test_missing_extra_or_reordered_format_tokens_are_rejected(self):
        source = "Name: %s, count: %g"
        for translated in ("Имя, число: %g", "Имя: %g, число: %s", "Имя: %s, число: %g %n", "Имя: %S, число: %g"):
            with self.subTest(translated=translated), self.assertRaises(TextError):
                encode_translation(source, translated, original(source))

    def test_modifying_markup_attribute_or_entity_is_rejected(self):
        source = '<font face="1">Hello &amp; goodbye</font>'
        for translated in ('<font face="2">Привет &amp; пока</font>',
                           '<font face="1">Привет & пока</font>',
                           '<font face="1">Привет &amp; пока</b>'):
            with self.subTest(translated=translated), self.assertRaises(TextError):
                encode_translation(source, translated, original(source))

    def test_lost_or_changed_brace_placeholders_are_rejected(self):
        source = "Hello {name}, you have {count}."
        for translated in ("Привет, {имя}, у тебя {count}.", "Привет, {name}, у тебя count.",
                           "Привет, {count}, у тебя {name}."):
            with self.subTest(translated=translated), self.assertRaises(TextError):
                encode_translation(source, translated, original(source))

    def test_newline_styles_and_relative_token_positions_are_preserved(self):
        source = "%s\r\nCount: %g\tReady\n"
        for translated in ("%s\nЧисло: %g\tГотово\n", "%s\r\nЧисло: %g Готово\n",
                           "\r\n%sЧисло: %g\tГотово\n", "%s\r\nЧисло: %g\tГотово"):
            with self.subTest(translated=repr(translated)), self.assertRaises(TextError):
                encode_translation(source, translated, original(source))

    def test_literal_escape_cannot_be_changed_into_actual_newline(self):
        source = r"Hello\nWorld"
        with self.assertRaises(TextError):
            encode_translation(source, "Привет\nМир", original(source))
        self.assertEqual(encode_translation(source, r"Привет\nМир", original(source)), original(r"Привет\nМир"))

    def test_normal_percentage_sentence_can_be_translated(self):
        source = "You have a 10% chance of success."
        translated = "У тебя 10% шанс на успех."
        self.assertEqual(encode_translation(source, translated, original(source)), original(translated))

    def test_long_text_crossing_uint16_boundary_is_allowed(self):
        translated = "Т" * 70000
        self.assertEqual(len(encode_translation("Long text", translated, original("Long text"))), 70001)

    def test_byte_limit_includes_terminating_nul(self):
        self.assertEqual(encode_translation("Name", "Я" * 9, original("Name"), 10), original("Я" * 9))
        with self.assertRaises(TextError):
            encode_translation("Name", "Я" * 10, original("Name"), 10)
        for maximum in (0, -1, True, 1.5, "10"):
            with self.subTest(maximum=maximum), self.assertRaises(TextError):
                encode_translation("Name", "Имя", original("Name"), maximum)

    def test_original_cstring_shape_and_source_controls_are_checked(self):
        for value in (b"Name", b"Name\0\0", b"Na\0me\0"):
            with self.subTest(value=value), self.assertRaises(TextError):
                encode_translation("Name", "Имя", value)
        with self.assertRaises(TextError):
            encode_translation("A\nB", "А\nБ", b"A\r\nB\0")

    def test_no_trimming_or_normalization_is_performed(self):
        self.assertEqual(encode_translation(" Name ", " Имя ", b" Name \0"), original(" Имя "))

    def test_rejects_non_string_json_values(self):
        for bad in (None, 42, ["Text"], {"text": "Text"}):
            with self.subTest(bad=bad), self.assertRaises(TextError):
                encode_translation("Name", bad, original("Name"))


if __name__ == "__main__":
    unittest.main()
