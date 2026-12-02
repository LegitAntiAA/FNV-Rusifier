"""Conservative, schema-based text-field selection for Fallout: New Vegas.

This module describes fields; it never decodes, edits or serializes their data.
Subrecord indexes address the original ordered subrecord list. Array indexes in
context are zero-based; quest stage/objective and faction-rank numbers are the
actual values stored by the game. Unknown record types fail closed.

The mapping was checked against xEdit's FNV definitions and its fopdoc project.
It is original code, not a copy of xEdit's implementation. A textual field is not
proof that a particular record is reachable by the player during gameplay.
"""

from __future__ import annotations

import struct
from typing import Any


SCHEMA_VERSION = "fnv-inline-text-v1"
SCHEMA_SOURCE_URL = (
    "https://github.com/TES5Edit/TES5Edit/blob/dev-4.1.6/"
    "Core/wbDefinitionsFNV.pas"
)
SCHEMA_SOURCES = (
    SCHEMA_SOURCE_URL,
    "https://tes5edit.github.io/fopdoc/FalloutNV/Records.html",
    "https://tes5edit.github.io/fopdoc/FalloutNV/Records/NOTE.html",
    "https://tes5edit.github.io/fopdoc/FalloutNV/Records/PERK.html",
    "https://tes5edit.github.io/fopdoc/FalloutNV/Records/QUST.html",
    "https://tes5edit.github.io/fopdoc/FalloutNV/Records/INFO.html",
    "https://tes5edit.github.io/fopdoc/FalloutNV/Records/Subrecords/Script.html",
)

COVERAGE_LIMITATIONS = (
    "Строки внутри SCDA/SCTX не изменяются: перевод исходного текста скрипта "
    "без перекомпиляции не переводит исполняемый байткод.",
    "Тексты NVSE/DLL, внешние XML/INI/JSON, изображения и озвучка не входят "
    "в поддерживаемые текстовые поля ESP/ESM.",
    "Наличие поля имени не доказывает, что конкретная запись показывается "
    "игроку; для вспомогательных записей доступны исключения.",
    "Распознавание языка и исходной кодировки выполняется отдельно; "
    "в ESP/ESM нет надёжной метки языка каждой строки.",
    "NOTE/TNAM поддерживается только для DATA=1 (текстовая записка). "
    "Аудио, изображения и ссылки на реплики не редактируются как текст.",
)

# These names are strings in xEdit's schema. REFR/FULL is additionally gated
# by its XMRK/MMRK collection markers below. Never use a global FULL wildcard.
FULL_RECORDS = frozenset(
    "ACTI ALCH AMMO ARMO ARMA BOOK CELL CLAS CONT CREA DIAL DOOR "
    "ENCH EYES FACT FURN HDPT TACT TERM MSTT NOTE PROJ EXPL PERK "
    "AVIF MESG HAIR INGR KEYM LIGH MGEF MISC COBJ NPC_ QUST RACE "
    "REFR SPEL IMOD ALOC MSET AMEF CCRD CDCK CHAL CHIP CMNY CSNO "
    "RCCT RCPE REPU WATR WEAP WRLD".split()
)

DESC_RECORDS = frozenset(
    "BOOK CLAS TERM PERK AVIF MESG LSCR MGEF RACE IMOD CHAL".split()
)

ACTIVATION_PROMPT_RECORDS = frozenset(
    "ACTI ACHR ACRE REFR PGRE PMIS PBEA".split()
)

UNSUPPORTED_NOTE_TYPES = {
    0: "sound",
    2: "image",
    3: "voice_topic_reference",
}

_FULL_ROLES = {
    "CELL": ("location_name", "Название локации"),
    "WRLD": ("worldspace_name", "Название мира"),
    "DIAL": ("dialogue_topic", "Тема диалога"),
    "FACT": ("faction_name", "Название фракции"),
    "NOTE": ("note_title", "Заголовок записки"),
    "PERK": ("perk_name", "Название способности"),
    "QUST": ("quest_name", "Название задания"),
    "TERM": ("terminal_title", "Название терминала"),
    "MESG": ("message_title", "Заголовок сообщения"),
    "RCPE": ("recipe_name", "Название рецепта"),
    "RCCT": ("recipe_category", "Категория рецептов"),
    "CHAL": ("challenge_name", "Название испытания"),
}

_DESC_ROLES = {
    "BOOK": ("book_text", "Текст книги"),
    "TERM": ("terminal_welcome", "Приветственный текст терминала"),
    "MESG": ("message_text", "Текст сообщения"),
    "LSCR": ("loading_screen_text", "Текст экрана загрузки"),
}

_SIMPLE_FIELDS = {
    ("AMMO", "ONAM"): ("ammo_short_name", "Короткое название патрона"),
    ("AMMO", "QNAM"): ("ammo_abbreviation", "Сокращение названия патрона"),
    ("AVIF", "ANAM"): ("actor_value_short_name", "Короткое название характеристики"),
    ("DIAL", "TDUM"): ("dialogue_alternative", "Особый вариант реплики"),
    ("WEAP", "VANM"): ("vats_attack_name", "Название атаки VATS"),
}

_EMOTIONS = (
    "neutral", "anger", "disgust", "fear", "sadness", "happy", "surprise", "pain"
)


def _single_data(subrecords: list[Any], signature: str) -> bytes | None:
    """Return an unambiguous record-level discriminator, or fail closed."""
    values = [sub.data for sub in subrecords if sub.signature == signature]
    return values[0] if len(values) == 1 else None


def _integer(data: bytes | None, fmt: str) -> int | None:
    if data is None or len(data) != struct.calcsize(fmt):
        return None
    return struct.unpack(fmt, data)[0]


def _form_context(subrecords: list[Any], fields: dict[str, str]) -> dict[str, str]:
    result = {}
    for signature, label in fields.items():
        value = _integer(_single_data(subrecords, signature), "<I")
        if value is not None:
            result[label] = f"{value:08X}"
    return result


def field_descriptors(record: Any) -> dict[int, dict[str, Any]]:
    """Return only known human-text fields of a parsed FNV record.

    ``record`` provides ``signature`` and ``subrecords``. Each subrecord
    provides ``signature`` and ``data``. Text validation, language detection,
    deletion flags and translation policy belong to the caller. In particular,
    text is never rejected merely because its serialized length is four bytes.
    """
    record_type = record.signature
    subs = record.subrecords
    result: dict[int, dict[str, Any]] = {}

    editor_id = _single_data(subs, "EDID") if record_type == "GMST" else None
    note_type = (
        _integer(_single_data(subs, "DATA"), "<B")
        if record_type == "NOTE" else None
    )
    info_common = (
        _form_context(subs, {
            "QSTI": "quest_form_id", "TPIC": "topic_form_id",
            "ANAM": "speaker_form_id",
        }) if record_type == "INFO" else {}
    )

    reference_section: str | None = None
    stage: int | None = None
    objective: int | None = None
    objective_ordinal = -1
    log_entry_index = -1
    log_marker_pending = False
    response_index = -1
    response_context: dict[str, Any] = {}
    response_pending = False
    terminal_item_index = -1
    terminal_item_pending = False
    message_button_index = -1
    faction_rank: int | None = None
    faction_rank_index = -1
    body_parts_seen = 0
    effect_index = -1
    effect_type: int | None = None
    effect_rank: int | None = None
    effect_priority: int | None = None
    effect_parameter_type: int | None = None
    region_type: int | None = None
    region_entry_index = -1

    def add(index: int, role: tuple[str, str], context: dict[str, Any] | None = None) -> None:
        result[index] = {
            "kind": role[0],
            "label": role[1],
            "context": dict(context or {}),
        }

    for index, sub in enumerate(subs):
        signature, data = sub.signature, sub.data

        if record_type == "REFR":
            if signature == "XMRK":
                reference_section = "map" if len(data) == 0 else None
            elif signature == "MMRK":
                reference_section = "audio"

        if record_type == "QUST":
            if signature == "INDX":
                stage = _integer(data, "<h")
                log_entry_index = -1
                log_marker_pending = False
            elif signature == "QSDT":
                log_entry_index += 1
                log_marker_pending = True
            elif signature == "QOBJ":
                objective = _integer(data, "<i")
                objective_ordinal += 1
            elif signature == "CNAM":
                if not log_marker_pending:
                    log_entry_index += 1
                context = {"log_entry_index": log_entry_index}
                if stage is not None:
                    context["stage_index"] = stage
                add(index, ("quest_log_entry", "Запись журнала задания"), context)
                log_marker_pending = False
                continue
            elif signature == "NNAM":
                context = {}
                if objective_ordinal >= 0:
                    context["objective_ordinal"] = objective_ordinal
                if objective is not None:
                    context["objective_index"] = objective
                add(index, ("quest_objective", "Цель задания"), context)
                continue

        if record_type == "INFO":
            if signature == "TRDT":
                response_index += 1
                response_context = {"response_index": response_index}
                if len(data) >= 13:
                    response_context["response_number"] = data[12]
                if len(data) >= 8:
                    emotion, emotion_value = struct.unpack_from("<Ii", data)
                    if emotion < len(_EMOTIONS):
                        response_context["emotion"] = _EMOTIONS[emotion]
                    response_context["emotion_value"] = emotion_value
                response_pending = True
            elif signature == "NAM1":
                if not response_pending:
                    response_index += 1
                    response_context = {"response_index": response_index}
                add(index, ("dialogue_response", "Реплика персонажа"), {
                    **info_common, **response_context,
                })
                response_pending = False
                continue
            elif signature == "RNAM":
                add(index, ("dialogue_prompt", "Реплика выбора игрока"), info_common)
                continue

        if record_type == "TERM":
            if signature == "ITXT":
                terminal_item_index += 1
                terminal_item_pending = True
                add(index, ("terminal_menu_item", "Пункт меню терминала"), {
                    "item_index": terminal_item_index,
                })
                continue
            if signature == "RNAM":
                if not terminal_item_pending:
                    terminal_item_index += 1
                add(index, ("terminal_result", "Текст страницы терминала"), {
                    "item_index": terminal_item_index,
                })
                terminal_item_pending = False
                continue

        if record_type == "MESG" and signature == "ITXT":
            message_button_index += 1
            add(index, ("message_button", "Кнопка сообщения"), {
                "button_index": message_button_index,
            })
            continue

        if record_type == "FACT":
            if signature == "RNAM":
                faction_rank = _integer(data, "<i")
                faction_rank_index += 1
            elif signature in {"MNAM", "FNAM"}:
                context = {"gender": "male" if signature == "MNAM" else "female"}
                if faction_rank is not None:
                    context["rank_number"] = faction_rank
                if faction_rank_index >= 0:
                    context["rank_index"] = faction_rank_index
                add(index, ("faction_rank", "Название ранга фракции"), context)
                continue

        if record_type == "BPTD":
            if signature == "BPTN":
                add(index, ("body_part_name", "Название части тела"), {
                    "part_index": body_parts_seen,
                })
                continue
            if signature == "BPNN":
                body_parts_seen += 1

        if record_type == "PERK":
            if signature == "PRKE":
                effect_index += 1
                effect_parameter_type = None
                effect_type = data[0] if len(data) == 3 else None
                effect_rank = data[1] if len(data) == 3 else None
                effect_priority = data[2] if len(data) == 3 else None
            elif signature == "PRKF":
                effect_type = effect_parameter_type = None
                effect_rank = effect_priority = None
            elif signature == "EPFT":
                effect_parameter_type = _integer(data, "<B")
            elif signature == "EPF2":
                if effect_type == 2 and effect_parameter_type == 4:
                    add(index, ("perk_button_label", "Подпись действия способности"), {
                        "effect_index": effect_index,
                        "perk_rank_raw": effect_rank,
                        "effect_priority": effect_priority,
                    })
                continue

        if record_type == "REGN":
            if signature == "RDAT":
                region_entry_index += 1
                region_type = struct.unpack_from("<I", data)[0] if len(data) == 8 else None
            elif signature == "RDMP":
                if region_type == 4:
                    add(index, ("region_map_name", "Название области на карте"), {
                        "region_entry_index": region_entry_index,
                    })
                continue

        if signature == "FULL" and record_type in FULL_RECORDS:
            if record_type == "REFR":
                if reference_section == "map":
                    add(index, ("map_marker_name", "Название маркера карты"))
            else:
                add(index, _FULL_ROLES.get(record_type, ("name", "Название")))
        elif signature == "DESC" and record_type in DESC_RECORDS:
            add(index, _DESC_ROLES.get(record_type, ("description", "Описание")))
        elif signature == "XATO" and record_type in ACTIVATION_PROMPT_RECORDS:
            add(index, ("activation_prompt", "Надпись действия при активации"))
        elif (record_type, signature) in _SIMPLE_FIELDS:
            add(index, _SIMPLE_FIELDS[(record_type, signature)])
        elif record_type == "GMST" and signature == "DATA":
            if editor_id is not None and editor_id.startswith(b"s"):
                add(index, ("game_setting_text", "Текст интерфейса"))
        elif record_type == "NOTE" and signature == "TNAM" and note_type == 1:
            add(index, ("note_text", "Текст записки"), {"note_type": "text"})

    return result
