"""Extract unique player-facing text without sending identifiers to the translator."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path

from fnv_text import classify_source

ROOT = Path(__file__).resolve().parent
VERSION = 2
MAP_NAME = '.fnv_strings/map.json'
TOKEN = re.compile(r'[A-Za-z][A-Za-z0-9_]*\Z')
CAMEL = re.compile(r'(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])')
DIGIT_END = re.compile(r'\d+[A-Z]?\Z')
ID_MARKER = re.compile(r'(?:Line|Topic|Top|Quest|Stage|Scene|Greeting|Response|Dialog(?:ue)?|Script|Trigger|Marker|Dummy|Test|Debug|Ref|NPC|Actor|Prompt|Objective|Faction|Activator)(?:[A-Z]|\d|$)')
NUMBER_PREFIX = re.compile(r'^\s*(?:\d+[.):](?:\s+|$)|[-*]\s+)')
OLD_ID = re.compile(r'^[a-fA-F0-9]{20}\t')


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.' + path.name + '.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def save_json(path: Path, obj: object) -> None:
    atomic_write(path, (json.dumps(obj, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))


def escape_line(text: str) -> str:
    # No JSON quotes; double backslashes to distinguish actual newlines from literal \n.
    return text.replace('\\', '\\\\').replace('\r', '\\r').replace('\n', '\\n').replace('\t', '\\t')


def unescape_line(line: str) -> str:
    result = []
    i = 0
    replacements = {'\\': '\\', 'r': '\r', 'n': '\n', 't': '\t'}
    while i < len(line):
        ch = line[i]
        if ch in '\r\n\t':
            raise ValueError('Неэкранированный перенос строки или TAB')
        if ch == '\\':
            if i + 1 == len(line) or line[i + 1] not in replacements:
                raise ValueError('Неизвестная escape-последовательность; сохраняйте \\\\, \\n, \\r, \\t')
            result.append(replacements[line[i + 1]])
            i += 2
        else:
            result.append(ch)
            i += 1
    return ''.join(result)


def text_bytes(lines: list[str]) -> bytes:
    return ('\n'.join(lines) + ('\n' if lines else '')).encode('utf-8')


def physical_lines(path: Path) -> list[str]:
    # CRLF/LF are file-level separators. Blank physical lines are NOT discarded.
    text = path.read_bytes().decode('utf-8-sig').replace('\r\n', '\n')
    if '\r' in text:
        raise ValueError(f'{path.name}: неожиданный CR; используйте \\r внутри текста')
    if text.endswith('\n'):
        text = text[:-1]
        return text.split('\n')
    return text.split('\n') if text else []


def load_source(root: Path = ROOT) -> tuple[dict, str]:
    raw = (root / 'untranslated.json').read_bytes()
    doc = json.loads(raw.decode('utf-8-sig'))
    if not isinstance(doc, dict) or not isinstance(doc.get('strings'), list):
        raise ValueError('untranslated.json: ожидается объект с массивом strings')
    seen = set()
    for r in doc['strings']:
        if not isinstance(r, dict) or not isinstance(r.get('id'), str) or not isinstance(r.get('source'), str):
            raise ValueError('untranslated.json: некорректная запись id/source')
        if not r['id'] or r['id'] in seen:
            raise ValueError('untranslated.json: пустой или повторный id')
        seen.add(r['id'])
    return doc, sha(raw)


def read_overrides(path: Path) -> set[str]:
    if not path.exists():
        return set()
    return {unescape_line(line) for line in physical_lines(path) if line.strip() and not line.startswith('#')}


def technical_reason(row: dict) -> str | None:
    source = row['source']
    s = source.strip()
    classification = classify_source(source)
    if classification != 'english':
        return classification
    if not TOKEN.fullmatch(s):
        return None
    typ = row.get('record_type')
    eid = row.get('editor_id')
    topic = typ == 'DIAL' and row.get('field') == 'FULL'
    transitions = len(CAMEL.findall(s))
    digit_end = bool(DIGIT_END.search(s))
    marker = bool(ID_MARKER.search(s))
    # Plain names matching EDID (e.g. Dog) are not enough to prove a technical ID.
    if isinstance(eid, str) and eid.casefold() == s.casefold():
        if transitions >= 2 or (topic and digit_end) or (marker and transitions >= 1) or '_' in s:
            return 'editor_id_match'
    if topic:
        if transitions >= 2 or (digit_end and transitions >= 1) or (marker and transitions >= 1) or re.fullmatch(r'[A-Z]{3,}\d+[A-Z]?', s):
            return 'dialogue_topic_identifier'
    # In other visible fields, require stronger evidence to avoid filtering
    # McCarran, Stimpak, NukaCola, 10mm, NCR, and ordinary English words.
    if (transitions >= 2 and (marker or digit_end)) or (transitions >= 1 and marker and digit_end and re.match(r'[A-Z]{3,}', s)):
        return 'compound_identifier'
    return None


def build_groups(doc: dict, keep: set[str], skip: set[str], keep_technical: bool = False):
    if keep & skip:
        raise ValueError('Одна и та же строка есть и в keep_strings.txt, и в skip_strings.txt')
    groups: dict[str, list[str]] = {}
    filtered = []
    for row in doc['strings']:
        source = row['source']
        reason = None
        if source in skip:
            reason = 'manual_skip'
        elif not source.strip():
            reason = 'empty'
        elif source not in keep:
            reason = technical_reason(row)
            if keep_technical and reason not in ('empty', 'russian', 'no_latin'):
                reason = None
        if reason:
            filtered.append({k: row.get(k) for k in ('id', 'plugin', 'form_id', 'record_type', 'field', 'editor_id', 'source')} | {'reason': reason})
            continue
        groups.setdefault(source, []).append(row['id'])
    return [{'source': s, 'ids': ids} for s, ids in groups.items()], filtered


def split_batches(groups: list[dict], chars: int, max_lines: int) -> list[dict]:
    batches = []
    start = 0
    size = 0
    for i, group in enumerate(groups):
        n = len(escape_line(group['source'])) + 1
        if i > start and (size + n > chars or i - start >= max_lines):
            batches.append({'name': f'part_{len(batches)+1:04d}.txt', 'start': start, 'end': i})
            start, size = i, 0
        size += n
    if len(groups) > start:
        batches.append({'name': f'part_{len(batches)+1:04d}.txt', 'start': start, 'end': len(groups)})
    return batches


def translation_files(root: Path) -> list[Path]:
    full = root / 'translated_string.txt'
    parts = root / 'translated_batches'
    return ([full] if full.exists() else []) + sorted(parts.glob('*.txt'))


def export(root: Path, chars: int = 8000, max_lines: int = 100, keep_technical: bool = False) -> dict:
    if chars < 100 or max_lines < 1:
        raise ValueError('--chars >= 100, --lines >= 1')
    doc, source_hash = load_source(root)
    keep, skip = (read_overrides(root / filename) for filename in ('keep_strings.txt', 'skip_strings.txt'))
    groups, filtered = build_groups(doc, keep, skip, keep_technical)
    lines = [escape_line(g['source']) for g in groups]
    batches = split_batches(groups, chars, max_lines)
    for batch in batches:
        batch['sha256'] = sha(text_bytes(lines[batch['start']:batch['end']]))
    manifest = {'version': VERSION, 'source_sha256': source_hash, 'export_id': doc.get('export_id'),
                'groups': groups, 'batches': batches, 'full_sha256': sha(text_bytes(lines)),
                'keep_technical': keep_technical, 'filtered_ids': [r['id'] for r in filtered]}
    # Refuse stale positional translations after any mapping change; same-map
    # re-export is safe and lets the user recover deleted input batches.
    old = root / MAP_NAME
    if translation_files(root):
        try:
            previous = json.loads(old.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            previous = None
        if previous != manifest:
            raise ValueError('Найдены старые translated_string.txt / translated_batches/*.txt. '
                             'Переместите их в отдельную папку перед новым экспортом: порядок строк мог измениться.')
    folder = root / 'string_batches'
    folder.mkdir(exist_ok=True)
    for f in folder.glob('part_*.txt'):
        f.unlink()
    for batch in batches:
        atomic_write(folder / batch['name'], text_bytes(lines[batch['start']:batch['end']]))
    atomic_write(root / 'untranslated_string.txt', text_bytes(lines))
    save_json(root / 'filtered_strings.json', {'notice': 'Эвристика. Для возврата строки впишите source в keep_strings.txt (с экранированием).', 'strings': filtered})
    unique_filtered = list(dict.fromkeys(r['source'] for r in filtered))
    atomic_write(root / 'filtered_strings.txt', text_bytes([escape_line(s) for s in unique_filtered]))
    (root / 'translated_batches').mkdir(exist_ok=True)
    save_json(old, manifest)
    report = {'original_records': len(doc['strings']), 'filtered_records': len(filtered),
              'filtered_unique': len(unique_filtered), 'filtered_reasons': dict(Counter(r['reason'] for r in filtered)),
              'unique_exported': len(groups), 'exported_records': sum(len(g['ids']) for g in groups),
              'batches': len(batches), 'source_json_bytes': (root / 'untranslated.json').stat().st_size,
              'text_bytes': len(text_bytes(lines)),
              'previous_format_same_strings_bytes': sum(22 + len(json.dumps(g['source'], ensure_ascii=False).encode('utf-8')) for g in groups),
              'oversize_strings': sum(len(line) + 1 > chars for line in lines)}
    save_json(root / 'strings_export_report.json', report)
    return report


def main():
    p = argparse.ArgumentParser(description='Экспорт строк без ID для перевода')
    p.add_argument('--chars', type=int, default=8000, help='максимум символов на часть (кроме длинной одиночной строки)')
    p.add_argument('--lines', type=int, default=100, help='максимум строк на часть')
    p.add_argument('--keep-technical', action='store_true', help='отключить эвристику технических строк')
    a = p.parse_args()
    try:
        r = export(ROOT, a.chars, a.lines, a.keep_technical)
        print(f"Записей в JSON: {r['original_records']}; отфильтровано: {r['filtered_records']}; уникальных строк: {r['unique_exported']}")
        print(f"Частей: {r['batches']}; чистый TXT: {r['text_bytes']:,} байт; прежний формат тех же строк: {r['previous_format_same_strings_bytes']:,} байт")
        print('Метаданные: .fnv_strings/map.json. Исключения: filtered_strings.txt / .json.')
        if r['oversize_strings']:
            print(f"Длинных одиночных строк, превышающих лимит части: {r['oversize_strings']}. Они не разбиваются.")
    except (OSError, ValueError, UnicodeError) as exc:
        print('ОШИБКА:', exc, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
