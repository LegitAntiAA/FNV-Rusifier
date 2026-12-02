"""Schema safety tests independent of the binary parser."""

from __future__ import annotations

from dataclasses import dataclass
import struct
import unittest

from fnv_fields import (
    ACTIVATION_PROMPT_RECORDS, COVERAGE_LIMITATIONS, DESC_RECORDS,
    FULL_RECORDS, SCHEMA_SOURCE_URL, field_descriptors,
)


@dataclass
class Subrecord:
    signature: str
    data: bytes


@dataclass
class Record:
    signature: str
    subrecords: list[Subrecord]


def record(signature: str, *subrecords: tuple[str, bytes]) -> Record:
    return Record(signature, [Subrecord(*sub) for sub in subrecords])


class FieldSelectionTests(unittest.TestCase):
    def test_known_full_record_types_only(self):
        for signature in FULL_RECORDS - {"REFR"}:
            with self.subTest(signature=signature):
                self.assertEqual(set(field_descriptors(record(signature, ("FULL", b"Name\0")))), {0})
        for signature in ("ZZZZ", "SCPT", "TES4", "LAND", "NAVM", "PACK", "INFO"):
            with self.subTest(signature=signature):
                self.assertEqual(field_descriptors(record(signature, ("FULL", b"Name\0"))), {})

    def test_descriptions_are_record_specific(self):
        for signature in DESC_RECORDS:
            with self.subTest(signature=signature):
                self.assertEqual(set(field_descriptors(record(signature, ("DESC", b"Text\0")))), {0})
        for signature in ("SCPT", "TES4", "ZZZZ", "INFO", "NOTE", "WEAP"):
            self.assertEqual(field_descriptors(record(signature, ("DESC", b"Text\0"))), {})

    def test_refr_map_name_requires_map_marker(self):
        rec = record("REFR", ("FULL", b"Unmarked\0"), ("XMRK", b""),
                     ("FNAM", b"\x01"), ("FULL", b"Map name\0"),
                     ("MMRK", b""), ("FULL", b"Audio location\0"))
        fields = field_descriptors(rec)
        self.assertEqual(set(fields), {3})
        self.assertEqual(fields[3]["kind"], "map_marker_name")

    def test_refr_new_map_marker_restores_map_context(self):
        rec = record("REFR", ("MMRK", b""), ("FULL", b"Audio\0"),
                     ("XMRK", b""), ("FULL", b"Map\0"))
        self.assertEqual(set(field_descriptors(rec)), {3})

    def test_malformed_map_marker_fails_closed(self):
        self.assertEqual(field_descriptors(record("REFR", ("XMRK", b"x"),
                                                 ("FULL", b"Map\0"))), {})

    def test_gmst_requires_unambiguous_lowercase_s_editor_id(self):
        for editorid in (b"iSetting\0", b"fSetting\0", b"SSetting\0", b"\0"):
            with self.subTest(editorid=editorid):
                self.assertEqual(field_descriptors(record("GMST", ("EDID", editorid),
                                                         ("DATA", b"ABC\0"))), {})
        fields = field_descriptors(record("GMST", ("EDID", b"sSetting\0"), ("DATA", b"ABC\0")))
        self.assertEqual(set(fields), {1})
        self.assertEqual(fields[1]["kind"], "game_setting_text")
        self.assertEqual(field_descriptors(record("GMST", ("DATA", b"ABC\0"))), {})
        self.assertEqual(field_descriptors(record("GMST", ("EDID", b"sOne\0"),
                                                 ("EDID", b"iOther\0"), ("DATA", b"ABC\0"))), {})

    def test_note_text_union_is_type_one(self):
        for note_type in (0, 2, 3, 255):
            with self.subTest(note_type=note_type):
                fields = field_descriptors(record("NOTE", ("DATA", bytes([note_type])),
                                                  ("FULL", b"Note\0"), ("TNAM", b"ABC\0")))
                self.assertEqual(set(fields), {1})
        fields = field_descriptors(record("NOTE", ("DATA", b"\x01"), ("TNAM", b"ABC\0")))
        self.assertEqual(set(fields), {1})
        self.assertEqual(fields[1]["context"], {"note_type": "text"})

    def test_note_missing_invalid_or_duplicate_type_fails_closed(self):
        for subrecords in (
            (("TNAM", b"ABC\0"),),
            (("DATA", b"\x01\0"), ("TNAM", b"ABC\0")),
            (("DATA", b"\x01"), ("DATA", b"\x03"), ("TNAM", b"ABC\0")),
        ):
            self.assertEqual(field_descriptors(record("NOTE", *subrecords)), {})

    def test_perk_button_requires_entry_point_and_script_parameters(self):
        for effect_type in (0, 1, 2):
            for parameter_type in (0, 1, 2, 3, 4, 5):
                with self.subTest(effect=effect_type, parameter=parameter_type):
                    fields = field_descriptors(record(
                        "PERK", ("PRKE", bytes([effect_type, 0, 1])),
                        ("EPFT", bytes([parameter_type])), ("EPF2", b"Act\0"),
                        ("EPF3", b"\x01\0"),
                    ))
                    self.assertEqual(set(fields), {2} if effect_type == 2 and parameter_type == 4 else set())

    def test_perk_parameter_state_resets_between_effects(self):
        fields = field_descriptors(record(
            "PERK", ("PRKE", b"\x02\x01\x05"), ("EPFT", b"\x04"),
            ("EPF2", b"First\0"), ("PRKF", b""), ("EPF2", b"Outside\0"),
            ("PRKE", b"\x02\x02\x06"), ("EPF2", b"Missing EPFT\0"),
            ("EPFT", b"\x04"), ("EPF2", b"Second\0"),
        ))
        self.assertEqual(set(fields), {2, 8})
        self.assertEqual(fields[2]["context"]["effect_index"], 0)
        self.assertEqual(fields[8]["context"]["effect_index"], 1)
        self.assertEqual(fields[8]["context"]["perk_rank_raw"], 2)

    def test_malformed_perk_discriminators_fail_closed(self):
        for header, epft in ((b"\x02", b"\x04"), (b"\x02\0\0", b"\x04\0")):
            self.assertEqual(field_descriptors(record(
                "PERK", ("PRKE", header), ("EPFT", epft), ("EPF2", b"Act\0")
            )), {})

    def test_region_name_requires_map_entry_and_resets_context(self):
        fields = field_descriptors(record(
            "REGN", ("RDMP", b"Orphan\0"), ("RDAT", struct.pack("<IBBH", 4, 0, 0, 0)),
            ("RDMP", b"Region\0"), ("RDAT", struct.pack("<IBBH", 7, 0, 0, 0)),
            ("RDMP", b"Sound entry\0"), ("RDAT", b"\x04"), ("RDMP", b"Malformed\0"),
        ))
        self.assertEqual(set(fields), {2})
        self.assertEqual(fields[2]["context"], {"region_entry_index": 0})

    def test_quest_stage_log_and_objective_context(self):
        fields = field_descriptors(record(
            "QUST", ("FULL", b"Quest\0"), ("INDX", struct.pack("<h", 10)),
            ("QSDT", b"\0"), ("CNAM", b"Stage entry\0"),
            ("QSDT", b"\0"), ("CNAM", b"Other entry\0"),
            ("INDX", struct.pack("<h", 20)), ("QSDT", b"\0"), ("CNAM", b"New stage\0"),
            ("QOBJ", struct.pack("<i", 100)), ("NNAM", b"Objective\0"),
            ("QOBJ", struct.pack("<i", 200)), ("NNAM", b"Other objective\0"),
            ("SCTX", b'MessageEx "Do not edit source"'), ("SCDA", b"\x01\0\xff"),
        ))
        self.assertEqual(set(fields), {0, 3, 5, 8, 10, 12})
        self.assertEqual(fields[3]["context"], {"stage_index": 10, "log_entry_index": 0})
        self.assertEqual(fields[5]["context"], {"stage_index": 10, "log_entry_index": 1})
        self.assertEqual(fields[8]["context"], {"stage_index": 20, "log_entry_index": 0})
        self.assertEqual(fields[12]["context"], {"objective_index": 200, "objective_ordinal": 1})

    def test_quest_missing_optional_log_text_keeps_correct_log_index(self):
        fields = field_descriptors(record("QUST", ("INDX", b"\x0a\0"),
                                          ("QSDT", b"\0"), ("QSDT", b"\0"),
                                          ("CNAM", b"Second log\0")))
        self.assertEqual(fields[3]["context"]["log_entry_index"], 1)

    def test_info_replies_have_numbers_emotion_and_links_but_not_editor_notes(self):
        trdt = struct.pack("<IiIB3x", 1, 75, 0, 3)
        fields = field_descriptors(record(
            "INFO", ("QSTI", struct.pack("<I", 0x01001234)),
            ("TPIC", struct.pack("<I", 0x01005678)), ("TRDT", trdt),
            ("NAM1", b"Response\0"), ("NAM2", b"Stage direction\0"),
            ("NAM3", b"Editing note\0"), ("RNAM", b"Player prompt\0"),
            ("ANAM", struct.pack("<I", 0x01000021)),
        ))
        self.assertEqual(set(fields), {3, 6})
        context = fields[3]["context"]
        self.assertEqual(context["response_number"], 3)
        self.assertEqual(context["emotion"], "anger")
        self.assertEqual(context["emotion_value"], 75)
        self.assertEqual(context["quest_form_id"], "01001234")
        self.assertEqual(context["speaker_form_id"], "01000021")
        self.assertNotIn("response_number", fields[6]["context"])

    def test_multiple_info_responses_do_not_share_context_dict(self):
        fields = field_descriptors(record("INFO", ("NAM1", b"One\0"), ("NAM1", b"Two\0")))
        self.assertEqual(fields[0]["context"]["response_index"], 0)
        self.assertEqual(fields[1]["context"]["response_index"], 1)
        fields[0]["context"]["changed"] = True
        self.assertNotIn("changed", fields[1]["context"])

    def test_terminal_items_pair_labels_and_results(self):
        fields = field_descriptors(record(
            "TERM", ("DESC", b"Welcome\0"), ("ITXT", b"Item one\0"),
            ("RNAM", b"Page one\0"), ("ITXT", b"Item two\0"),
            ("RNAM", b"Page two\0"), ("RNAM", b"Optional label omitted\0"),
            ("INAM", b"ABC\0"), ("TNAM", b"ABC\0"),
        ))
        self.assertEqual(set(fields), {0, 1, 2, 3, 4, 5})
        self.assertEqual(fields[1]["context"], {"item_index": 0})
        self.assertEqual(fields[2]["context"], {"item_index": 0})
        self.assertEqual(fields[3]["context"], {"item_index": 1})
        self.assertEqual(fields[4]["context"], {"item_index": 1})
        self.assertEqual(fields[5]["context"], {"item_index": 2})

    def test_message_buttons_are_indexed_and_binary_fields_are_excluded(self):
        fields = field_descriptors(record(
            "MESG", ("FULL", b"Title\0"), ("DESC", b"Body\0"),
            ("ITXT", b"Yes\0"), ("ITXT", b"No\0"),
            ("NAM1", b"Internal\0"), ("TNAM", b"ABC\0"),
        ))
        self.assertEqual(set(fields), {0, 1, 2, 3})
        self.assertEqual(fields[2]["context"], {"button_index": 0})
        self.assertEqual(fields[3]["context"], {"button_index": 1})

    def test_faction_rank_gender_context(self):
        fields = field_descriptors(record(
            "FACT", ("RNAM", struct.pack("<i", 2)),
            ("MNAM", b"Member\0"), ("FNAM", b"Member\0"),
            ("INAM", b"unused.dds\0"), ("CNAM", b"ABC\0"),
        ))
        self.assertEqual(set(fields), {1, 2})
        self.assertEqual(fields[1]["context"], {"rank_number": 2, "rank_index": 0, "gender": "male"})
        self.assertEqual(fields[2]["context"]["gender"], "female")

    def test_body_part_name_does_not_include_model_node_names(self):
        fields = field_descriptors(record(
            "BPTD", ("BPTN", b"Head\0"), ("BPNN", b"Bip01 Head\0"),
            ("BPNT", b"Bip01 Head\0"), ("BPNI", b"Bip01 Spine\0"),
            ("NAM1", b"Head.nif\0"), ("NAM4", b"Bone\0"),
            ("BPNN", b"UnnamedNode\0"),
            ("BPTN", b"Arm\0"), ("BPNN", b"Bip01 Arm\0"),
        ))
        self.assertEqual(set(fields), {0, 7})
        self.assertEqual(fields[0]["context"]["part_index"], 0)
        self.assertEqual(fields[7]["context"]["part_index"], 2)

    def test_activation_prompt_is_limited_to_known_record_types(self):
        for signature in ACTIVATION_PROMPT_RECORDS:
            self.assertEqual(set(field_descriptors(record(signature, ("XATO", b"Use\0")))), {0})
        for signature in ("ZZZZ", "NAVM", "SCPT", "TES4", "TERM"):
            self.assertEqual(field_descriptors(record(signature, ("XATO", b"Use\0"))), {})

    def test_special_fields_have_exact_record_types(self):
        cases = {"AMMO": ("ONAM", "QNAM"), "AVIF": ("ANAM",),
                 "DIAL": ("TDUM",), "WEAP": ("VANM",)}
        for record_type, signatures in cases.items():
            for signature in signatures:
                with self.subTest(record_type=record_type, signature=signature):
                    self.assertEqual(set(field_descriptors(record(record_type, (signature, b"Text\0")))), {0})
                    self.assertEqual(field_descriptors(record("ZZZZ", (signature, b"Text\0"))), {})

    def test_script_source_bytecode_resource_paths_and_header_are_never_fields(self):
        fields = (("EDID", b"Identifier\0"), ("SCVR", b"Variable\0"),
                  ("SCTX", b'MessageEx "Visible"'), ("SCDA", b"Visible\0"),
                  ("MAST", b"FalloutNV.esm\0"), ("MODL", b"mesh.nif\0"),
                  ("ICON", b"icon.dds\0"), ("MICO", b"small.dds\0"))
        for record_type in ("SCPT", "MESG", "TERM", "BOOK", "PERK"):
            self.assertEqual(field_descriptors(record(record_type, *fields)), {})
        self.assertEqual(field_descriptors(record("TES4", ("CNAM", b"Author\0"),
                                                 ("SNAM", b"Description\0"))), {})

    def test_selector_does_not_modify_or_decode_input_bytes(self):
        rec = record("BOOK", ("FULL", b"\xff\xfe\0"), ("DESC", b"\x98\0"), ("DATA", b"\xff\0\0\0"))
        before = [(sub.signature, sub.data) for sub in rec.subrecords]
        fields = field_descriptors(rec)
        self.assertEqual(set(fields), {0, 1})
        self.assertEqual(before, [(sub.signature, sub.data) for sub in rec.subrecords])

    def test_coverage_and_source_are_explicit(self):
        self.assertIn("TES5Edit/TES5Edit", SCHEMA_SOURCE_URL)
        self.assertGreaterEqual(len(COVERAGE_LIMITATIONS), 4)


if __name__ == "__main__":
    unittest.main()
