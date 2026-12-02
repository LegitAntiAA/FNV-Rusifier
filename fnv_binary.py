"""Conservative, lossless Fallout: New Vegas ESP/ESM container reader.

Original implementation using the public FNV format documentation maintained by
the xEdit project:
  https://tes5edit.github.io/fopdoc/FalloutNV/Records.html
  https://tes5edit.github.io/fopdoc/FalloutNV/Groups.html
  https://tes5edit.github.io/fopdoc/FalloutNV/Records/TES4.html

This module understands *containers*, not the game semantics of every field.
Only explicit (record_index, subrecord_index) replacements are written.  Unknown
fields, record headers, group metadata, and untouched compressed streams retain
their original bytes.  Do not modify the parsed objects: supply a changes mapping.
The caller must enforce a game-specific allowlist for translatable fields.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
import struct
from typing import Mapping
import zlib


RECORD_HEADER_SIZE = 24
GROUP_HEADER_SIZE = 24
SUBRECORD_HEADER_SIZE = 6
COMPRESSED_FLAG = 0x00040000
MAX_FILE_BYTES = 1024 * 1024 * 1024
MAX_RECORD_BYTES = 128 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 2 * 1024 * 1024 * 1024
MAX_DEPTH = 64
MAX_RECORDS = 2_000_000
MAX_SUBRECORDS = 10_000_000
_U16 = struct.Struct("<H")
_U32 = struct.Struct("<I")
_I32 = struct.Struct("<i")
_SCRIPT_FIELDS = frozenset({"SCDA", "SCTX", "SCHR", "SCRO", "SCRV", "SLSD", "SCVR"})
# FNV has documented binary subrecord signatures.  These are literal bytes,
# not the printable strings "00IAD" or "_00_IAD" used to describe them.
# WTHR: six Image Space Adapter FormIDs; IMAD: 21 multiplier interpolators.
# IMAD's paired 0x40..0x54 IAD tags are already printable ASCII.
# https://tes5edit.github.io/fopdoc/FalloutNV/Records/WTHR.html
# https://tes5edit.github.io/fopdoc/FalloutNV/Records/IMAD.html
_BINARY_SUBRECORD_SIGNATURES = {
    "WTHR": frozenset(bytes((index,)) + b"IAD" for index in range(0x06)),
    "IMAD": frozenset(bytes((index,)) + b"IAD" for index in range(0x15)),
}


class ParseError(ValueError):
    """Invalid, truncated, unsupported, or resource-excessive plugin container."""


def _signature(value: bytes | memoryview, where: str, *, record_type: str | None = None) -> str:
    raw = bytes(value)
    if len(raw) != 4 or (any(c < 0x20 or c > 0x7E for c in raw)
                        and raw not in _BINARY_SUBRECORD_SIGNATURES.get(record_type, ())):
        raise ParseError(f"Invalid four-byte signature at {where}: {raw.hex()}")
    # ASCII decoding preserves the permitted control byte, including NUL.
    # Original signature bytes remain in _prefix/_raw for lossless writing.
    return raw.decode("ascii")


def _replace_u32(header: bytes, offset: int, value: int) -> bytes:
    if not 0 <= value <= 0xFFFFFFFF:
        raise ParseError("An encoded container exceeds the uint32 size limit")
    return header[:offset] + _U32.pack(value) + header[offset + 4:]


@dataclass(frozen=True)
class Subrecord:
    signature: str
    data: bytes
    # Prefix includes an XXXX marker, if one was present in the input.
    _prefix: bytes
    _raw: memoryview
    extended: bool = False

    @property
    def raw(self) -> bytes:
        return bytes(self._raw)

    def _encode(self, data: bytes) -> bytes:
        if data == self.data:
            return bytes(self._raw)
        if len(data) > 0xFFFFFFFF:
            raise ParseError("A subrecord exceeds the uint32 size limit")
        if self.extended:
            # Keep even noncanonical ignored uint16 sizes following XXXX.
            prefix = self._prefix[:6] + _U32.pack(len(data)) + self._prefix[10:]
        elif len(data) <= 0xFFFF:
            prefix = self._prefix[:4] + _U16.pack(len(data))
        else:
            prefix = b"XXXX\x04\x00" + _U32.pack(len(data))
            prefix += self._prefix[:4] + b"\x00\x00"
        return prefix + data


@dataclass(frozen=True)
class Record:
    signature: str
    form_id: int
    flags: int
    header: bytes
    subrecords: list[Subrecord]
    index: int
    group_path: tuple[str, ...]
    offset: int
    _raw: memoryview

    @property
    def raw(self) -> bytes:
        return bytes(self._raw)

    @property
    def compressed(self) -> bool:
        return bool(self.flags & COMPRESSED_FLAG)


@dataclass(frozen=True)
class _Group:
    header: bytes
    children: list[Record | _Group]
    _raw: memoryview


class _Parser:
    def __init__(self, data: bytes, *, max_record_bytes: int, max_depth: int):
        self.data = memoryview(data)
        self.max_record_bytes = max_record_bytes
        self.max_depth = max_depth
        self.records: list[Record] = []
        self.groups = 0
        self.subrecords = 0
        self.uncompressed_bytes = 0

    def parse_nodes(self, start: int, end: int, path: tuple[str, ...] = ()) -> list[Record | _Group]:
        if len(path) > self.max_depth:
            raise ParseError(f"Group nesting exceeds the limit of {self.max_depth}")
        nodes: list[Record | _Group] = []
        position = start
        while position < end:
            if end - position < RECORD_HEADER_SIZE:
                raise ParseError(f"Truncated record/group header at file offset {position}")
            header = bytes(self.data[position:position + RECORD_HEADER_SIZE])
            tag = _signature(header[:4], f"file offset {position}")
            size = _U32.unpack_from(header, 4)[0]
            if tag == "GRUP":
                if size < GROUP_HEADER_SIZE:
                    raise ParseError(f"GRUP size is less than 24 at file offset {position}")
                stop = position + size
                if stop > end:
                    raise ParseError(f"GRUP extends outside its parent at file offset {position}")
                self.groups += 1
                if self.groups > MAX_RECORDS:
                    raise ParseError("Too many GRUP containers")
                group_type = _I32.unpack_from(header, 12)[0]
                component = f"{group_type}:{header[8:12].hex()}"
                children = self.parse_nodes(position + GROUP_HEADER_SIZE, stop, path + (component,))
                nodes.append(_Group(header, children, self.data[position:stop]))
            else:
                stop = position + RECORD_HEADER_SIZE + size
                if stop > end:
                    raise ParseError(f"{tag} extends outside its parent at file offset {position}")
                # zlib can slightly expand incompressible input.  Permit its
                # framing/deflate-block overhead without relaxing output limits.
                max_stored = self.max_record_bytes + self.max_record_bytes // 500 + 64
                if size > max_stored:
                    raise ParseError(f"Stored {tag} record exceeds the configured size limit")
                flags = _U32.unpack_from(header, 8)[0]
                payload = self.data[position + RECORD_HEADER_SIZE:stop]
                if flags & COMPRESSED_FLAG:
                    payload = memoryview(self.decompress(payload, position))
                elif size > self.max_record_bytes:
                    raise ParseError(f"{tag} record exceeds the configured size limit")
                self.uncompressed_bytes += len(payload)
                if self.uncompressed_bytes > MAX_UNCOMPRESSED_BYTES:
                    raise ParseError("Total uncompressed data exceeds the resource limit")
                form_id = _U32.unpack_from(header, 12)[0]
                where = f"{tag} FormID {form_id:08X} at file offset {position}"
                subs = self.parse_subrecords(payload, where, record_type=tag)
                record = Record(tag, form_id, flags, header,
                                subs, len(self.records), path, position, self.data[position:stop])
                self.records.append(record)
                if len(self.records) > MAX_RECORDS:
                    raise ParseError("Too many records")
                nodes.append(record)
            position = stop
        return nodes

    def decompress(self, payload: memoryview, offset: int) -> bytes:
        if len(payload) < 4:
            raise ParseError(f"Missing decompressed-size word at file offset {offset}")
        expected = _U32.unpack_from(payload, 0)[0]
        if expected > self.max_record_bytes:
            raise ParseError(f"Decompressed record exceeds the size limit at file offset {offset}")
        try:
            inflater = zlib.decompressobj()
            unpacked = inflater.decompress(payload[4:], expected + 1)
        except zlib.error as exc:
            raise ParseError(f"Invalid zlib stream at file offset {offset}: {exc}") from exc
        if len(unpacked) != expected:
            raise ParseError(f"Decompressed size mismatch at file offset {offset}")
        if not inflater.eof or inflater.unconsumed_tail or inflater.unused_data:
            raise ParseError(f"Truncated, excessive, or trailing zlib data at file offset {offset}")
        return unpacked

    def parse_subrecords(self, payload: memoryview, where: str, *, record_type: str) -> list[Subrecord]:
        subs: list[Subrecord] = []
        pos = 0
        end = len(payload)
        while pos < end:
            begin = pos
            if end - pos < SUBRECORD_HEADER_SIZE:
                raise ParseError(f"Truncated subrecord header in {where} at payload offset {pos}")
            tag = _signature(payload[pos:pos + 4], f"{where}, payload offset {pos}",
                             record_type=record_type)
            short_size = _U16.unpack_from(payload, pos + 4)[0]
            pos += SUBRECORD_HEADER_SIZE
            extended = tag == "XXXX"
            if extended:
                if short_size != 4:
                    raise ParseError(f"XXXX size is not 4 in {where}")
                if end - pos < 4 + SUBRECORD_HEADER_SIZE:
                    raise ParseError(f"Dangling/truncated XXXX in {where}")
                size = _U32.unpack_from(payload, pos)[0]
                pos += 4
                tag = _signature(payload[pos:pos + 4], f"{where}, payload offset {pos}",
                                 record_type=record_type)
                if tag == "XXXX":
                    raise ParseError(f"Consecutive XXXX markers in {where}")
                # The ordinary uint16 after XXXX is ignored by the format.
                pos += SUBRECORD_HEADER_SIZE
            else:
                size = short_size
            stop = pos + size
            if stop > end:
                raise ParseError(f"{tag!r} subrecord extends outside its record in {where}, "
                                 f"payload offset {begin}, size {size}")
            subs.append(Subrecord(tag, bytes(payload[pos:stop]), bytes(payload[begin:pos]),
                                  payload[begin:stop], extended))
            self.subrecords += 1
            if self.subrecords > MAX_SUBRECORDS:
                raise ParseError("Too many subrecords")
            pos = stop
        return subs


class Plugin:
    """Parsed plugin with stable depth-first record/subrecord indexes."""

    def __init__(self, raw: bytes, nodes: list[Record | _Group], records: list[Record],
                 group_count: int, max_record_bytes: int, max_depth: int,
                 max_file_bytes: int):
        self.raw = raw
        self.records = records
        self._nodes = nodes
        self.group_count = group_count
        self.max_record_bytes = max_record_bytes
        self.max_depth = max_depth
        self.max_file_bytes = max_file_bytes
        self.sha256 = hashlib.sha256(raw).hexdigest()

    @classmethod
    def from_bytes(cls, data: bytes, *, max_file_bytes: int = MAX_FILE_BYTES,
                   max_record_bytes: int = MAX_RECORD_BYTES, max_depth: int = MAX_DEPTH) -> Plugin:
        if not isinstance(data, bytes):
            raise TypeError("Plugin.from_bytes expects immutable bytes")
        if len(data) > max_file_bytes:
            raise ParseError("Plugin exceeds the configured file-size limit")
        if len(data) < RECORD_HEADER_SIZE or data[:4] != b"TES4":
            raise ParseError("Plugin must start with a complete TES4 record")
        if max_record_bytes < 12 or not 1 <= max_depth <= MAX_DEPTH:
            raise ValueError("Invalid parser resource limits")
        parser = _Parser(data, max_record_bytes=max_record_bytes, max_depth=max_depth)
        nodes = parser.parse_nodes(0, len(data))
        headers = [r for r in parser.records if r.signature == "TES4"]
        if len(headers) != 1 or headers[0].index != 0 or headers[0].group_path:
            raise ParseError("Plugin must contain exactly one top-level TES4 record")
        first = headers[0]
        if first.form_id != 0:
            raise ParseError("TES4 record must have FormID zero")
        hedr = [s for s in first.subrecords if s.signature == "HEDR"]
        if len(hedr) != 1 or len(hedr[0].data) != 12:
            raise ParseError("TES4 must contain one 12-byte HEDR subrecord")
        version = struct.unpack_from("<f", hedr[0].data)[0]
        if not math.isfinite(version) or version <= 0:
            raise ParseError("Invalid HEDR format version")
        return cls(data, nodes, parser.records, parser.groups, max_record_bytes, max_depth, max_file_bytes)

    def masters(self, encoding: str = "cp1252") -> list[str]:
        """Master filenames in their original order; encoding is caller-selectable."""
        result: list[str] = []
        for sub in self.records[0].subrecords:
            if sub.signature != "MAST":
                continue
            if not sub.data or not sub.data.endswith(b"\0") or b"\0" in sub.data[:-1]:
                raise ParseError("Malformed MAST filename")
            try:
                result.append(sub.data[:-1].decode(encoding, errors="strict"))
            except UnicodeDecodeError as exc:
                raise ParseError(f"MAST filename cannot be decoded as {encoding}") from exc
        return result

    def header_count_warning(self) -> str | None:
        """Report an existing count inconsistency, without silently repairing it."""
        hedr = next(s for s in self.records[0].subrecords if s.signature == "HEDR")
        declared = _U32.unpack_from(hedr.data, 4)[0]
        actual = len(self.records) - 1 + self.group_count
        if declared != actual:
            return f"HEDR declares {declared} records/groups; container contains {actual}"
        return None

    def _checked_changes(self, changes: Mapping[tuple[int, int], bytes] | None) -> dict[tuple[int, int], bytes]:
        checked: dict[tuple[int, int], bytes] = {}
        if changes is None:
            return checked
        if not isinstance(changes, Mapping):
            raise TypeError("Changes must map (record_index, subrecord_index) to bytes")
        for key, value in changes.items():
            if (not isinstance(key, tuple) or len(key) != 2 or
                    any(type(i) is not int or i < 0 for i in key)):
                raise ParseError(f"Invalid replacement coordinate: {key!r}")
            ri, si = key
            if ri >= len(self.records) or si >= len(self.records[ri].subrecords):
                raise ParseError(f"Replacement coordinate is outside the plugin: {key!r}")
            if not isinstance(value, bytes):
                raise TypeError(f"Replacement {key!r} must be immutable bytes")
            if len(value) > self.max_record_bytes:
                raise ParseError(f"Replacement {key!r} exceeds the record-size limit")
            if value != self.records[ri].subrecords[si].data:
                checked[key] = value
        return checked

    def to_bytes(self, changes: Mapping[tuple[int, int], bytes] | None = None) -> bytes:
        changes = self._checked_changes(changes)
        if not changes:
            return self.raw
        changed_record_ids = {ri for ri, _ in changes}

        def encode(node: Record | _Group) -> tuple[bytes | memoryview, bool]:
            if isinstance(node, Record):
                if node.index not in changed_record_ids:
                    return node._raw, False
                parts = [s._encode(changes.get((node.index, si), s.data))
                         for si, s in enumerate(node.subrecords)]
                total = sum(len(p) for p in parts)
                if total > self.max_record_bytes:
                    raise ParseError(f"Modified {node.signature} exceeds the record-size limit")
                payload = b"".join(parts)
                if node.compressed:
                    payload = _U32.pack(len(payload)) + zlib.compress(payload)
                header = _replace_u32(node.header, 4, len(payload))
                return header + payload, True
            encoded = [encode(child) for child in node.children]
            if not any(changed for _, changed in encoded):
                return node._raw, False
            payload = b"".join(data for data, _ in encoded)
            header = _replace_u32(node.header, 4, GROUP_HEADER_SIZE + len(payload))
            return header + payload, True

        result = b"".join(encode(node)[0] for node in self._nodes)
        if len(result) > self.max_file_bytes:
            raise ParseError("Modified plugin exceeds the file-size limit")
        return result

    def verify_changed(self, new_bytes: bytes, changes: Mapping[tuple[int, int], bytes]) -> dict:
        """Reparse output and independently check all protected bytes and structure.

        A successful parse alone is insufficient: this also rejects reordered
        records/groups, changed headers, changed dependencies/scripts, changed
        unknown fields, or a recompressed record that was meant to be untouched.
        Scripts/dependencies are protected unless the caller explicitly includes
        one of their subrecords in changes; the evidence reports this separately.
        """
        changes = self._checked_changes(changes)
        candidate = Plugin.from_bytes(new_bytes, max_record_bytes=self.max_record_bytes,
                                      max_depth=self.max_depth, max_file_bytes=self.max_file_bytes)
        if len(candidate.records) != len(self.records) or candidate.group_count != self.group_count:
            raise ParseError("Verification failed: record/group count changed")
        changed_record_ids = {ri for ri, _ in changes}
        script_fields_unchanged = True
        masters_unchanged = True

        def compare(before: list[Record | _Group], after: list[Record | _Group]) -> bool:
            nonlocal script_fields_unchanged, masters_unchanged
            if len(before) != len(after):
                raise ParseError("Verification failed: container child count changed")
            anything_changed = False
            for old, new in zip(before, after):
                if type(old) is not type(new):
                    raise ParseError("Verification failed: record/group topology changed")
                if old.header[:4] != new.header[:4] or old.header[8:] != new.header[8:]:
                    raise ParseError("Verification failed: protected header bytes changed")
                if isinstance(old, _Group):
                    changed = compare(old.children, new.children)
                    if not changed and old._raw != new._raw:
                        raise ParseError("Verification failed: untouched group bytes changed")
                    anything_changed = anything_changed or changed
                    continue
                if old.index not in changed_record_ids:
                    if old._raw != new._raw:
                        raise ParseError(f"Verification failed: untouched record {old.index} changed")
                    continue
                anything_changed = True
                if len(old.subrecords) != len(new.subrecords):
                    raise ParseError(f"Verification failed: subrecord count changed in record {old.index}")
                for si, (old_sub, new_sub) in enumerate(zip(old.subrecords, new.subrecords)):
                    if old_sub.signature != new_sub.signature:
                        raise ParseError(f"Verification failed: subrecord order/signature changed at {old.index}:{si}")
                    key = (old.index, si)
                    expected = changes.get(key, old_sub.data)
                    if new_sub.data != expected:
                        raise ParseError(f"Verification failed: unexpected payload at {old.index}:{si}")
                    if key in changes:
                        if bytes(new_sub._raw) != old_sub._encode(expected):
                            raise ParseError(f"Verification failed: unexpected subrecord framing at {old.index}:{si}")
                        if old_sub.signature in _SCRIPT_FIELDS:
                            script_fields_unchanged = False
                        if old.index == 0 and old_sub.signature in {"MAST", "DATA"}:
                            masters_unchanged = False
                    elif old_sub._raw != new_sub._raw:
                        raise ParseError(f"Verification failed: protected subrecord bytes changed at {old.index}:{si}")
            return anything_changed

        compare(self._nodes, candidate._nodes)
        return {
            "records": len(self.records),
            "groups": self.group_count,
            "changed_records": len(changed_record_ids),
            "changed_subrecords": len(changes),
            "unchanged_records_byte_identical": len(self.records) - len(changed_record_ids),
            "protected_headers_unchanged": True,
            "form_ids_unchanged": True,
            "masters_unchanged": masters_unchanged,
            "script_subrecords_unchanged": script_fields_unchanged,
            "container_structure_verified": True,
            "sha256_before": self.sha256,
            "sha256_after": candidate.sha256,
        }
