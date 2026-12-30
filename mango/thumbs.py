# -*- coding: utf-8 -*-
"""썸네일 만들기."""
from __future__ import annotations

import io
import os

from PIL import Image

from .config import dbg
from .formats import DIR_CTYPE, is_video
from .images import decode_image
from .records import Rec
from .sources import src_join, src_open
from .store import DISK, MetaStore
from .util import safe_name
from .video import make_video_thumb
from .zipio import read_full


def save_thumb(p: str, data: bytes):
    """썸네일을 디스크에 남긴다. 못 남겨도 화면에는 보여 줄 수 있으므로 오류를 내지 않는다."""
    try:
        d = os.path.dirname(p)
        if not os.path.isdir(d):
            os.mkdir(d)            # 다른 창이 캐시를 비웠을 때
        with open(p + ".tmp", "wb") as f:
            f.write(data)
        os.replace(p + ".tmp", p)
    except OSError as exc:
        dbg("save_thumb FAIL %s" % exc)
        return
    DISK.add(len(data))


def read_rec_bytes(rec: Rec, zip_path: str, extract_dir: str | None = None,
                   stop=None, prio=False) -> bytes:
    if rec.ctype == DIR_CTYPE:
        with src_open(src_join(zip_path, rec.name), stop, prio) as f:
            return f.read()
    if extract_dir:
        base = os.path.join(extract_dir, safe_name(rec.folder)) if rec.folder else extract_dir
        p = os.path.join(base, safe_name(rec.fname))
        if os.path.isfile(p) and os.path.getsize(p) == rec.size:
            with open(p, "rb") as f:
                return f.read()
    with src_open(zip_path, stop, prio) as fp:
        return read_full(fp, rec.hoff, rec.csize, rec.ctype)


def make_thumb(rec: Rec, zip_path: str, store: MetaStore, size,
               extract_dir: str | None = None, stop=None) -> bytes:
    if is_video(rec):
        box = size if isinstance(size, (tuple, list)) else (size, size)
        return make_video_thumb(rec, zip_path, store, box, extract_dir, stop)
    data = read_rec_bytes(rec, zip_path, extract_dir, stop)
    box = size if isinstance(size, (tuple, list)) else (size, size)
    im = decode_image(data, rec.ext, max(box))
    bw, bh = max(8, box[0]), max(8, box[1])
    sw, sh = im.size
    sc = min(bw / float(sw), bh / float(sh))
    nw, nh = max(1, int(sw * sc)), max(1, int(sh * sc))
    if (nw, nh) != (sw, sh):
        im = im.resize((nw, nh), Image.LANCZOS)
    if im.mode not in ("RGB", "L"):
        im = im.convert("RGB")
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=82)
    return buf.getvalue()
