"""Strict text decoding, conservative language filtering and token protection.

No Unicode normalization, transliteration, trimming, newline conversion or
replacement-character fallback is performed. Encoding is a caller-selected
source property; output is always Windows-1251. Language identification is a
heuristic, not a proof that a short name belongs to a particular language.
"""

from __future__ import annotations

import re
import unicodedata


class TextError(ValueError):
    """The input cannot be represented or edited under the text safety rules."""


LANGUAGE_DETECTION_LIMITATION = (
    "Язык определяется эвристически: кириллица означает уже русифицированную "
    "строку, A–Z/a–z — кандидата на перевод. Имена, сокращения, другие языки "
    "на латинице и некоторые технические строки нельзя определить безошибочно."
)

FORMAT_SOURCE_URLS = (
    "https://github.com/xNVSE/NVSE/blob/master/nvse/nvse/GameAPI.cpp",
    "https://geckwiki.com/index.php/String_Formatting",
)

_CYRILLIC = re.compile(
    r"[\u0400-\u052f\u1c80-\u1c8f\u2de0-\u2dff\ua640-\ua69f"
    r"\U0001e030-\U0001e08f]"
)
_LATIN = re.compile(r"[A-Za-z]")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_HEX_IDENTIFIER = re.compile(r"(?:0[xX][0-9A-Fa-f]+|[0-9A-Fa-f]{8})\Z")
_URL = re.compile(r"(?:[A-Za-z][A-Za-z0-9+.-]*://|mailto:)[^\s]+\Z")
_DRIVE_PATH = re.compile(r"[A-Za-z]:[\\/]")
_RESOURCE_ROOT = re.compile(
    r"(?:data|meshes|textures|sound|music|menus|interface|shaders|video|fonts|"
    r"nvse|scripts|strings|config|configuration)[\\/]", re.IGNORECASE
)
_RESOURCE_EXTENSION = re.compile(
    r"\.(?:nif|dds|tga|png|jpe?g|bmp|gif|svg|fnt|kf|kfm|hkx|egm|egt|tri|"
    r"wav|mp3|ogg|lip|fuz|bsa|ba2|esm|esp|esl|dll|exe|txt|ini|json|xml|"
    r"ya?ml|toml|csv|pex|psc|geck|fx|hlsl|bat|cmd|py|lua)\Z", re.IGNORECASE
)

# Do not allow printf's space flag here: "10% chance" is ordinary prose,
# not a "% c" conversion. Sign, zero-padding, width, precision, positional
# arguments and usual size modifiers are still protected conservatively.
_POSITION = r"(?:[1-9][0-9]*\$)"
_WIDTH = rf"(?:[0-9]+|\*(?:{_POSITION})?)"
_PRINTF = (
    rf"%(?:{_POSITION})?[-+#0]*(?:{_WIDTH})?"
    rf"(?:\.(?:{_WIDTH})?)?"
    r"(?:I64|I32|hh|ll|[hlLjzt])?[diuoxXfFeEgGaAcCsSpn]"
)
_PERCENT = (
    r"%(?:%|[{}]|[pP][oOsSpP]|[xX][0-9])"
    + "|" + _PRINTF + r"|%[A-Za-z]"
)

# Preserve full placeholders, including Mustache-style doubled/tripled braces
# and common C#/Python field formats. Surrounding natural-language text is not
# included. The inner alternatives allow one nested format-width placeholder.
_BRACE_CONTENT = r"(?:[^{}\r\n]|\{[^{}\r\n]*\})*"
_BRACE = (
    r"\$?\{\{\{[^{}\r\n]*\}\}\}"
    r"|\$?\{\{[^{}\r\n]*\}\}"
    rf"|\$?\{{{_BRACE_CONTENT}\}}"
    r"|\{\{|\}\}"
)

# Attribute quotes may themselves contain '>'; keep the entire original tag.
_QUOTED_ATTRIBUTE = r'''(?:"[^"\x00]*"|'[^'\x00]*')'''
_TAG = (
    rf"</?[A-Za-z_][A-Za-z0-9_:.-]*(?:[^<>\"'\x00]|{_QUOTED_ATTRIBUTE})*>"
    r"|<!--[\s\S]*?-->"
    r"|<\?[\s\S]*?\?>"
    r"|<!\[CDATA\[[\s\S]*?\]\]>"
)
_ENTITY = r"&(?:\#[0-9]+|\#[xX][0-9A-Fa-f]+|[A-Za-z_][A-Za-z0-9_:.-]*);"
_ESCAPE = r'''\\(?:U[0-9A-Fa-f]{8}|u[0-9A-Fa-f]{4}|x[0-9A-Fa-f]{2}|[0-7]{1,3}|[\\'"abfnrtv])'''
_CONTROLS = r"\r\n|\r|\n|\t"

_PROTECTED = re.compile(
    "(?:" + ")|(?:".join((_TAG, _ENTITY, _ESCAPE, _PERCENT, _BRACE, _CONTROLS)) + ")"
)
_CONTROL_SEQUENCE = re.compile(_CONTROLS)
_RAW_CONTROL_SEQUENCE = re.compile(rb"\r\n|\r|\n|\t")


def _require_text(value: str, label: str) -> None:
    if not isinstance(value, str):
        raise TextError(f"{label}: требуется строка Unicode.")


def _validate_characters(text: str, label: str) -> None:
    for index, character in enumerate(text):
        if character in "\r\n\t":
            continue
        # Reject C0/C1 controls, bidi/format controls and isolated surrogates.
        if unicodedata.category(character) in {"Cc", "Cf", "Cs"}:
            raise TextError(
                f"{label}: запрещён символ U+{ord(character):04X} "
                f"в позиции {index}; допустимы только TAB, CR и LF."
            )


def _cstring_payload(data: bytes) -> bytes:
    if not isinstance(data, bytes):
        raise TextError("Поле cstring должно быть bytes.")
    if not data or data[-1:] != b"\x00":
        raise TextError("У строки отсутствует единственный завершающий NUL.")
    payload = data[:-1]
    if b"\x00" in payload:
        raise TextError("Внутри строки найден NUL или несколько завершающих NUL.")
    return payload


def decode_cstring(data: bytes, encoding: str) -> str:
    """Decode one canonical NUL-terminated cstring using a strict codec.

    Empty content (``b"\\0"``) is valid. Missing terminators, embedded NUL,
    unknown encodings, invalid byte sequences and controls other than TAB/CR/LF
    raise ``TextError``. Original text is returned without normalization.
    """
    payload = _cstring_payload(data)
    if not isinstance(encoding, str) or not encoding:
        raise TextError("Не указана исходная кодировка строки.")
    try:
        text = payload.decode(encoding, errors="strict")
    except (UnicodeError, LookupError) as error:
        raise TextError(f"Строка не декодируется строго как {encoding}: {error}") from error
    _validate_characters(text, "Исходный текст")
    return text


def _looks_technical(text: str) -> bool:
    """Recognize entire identifiers/resources, not words occurring in prose."""
    if "_" in text and _IDENTIFIER.fullmatch(text):
        return True
    if _HEX_IDENTIFIER.fullmatch(text) or _URL.fullmatch(text):
        return True
    # A quoted filename/path may itself be the complete field value.
    candidate = text
    if len(candidate) >= 2 and candidate[0] == candidate[-1] and candidate[0] in "\"'":
        candidate = candidate[1:-1]
    if any(character in candidate for character in "\r\n\t"):
        return False
    if _DRIVE_PATH.match(candidate) or candidate.startswith(("\\\\", "//", "./", "../", ".\\", "..\\")):
        return True
    if _RESOURCE_ROOT.match(candidate):
        # Whole paths contain no prose delimiters; separators and filenames
        # containing spaces are allowed. A final full stop signals prose.
        return not candidate.endswith((".", "!", "?")) and not any(
            character in candidate for character in "<>|"
        )
    has_space = any(character.isspace() for character in candidate)
    if not has_space and _RESOURCE_EXTENSION.search(candidate):
        return True
    # Relative resource paths with spaces in a leaf filename are still paths.
    # Requiring a single-word first component avoids "Open folder/file.dds".
    if _RESOURCE_EXTENSION.search(candidate) and ("/" in candidate or "\\" in candidate):
        first_component = re.split(r"[/\\]", candidate, maxsplit=1)[0]
        return bool(first_component) and not any(ch.isspace() for ch in first_component)
    # Unknown extensions are not a reason to translate unambiguous directory
    # paths. Slash-separated ordinary alternatives (e.g. "Yes/No") are left
    # alone unless they have an explicit path prefix or resource extension.
    return False


def classify_source(text: str, skip_technical: bool = True) -> str:
    """Classify as english/russian/no_latin/empty/technical, heuristically.

    Any Cyrillic character makes a string ``russian``, including mixed text.
    ``english`` only means that ASCII Latin letters occur outside protected
    markup/placeholders: French names and other Latin-script languages cannot
    reliably be distinguished here.
    Uppercase natural names such as ``POWER ARMOR`` remain candidates.
    """
    _require_text(text, "Исходный текст")
    if not text.strip():
        return "empty"
    if _CYRILLIC.search(text):
        return "russian"
    if skip_technical and _looks_technical(text.strip()):
        return "technical"
    # A field such as <font=1>123</font> contains no English display text.
    # Likewise, a field consisting solely of %s or {player_name} has nothing
    # translatable while its protected contents must remain exact.
    visible_text = _PROTECTED.sub(" ", text)
    if _LATIN.search(visible_text):
        return "english"
    return "no_latin"


def protected_tokens(text: str) -> list[str]:
    """Return exact tokens in their shared original order.

    Covers FNV/NVSE percent formats, common printf forms, brace placeholders,
    XML-style tags/entities, literal backslash escapes and actual TAB/CR/LF.
    Comparing the list protects positions relative to other protected tokens,
    including paragraph boundaries. Bare percentage signs are ordinary text.
    """
    _require_text(text, "Текст")
    return [match.group(0) for match in _PROTECTED.finditer(text)]


# Literal FNV dialogue directions and author notes verified in a real export
# error report. Deliberately exact allowlist: do not generalize to all <...>
# or {...}; unknown markup, substitutions and escapes remain protected.
_DIALOGUE_NOTES = frozenset({
    '<Attack>',
    '<Buzzing and clicking noises>',
    '<Clearing throat>',
    '<Cough>',
    '<Dialing & Beeps>',
    '<Give 100 caps>',
    '<Give purified water>',
    '<Growl>',
    '<Growling>',
    '<Growls>',
    '<He deftly dodges your punch>',
    '<He easily escapes your grasp>',
    '<He leans in>',
    '<He points it out on your map>',
    '<He points out the spot on your map>',
    '<Kick him in the head>',
    '<Knocking>',
    '<Lie>',
    '<Microphone Dropping>',
    '<Pay 1,250 caps>',
    '<Pay 100 Caps>',
    '<Pay 100 caps>',
    '<Pay 150 caps>',
    '<Pay 200 Caps>',
    '<Pay 200 caps>',
    '<Pay 25 caps>',
    '<Pay 300 caps>',
    '<Pay 400 Caps>',
    '<Pay 5000>',
    '<Pay 750 caps>',
    '<Pay Caps>',
    '<Portuguese>',
    '<Proud Growl>',
    '<Quacks>',
    '<Sarcastic>',
    '<Show Paper>',
    '<Show Processor>',
    '<Show Receipt>',
    '<Show ear>',
    '<Take Gun>',
    '<Threaten>',
    '<Translate>',
    '<Translated>',
    '<Whisper>',
    '<Wood Cracking>',
    '<blah blah>',
    '<bzzt>',
    '<cough.>',
    '<cough>',
    '<dummied out, altered comments directly>',
    '<exploding sound>',
    '<grunt>',
    '<pthhht!>',
    '<sigh>',
    '<sighs>',
    '<static>',
    "{Looking at the player's injuries}",
    "{My daughter! They've taken her!}",
    '{Pauses as he realises}',
    '{Please help. Those men. They took my daughter.}',
    '{Please, hurry back}',
    '{Por favor. Aqueles homens. Eles levaram minha filha.}',
    '{Repair skill of 80 or higher required}',
    "{Try to convince Caesar of the Brotherhood's usefulness.}",
    '{You son of a bitch!}',
    "{exulting - you won lottery - you weren't killed}",
    '{laugh, slightly maniacal}',
    '{sighing, sad}',
    '{sighs with resignation}',
})


def _localized_note(original: str, candidate: str) -> bool:
    """Accept unchanged notes or simple Cyrillic prose in the same delimiters.

    No attributes, nested braces, percent formats, entities, or escapes can
    be swallowed by this exception. Angle notes rewritten as plain text or
    Cyrillic brackets may not be captured by _PROTECTED at all.
    """
    if candidate == original:
        return True
    if not (candidate.startswith(original[0]) and candidate.endswith(original[-1])):
        return False
    body = candidate[1:-1]
    return bool(_CYRILLIC.search(body)) and bool(re.fullmatch(
        r"[A-Za-zА-Яа-яЁё0-9 .,!?;:()'’\"«»—–-]+", body
    ))


def _compatible_tokens(source: list[str], translated: list[str]) -> bool:
    """Match every hard token in order; permit only listed prose notes to vary.

    Optional notes may be localized, moved into ordinary visible text, or
    omitted. Ambiguities are explored without dropping any actual hard token.
    """
    if source == translated:
        return True
    if not any(t in _DIALOGUE_NOTES for t in source):
        return False
    positions = {0}
    for token in source:
        next_positions = set()
        for i in positions:
            if token in _DIALOGUE_NOTES:
                next_positions.add(i)
                if i < len(translated) and _localized_note(token, translated[i]):
                    next_positions.add(i + 1)
            elif i < len(translated) and token == translated[i]:
                next_positions.add(i + 1)
        if not next_positions:
            return False
        positions = next_positions
    return len(translated) in positions


def _short_token(token: str | None) -> str:
    if token is None:
        return "<нет>"
    value = repr(token)
    return value if len(value) <= 100 else value[:97] + "..."


def encode_translation(
    source: str,
    translation: str,
    original: bytes,
    maximum_bytes: int = 1048576,
) -> bytes:
    """Validate and encode a translation as Windows-1251 plus one NUL.

    ``maximum_bytes`` includes the terminating NUL. The caller must already
    have verified that ``source`` is the decoded original field under its
    selected source encoding; the original byte shape and control sequences
    are checked again here. Translations need not contain Cyrillic.
    """
    _require_text(source, "Исходный текст")
    _require_text(translation, "Перевод")
    if type(maximum_bytes) is not int or maximum_bytes < 1:
        raise TextError("maximum_bytes должен быть положительным целым числом.")
    payload = _cstring_payload(original)
    _validate_characters(source, "Исходный текст")
    _validate_characters(translation, "Перевод")

    # ASCII control bytes have the same meaning in supported single-byte
    # encodings and UTF-8. Do not silently normalize CRLF into LF.
    raw_controls = [token.decode("ascii") for token in _RAW_CONTROL_SEQUENCE.findall(payload)]
    if raw_controls != _CONTROL_SEQUENCE.findall(source):
        raise TextError("Переносы строк или табуляция source не совпадают с исходными байтами.")

    source_tokens = protected_tokens(source)
    translated_tokens = protected_tokens(translation)
    if not _compatible_tokens(source_tokens, translated_tokens):
        first_difference = 0
        while (
            first_difference < min(len(source_tokens), len(translated_tokens))
            and source_tokens[first_difference] == translated_tokens[first_difference]
        ):
            first_difference += 1
        expected = source_tokens[first_difference] if first_difference < len(source_tokens) else None
        received = translated_tokens[first_difference] if first_difference < len(translated_tokens) else None
        raise TextError(
            "Изменён порядок или состав защищённых токенов "
            f"(позиция {first_difference}): ожидалось {_short_token(expected)}, "
            f"получено {_short_token(received)}."
        )

    try:
        encoded = translation.encode("cp1251", errors="strict") + b"\x00"
    except UnicodeError as error:
        raise TextError(
            "Перевод содержит символы, которых нет в Windows-1251; "
            "исправьте их явно, автоматическая замена отключена. " + str(error)
        ) from error
    if len(encoded) > maximum_bytes:
        raise TextError(
            f"Перевод занимает {len(encoded)} байт с NUL, предел — {maximum_bytes}."
        )
    return encoded
