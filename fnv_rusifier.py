#!/usr/bin/env python3
"""Offline, conservative bulk text export/import for Fallout: New Vegas.

Only field_descriptors() approved text payloads can be modified. Translation JSON
is untrusted input: record addresses and original hashes come from the separate
export state, never from that JSON. No third-party Python packages are needed.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile

from fnv_binary import ParseError, Plugin
from fnv_discovery import (DiscoveryError, canonical_form, discover, exclusion_reason,
                           plugin_name, read_user_exclusions, record_index)
from fnv_exclusions import discover_translation_exclusions, UNRESOLVED_TRANSLATIONS_PREFIX
from fnv_fields import COVERAGE_LIMITATIONS, SCHEMA_SOURCES, field_descriptors
from fnv_text import TextError, classify_source, decode_cstring, encode_translation

VERSION = '1.0.2'
FORMAT = 'fnv-rusifier/v1'
ROOT = Path(__file__).resolve().parent
MAX_JSON_BYTES = 512 * 1024 * 1024
DELETED = 0x20
IGNORED = 0x1000
SCRIPT_COMMANDS = re.compile(
    r'\b(MessageBoxEx|MessageEx|MessageBox|Message|SetUIString(?:Ex)?)\s+"([^"\r\n]*)"',
    re.IGNORECASE)


class ToolError(ValueError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def stamp() -> str:
    return datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8]


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_hash(path: Path) -> str:
    result = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(chunk)
    return result.hexdigest()


def unique_object(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ToolError('Повторяющийся ключ JSON: ' + key)
        result[key] = value
    return result


def read_json(path: Path) -> dict:
    if path.stat().st_size > MAX_JSON_BYTES:
        raise ToolError('JSON превышает допустимый размер: ' + str(path))
    with path.open('r', encoding='utf-8-sig') as stream:
        data = json.load(stream, object_pairs_hook=unique_object,
                         parse_constant=lambda x: (_ for _ in ()).throw(ToolError('Invalid JSON: ' + x)))
    if not isinstance(data, dict):
        raise ToolError('Верхний уровень JSON должен быть объектом: ' + str(path))
    return data


def atomic_write(path: Path, data: bytes, *, times: tuple[int, int] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name + '.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if times is not None:
            os.utime(temporary, ns=times)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def save_json(path: Path, value: dict | list) -> None:
    atomic_write(path, (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8'))


def load_config(path: Path) -> dict:
    config = read_json(path)
    defaults = {
        'game_path': r'C:\Games\Fallout New Vegas', 'plugins_file': None, 'loadorder_file': None, 'ini_file': None,
        'load_order_mode': 'timestamps', 'exclude_official_plugins': True,
        'excluded_plugins_file': 'excluded_plugins.txt', 'source_encoding': 'cp1251',
        'source_encoding_overrides': {}, 'winning_records_only': True,
        'auto_exclude_detected_translations': True, 'skip_technical_looking_text': True,
        'require_resolved_translations': True,
        'maximum_translation_bytes': 1048576,
    }
    config = defaults | config
    for key in ('exclude_official_plugins', 'winning_records_only',
                'auto_exclude_detected_translations', 'skip_technical_looking_text',
                'require_resolved_translations'):
        if not isinstance(config[key], bool):
            raise ToolError(key + ' должен быть true или false.')
    if config['source_encoding'] not in {'cp1251', 'cp1252', 'utf-8'}:
        raise ToolError('source_encoding: допустимы cp1251, cp1252, utf-8.')
    overrides = config['source_encoding_overrides']
    if not isinstance(overrides, dict):
        raise ToolError('source_encoding_overrides должен быть объектом.')
    config['source_encoding_overrides'] = {plugin_name(k).casefold(): v for k, v in overrides.items()}
    if any(v not in {'cp1251', 'cp1252', 'utf-8'} for v in overrides.values()):
        raise ToolError('Некорректная кодировка в source_encoding_overrides.')
    limit = config['maximum_translation_bytes']
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 16 * 1024 * 1024:
        raise ToolError('maximum_translation_bytes: требуется число от 1 до 16777216.')
    return config


def discover_from(config: dict, args: argparse.Namespace) -> dict:
    game = Path(getattr(args, 'game', None) or config['game_path'])
    active = getattr(args, 'plugins_file', None) or config.get('plugins_file')
    order = getattr(args, 'loadorder_file', None) or config.get('loadorder_file')
    ini = getattr(args, 'ini_file', None) or config.get('ini_file')
    return discover(game, Path(active) if active else None, Path(order) if order else None,
                    config['load_order_mode'], Path(ini) if ini else None)


def exclusions_for(config: dict, discovery: dict, work: Path) -> tuple[dict, list[str]]:
    warnings = []
    automatic = {}
    if config['auto_exclude_detected_translations']:
        inventory_file = work / 'known_translations.json'
        if not inventory_file.exists():
            raise ToolError('Отсутствует known_translations.json; восстановите его из архива.')
        automatic, warnings = discover_translation_exclusions(
            discovery['data_dir'], [p['name'] for p in discovery['plugins']], read_json(inventory_file))
    exclude_path = Path(config['excluded_plugins_file'])
    if not exclude_path.is_absolute():
        exclude_path = work / exclude_path
    patterns = read_user_exclusions(exclude_path)
    reasons = {p['name']: exclusion_reason(p['name'], patterns,
                                          config['exclude_official_plugins'], automatic)
               for p in discovery['plugins']}
    unresolved = [message for message in warnings if message.startswith(UNRESOLVED_TRANSLATIONS_PREFIX)]
    if unresolved and config['require_resolved_translations']:
        save_json(work / 'exclusion_review.json', {
            'status': 'blocked_until_translation_exclusions_are_resolved',
            'active_plugins': [p['name'] for p in discovery['plugins']],
            'resolved_exclusions': {name: why for name, why in reasons.items() if why},
            'warnings': warnings,
            'next_step': 'Укажите нужные ESP/ESM в excluded_plugins.txt. Для полностью ручного '
                         'списка затем задайте auto_exclude_detected_translations=false в config.json.',
        })
        raise ToolError('Не все известные русификаторы удалось сопоставить с файлами. '
                        'Экспорт/импорт остановлен, чтобы не включить их по ошибке. '
                        'Смотрите exclusion_review.json и excluded_plugins.txt.')
    return {name: why for name, why in reasons.items() if why}, warnings


def editor_id(record) -> str:
    for sub in record.subrecords:
        if sub.signature == 'EDID':
            return sub.data.rstrip(b'\0').decode('ascii', errors='backslashreplace')
    return ''


def identifier(name: str, record, sub_index: int, data: bytes) -> str:
    key = f'{name.casefold()}\0{record.index}\0{record.form_id:08X}\0{sub_index}\0'.encode('utf-8')
    return hashlib.sha256(key + data).hexdigest()


def scan_script_text(plugin: str, record, encoding: str) -> list[dict]:
    result = []
    for sub in record.subrecords:
        if sub.signature != 'SCTX':
            continue
        source = sub.data.rstrip(b'\0').decode(encoding, errors='replace')
        for number, line in enumerate(source.splitlines(), 1):
            if line.lstrip().startswith(';'):
                continue
            for match in SCRIPT_COMMANDS.finditer(line):
                if classify_source(match.group(2)) != 'english':
                    continue
                result.append({'plugin': plugin, 'form_id': f'{record.form_id:08X}',
                               'record_type': record.signature, 'editor_id': editor_id(record),
                               'line': number, 'command': match.group(1), 'source': match.group(2),
                               'editable': False, 'reason': 'Текст внутри скрипта; SCDA не изменяется.'})
    return result


def archive_previous(path: Path, work: Path) -> None:
    if path.exists():
        old = work / 'history' / (stamp() + '-' + path.name)
        old.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, old)


def export_project(config: dict, args: argparse.Namespace, work: Path) -> dict:
    discovery = discover_from(config, args)
    exclusions, exclude_warnings = exclusions_for(config, discovery, work)
    warnings = discovery['warnings'] + exclude_warnings
    export_id = uuid.uuid4().hex
    rows, script_rows, metadata, report_plugins = [], [], [], []
    winners = {}
    totals = Counter()
    print(f'Найдено активных плагинов с зависимостями: {len(discovery["plugins"])}', flush=True)
    for index, info in enumerate(discovery['plugins'], 1):
        name, path = info['name'], info['path']
        before = path.stat()
        excluded = name in exclusions
        print(f'[{index}/{len(discovery["plugins"])}] {name}' + (' — исключён' if excluded else ''), flush=True)
        item = {'name': name, 'sha256': '', 'size': before.st_size,
                'mtime_ns': before.st_mtime_ns, 'masters': info['masters'], 'excluded': excluded}
        counts = Counter()
        if excluded:
            headers = record_index(path)
            item['sha256'] = file_hash(path)
            for ri, (tag, form_id, flags) in enumerate(headers):
                if tag == 'TES4' or flags & IGNORED:
                    continue
                if (form_id >> 24) > len(info['masters']):
                    counts['hitme_formids_mapped_to_self'] += 1
                key = canonical_form(name, info['masters'], form_id)
                winners[key] = (name, ri)
            counts['records_indexed_only'] = len(headers)
        else:
            data = path.read_bytes()
            try:
                plugin = Plugin.from_bytes(data)
            except ParseError as exc:
                raise ToolError(f'{name}: {exc}') from exc
            item['sha256'] = digest(data)
            if plugin.to_bytes() != data:
                raise ToolError(name + ': lossless проверка не пройдена.')
            header_warning = plugin.header_count_warning()
            if header_warning:
                warnings.append(name + ': ' + str(header_warning))
            encoding = config['source_encoding_overrides'].get(name.casefold(), config['source_encoding'])
            item['source_encoding'] = encoding
            local_forms = set()
            for record in plugin.records:
                if record.signature == 'TES4':
                    continue
                if record.flags & IGNORED:
                    counts['ignored_records_skipped'] += 1
                    continue
                if (record.form_id >> 24) > len(info['masters']):
                    counts['hitme_formids_mapped_to_self'] += 1
                key = canonical_form(name, info['masters'], record.form_id)
                if key in local_forms:
                    raise ToolError(f'{name}: повторный FormID {record.form_id:08X}; экспорт остановлен.')
                local_forms.add(key)
                winners[key] = (name, record.index)
                counts['records_parsed'] += 1
                if record.flags & DELETED:
                    counts['deleted_records_skipped'] += 1
                    continue
                if any(sub.signature == 'SCDA' for sub in record.subrecords):
                    counts['records_with_compiled_scripts'] += 1
                    script_rows.extend(scan_script_text(name, record, encoding))
                descriptors = field_descriptors(record)
                occurrences = Counter()
                for si, sub in enumerate(record.subrecords):
                    occurrence = occurrences[sub.signature]
                    occurrences[sub.signature] += 1
                    if si not in descriptors:
                        continue
                    counts['text_fields_seen'] += 1
                    try:
                        source = decode_cstring(sub.data, encoding)
                    except (TextError, UnicodeError) as exc:
                        counts['invalid_text_fields_skipped'] += 1
                        warnings.append(f'{name} {record.form_id:08X}/{sub.signature}[{occurrence}]: {exc}')
                        continue
                    classification = classify_source(source, config['skip_technical_looking_text'])
                    if classification != 'english':
                        counts[classification + '_fields_skipped'] += 1
                        continue
                    descriptor = descriptors[si]
                    rows.append({
                        'id': identifier(name, record, si, sub.data), 'plugin': name,
                        'form_id': f'{record.form_id:08X}', 'canonical_form': key,
                        'record_type': record.signature, 'record_index': record.index,
                        'editor_id': editor_id(record), 'field': sub.signature,
                        'field_index': si, 'field_occurrence': occurrence,
                        'kind': descriptor['kind'], 'label': descriptor['label'],
                        'context': descriptor.get('context', {}), 'group_path': list(record.group_path),
                        'source_encoding': encoding, 'source_bytes_sha256': digest(sub.data),
                        'source': source, 'translation': '',
                    })
                    counts['english_candidates'] += 1
            del plugin, data
        if counts['hitme_formids_mapped_to_self']:
            warnings.append(
                f'{name}: найдено {counts["hitme_formids_mapped_to_self"]} FormID с префиксом выше '
                'числа MAST (HITME). Для сопоставления записей используется текущий плагин; '
                'исходные FormID в файле не изменяются.'
            )
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ToolError(name + ': файл изменился во время экспорта. Закройте редакторы и повторите.')
        metadata.append(item)
        report_plugins.append({'plugin': name, 'excluded': excluded,
                               'exclusion_reasons': exclusions.get(name, []), 'counts': dict(counts)})
        totals.update(counts)
    if config['winning_records_only']:
        visible = [row for row in rows if winners[row['canonical_form']] == (row['plugin'], row['record_index'])]
        totals['overridden_fields_skipped'] = len(rows) - len(visible)
        rows = visible
    totals['exported_strings'] = len(rows)
    totals['script_text_candidates_not_editable'] = len(script_rows)
    row_counts = Counter(row['plugin'] for row in rows)
    for item in report_plugins:
        item['exported_strings'] = row_counts[item['plugin']]
    report = {
        'format': FORMAT, 'tool_version': VERSION, 'export_id': export_id, 'created_utc': now(),
        'game_path': str(discovery['game_path']), 'plugins_file': str(discovery['plugins_file']),
        'load_order_mode': discovery['order_mode'], 'active_plugins': [p['name'] for p in metadata],
        'counts': dict(totals), 'plugins': report_plugins, 'warnings': warnings,
        'coverage_limits': list(COVERAGE_LIMITATIONS) + [
            'Экспортирует только структурные текстовые поля. Скриптовый байткод не переводится.',
            'Внешние XML/INI/JSON/DLL/BSA, текстуры и аудио не изменяются.',
            'Наличие латинских букв — эвристика, а не доказательство английского языка.',
            'Кириллические и смешанные русско-английские строки пропускаются целиком.',
            'Проверка структуры и неизменности защищённых данных не заменяет запуск игры.',
        ], 'schema_sources': list(SCHEMA_SOURCES),
    }
    document = {'format': FORMAT, 'export_id': export_id, 'created_utc': report['created_utc'],
                'instructions': 'Заполняйте только translation. Сохраняйте id, export_id, подстановки и теги.',
                'strings': rows}
    state = {'format': FORMAT, 'export_id': export_id, 'game_path': str(discovery['game_path']),
             'created_utc': report['created_utc'], 'plugins_file': str(discovery['plugins_file']),
             'active_plugins': [p['name'] for p in metadata], 'plugins': metadata,
             'strings': rows, 'exclusions': exclusions,
             'config_fingerprint': digest(json.dumps(config, sort_keys=True).encode('utf-8'))}
    # State must exist before a document that refers to it becomes available.
    save_json(work / '.fnv_state' / (export_id + '.json'), state)
    target = Path(getattr(args, 'output', None) or work / 'untranslated.json')
    archive_previous(target, work)
    save_json(target, document)
    save_json(work / 'export_report.json', report)
    save_json(work / 'unhandled_script_text.json', {
        'export_id': export_id, 'editable': False,
        'notice': 'Только кандидаты из исходников SCTX. Список не полон; импорт не поддерживается.',
        'strings': script_rows,
    })
    exclusion_text = '# Фактически исключённые плагины; это отчёт, редактируйте excluded_plugins.txt.\n'
    for name, reasons in exclusions.items():
        exclusion_text += name + '\n' + ''.join('# ' + reason + '\n' for reason in reasons) + '\n'
    atomic_write(work / 'detected_exclusions.txt', exclusion_text.encode('utf-8'))
    print(f'Экспортировано {len(rows)} строк в {target}. Исключено плагинов: {len(exclusions)}.')
    if warnings:
        print(f'Предупреждений: {len(warnings)}. Смотрите export_report.json.')
    print('Текст из скриптов и внешних ресурсов не входит в импорт; подробности в отчёте.')
    return report


def ensure_closed() -> None:
    if os.name != 'nt':
        return
    result = subprocess.run(['tasklist', '/FO', 'CSV', '/NH'], capture_output=True, timeout=20)
    if result.returncode:
        raise ToolError('Не удалось проверить запущенные процессы. Импорт в Data остановлен.')
    output = result.stdout.decode('utf-8', errors='replace').casefold()
    names = ('falloutnv.exe', 'falloutnvng.exe', 'geck.exe', 'fnvedit.exe',
             'fnvedit64.exe', 'xedit.exe', 'xedit64.exe', 'vortex.exe')
    running = [name for name in names if ('"' + name + '"') in output]
    if running:
        raise ToolError('Перед записью закройте: ' + ', '.join(running))


@contextmanager
def project_lock(work: Path):
    lock = work / '.fnv-rusifier.lock'
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise ToolError('Есть .fnv-rusifier.lock. Дождитесь другого запуска; если он аварийно '
                        'завершился, проверьте backups и удалите lock вручную.') from exc
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(f'pid={os.getpid()}\ncreated_utc={now()}\n')
        yield
    finally:
        lock.unlink(missing_ok=True)


def load_translations(path: Path, work: Path) -> tuple[dict, dict[str, str]]:
    translated = read_json(path)
    export_id = translated.get('export_id')
    if not isinstance(export_id, str) or not re.fullmatch(r'[0-9a-f]{32}', export_id):
        raise ToolError('Отсутствует корректный export_id; используйте untranslated.json целиком.')
    state_file = work / '.fnv_state' / (export_id + '.json')
    if not state_file.is_file():
        raise ToolError('Не найден исходный экспорт .fnv_state/' + export_id + '.json')
    state = read_json(state_file)
    if state.get('format') != FORMAT or state.get('export_id') != export_id:
        raise ToolError('Неизвестный или повреждённый формат состояния экспорта.')
    known = {row['id']: row for row in state['strings']}
    if len(known) != len(state['strings']):
        raise ToolError('Повторяющиеся ID в состоянии экспорта.')
    rows = translated.get('strings')
    if not isinstance(rows, list):
        raise ToolError('translated.json должен содержать массив strings.')
    seen, changes = set(), {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('id'), str):
            raise ToolError('У строки отсутствует строковый id.')
        key = row['id']
        if key not in known:
            raise ToolError('Неизвестный ID строки: ' + key)
        if key in seen:
            raise ToolError('Повторяющийся ID строки: ' + key)
        seen.add(key)
        if 'source' in row and row['source'] != known[key]['source']:
            raise ToolError('Изменено исходное поле source у строки ' + key)
        translation = row.get('translation', '')
        if translation is None or translation == '':
            continue
        if not isinstance(translation, str) or not translation.strip():
            raise ToolError('translation должен содержать текст или пустую строку: ' + key)
        if translation != known[key]['source']:
            changes[key] = translation
    return state, changes


def check_snapshot(state: dict, discovery: dict) -> None:
    if Path(state['game_path']).resolve() != discovery['game_path']:
        raise ToolError('Экспорт сделан для другого пути игры. Выполните новый экспорт.')
    active = [p['name'].casefold() for p in discovery['plugins']]
    if active != [name.casefold() for name in state['active_plugins']]:
        raise ToolError('После экспорта изменились активные плагины или порядок загрузки. Нужен новый экспорт.')
    current = {p['name'].casefold(): p['path'] for p in discovery['plugins']}
    for item in state['plugins']:
        key = plugin_name(item['name']).casefold()
        if key not in current or file_hash(current[key]) != item['sha256']:
            raise ToolError(item['name'] + ': файл отличается от версии при экспорте. Нужен новый экспорт.')


def prepare_changes(state: dict, translations: dict[str, str], discovery: dict,
                    config: dict, exclusions: dict) -> list[dict]:
    requested = defaultdict(list)
    for row in state['strings']:
        if row['id'] in translations:
            requested[row['plugin']].append(row)
    excluded = {name.casefold() for name in exclusions}
    by_name = {p['name'].casefold(): p for p in discovery['plugins']}
    expected_hashes = {p['name'].casefold(): p['sha256'] for p in state['plugins']}
    prepared = []
    for name, rows in requested.items():
        plugin_name(name)
        if name.casefold() in excluded:
            raise ToolError(name + ': плагин теперь исключён. Уберите его переводы или выполните новый экспорт.')
        info = by_name[name.casefold()]
        original = info['path'].read_bytes()
        if digest(original) != expected_hashes[name.casefold()]:
            raise ToolError(name + ': файл изменился между проверкой и чтением. Нужен новый экспорт.')
        parser = Plugin.from_bytes(original)
        changes = {}
        for row in rows:
            ri, si = row['record_index'], row['field_index']
            try:
                record = parser.records[ri]
                sub = record.subrecords[si]
            except (IndexError, TypeError) as exc:
                raise ToolError('Повреждён адрес строки в .fnv_state: ' + row['id']) from exc
            if (record.form_id != int(row['form_id'], 16) or record.signature != row['record_type']
                    or sub.signature != row['field'] or digest(sub.data) != row['source_bytes_sha256']
                    or identifier(name, record, si, sub.data) != row['id']):
                raise ToolError('Адрес/оригинал строки не совпадает: ' + row['id'])
            if record.flags & (DELETED | IGNORED) or si not in field_descriptors(record):
                raise ToolError('Попытка изменить неразрешённое поле: ' + row['id'])
            source = decode_cstring(sub.data, row['source_encoding'])
            if source != row['source']:
                raise ToolError('Исходные байты не соответствуют source: ' + row['id'])
            try:
                replacement = encode_translation(source, translations[row['id']], sub.data,
                                                 config['maximum_translation_bytes'])
            except (TextError, UnicodeError) as exc:
                raise ToolError(f'{name} {row["form_id"]}/{row["field"]}: {exc}') from exc
            changes[(ri, si)] = replacement
        result = parser.to_bytes(changes)
        evidence = parser.verify_changed(result, changes)
        stat = info['path'].stat()
        prepared.append({'name': name, 'path': info['path'], 'original': original, 'result': result,
                         'changes': changes, 'evidence': evidence, 'original_sha256': digest(original),
                         'translated_sha256': digest(result), 'atime_ns': stat.st_atime_ns,
                         'mtime_ns': stat.st_mtime_ns})
    return prepared


def replace_checked(path: Path, expected_hash: str, data: bytes, times: tuple[int, int]) -> None:
    if file_hash(path) != expected_hash:
        raise ToolError(path.name + ': файл изменился перед записью. Применение остановлено.')
    # Replace the directory entry, never write through Vortex hardlinks.
    atomic_write(path, data, times=times)
    if file_hash(path) != digest(data):
        raise ToolError(path.name + ': записанный файл не прошёл SHA-256 проверку.')


def apply_prepared(prepared: list[dict], state: dict, work: Path, apply: bool) -> dict:
    run = stamp()
    output = work / 'output' / run
    backup = work / 'backups' / run
    (output / 'Data').mkdir(parents=True)
    (backup / 'Data').mkdir(parents=True)
    entries = []
    for item in prepared:
        times = (item['atime_ns'], item['mtime_ns'])
        atomic_write(output / 'Data' / item['name'], item['result'], times=times)
        atomic_write(backup / 'Data' / item['name'], item['original'], times=times)
        if file_hash(backup / 'Data' / item['name']) != item['original_sha256']:
            raise ToolError('Не прошла проверка резервной копии: ' + item['name'])
        # Verify materialized output, not merely the in-memory buffer.
        parsed = Plugin.from_bytes(item['original'])
        parsed.verify_changed((output / 'Data' / item['name']).read_bytes(), item['changes'])
        entries.append({key: item[key] for key in ('name', 'original_sha256', 'translated_sha256',
                                                   'atime_ns', 'mtime_ns')})
    manifest = {'format': 'fnv-rusifier-backup/v1', 'created_utc': now(), 'export_id': state['export_id'],
                'game_path': state['game_path'], 'status': 'prepared', 'files': entries}
    save_json(backup / 'manifest.json', manifest)
    zip_path = output / 'FNV_Russian_Translation.zip'
    with zipfile.ZipFile(zip_path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for item in prepared:
            archive.write(output / 'Data' / item['name'], arcname=item['name'])
    with zipfile.ZipFile(zip_path) as archive:
        if archive.testzip() is not None:
            raise ToolError('Не прошла проверка архива переводов.')
    if apply:
        ensure_closed()
        manifest['status'] = 'applying'
        save_json(backup / 'manifest.json', manifest)
        written = []
        try:
            for item in prepared:
                # Include this entry before replace: post-write errors must also roll it back.
                written.append(item)
                replace_checked(item['path'], item['original_sha256'], item['result'],
                                (item['atime_ns'], item['mtime_ns']))
            manifest['status'] = 'applied'
            save_json(backup / 'manifest.json', manifest)
        except BaseException as exc:
            rollback_errors = []
            for item in reversed(written):
                try:
                    current = file_hash(item['path'])
                    if current == item['original_sha256']:
                        continue
                    if current != item['translated_sha256']:
                        raise ToolError('Файл изменён другим процессом; автоматический откат не перезаписывает его.')
                    atomic_write(item['path'], item['original'], times=(item['atime_ns'], item['mtime_ns']))
                    if file_hash(item['path']) != item['original_sha256']:
                        raise ToolError('Проверка отката не пройдена.')
                except BaseException as error:
                    rollback_errors.append(item['name'] + ': ' + str(error))
            manifest['status'] = 'rollback_incomplete' if rollback_errors else 'rolled_back'
            manifest['error'] = str(exc)
            manifest['rollback_errors'] = rollback_errors
            save_json(backup / 'manifest.json', manifest)
            if rollback_errors:
                raise ToolError(f'Частичный откат. Оригиналы: {backup}. ' + '; '.join(rollback_errors)) from exc
            raise ToolError('Применение не завершилось; внесённые изменения отменены: ' + str(exc)) from exc
    else:
        manifest['status'] = 'staged_only'
        save_json(backup / 'manifest.json', manifest)
    report = {'format': FORMAT, 'export_id': state['export_id'], 'created_utc': now(),
              'applied': apply, 'backup': str(backup), 'output': str(output), 'vortex_zip': str(zip_path),
              'changed_plugins': len(prepared), 'translated_strings': sum(len(p['changes']) for p in prepared),
              'files': [{'name': p['name'], 'changes': len(p['changes']), 'verification': p['evidence'],
                         'original_sha256': p['original_sha256'], 'translated_sha256': p['translated_sha256']}
                        for p in prepared]}
    save_json(work / 'import_report.json', report)
    save_json(output / 'import_report.json', report)
    print(f'Проверено и переведено плагинов: {len(prepared)}; строк: {report["translated_strings"]}.')
    print('Изменения применены к Data.' if apply else 'Созданы переведённые копии; Data не изменена.')
    print('Резервная копия: ' + str(backup))
    print('Архив для постоянной установки через Vortex: ' + str(zip_path))
    if apply:
        print('Следующий deploy Vortex может вернуть исходные файлы. Установите ZIP как мод после оригиналов.')
    return report


def import_project(config: dict, args: argparse.Namespace, work: Path) -> dict:
    state, translations = load_translations(Path(args.input or work / 'translated.json'), work)
    if not translations:
        print('Заполненных переводов нет. Ничего не изменено.')
        return {'changed_plugins': 0, 'translated_strings': 0, 'applied': False}
    print(f'Заполненных изменений: {len(translations)} из {len(state["strings"])} экспортированных строк.')
    apply = args.apply and not args.dry_run
    if apply:
        ensure_closed()
    discovery = discover_from(config, args)
    check_snapshot(state, discovery)
    exclusions, warnings = exclusions_for(config, discovery, work)
    prepared = prepare_changes(state, translations, discovery, config, exclusions)
    if args.dry_run:
        report = {'format': FORMAT, 'export_id': state['export_id'], 'dry_run': True, 'applied': False,
                  'changed_plugins': len(prepared), 'translated_strings': len(translations),
                  'warnings': warnings,
                  'files': [{'name': p['name'], 'verification': p['evidence']} for p in prepared]}
        save_json(work / 'import_dry_run_report.json', report)
        print(f'Пробная проверка пройдена: {len(prepared)} плагинов, {len(translations)} строк. Data не изменена.')
        return report
    return apply_prepared(prepared, state, work, apply)


def restore_backup(path: Path, game_override: str | None = None) -> dict:
    path = path.resolve()
    manifest = read_json(path / 'manifest.json')
    if manifest.get('format') != 'fnv-rusifier-backup/v1':
        raise ToolError('Неизвестный формат резервной копии.')
    game = Path(game_override or manifest['game_path']).resolve()
    if game != Path(manifest['game_path']).resolve():
        raise ToolError('Резервная копия относится к другой папке игры.')
    ensure_closed()
    entries = manifest.get('files')
    if not isinstance(entries, list):
        raise ToolError('Повреждён manifest резервной копии.')
    plan = []
    seen = set()
    for item in entries:
        name = plugin_name(item['name'])
        if name.casefold() in seen:
            raise ToolError('Повторяющийся файл в резервной копии.')
        seen.add(name.casefold())
        original = (path / 'Data' / name).read_bytes()
        if digest(original) != item['original_sha256']:
            raise ToolError('Резервная копия повреждена: ' + name)
        Plugin.from_bytes(original)
        target = game / 'Data' / name
        current = file_hash(target)
        if current == item['original_sha256']:
            continue
        if current != item['translated_sha256']:
            raise ToolError(name + ': после перевода файл изменён. Автоматический откат остановлен.')
        plan.append((item, target, original, target.read_bytes()))
    completed = []
    try:
        for item, target, original, translated in plan:
            completed.append((item, target, translated))
            replace_checked(target, item['translated_sha256'], original, (item['atime_ns'], item['mtime_ns']))
    except BaseException as exc:
        errors = []
        for item, target, translated in reversed(completed):
            try:
                h = file_hash(target)
                if h == item['translated_sha256']:
                    continue
                if h != item['original_sha256']:
                    raise ToolError('Файл изменился извне.')
                atomic_write(target, translated, times=(item['atime_ns'], item['mtime_ns']))
            except BaseException as error:
                errors.append(item['name'] + ': ' + str(error))
        raise ToolError('Откат прерван: ' + str(exc) + ('; ' + '; '.join(errors) if errors else '')) from exc
    manifest['status'] = 'restored'
    manifest['restored_utc'] = now()
    save_json(path / 'manifest.json', manifest)
    print(f'Восстановлено файлов: {len(plan)}.')
    return {'restored': len(plan)}


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Массовый экспорт/импорт текстов активных FNV ESP/ESM.')
    parser.add_argument('--version', action='version', version=VERSION)
    sub = parser.add_subparsers(dest='command', required=True)
    for command in ('export', 'import'):
        child = sub.add_parser(command)
        child.add_argument('--config', type=Path, default=ROOT / 'config.json')
        child.add_argument('--game', help='Путь к игре вместо config.json')
        child.add_argument('--plugins-file', help='Явный plugins.txt')
        child.add_argument('--loadorder-file', help='Явный loadorder.txt при режиме file')
        child.add_argument('--ini-file', help='Явный Fallout.ini профиля для sTestFile1..10')
        if command == 'export':
            child.add_argument('--output', type=Path)
        else:
            child.add_argument('--input', type=Path)
            child.add_argument('--apply', action='store_true', help='Применить к Data с резервными копиями')
            child.add_argument('--dry-run', action='store_true', help='Только проверка; отменяет --apply')
    child = sub.add_parser('restore')
    child.add_argument('--backup', required=True, type=Path)
    child.add_argument('--game')
    child = sub.add_parser('validate')
    child.add_argument('plugin', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == 'validate':
            data = args.plugin.read_bytes()
            plugin = Plugin.from_bytes(data)
            if plugin.to_bytes() != data:
                raise ToolError('Побайтная проверка без изменений не пройдена.')
            print(f'Структура корректна; записей: {len(plugin.records)}; SHA-256: {digest(data)}')
            if plugin.header_count_warning():
                print(plugin.header_count_warning())
        elif args.command == 'restore':
            with project_lock(ROOT):
                restore_backup(args.backup, args.game)
        else:
            config = load_config(args.config)
            work = args.config.resolve().parent
            with project_lock(work):
                if args.command == 'export':
                    export_project(config, args, work)
                else:
                    import_project(config, args, work)
        return 0
    except (ToolError, ParseError, DiscoveryError, TextError, OSError, UnicodeError,
            json.JSONDecodeError, KeyError, TypeError, IndexError, ValueError) as exc:
        print('ОШИБКА: ' + str(exc), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('Остановлено пользователем.', file=sys.stderr)
        return 130


if __name__ == '__main__':
    raise SystemExit(cli())
