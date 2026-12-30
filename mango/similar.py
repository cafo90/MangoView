# -*- coding: utf-8 -*-
"""중복/비슷한 사진 찾기."""
from __future__ import annotations

import hashlib
import os
import zlib
from concurrent.futures import ThreadPoolExecutor

from PIL import Image, ImageStat

from .formats import DIR_CTYPE, is_video
from .images import decode_image
from .sources import src_isdir, src_join, src_open
from .thumbs import read_rec_bytes
from .util import _aspect_wh, nat_key
from .zipio import copy_entry


# ---------------------------------------------------------------- 중복/비슷한 사진 찾기

SIM_BITS = 10        # 지문 128비트 중 이만큼까지 달라도 같은 사진으로 본다


class _HashOut:
    """copy_entry의 출력을 파일 대신 해시로 받는다."""
    def __init__(self):
        self.h = hashlib.blake2b(digest_size=16)

    def write(self, b):
        self.h.update(b)


def content_hash(rec, src, stop=None) -> bytes:
    out = _HashOut()
    if rec.ctype == DIR_CTYPE:
        with src_open(src_join(src, rec.name), stop) as f:
            for b in iter(lambda: f.read(4 << 20), b""):
                if stop and stop():
                    raise InterruptedError
                out.write(b)
    else:
        with src_open(src, stop) as fp:
            copy_entry(fp, rec, out, stop)
    return out.h.digest()


def _rank(recs):
    """묶음 안의 순서: 남길 만한 것(해상도, 파일 크기가 큰 것)부터."""
    return sorted(recs, key=lambda r: (-(r.width or 0) * (r.height or 0), -r.size,
                                       nat_key(r.name)))


def find_same(src, recs, stop, prog):
    """내용이 완전히 같은 파일 묶음. 크기(zip은 CRC도)가 같은 것만 읽어 비교한다."""
    crc = {}
    if not src_isdir(src):
        import zipfile
        with src_open(src, stop) as fp, zipfile.ZipFile(fp) as zf:
            crc = {zi.header_offset: zi.CRC for zi in zf.infolist()}
    by = {}
    for r in recs:
        if r.size:
            by.setdefault((r.size, crc.get(r.hoff) if crc else 0), []).append(r)
    todo = [r for g in by.values() if len(g) > 1 for r in g]
    same = {}
    for k, r in enumerate(todo, 1):
        if stop():
            raise InterruptedError
        try:
            same.setdefault((r.size, content_hash(r, src, stop)), []).append(r)
        except (OSError, ValueError, zlib.error):
            pass                       # 못 읽는 파일은 같다고 할 수 없다
        prog(k, len(todo))
    return [_rank(g) for g in same.values() if len(g) > 1]


def look_hash(im) -> bytes:
    """사진의 '모습' 지문: 가로/세로 밝기 변화 128비트 + 평균색 3바이트.
    크기나 화질을 바꿔도 거의 그대로다. 무늬 없는 단색은 비교할 수 없어 빈 값."""
    im = im.convert("RGB")
    g = im.convert("L")
    if ImageStat.Stat(g.resize((32, 32), Image.BOX)).stddev[0] < 3:
        return b""
    a = g.resize((9, 8), Image.BOX).tobytes()
    b = g.resize((8, 9), Image.BOX).tobytes()
    bits = 0
    for y in range(8):
        for x in range(8):
            bits = (bits << 1) | (a[y * 9 + x] < a[y * 9 + x + 1])
    for y in range(8):
        for x in range(8):
            bits = (bits << 1) | (b[y * 8 + x] < b[y * 8 + x + 8])
    return bits.to_bytes(16, "little") + im.resize((1, 1), Image.BOX).tobytes()


def match_looks(hashes, aspects, stop=lambda: False):
    """지문 목록 -> 비슷한 것끼리의 번호 묶음. 묶음의 첫 장과 직접 비슷한 것만
    모은다 (A~B~C로 이어져 서로 다른 사진이 한데 묶이지 않게)."""
    import numpy as np
    n = len(hashes)
    if n < 2:
        return []
    raw = np.frombuffer(b"".join(hashes), np.uint8).reshape(n, 19)
    bits = raw[:, :16].copy().view(np.uint64)
    col = raw[:, 16:].astype(np.int16)
    asp = np.log(np.asarray(aspects, np.float32))
    owner = np.full(n, -1, np.int32)
    out = []
    step = 64
    for i0 in range(0, n, step):
        if stop():
            raise InterruptedError
        rows, rest = bits[i0:i0 + step], bits[i0:]
        d = np.bitwise_count(rows[:, None, 0] ^ rest[None, :, 0])
        d += np.bitwise_count(rows[:, None, 1] ^ rest[None, :, 1])
        hit = d <= SIM_BITS
        for k in np.nonzero(hit.sum(axis=1) > 1)[0]:
            i = i0 + int(k)
            if owner[i] >= 0:
                continue
            js = np.nonzero(hit[k])[0] + i0
            js = js[(js > i) & (owner[js] < 0)]
            js = js[(np.abs(asp[js] - asp[i]) < 0.04)
                    & (np.abs(col[js] - col[i]).max(axis=1) <= 16)]
            if len(js):
                owner[js] = owner[i] = i
                out.append([i] + js.tolist())
    return out


def find_similar(src, recs, store, exdir, stop, prog):
    """크기나 화질이 달라도 같은 모습인 이미지 묶음. 지문은 저장해 두고 다시 쓴다."""
    recs = [r for r in recs if not is_video(r)]
    old = store.load_hashes()
    got, todo = {}, []
    for r in recs:
        o = old.get(r.name)
        if o and o[0] == r.size and o[1] == r.mtime:
            got[r.name] = o[2]
        else:
            todo.append(r)

    def work(r):
        if stop():
            return None
        try:
            return look_hash(decode_image(read_rec_bytes(r, src, exdir), r.ext, 96))
        except Exception:
            return b""                 # 못 여는 이미지
    rows = []
    pool = ThreadPoolExecutor(max_workers=max(2, min(6, os.cpu_count() or 4)))
    try:
        for k, (r, h) in enumerate(zip(todo, pool.map(work, todo)), 1):
            if h is None or stop():
                raise InterruptedError
            got[r.name] = h
            rows.append((r.name, r.size, r.mtime, h))
            if len(rows) >= 500:       # 중지해도 여기까지는 다시 하지 않는다
                store.save_hashes(rows)
                rows = []
            prog(k, len(todo))
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
        if rows:
            store.save_hashes(rows)
    ok = [r for r in recs if len(got[r.name]) == 19]

    def asp(r):
        w, h = _aspect_wh(r)
        return w / float(h) if w and h else 1.0
    return [_rank([ok[i] for i in g])
            for g in match_looks([got[r.name] for r in ok], [asp(r) for r in ok], stop)]
