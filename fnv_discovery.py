"""Active FNV plugin discovery; no game/mod-manager writes.

Native rules are based on libloadorder's timestamp-based loader, INI reader,
and .nam discovery.  Master activation is also documented in nv-rs's trace of
the original FNV executable.  See SOURCES.md in the delivered package.
Only plugin headers are read for inactive files; they are never exported.
"""
from __future__ import annotations

import fnmatch
import mmap
import os
import struct
from pathlib import Path

from fnv_binary import ParseError, Plugin

OFFICIAL = {
    'falloutnv.esm', 'deadmoney.esm', 'honesthearts.esm', 'oldworldblues.esm',
    'lonesomeroad.esm', 'gunrunnersarsenal.esm', 'classicpack.esm',
    'mercenarypack.esm', 'tribalpack.esm', 'caravanpack.esm',
}


class DiscoveryError(ValueError):
    pass


def plugin_name(value: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise DiscoveryError('Некорректное имя плагина.')
    if any(c in value for c in '/\\:\x00*?<>|"') or value in {'.', '..'}:
        raise DiscoveryError('Имя плагина должно быть именем файла, без пути: ' + value)
    if Path(value).suffix.casefold() not in {'.esp', '.esm'}:
        raise DiscoveryError('Поддерживаются только .esp и .esm: ' + value)
    return value


def decode_list(data: bytes) -> str:
    if data.startswith((b'\xff\xfe', b'\xfe\xff')):
        return data.decode('utf-16')
    try:
        return data.decode('utf-8-sig')
    except UnicodeDecodeError:
        return data.decode('cp1251')


def list_lines(path: Path, active_only: bool = True) -> list[str]:
    try:
        lines = [line.strip() for line in decode_list(path.read_bytes()).splitlines()]
    except (OSError, UnicodeError) as exc:
        raise DiscoveryError(f'Не удалось прочитать {path}: {exc}') from exc
    lines = [x for x in lines if x and not x.startswith(('#', ';', '//'))]
    stars = active_only and any(x.startswith('*') for x in lines)
    result, seen = [], set()
    for line in lines:
        if stars and not line.startswith('*'):
            continue
        name = plugin_name(line.removeprefix('*').strip())
        key = name.casefold()
        if key in seen:
            raise DiscoveryError(f'Повторяющийся плагин в {path.name}: {name}')
        seen.add(key)
        result.append(name)
    return result


def read_header(path: Path) -> dict:
    with path.open('rb') as stream:
        header = stream.read(24)
        if len(header) != 24 or header[:4] != b'TES4':
            raise DiscoveryError('Нет корректного заголовка TES4: ' + path.name)
        size = struct.unpack_from('<I', header, 4)[0]
        if size > 16 * 1024 * 1024:
            raise DiscoveryError('Слишком большой заголовок TES4: ' + path.name)
        payload = stream.read(size)
        if len(payload) != size:
            raise DiscoveryError('Обрезан заголовок TES4: ' + path.name)
    try:
        plugin = Plugin.from_bytes(header + payload)
        masters = [plugin_name(x) for x in plugin.masters(encoding='cp1251')]
    except (ParseError, UnicodeError) as exc:
        raise DiscoveryError(f'Ошибка заголовка {path.name}: {exc}') from exc
    if len({x.casefold() for x in masters}) != len(masters):
        raise DiscoveryError('Повторяющийся MAST в заголовке: ' + path.name)
    return {'masters': masters, 'is_master': bool(struct.unpack_from('<I', header, 8)[0] & 1)}


def _documents_path() -> Path:
    """Use Windows' actual Documents folder, including its redirected location."""
    if os.name == 'nt':
        import ctypes
        buffer = ctypes.create_unicode_buffer(32768)
        result = ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buffer)
        if result == 0 and buffer.value:
            return Path(buffer.value)
        raise DiscoveryError('Не удалось определить папку Документы Windows; укажите ini_file.')
    return Path.home() / 'Documents'


def _read_test_files(path: Path) -> list[str]:
    """Read only native [General] sTestFile1..10, not arbitrary INI values.

    An extender's additional INI merging is not guessed.  ini_file can point to
    the effective profile INI when the normal Windows location is unsuitable.
    """
    try:
        content = decode_list(path.read_bytes())
    except (OSError, UnicodeError) as exc:
        raise DiscoveryError(f'Не удалось прочитать INI {path}: {exc}') from exc
    section = ''
    settings: dict[str, str] = {}
    allowed = {f'stestfile{i}' for i in range(1, 11)}
    for raw in content.splitlines():
        line = raw.strip()
        if not line or line.startswith((';', '#')):
            continue
        if line.startswith('[') and ']' in line:
            section = line[1:line.index(']')].strip().casefold()
            continue
        if section != 'general' or '=' not in line:
            continue
        key, value = (part.strip() for part in line.split('=', 1))
        key = key.casefold()
        if key not in allowed:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        if key in settings and settings[key] != value:
            raise DiscoveryError(f'Неоднозначные повторяющиеся {key} в {path.name}.')
        settings[key] = value
    return [plugin_name(settings[key]) for key in (f'stestfile{i}' for i in range(1, 11))
            if settings.get(key)]


def _hoist_master_dependencies(order: list[str], headers: dict[str, dict]) -> list[str]:
    """Move dependencies before master-flagged files, retaining other order.

    Ordinary ESP files do not cause hoisting.  Inactive masters can still cause
    hoisting, so callers pass installed headers and filter active files afterward.
    """
    ranks = {key: i for i, key in enumerate(order)}
    result: list[str] = []
    done: set[str] = set()
    visiting: set[str] = set()

    def visit(key: str) -> None:
        if key in done:
            return
        if key in visiting:
            raise DiscoveryError('Циклическая зависимость master-файлов: ' + key)
        visiting.add(key)
        if headers[key]['is_master']:
            dependencies = [x.casefold() for x in headers[key]['masters'] if x.casefold() in ranks]
            for master in sorted(dependencies, key=ranks.__getitem__):
                visit(master)
        visiting.remove(key)
        done.add(key)
        result.append(key)

    for key in order:
        visit(key)
    return result


def _validate_dependency_order(order: list[str], headers: dict[str, dict]) -> None:
    rank = {key: i for i, key in enumerate(order)}
    for key in order:
        for master in headers[key]['masters']:
            mk = master.casefold()
            if mk not in rank or rank[mk] >= rank[key]:
                raise DiscoveryError(f'{key}: мастер {master} не загружается раньше зависимого '
                                     'плагина. Проверьте порядок в менеджере модов.')


def discover(game_path: Path, plugins_file: Path | None = None,
             loadorder_file: Path | None = None, order_mode: str = 'timestamps',
             ini_file: Path | None = None) -> dict:
    game_path = game_path.expanduser().resolve()
    data = game_path / 'Data'
    if not data.is_dir():
        raise DiscoveryError(f'Не найдена папка Data: {data}')
    files = {}
    nam_names = set()
    for path in data.iterdir():
        if path.is_file() and path.suffix.casefold() == '.nam':
            nam_names.add(path.stem.casefold())
        if path.is_file() and path.suffix.casefold() in {'.esm', '.esp'}:
            key = path.name.casefold()
            if key in files:
                raise DiscoveryError('Неоднозначные имена файлов: ' + path.name)
            files[key] = path
    folder_name = ('FalloutNV_Epic' if (game_path / 'EOSSDK-Win32-Shipping.dll').exists()
                   else 'FalloutNV')
    if plugins_file is None:
        local = os.environ.get('LOCALAPPDATA')
        if not local:
            raise DiscoveryError('LOCALAPPDATA не задан. Укажите plugins_file в config.json.')
        plugins_file = Path(local) / folder_name / 'plugins.txt'
    plugins_file = plugins_file.expanduser().resolve()
    if not plugins_file.is_file():
        raise DiscoveryError(f'Не найден список активных плагинов: {plugins_file}. '
                             'Укажите plugins_file в config.json.')
    requested = list_lines(plugins_file)
    warnings = []
    explicit_ini = ini_file is not None
    if ini_file is None:
        ini_file = _documents_path() / 'My Games' / folder_name / 'Fallout.ini'
    ini_file = ini_file.expanduser().resolve()
    test_names = []
    if ini_file.is_file():
        test_names = _read_test_files(ini_file)
    elif explicit_ini:
        raise DiscoveryError('Не найден явно заданный ini_file: ' + str(ini_file))
    else:
        warnings.append('Fallout.ini не найден; sTestFile2..10 проверить невозможно. '
                        'При нестандартном профиле задайте ini_file в config.json.')
        # Standard FNV default; do not assume every installed DLC/mod is active.
        if 'falloutnv.esm' in files:
            test_names = [files['falloutnv.esm'].name]
    implicit_nam = [path.name for path in files.values() if path.stem.casefold() in nam_names]
    keys = list(dict.fromkeys(x.casefold() for x in [*requested, *test_names, *implicit_nam]))
    if not keys:
        raise DiscoveryError('Не обнаружено активных плагинов в plugins.txt, sTestFile или .nam. '
                             'Папка Data не используется вместо списка активных плагинов.')
    headers, implicit = {}, []

    def add(key: str, trail: tuple[str, ...] = ()) -> None:
        if key in trail:
            raise DiscoveryError('Циклическая зависимость: ' + ' -> '.join((*trail, key)))
        if key in headers:
            return
        if key not in files:
            raise DiscoveryError('Активный плагин или его мастер отсутствует в Data: ' + key)
        info = read_header(files[key])
        # Delay insertion until dependencies are checked, so cycles cannot be hidden.
        for master in info['masters']:
            mk = master.casefold()
            if mk not in keys:
                keys.append(mk)
                implicit.append(master)
            add(mk, (*trail, key))
        headers[key] = info

    for key in list(keys):
        add(key)
    if implicit:
        warnings.append('Учтены обязательные master-зависимости: ' + ', '.join(implicit))
    if len(keys) > 255:
        raise DiscoveryError('Обнаружено более 255 активных ESP/ESM — превышен предел FNV.')
    if order_mode == 'file':
        if loadorder_file is None:
            loadorder_file = plugins_file.with_name('loadorder.txt')
        order_names = list_lines(loadorder_file, active_only=False)
        rank = {name.casefold(): i for i, name in enumerate(order_names)}
        missing = [key for key in keys if key not in rank]
        if missing:
            raise DiscoveryError('В loadorder.txt нет активных плагинов: ' + ', '.join(missing))
        ordered = sorted(keys, key=lambda x: rank[x])
        _validate_dependency_order(ordered, headers)
    elif order_mode == 'timestamps':
        # The engine builds/sorts its whole installed header list before filtering
        # active files.  An inactive ESM may hoist an active dependency.
        all_headers = dict(headers)
        for key, path in files.items():
            if key not in all_headers:
                try:
                    all_headers[key] = read_header(path)
                except (DiscoveryError, OSError) as exc:
                    raise DiscoveryError('Нельзя точно определить порядок: повреждён заголовок '
                                         f'неактивного плагина {path.name}: {exc}') from exc
        # Stable sorts: equal timestamp ties are uppercase filename DESCENDING.
        installed_order = sorted(all_headers, key=lambda x: files[x].name.upper(), reverse=True)
        installed_order.sort(key=lambda x: (not all_headers[x]['is_master'],
                                           files[x].stat().st_mtime_ns))
        installed_order = _hoist_master_dependencies(installed_order, all_headers)
        active = set(keys)
        ordered = [key for key in installed_order if key in active]
        _validate_dependency_order(ordered, headers)
    else:
        raise DiscoveryError('load_order_mode должен быть timestamps или file.')
    return {
        'game_path': game_path, 'data_dir': data, 'plugins_file': plugins_file,
        'ini_file': ini_file, 'order_mode': order_mode, 'warnings': warnings,
        'plugins': [{'name': files[k].name, 'path': files[k], **headers[k],
                     'mtime_ns': files[k].stat().st_mtime_ns,
                     'size': files[k].stat().st_size} for k in ordered],
    }


def read_user_exclusions(path: Path) -> list[str]:
    if not path.exists():
        raise DiscoveryError(f'Не найден файл исключений: {path}')
    patterns = []
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        line = line.strip()
        if not line or line.startswith(('#', ';')):
            continue
        if any(c in line for c in '/\\:\x00'):
            raise DiscoveryError('В исключениях нужны имена ESP/ESM или маски, без пути: ' + line)
        patterns.append(line.casefold())
    return patterns


def exclusion_reason(name: str, patterns: list[str], exclude_official: bool,
                     automatic: dict[str, list[str]]) -> list[str]:
    key = name.casefold()
    reasons = list(automatic.get(key, []))
    if exclude_official and key in OFFICIAL:
        reasons.append('Официальный плагин игры/DLC')
    reasons.extend('Исключение пользователя: ' + pat for pat in patterns
                   if fnmatch.fnmatchcase(key, pat))
    return reasons


def canonical_form(name: str, masters: list[str], form_id: int) -> str:
    """Return the owner/object key used only for comparing override records.

    For ordinary full plugins, xEdit resolves a prefix below MasterCount via
    MAST; every prefix at or above MasterCount denotes the current file. A
    prefix above the usual own-file index is reported by xEdit as a HITME,
    not rejected during lookup. See TwbMainRecord.ComputeFixedFormID and
    TwbFile.FileFileIDtoLoadOrderFileID in Core/wbImplementation.pas.

    This function never rewrites the raw FormID in a record header or payload.
    """
    if type(form_id) is not int or not 0 <= form_id <= 0xFFFFFFFF:
        raise DiscoveryError('FormID должен быть целым uint32.')
    index = form_id >> 24
    owner = masters[index] if index < len(masters) else name
    return owner.casefold() + ':' + f'{form_id & 0xFFFFFF:06X}'


def record_index(path: Path) -> list[tuple[str, int, int]]:
    """Index headers of excluded files without allocating/decompressing their contents.

    This verifies envelope boundaries only; included/changed plugins receive the full
    binary parser's checks. Kept separate to make the weaker guarantee explicit.
    """
    result = []
    with path.open('rb') as stream:
        if path.stat().st_size < 24:
            raise DiscoveryError('Пустой/обрезанный плагин: ' + path.name)
        with mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
            def walk(start: int, end: int, depth: int) -> None:
                if depth > 64:
                    raise DiscoveryError('Слишком глубокие GRUP: ' + path.name)
                pos = start
                while pos < end:
                    if end - pos < 24:
                        raise DiscoveryError('Обрезан заголовок записи: ' + path.name)
                    tag, size = struct.unpack_from('<4sI', data, pos)
                    if tag == b'GRUP':
                        stop = pos + size
                        if size < 24 or stop > end:
                            raise DiscoveryError('Некорректный размер GRUP: ' + path.name)
                        walk(pos + 24, stop, depth + 1)
                    else:
                        stop = pos + 24 + size
                        if stop > end or not re_signature(tag):
                            raise DiscoveryError('Некорректная запись: ' + path.name)
                        flags, form_id = struct.unpack_from('<II', data, pos + 8)
                        result.append((tag.decode('ascii'), form_id, flags))
                    pos = stop
            walk(0, len(data), 0)
    if not result or result[0][0] != 'TES4' or sum(x[0] == 'TES4' for x in result) != 1:
        raise DiscoveryError('Некорректное число заголовков TES4: ' + path.name)
    return result


def re_signature(tag: bytes) -> bool:
    return len(tag) == 4 and all(65 <= c <= 90 or 48 <= c <= 57 or c == 95 for c in tag)
