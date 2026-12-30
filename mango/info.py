# -*- coding: utf-8 -*-
"""파일 정보 글."""
from __future__ import annotations

from datetime import datetime

from .formats import is_video
from .names import NAMES, title_of
from .records import Rec
from .subs import sub_names
from .util import fmt_bytes, fmt_dur


# ---------------------------------------------------------------- EXIF 패널 텍스트

_EXIF_LABELS = {
    "make": "제조사", "model": "모델", "orientation": "회전", "software": "소프트웨어",
    "datetime": "EXIF 날짜", "datetime_original": "촬영일(원본)", "datetime_digitized": "촬영일(디지털)",
    "artist": "작성자", "copyright": "저작권", "exposure_time": "셔터", "fnumber": "조리개",
    "iso": "ISO", "focal_length": "초점거리", "focal_35mm": "35mm 환산", "lens_make": "렌즈 제조사",
    "lens_model": "렌즈", "lens_spec": "렌즈 사양", "exposure_program": "노출 프로그램",
    "aperture": "조리개(태그)", "shutter": "셔터(태그)", "exif_width": "EXIF 폭", "exif_height": "EXIF 높이",
    "lat_ref": "위도 ref", "lat": "위도", "lon_ref": "경도 ref", "lon": "경도",
    "duration": "길이", "vcodec": "영상 코덱", "acodec": "소리 코덱", "fps": "프레임",
    "subs": "영상에 든 자막",
    "alt": "고도", "gpstimestamp": "GPS 시각", "gpsdatestamp": "GPS 날짜", "gps": "GPS",
}
_ORIENT = {1: "1 정상", 2: "2 좌우반전", 3: "3 180도", 4: "4 상하반전",
           5: "5 90시계방향+좌우", 6: "6 90도 시계방향", 7: "7", 8: "8 90도 반시계"}


def _fmt_exif_val(key: str, v):
    try:
        if key == "duration":
            return fmt_dur(v)
        if key == "fps":
            return "%g fps" % v
        if key == "subs":
            return sub_names(v)
        if key == "orientation":
            return _ORIENT.get(int(v), str(v))
        if key in ("exposure_time", "shutter") and isinstance(v, (int, float)) and v > 0:
            return ("1/%d초" % round(1 / v)) if v < 1 else ("%g초" % v)
        if key in ("fnumber", "aperture") and isinstance(v, (int, float)):
            return "f/%g" % v
        if key in ("focal_length", "focal_35mm") and isinstance(v, (int, float)):
            return "%gmm" % v
        if isinstance(v, float) and v == int(v) and abs(v) < 1e15:
            return str(int(v))
        if key == "gps" and isinstance(v, list) and len(v) == 2:
            return "%.5f, %.5f" % (v[0], v[1])
        if isinstance(v, list):
            return ", ".join(str(x) for x in v)
        return str(v)
    except Exception:
        return str(v)


def exif_rows(rec: Rec):
    """정보 표시용 [(섹션 제목, [(라벨, 값), ...]), ...]."""
    basic = []
    t = title_of(rec)
    if t:
        basic.append(("제목", t))
        ko = NAMES.want(t)
        if ko:
            basic.append(("제목 번역", ko))
    basic += [("형식", (rec.ext or "?").lstrip(".").upper()),
             ("크기", "%d × %d px" % (rec.width, rec.height) if rec.width else "알 수 없음"),
             ("파일크기", fmt_bytes(rec.size))]
    if rec.date_ts:
        basic.append(("촬영일", "%s  (%s)" % (
            datetime.fromtimestamp(rec.date_ts).strftime("%Y-%m-%d %H:%M:%S"),
            rec.date_src)))
    else:
        basic.append(("촬영일", "없음" if is_video(rec) else "없음 (EXIF/XMP 없음)"))
    basic.append(("수정일",
                  datetime.fromtimestamp(rec.mtime).strftime("%Y-%m-%d %H:%M")))
    rows = []
    e = rec.exif
    if e:
        order = ["duration", "vcodec", "acodec", "fps", "subs", "make", "model", "lens_make", "lens_model", "lens_spec",
                 "datetime_original", "datetime_digitized", "datetime",
                 "iso", "fnumber", "aperture", "exposure_time", "shutter",
                 "exposure_program", "focal_length", "focal_35mm",
                 "orientation", "gps", "lat", "lon", "alt", "gpsdatestamp",
                 "artist", "copyright", "software", "exif_width", "exif_height"]
        seen = {"title"}           # 제목은 기본 정보에
        for k in order:
            if k in e:
                seen.add(k)
                rows.append((_EXIF_LABELS.get(k, k), _fmt_exif_val(k, e[k])))
        for k in sorted(e):
            if k not in seen and k != "gps":
                rows.append((_EXIF_LABELS.get(k, k), _fmt_exif_val(k, e[k])))
    return [("기본 정보", basic), ("동영상" if is_video(rec) else "EXIF", rows)]


def format_exif(rec: Rec) -> str:
    L = ["[%s" % (rec.folder or "(루트)"), " %s]" % rec.fname]
    for sec, rows in exif_rows(rec):
        L.append("")
        L.append("--- %s ---" % sec)
        if not rows:
            L.append("정보 없음")
        for k, v in rows:
            L.append("%-12s: %s" % (k, v))
    return "\n".join(L)
