# -*- coding: utf-8 -*-
"""파일 정보 병렬 스캔."""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor

from . import mvremote
from .formats import HEAD_BYTES, is_video
from .images import probe_image
from .records import Rec
from .sources import src_isdir, src_join, src_open
from .store import MetaStore
from .util import nat_key
from .video import probe_video
from .zipio import read_full, read_head


# ---------------------------------------------------------------- 병렬 스캔

SCAN_CHUNK = 32          # 워커가 한 번에 맡는 항목 수
SCAN_FLUSH_SEC = 0.4     # 스캔된 묶음을 저장/표시하는 간격


def scan_entries(zip_path: str, entries, workers: int, store: MetaStore,
                 batch_cb=None, stop=None, first=None):
    """작은 묶음으로 나눠 병렬 스캔하고, 끝난 것부터 '순서대로' 저장/통지한다.

    zip은 오프셋 순, 폴더는 폴더/파일명 순이라 워커들이 항상 인접한 구간을 읽는다.
    batch_cb(새 Rec 목록, 완료 수, 전체 수), stop()이 참이면 중단.
    first: 가장 먼저 스캔할 항목 이름."""
    is_dir, remote = src_isdir(zip_path), mvremote.is_remote(zip_path)
    if remote:                     # 연결이 모자라면 더 많아도 기다리기만 한다
        workers = min(workers, mvremote.server(zip_path).cap)
    if is_dir:
        entries = sorted(entries, key=lambda e: (nat_key(e.folder), nat_key(e.fname)))
    else:
        entries = sorted(entries, key=lambda e: e.hoff)
    if first:
        entries.sort(key=lambda e: e.name != first)    # 안정 정렬: 나머지 순서 유지
    total = len(entries)
    workers = max(1, min(workers, total or 1))

    def head_of(fp, e):
        if is_dir:
            with src_open(src_join(zip_path, e.name), stop) as f:
                return f.read(HEAD_BYTES)
        return read_head(fp, e.hoff, e.csize, e.ctype)

    def full_of(fp, e):
        if is_dir:
            with src_open(src_join(zip_path, e.name), stop) as f:
                return f.read()
        return read_full(fp, e.hoff, e.csize, e.ctype)

    def work(chunk):
        rows = []
        if stop and stop():
            return rows
        fp = None if is_dir else src_open(zip_path, stop)
        try:
            for e in chunk:
                if stop and stop():
                    break
                if is_video(e):
                    meta = probe_video(zip_path, e)
                else:
                    try:
                        head = head_of(fp, e)
                    except mvremote.NetError:
                        raise          # 서버 탓이다: 크기를 모르는 채로 저장하지 않는다
                    except Exception:
                        head = b""
                    meta = probe_image(head, e.ext, lambda e=e: full_of(fp, e))
                rows.append((e.name, e.size, e.mtime, e.hoff, e.csize, e.ctype,
                             e.folder, e.fname, e.ext,
                             meta["width"], meta["height"], meta["date_ts"], meta["date_src"],
                             json.dumps(meta["exif"], ensure_ascii=False) if meta["exif"] else ""))
        finally:
            if fp is not None:
                fp.close()
        return rows

    buf, done, last = [], 0, 0.0

    def flush():
        nonlocal done, last
        if not buf:
            return
        store.upsert(buf)
        done += len(buf)
        if batch_cb:
            batch_cb([Rec((None,) + row) for row in buf], done, total)
        buf.clear()
        last = time.monotonic()

    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        for rows in pool.map(work, (entries[i:i + SCAN_CHUNK]
                                    for i in range(0, total, SCAN_CHUNK))):
            if stop and stop():
                return
            buf.extend(rows)
            if time.monotonic() - last >= SCAN_FLUSH_SEC:   # 첫 묶음은 즉시
                flush()
        flush()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
