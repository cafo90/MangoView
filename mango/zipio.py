# -*- coding: utf-8 -*-
"""zip 속 항목 읽기."""
from __future__ import annotations

import struct
import zlib

from .formats import DIR_CTYPE, HEAD_BYTES, is_video
from .sources import src_open


# ---------------------------------------------------------------- zip 읽기

def read_head(fp, hoff: int, csize: int, ctype: int, want: int = HEAD_BYTES) -> bytes:
    """항목 로컬 헤더 위치로 seek한 뒤, 푼 데이터의 앞쪽 `want` 바이트만 읽는다."""
    fp.seek(hoff)
    lh = fp.read(30)
    if len(lh) < 30 or lh[:4] != b"PK\x03\x04":
        raise ValueError("bad local header @%d" % hoff)
    n, m = struct.unpack("<HH", lh[26:30])
    fp.seek(n + m, 1)
    remaining = csize
    out = bytearray()
    if ctype == 0:  # stored
        while len(out) < want and remaining > 0:
            chunk = fp.read(min(65536, remaining, want - len(out)))
            if not chunk:
                break
            remaining -= len(chunk)
            out += chunk
    else:  # deflate
        d = zlib.decompressobj(-15)
        while len(out) < want and remaining > 0:
            raw = fp.read(min(65536, remaining))
            if not raw:
                break
            remaining -= len(raw)
            out += d.decompress(raw)
        try:
            out += d.flush()
        except Exception:
            pass
    return bytes(out[:want])


def read_full(fp, hoff: int, csize: int, ctype: int) -> bytes:
    fp.seek(hoff)
    lh = fp.read(30)
    if len(lh) < 30 or lh[:4] != b"PK\x03\x04":
        raise ValueError("bad local header @%d" % hoff)
    n, m = struct.unpack("<HH", lh[26:30])
    fp.seek(n + m, 1)
    data = fp.read(csize)
    if ctype == 0:
        return data
    return zlib.decompress(data, -15)


def _entry_offset(fp, hoff: int) -> int:
    """zip 항목의 실제 데이터 시작 위치."""
    fp.seek(hoff)
    lh = fp.read(30)
    if len(lh) < 30 or lh[:4] != b"PK\x03\x04":
        raise ValueError("bad local header @%d" % hoff)
    n, m = struct.unpack("<HH", lh[26:30])
    return hoff + 30 + n + m


class ZipWindow:
    """무압축(stored) zip 항목을 풀지 않고 탐색 가능한 파일처럼 읽는다."""

    def __init__(self, zip_path, hoff, size, stop=None, prio=False):
        self.fp = src_open(zip_path, stop, prio)
        try:
            self.base = _entry_offset(self.fp, hoff)
        except Exception:
            self.fp.close()
            raise
        self.size = size
        self.pos = 0

    def read(self, n=-1):
        left = max(0, self.size - self.pos)
        n = left if n is None or n < 0 else min(n, left)
        self.fp.seek(self.base + self.pos)
        data = self.fp.read(n)
        self.pos += len(data)
        return data

    def seek(self, off, whence=0):
        self.pos = max(0, off + (0, self.pos, self.size)[whence])
        return self.pos

    def tell(self):
        return self.pos

    def seekable(self):
        return True

    def readable(self):
        return True

    def close(self):
        self.fp.close()


def needs_extract(rec, extracted=False) -> bool:
    """재생/썸네일 전에 임시 파일로 풀어야 하는, 압축된 zip 속 동영상인지."""
    return is_video(rec) and rec.ctype not in (DIR_CTYPE, 0) and not extracted


def copy_entry(fp, rec, out, stop=None, prog=None):
    """zip 항목을 조금씩 풀어 쓴다 (큰 동영상을 메모리에 통째로 올리지 않음)."""
    if rec.ctype not in (0, 8):
        raise ValueError("지원하지 않는 zip 압축 방식입니다 (%s)" % rec.ctype)
    fp.seek(_entry_offset(fp, rec.hoff))
    d = zlib.decompressobj(-15) if rec.ctype == 8 else None
    left = rec.csize
    while left > 0:
        if stop and stop():
            raise InterruptedError("중단됨")
        raw = fp.read(min(1 << 20, left))
        if not raw:
            raise ValueError("zip 데이터가 잘려 있습니다")
        left -= len(raw)
        out.write(d.decompress(raw) if d else raw)
        if prog:
            prog(1.0 - left / float(rec.csize))
    if d:
        out.write(d.flush())
