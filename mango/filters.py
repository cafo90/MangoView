# -*- coding: utf-8 -*-
"""정렬과 필터."""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from .formats import is_video
from .util import nat_key


# ---------------------------------------------------------------- 정렬

SORT_LABELS = ("폴더(배우명)", "파일명", "촬영일(EXIF)", "수정일", "파일크기", "해상도", "형식(확장자)")


def _sort_key_fn(label: str):
    if label == "폴더(배우명)":
        return lambda r: (nat_key(r.folder), nat_key(r.fname))
    if label == "파일명":
        return lambda r: (nat_key(r.fname), nat_key(r.folder))
    if label == "촬영일(EXIF)":
        return lambda r: (0, r.date_ts) if r.date_ts else (1, 0.0)
    if label == "수정일":
        return lambda r: (r.mtime, nat_key(r.folder), nat_key(r.fname))
    if label == "파일크기":
        return lambda r: (r.size, nat_key(r.folder), nat_key(r.fname))
    if label == "해상도":
        return lambda r: (r.width * r.height, nat_key(r.folder), nat_key(r.fname))
    return lambda r: (r.ext, nat_key(r.folder), nat_key(r.fname))


# ---------------------------------------------------------------- 필터

FLT_KIND = (("사진+동영상", ""), ("사진만", "image"), ("동영상만", "video"),
            ("보다 만 동영상", "seen"))
FLT_PX = (("모든 해상도", None), ("720p 미만", (1, 720)), ("720p 이상", (720, 1e9)),
          ("1080p 이상", (1080, 1e9)), ("4K 이상", (2160, 1e9)))    # 짧은 변
FLT_DUR = (("모든 길이", None), ("1분 미만", (0, 60)), ("1~5분", (60, 300)),
           ("5~20분", (300, 1200)), ("20분~1시간", (1200, 3600)),
           ("1시간 이상", (3600, 1e9)))
FLT_CAM = "모든 카메라"


def camera_of(rec) -> str:
    return " ".join(str(rec.exif.get("model") or "").split())


def parse_day(s, end=False):
    """'2024', '2024-5', '20240501' 같은 날짜 -> timestamp. end: 그 해/달/날이 끝나는 때.
    빈 글이면 None, 날짜가 아니면 ValueError."""
    s = s.strip()
    if not s:
        return None
    m = (re.fullmatch(r"(\d{4})(\d\d)(\d\d)?", s)
         or re.fullmatch(r"(\d{4})(?:[-./년 ]+(\d{1,2})(?:[-./월 ]+(\d{1,2}))?)?[-./년월일 ]*", s))
    if not m:
        raise ValueError(s)
    y, mo, d = (int(x) if x else None for x in m.groups())
    day = datetime(y, 1 if mo is None else mo, 1 if d is None else d)    # 없는 날짜면 ValueError
    try:
        if end:                    # 다음 해/달/날의 시작
            day += timedelta(days=1 if d else 31 if mo else 366)
            day = day.replace(day=day.day if d else 1, month=day.month if mo else 1)
        return day.timestamp()
    except (OSError, OverflowError):
        raise ValueError(s)


def match_filter(r, f, seen=None) -> bool:
    """f: {kind, px, dur, d0, d1, cam} (없는 것은 따지지 않음).
    크기나 길이를 모르는 파일은 그 조건을 건 동안 빠진다. 날짜는 촬영일, 없으면 수정일."""
    kind = f.get("kind")
    if kind == "image" and is_video(r) or kind in ("video", "seen") and not is_video(r):
        return False
    if kind == "seen" and not (seen and seen(r)):
        return False
    px, dur, cam = f.get("px"), f.get("dur"), f.get("cam")
    if px and not px[0] <= min(r.width or 0, r.height or 0) < px[1]:
        return False
    if dur:
        x = r.exif.get("duration") if is_video(r) else None
        if not x or not dur[0] <= x < dur[1]:
            return False
    if cam and camera_of(r) != cam:
        return False
    d0, d1 = f.get("d0"), f.get("d1")
    if d0 is not None or d1 is not None:
        t = r.date_ts or r.mtime
        if not t or d0 is not None and t < d0 or d1 is not None and t >= d1:
            return False
    return True
