# -*- coding: utf-8 -*-
"""이름 정렬, 크기/시간 표시 같은 작은 함수."""
from __future__ import annotations

import os
import re
from datetime import datetime

from .records import Rec


def fix_name(n: str) -> str:
    """UTF-8 플래그 없는 zip 항목명은 cp437로 풀린다 -> utf-8로 복원."""
    try:
        return n.encode("cp437").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return n


_nat_re = re.compile(r"(\d+)")


def nat_key(s: str):
    """자연 정렬 키: 'img-2' < 'img-10'."""
    return tuple((0, int(p), "") if p.isdigit() else (1, 0, p.lower())
                 for p in _nat_re.split(s) if p)


def dos_epoch(dt6) -> float:
    try:
        return datetime(*dt6).timestamp()
    except ValueError:
        return 0.0


def _aspect_wh(rec: Rec):
    """EXIF 회전 후 실제 표시 치수(썸네일과 동일 기준으로 일치시킨다)."""
    w, h = rec.width, rec.height
    if w and h:
        try:
            ori = int(rec.exif.get("orientation", 1))
        except Exception:
            ori = 1
        if ori in (5, 6, 7, 8):
            w, h = h, w
    return w, h


def trunc(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


def fmt_bytes(n) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%.0f%s" % (n, unit)) if unit == "B" else ("%.1f%s" % (n, unit))
        n /= 1024
    return "%.1fTB" % n


_bad_chars = re.compile(r'[<>:"|?*\x00-\x1f]')


def safe_name(name: str) -> str:
    return _bad_chars.sub("_", name) or "_"


def fmt_dur(sec) -> str:
    s = max(0, int(sec or 0))
    h, m, s = s // 3600, s // 60 % 60, s % 60
    return "%d:%02d:%02d" % (h, m, s) if h else "%d:%02d" % (m, s)


def left_text(sec) -> str:
    m = int(sec / 60.0 + 0.5)
    return "1분 미만" if m < 1 else "약 %d분" % m if m < 60 else "약 %d시간 %d분" % (m // 60, m % 60)


def resume_point(pos, dur):
    """다음에 이어 볼 자리(초). 짧은 영상이거나 처음/끝 가까이면 None."""
    if not dur or dur < 60 or pos < 10 or pos > dur - max(10.0, min(120.0, dur * 0.05)):
        return None
    return round(pos, 1)


def _unlink(p):
    try:
        os.remove(p)
    except OSError:
        pass
