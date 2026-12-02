"""Resolve known installed Russian translations without guessing ESP names.

This module reads Vortex's deployment manifest and, if available, its declared
staging folder.  It never mutates Vortex, follows source paths, or changes mods.
Only package IDs in the supplied inventory are considered translations.
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Any


MAX_MANIFEST_BYTES = 64 * 1024 * 1024
MAX_MANIFEST_FILES = 500_000
MAX_STAGING_ENTRIES = 20_000
UNRESOLVED_TRANSLATIONS_PREFIX = 'Не удалось определить имена плагинов для части известных русификаторов.'


def _component(value: Any) -> str | None:
    """Accept one filesystem component, not a path or a device name."""
    if not isinstance(value, str) or not value or value in {".", ".."}:
        return None
    if any(c in value for c in '/\\:\x00') or value != value.strip():
        return None
    if value.endswith((".", " ")):
        return None
    return value


def _plugin_name(value: Any) -> str | None:
    value = _component(value)
    return value if value and value.lower().endswith((".esp", ".esm")) else None


def _source_id(value: Any) -> str | None:
    """A path-valued source may identify a package, but is never opened."""
    if not isinstance(value, str) or not value or "\x00" in value:
        return None
    normalized = value.replace("\\", "/")
    if ".." in normalized.split("/"):
        return None
    return _component(normalized.rstrip("/").rsplit("/", 1)[-1])


def _deployed_plugin(entry: dict[str, Any]) -> str | None:
    # FNV loads root-level Data plugins. Subfolders are not active ESPs.
    rel = entry.get("relPath")
    target = entry.get("target", "")
    if not isinstance(rel, str) or target not in (None, "", "."):
        return None
    rel = rel.replace("\\", "/")
    if rel.startswith("./"):
        rel = rel[2:]
    return _plugin_name(rel)


def _within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (OSError, ValueError, RuntimeError):
        return False


def _staging_plugins(root: Path, mod_id: str) -> list[str] | None:
    """Inspect only this exact known package's installed root and Data folder.

    The deployed FNV plugin namespace is flat. Walking arbitrary optional or
    installer subfolders would infer files that were never selected in FOMOD.
    Symlinks or junctions escaping the staging root are refused.
    None means the package could not be inspected, [] means it has no plugins.
    """
    folder = root / mod_id
    if not _within(folder, root) or not folder.is_dir():
        return None
    found: list[str] = []
    try:
        entries = []
        for i, entry in enumerate(folder.iterdir()):
            if i >= MAX_STAGING_ENTRIES:
                return None
            entries.append(entry)
        scan_dirs = [folder]
        for entry in entries:
            if entry.name.casefold() == "data" and entry.is_dir() and _within(entry, folder):
                scan_dirs.append(entry)
        count = 0
        for directory in scan_dirs:
            source_entries = entries if directory == folder else directory.iterdir()
            for entry in source_entries:
                count += 1
                if count > MAX_STAGING_ENTRIES:
                    return None
                name = _plugin_name(entry.name)
                if name and _within(entry, folder) and entry.is_file():
                    found.append(name)
    except (OSError, RuntimeError):
        return None
    return sorted(set(found), key=str.casefold)


def discover_translation_exclusions(
    data_dir: Path,
    active_names: list[str],
    inventory: dict,
) -> tuple[dict[str, list[str]], list[str]]:
    """Return casefolded active plugin exclusions and diagnostic warnings.

    Inventory schema: translation_packages[] with enabled, modId, name and
    optional confirmed_plugin_files[]. A confirmation must originate from a
    verified local file or primary package metadata, never a guessed filename.
    Exact known mod IDs match manifest source basenames case-insensitively.
    Staging is checked even when an English package currently wins deployment,
    preserving the user's instruction to exclude already translated mods.
    """
    exclusions: dict[str, list[str]] = {}
    warnings: list[str] = []
    active = {name.casefold() for name in active_names if _plugin_name(name)}
    packages: dict[str, dict] = {}
    raw_packages = inventory.get("translation_packages", [])
    if not isinstance(raw_packages, list):
        return {}, ["Некорректный translation_packages в снимке русификаторов."]
    for package in raw_packages:
        if not isinstance(package, dict) or package.get("enabled") is not True:
            continue
        mod_id = _component(package.get("modId"))
        if mod_id:
            packages[mod_id.casefold()] = package
        else:
            warnings.append("Пропущен русификатор с небезопасным или отсутствующим modId.")
    if not packages:
        return exclusions, warnings

    resolved: set[str] = set()

    def add(name: str, package: dict, evidence: str) -> None:
        key = name.casefold()
        if key not in active:
            return
        label = package.get("name") or package["modId"]
        reason = f"Русификатор: {label}; {evidence}"
        reasons = exclusions.setdefault(key, [])
        if reason not in reasons:
            reasons.append(reason)

    for key, package in packages.items():
        confirmed = package.get("confirmed_plugin_files", [])
        if not isinstance(confirmed, list):
            continue
        for name in confirmed:
            if _plugin_name(name):
                add(name, package, "подтверждённое имя плагина в описании/содержимом пакета")
                resolved.add(key)

    manifest_path = Path(data_dir) / "vortex.deployment.json"
    manifest: dict | None = None
    try:
        if manifest_path.stat().st_size > MAX_MANIFEST_BYTES:
            raise ValueError("manifest exceeds 64 MiB limit")
        decoded = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        if not isinstance(decoded, dict) or decoded.get("version") != 1:
            raise ValueError("unsupported manifest schema; expected version 1")
        files = decoded.get("files")
        if not isinstance(files, list) or len(files) > MAX_MANIFEST_FILES:
            raise ValueError("invalid or oversized files array")
        if decoded.get("gameId") not in (None, "", "falloutnv"):
            raise ValueError("manifest belongs to a different game")
        manifest = decoded
    except FileNotFoundError:
        warnings.append("Data/vortex.deployment.json не найден; доступны только подтверждённые исключения.")
    except (OSError, UnicodeError, ValueError) as error:
        warnings.append(f"Не удалось прочитать Vortex manifest: {error}")

    if manifest is not None:
        for entry in manifest["files"]:
            if not isinstance(entry, dict):
                continue
            source = _source_id(entry.get("source"))
            key = source.casefold() if source else ""
            if key not in packages:
                continue
            plugin_name = _deployed_plugin(entry)
            if plugin_name:
                add(plugin_name, packages[key], "файл указан в Vortex deployment manifest")
                resolved.add(key)

        staging = manifest.get("stagingPath")
        if isinstance(staging, str) and staging and "\x00" not in staging:
            # Do not open UNC/device paths from metadata. The known package is
            # joined to this root; manifest entry.source is never used as a path.
            if staging.startswith(("\\\\", "//")):
                warnings.append("Сетевой/device stagingPath из manifest не сканировался.")
            else:
                root = Path(staging)
                if root.is_absolute() and root.is_dir():
                    for key, package in packages.items():
                        names = _staging_plugins(root, package["modId"])
                        if names is not None:
                            resolved.add(key)
                            for name in names:
                                add(name, package, "файл найден в каталоге установленного русификатора")
                else:
                    warnings.append("Каталог stagingPath из Vortex manifest недоступен или путь относительный.")

    unresolved = [p.get("name") or p["modId"] for key, p in packages.items() if key not in resolved]
    if unresolved:
        warnings.append(
            UNRESOLVED_TRANSLATIONS_PREFIX + " Проверьте excluded_plugins.txt: " + "; ".join(unresolved)
        )
    return exclusions, warnings
