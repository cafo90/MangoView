# -*- coding: utf-8 -*-
"""목록의 항목(Rec)과 zip/폴더의 항목(ZipEntry)."""
from __future__ import annotations

import json


# ---------------------------------------------------------------- 레코드/인덱스

class Rec:
    """그리드/미리보기에서 쓰는 이미지 한 장의 레코드."""
    __slots__ = ("id", "name", "folder", "fname", "ext", "size", "mtime",
                 "hoff", "csize", "ctype", "width", "height",
                 "date_ts", "date_src", "exif")

    def __init__(self, row):
        (self.id, self.name, self.size, self.mtime, self.hoff, self.csize,
         self.ctype, self.folder, self.fname, self.ext, self.width, self.height,
         self.date_ts, self.date_src, exif_json) = row
        try:
            self.exif = json.loads(exif_json) if exif_json else {}
        except Exception:
            self.exif = {}
        self.date_src = self.date_src or ""


class ZipEntry:
    __slots__ = ("name", "folder", "fname", "ext", "size", "mtime",
                 "hoff", "csize", "ctype")

    def __init__(self, name, folder, fname, ext, size, mtime, hoff, csize, ctype):
        self.name = name
        self.folder = folder
        self.fname = fname
        self.ext = ext
        self.size = size
        self.mtime = mtime
        self.hoff = hoff
        self.csize = csize
        self.ctype = ctype
