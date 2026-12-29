"""Bounded, read-only view of active LevelDB table and WAL records."""
from __future__ import annotations

import re
import struct
from pathlib import Path
from typing import Callable, Iterator, Optional, Tuple


class LevelDBError(ValueError):
    pass


class LevelDBLimit(LevelDBError):
    pass


_MAGIC = bytes.fromhex("57fb808b247547db")
_LOG_BLOCK = 32 * 1024
_MAX_BLOCK = 8 * 1024 * 1024
_MAX_KEY_BYTES = 64 * 1024
_MAX_MANIFEST = 16 * 1024 * 1024
_MAX_FILES = 2048
_MAX_INPUT = 512 * 1024 * 1024
_MAX_DECODED = 768 * 1024 * 1024
_MAX_SEQUENCE = (1 << 56) - 1


def _crc_entry(value: int) -> int:
    for _ in range(8):
        value = (value >> 1) ^ (0x82F63B78 if value & 1 else 0)
    return value


_CRC_TABLE = tuple(_crc_entry(i) for i in range(256))


def _check_crc(expected: int, *parts: bytes) -> None:
    crc = 0xFFFFFFFF
    for part in parts:
        for b in part:
            crc = (crc >> 8) ^ _CRC_TABLE[(crc ^ b) & 255]
    crc ^= 0xFFFFFFFF
    if ((crc >> 15 | crc << 17) + 0xA282EAD8) & 0xFFFFFFFF != expected:
        raise LevelDBError("校验和不符")


def _varint(data: bytes, pos: int, end: int, bits: int = 32) -> Tuple[int, int]:
    value = 0
    for shift in range(0, bits, 7):
        if pos >= end:
            break
        b = data[pos]
        pos += 1
        value |= (b & 127) << shift
        if b < 128 and value < (1 << bits):
            return value, pos
    raise LevelDBError("varint 截断或溢出")


def _length_string(data: bytes, pos: int) -> Tuple[bytes, int]:
    size, pos = _varint(data, pos, len(data))
    if size > len(data) - pos:
        raise LevelDBError("键值长度越界")
    return data[pos : pos + size], pos + size


def _snappy(data: bytes, budget: int) -> bytes:
    size, pos = _varint(data, 0, len(data))
    if size > min(_MAX_BLOCK, budget):
        raise LevelDBLimit("Snappy 解压长度超过上限")
    out = bytearray()
    while pos < len(data):
        tag = data[pos]
        pos += 1
        kind, n = tag & 3, tag >> 2
        if kind == 0:
            if n >= 60:
                width = n - 59
                if width > len(data) - pos:
                    raise LevelDBError("Snappy 字面量长度截断")
                n = int.from_bytes(data[pos : pos + width], "little")
                pos += width
            n += 1
            if n > min(len(data) - pos, size - len(out)):
                raise LevelDBError("Snappy 字面量越界")
            out.extend(data[pos : pos + n])
            pos += n
        else:
            width = (1, 2, 4)[kind - 1]
            if width > len(data) - pos:
                raise LevelDBError("Snappy 回引用截断")
            offset = int.from_bytes(data[pos : pos + width], "little")
            pos += width
            if kind == 1:
                offset += (tag & 0xE0) << 3
                n = (n & 7) + 4
            else:
                n += 1
            if not 0 < offset <= len(out) or n > size - len(out):
                raise LevelDBError("Snappy 回引用越界")
            # 重叠引用可重复使用刚生成的字节；最多复制本次需要的长度。
            start = len(out) - offset
            seed = out[start : start + min(n, offset)]
            out.extend((seed * ((n + len(seed) - 1) // len(seed)))[:n])
    if len(out) != size:
        raise LevelDBError("Snappy 解压长度不符")
    return bytes(out)


def _handle(data: bytes, pos: int, end: int) -> Tuple[Tuple[int, int], int]:
    offset, pos = _varint(data, pos, end, 64)
    size, pos = _varint(data, pos, end, 64)
    return (offset, size), pos


def _block(data: bytes, handle: Tuple[int, int], end: int, budget: int) -> bytes:
    offset, size = handle
    if size == 0 or offset + size + 5 > end:
        raise LevelDBError("表数据块越界")
    if size > _MAX_BLOCK:
        raise LevelDBLimit("表数据块超过上限")
    stop = offset + size
    payload, kind = data[offset:stop], data[stop]
    _check_crc(struct.unpack_from("<I", data, stop + 1)[0], payload, bytes([kind]))
    if kind == 1:
        return _snappy(payload, budget)
    if kind != 0:
        raise LevelDBError("未知表数据块压缩类型")
    if size > budget:
        raise LevelDBLimit("解码总量超过上限")
    return payload


def _entries(data: bytes) -> Iterator[Tuple[bytes, bytes]]:
    if len(data) < 8:
        raise LevelDBError("restart 数组缺失")
    count = struct.unpack_from("<I", data, len(data) - 4)[0]
    end = len(data) - (count + 1) * 4
    if count == 0 or end < 0 or struct.unpack_from("<I", data, end)[0] != 0:
        raise LevelDBError("restart 数组越界")
    if end == 0 and count == 1:
        return
    pos = restart_index = 0
    next_restart = 0
    key = b""
    while pos < end:
        start = pos
        shared, pos = _varint(data, pos, end)
        suffix, pos = _varint(data, pos, end)
        size, pos = _varint(data, pos, end)
        if shared > len(key) or pos + suffix + size > end or start > next_restart:
            raise LevelDBError("表条目越界")
        if shared + suffix > _MAX_KEY_BYTES:
            raise LevelDBLimit("表条目展开后的键超过上限")
        if start == next_restart:
            if shared:
                raise LevelDBError("无效的 restart 条目")
            restart_index += 1
            next_restart = (struct.unpack_from("<I", data, end + restart_index * 4)[0]
                            if restart_index < count else end)
            if not start < next_restart <= end or (restart_index < count and next_restart == end):
                raise LevelDBError("无效的 restart 偏移")
        key = key[:shared] + data[pos : pos + suffix]
        pos += suffix
        yield key, data[pos : pos + size]
        pos += size
    if restart_index != count:
        raise LevelDBError("restart 未指向条目起始位置")


def _table_records(data: bytes, budget: list[int]) -> Iterator[Tuple[bytes, int, Optional[bytes]]]:
    footer = len(data) - 48
    if footer < 0 or data[-8:] != _MAGIC:
        raise LevelDBError("表文件 footer 无效")
    meta, pos = _handle(data, footer, len(data) - 8)
    index, _ = _handle(data, pos, len(data) - 8)
    if meta[0] + meta[1] + 5 > index[0]:
        raise LevelDBError("表文件 index 位置无效")
    entries = _block(data, index, footer, budget[0])
    budget[0] -= len(entries)
    previous_end = 0
    for _, handle_bytes in _entries(entries):
        handle, pos = _handle(handle_bytes, 0, len(handle_bytes))
        if pos != len(handle_bytes) or handle[0] < previous_end:
            raise LevelDBError("数据块索引重叠或无效")
        previous_end = handle[0] + handle[1] + 5
        block = _block(data, handle, meta[0], budget[0])
        budget[0] -= len(block)
        for key, value in _entries(block):
            if len(key) < 8:
                raise LevelDBError("表内部键缺少序号")
            trailer = int.from_bytes(key[-8:], "little")
            kind = trailer & 255
            if kind not in (0, 1) or (kind == 0 and value):
                raise LevelDBError("表条目类型无效")
            yield key[:-8], trailer >> 8, value if kind else None


def _log_records(data: bytes) -> Iterator[bytes]:
    pos = 0
    pending: Optional[bytearray] = None
    while pos < len(data):
        space = _LOG_BLOCK - pos % _LOG_BLOCK
        end = min(pos + space, len(data))
        if end - pos < 7:
            if any(data[pos:end]):
                raise LevelDBError("日志块尾部无效")
            pos = end
            continue
        crc, length, kind = struct.unpack_from("<IHB", data, pos)
        pos += 7
        if crc == length == kind == 0 and not any(data[pos:end]):
            pos = end
            continue
        if kind not in (1, 2, 3, 4) or pos + length > end:
            raise LevelDBError("日志分片越界或类型无效")
        fragment = data[pos : pos + length]
        pos += length
        _check_crc(crc, bytes([kind]), fragment)
        if kind in (1, 2):
            if pending is not None:
                raise LevelDBError("日志分片没有结束")
            if kind == 1:
                yield fragment
            else:
                pending = bytearray(fragment)
        else:
            if pending is None:
                raise LevelDBError("日志分片没有起点")
            if len(pending) + length > _MAX_BLOCK:
                raise LevelDBLimit("日志记录超过上限")
            pending.extend(fragment)
            if kind == 4:
                yield bytes(pending)
                pending = None
    if pending is not None:
        raise LevelDBError("日志记录截断")


def _manifest(data: bytes) -> Tuple[dict[int, int], int, int]:
    active: dict[int, int] = {}
    log_number, previous_log = None, 0
    for edit in _log_records(data):
        pos = 0
        while pos < len(edit):
            tag, pos = _varint(edit, pos, len(edit))
            if tag == 1:  # comparator name
                _, pos = _length_string(edit, pos)
            elif tag in (2, 3, 4, 9):
                n, pos = _varint(edit, pos, len(edit), 64)
                if tag == 2:
                    log_number = n
                elif tag == 9:
                    previous_log = n
            elif tag in (5, 6, 7):
                _, pos = _varint(edit, pos, len(edit))  # level
                if tag == 5:  # compaction pointer
                    _, pos = _length_string(edit, pos)
                    continue
                number, pos = _varint(edit, pos, len(edit), 64)
                if tag == 6:
                    active.pop(number, None)
                else:
                    size, pos = _varint(edit, pos, len(edit), 64)
                    _, pos = _length_string(edit, pos)
                    _, pos = _length_string(edit, pos)
                    active[number] = size
                    if len(active) > _MAX_FILES:
                        raise LevelDBLimit("活动表文件数超过上限")
            else:
                raise LevelDBError("未知 MANIFEST 版本记录类型")
    if log_number is None:
        raise LevelDBError("MANIFEST 缺少日志编号")
    return active, log_number, previous_log


def _write_batch(data: bytes) -> Iterator[Tuple[bytes, int, Optional[bytes]]]:
    if len(data) < 12:
        raise LevelDBError("日志写批头部截断")
    sequence, count = struct.unpack_from("<QI", data)
    if sequence > _MAX_SEQUENCE or count > (len(data) - 12) // 2 or sequence + count > _MAX_SEQUENCE + 1:
        raise LevelDBError("日志写批计数或序号越界")
    pos = 12
    for i in range(count):
        if pos >= len(data) or data[pos] not in (0, 1):
            raise LevelDBError("日志写批条目类型无效")
        kind = data[pos]
        key, pos = _length_string(data, pos + 1)
        if len(key) > _MAX_KEY_BYTES:
            raise LevelDBLimit("日志条目的键超过上限")
        value = None
        if kind:
            value, pos = _length_string(data, pos)
        yield key, sequence + i, value
    if pos != len(data):
        raise LevelDBError("日志写批计数不符")


def snapshot_records(
    directory: Path, read_file: Callable[[Path, int], bytes], file_limit: int
) -> Iterator[Tuple[bytes, int, Optional[bytes]]]:
    """Yield active SST/WAL records; discard the snapshot on any read/format failure."""
    current_path = directory / "CURRENT"
    current = read_file(current_path, 128)
    if not re.fullmatch(rb"MANIFEST-[0-9]{1,20}\n", current):
        raise LevelDBError("CURRENT 无效")
    manifest_path = directory / current[:-1].decode("ascii")
    manifest_limit = min(file_limit, _MAX_MANIFEST)
    manifest = read_file(manifest_path, manifest_limit)
    active, log_number, previous_log = _manifest(manifest)
    files = {}
    for i, file in enumerate(directory.iterdir()):
        if i >= _MAX_FILES * 2:
            raise LevelDBLimit("数据库文件数超过上限")
        match = re.fullmatch(r"([0-9]{1,20})\.(ldb|sst|log)", file.name)
        if not match:
            continue
        number = int(match[1])
        kind = "log" if match[2] == "log" else "table"
        if (kind == "table" and number not in active) or (
            kind == "log" and number < log_number and number != previous_log
        ):
            continue
        if (kind, number) in files:
            raise LevelDBError("同编号活动文件冲突")
        files[kind, number] = file
    if any(("table", n) not in files for n in active) or any(
        n and ("log", n) not in files for n in (log_number, previous_log)
    ):
        raise LevelDBError("缺少活动表文件或日志")
    remaining = _MAX_INPUT - len(manifest)
    decoded = [_MAX_DECODED]
    # Last read the only appendable data files (WAL), then recheck the manifest.
    for (kind, number), file in sorted(files.items(), key=lambda item: (item[0][0] == "log", item[0][1])):
        if kind == "table" and active[number] > min(file_limit, remaining):
            raise LevelDBLimit("表文件或读取总量超过上限")
        data = read_file(file, min(file_limit, remaining))
        remaining -= len(data)
        if kind == "table":
            if len(data) != active[number]:
                raise LevelDBError("表文件长度与 MANIFEST 不一致")
            yield from _table_records(data, decoded)
        else:
            for batch in _log_records(data):
                decoded[0] -= len(batch)
                if decoded[0] < 0:
                    raise LevelDBLimit("解码总量超过上限")
                yield from _write_batch(batch)
        del data
    if read_file(current_path, 128) != current or read_file(manifest_path, manifest_limit) != manifest:
        raise LevelDBError("读取时活动清单发生变化")
