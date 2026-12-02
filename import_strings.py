"""Rebuild translated.json from positional, ID-free UTF-8 text batches."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from export_strings import (
    ROOT, VERSION, MAP_NAME, OLD_ID, NUMBER_PREFIX, atomic_write, escape_line,
    load_source, physical_lines, save_json, sha, text_bytes, unescape_line,
)
from fnv_text import encode_translation, protected_tokens


def load_map(root: Path, doc: dict, source_hash: str) -> dict:
    path = root / MAP_NAME
    if not path.is_file():
        raise ValueError(f'Нет {MAP_NAME}. Запустите новый ExportStrings.bat.')
    m = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(m, dict) or m.get('version') != VERSION:
        raise ValueError('Несовместимая версия карты строк. Выполните новый экспорт.')
    if m.get('source_sha256') != source_hash or m.get('export_id') != doc.get('export_id'):
        raise ValueError('untranslated.json изменился после экспорта строк. Не смешивайте разные экспорты.')
    by_id = {r['id']: r['source'] for r in doc['strings']}
    seen, seen_source = set(), set()
    groups = m.get('groups')
    if not isinstance(groups, list):
        raise ValueError('Повреждена карта групп')
    for g in groups:
        if not isinstance(g, dict) or not isinstance(g.get('source'), str) or not isinstance(g.get('ids'), list) or not g['ids']:
            raise ValueError('Повреждена группа строк')
        if g['source'] in seen_source:
            raise ValueError('Повтор исходной строки в карте')
        seen_source.add(g['source'])
        for k in g['ids']:
            if not isinstance(k, str) or k in seen or k not in by_id or by_id[k] != g['source']:
                raise ValueError('Карта ID не соответствует оригиналу')
            seen.add(k)
    filtered = m.get('filtered_ids')
    if not isinstance(filtered, list) or any(not isinstance(k, str) or k not in by_id for k in filtered):
        raise ValueError('Повреждён список исключений')
    if len(set(filtered)) != len(filtered) or seen & set(filtered) or seen | set(filtered) != set(by_id):
        raise ValueError('Карта строк и исключения не покрывают оригинал без пересечений')
    lines = [escape_line(g['source']) for g in groups]
    if sha(text_bytes(lines)) != m.get('full_sha256'):
        raise ValueError('Порядок строк в карте повреждён')
    if not isinstance(m.get('batches'), list):
        raise ValueError('Нет карты частей')
    pos = 0
    for n, b in enumerate(m['batches'], 1):
        if not isinstance(b, dict) or b.get('name') != f'part_{n:04d}.txt' or type(b.get('start')) is not int or type(b.get('end')) is not int:
            raise ValueError('Повреждена карта частей')
        if b['start'] != pos or not pos < b['end'] <= len(lines):
            raise ValueError('Повреждены границы частей')
        if sha(text_bytes(lines[pos:b['end']])) != b.get('sha256'):
            raise ValueError('Повреждена контрольная сумма части')
        pos = b['end']
    if pos != len(lines):
        raise ValueError('Карта частей не покрывает все строки')
    return m


def verify_source_file(path: Path, expected: str) -> None:
    if sha(text_bytes(physical_lines(path))) != expected:
        raise ValueError(f'{path.name}: исходный TXT был изменён. Восстановите его повторным ExportStrings.bat.')


def read_translations(path: Path, groups: list[dict], start: int, end: int) -> tuple[dict[int, str], list[str]]:
    lines = physical_lines(path)
    expected = end - start
    if len(lines) != expected:
        return {}, [f'{path.name}: ожидалось {expected} строк, получено {len(lines)}. Вся часть отклонена.']
    values, errors = {}, []
    for offset, line in enumerate(lines):
        group = groups[start + offset]
        source = group['source']
        try:
            if not line.strip():
                raise ValueError('Пустая строка запрещена: если перевод не нужен, повторите оригинал')
            if OLD_ID.match(line):
                raise ValueError('Старый формат с ID не поддерживается; нужен новый TXT без ID')
            if line.lstrip().startswith('```') and not escape_line(source).lstrip().startswith('```'):
                raise ValueError('Markdown-ограждение не должно попадать в файл перевода')
            if NUMBER_PREFIX.match(line) and not NUMBER_PREFIX.match(escape_line(source)):
                raise ValueError('Добавлена нумерация или маркер списка')
            t = unescape_line(line)
            if not t.strip():
                raise ValueError('Перевод пуст')
            # Unchanged entries are intentionally left alone by the plugin importer;
            # no re-encoding is needed (including original CP1252 names).
            if t != source:
                encode_translation(source, t, source.encode('utf-8') + b'\0')
            values[start + offset] = t
        except (ValueError, UnicodeError) as exc:
            errors.append(f'{path.name}:{offset + 1}: {exc}\n  Исходник: {escape_line(source)[:240]}')
    return values, errors


def import_strings(root: Path, require_complete: bool = False) -> dict:
    doc, source_hash = load_source(root)
    m = load_map(root, doc, source_hash)
    groups = m['groups']
    full = root / 'translated_string.txt'
    parts = sorted((root / 'translated_batches').glob('*.txt'))
    if full.exists() and parts:
        raise ValueError('Используйте либо translated_string.txt, либо translated_batches, но не оба одновременно.')
    if not full.exists() and not parts:
        raise ValueError('Нет translated_string.txt или translated_batches/part_XXXX.txt')
    values: dict[int, str] = {}
    errors = []
    if full.exists():
        verify_source_file(root / 'untranslated_string.txt', m['full_sha256'])
        values, errors = read_translations(full, groups, 0, len(groups))
    else:
        by_name = {b['name']: b for b in m['batches']}
        for path in parts:
            if path.name not in by_name:
                errors.append(f'{path.name}: нет такой части в карте текущего экспорта')
                continue
            b = by_name[path.name]
            try:
                verify_source_file(root / 'string_batches' / b['name'], b['sha256'])
                v, e = read_translations(path, groups, b['start'], b['end'])
                values.update(v)
                errors.extend(e)
            except (OSError, ValueError, UnicodeError) as exc:
                errors.append(f'{path.name}: {exc}')
    missing = [i for i in range(len(groups)) if i not in values]
    if require_complete and missing:
        errors.append(f'Не переведено частей/строк: {len(missing)}; режим --require-complete')
    atomic_write(root / 'strings_import_errors.txt', text_bytes(errors))
    if errors:
        raise ValueError(f'Ошибок: {len(errors)}. Смотрите strings_import_errors.txt. translated.json не изменён.')
    # Report relaxed dialogue-note checks for manual linguistic review.
    # The translated input is not rewritten.
    notes_review = [
        {'line': i + 1, 'source': groups[i]['source'], 'translation': t}
        for i, t in sorted(values.items())
        if t != groups[i]['source'] and protected_tokens(groups[i]['source']) != protected_tokens(t)
    ]
    save_json(root / 'strings_annotation_review.json', notes_review)
    by_id = {}
    unchanged = 0
    for i, t in values.items():
        if t == groups[i]['source']:
            unchanged += 1
        else:
            by_id.update({k: t for k in groups[i]['ids']})
    for r in doc['strings']:
        if r['id'] in by_id:
            r['translation'] = by_id[r['id']]
    missing_set = set(missing)
    missing_parts = [b['name'] for b in m['batches'] if any(i in missing_set for i in range(b['start'], b['end']))]
    atomic_write(root / 'missing_strings.txt', text_bytes([escape_line(groups[i]['source']) for i in missing]))
    atomic_write(root / 'missing_batches.txt', text_bytes(missing_parts))
    target = root / 'translated.json'
    if target.exists():
        atomic_write(root / '.fnv_strings' / 'translated.previous.json', target.read_bytes())
    save_json(target, doc)
    report = {'unique_total': len(groups), 'unique_processed': len(values), 'unique_changed': len(values) - unchanged,
              'unique_unchanged': unchanged, 'records_changed': len(by_id), 'unique_missing': len(missing),
              'missing_batches': missing_parts, 'filtered_records': len(m['filtered_ids']),
              'annotations_for_review': len(notes_review),
              'notice': 'Позиционное сопоставление проверяет число строк, но не может гарантировать правильный порядок при совпадающем числе строк.'}
    save_json(root / 'strings_import_report.json', report)
    return report


def main():
    p = argparse.ArgumentParser(description='Сборка translated.json из TXT без ID')
    p.add_argument('--require-complete', action='store_true', help='отклонить неполный набор частей')
    a = p.parse_args()
    try:
        r = import_strings(ROOT, a.require_complete)
        print(f"Обработано: {r['unique_processed']}/{r['unique_total']}; переведено уникальных: {r['unique_changed']}; заполнено записей: {r['records_changed']}; оставлено оригиналов: {r['unique_unchanged']}; ещё не обработано: {r['unique_missing']}")
        print(f"Текстовые ремарки с изменёнными скобками: {r['annotations_for_review']}; strings_annotation_review.json")
        print('Готово: translated.json. Для применения к ESP/ESM отдельно запустите Import.bat.')
        print('Сохраняйте переведённые части. Совпадение числа строк не доказывает совпадение порядка.')
    except (OSError, ValueError, UnicodeError) as exc:
        print('ОШИБКА:', exc, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
