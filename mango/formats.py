# -*- coding: utf-8 -*-
"""늦게 읽는 라이브러리(av, rawpy 등)와 다루는 파일 형식.

av, rawpy 등은 load_libs가 나중에 채우므로 formats.av처럼 모듈로 읽는다.
"""
from __future__ import annotations

import threading
import warnings

from PIL import ImageFile, features

ImageFile.LOAD_TRUNCATED_IMAGES = True
warnings.filterwarnings("ignore", category=UserWarning)


av = rawpy = pillow_heif = pillow_jxl = None      # load_libs가 채운다
_LIBS = {"ok": False, "lock": threading.Lock()}


def load_libs():
    """무거운 라이브러리(약 0.4초)를 읽는다. 창을 먼저 띄우려고 뒤에서 부른다(App.boot).
    형식(IMAGE_EXTS/VIDEO_EXTS)도 여기서 정해지므로, 그것을 쓰기 전에 반드시 끝나 있어야 한다."""
    global av, rawpy, pillow_heif, pillow_jxl
    if _LIBS["ok"]:
        return
    with _LIBS["lock"]:
        if _LIBS["ok"]:
            return
        try:
            import av          # 동영상(FFmpeg 내장). 없으면 이미지만 다룬다
        except Exception:
            av = None
            VIDEO_EXTS.clear()
        try:
            import rawpy       # 카메라 RAW(LibRaw). 없으면 Pillow가 여는 만큼만 보인다
        except Exception:
            rawpy = None
        try:
            import pillow_heif     # 아이폰 HEIC/HEIF
            pillow_heif.register_heif_opener()
            IMAGE_EXTS.update((".heic", ".heif", ".hif"))
        except Exception:
            pillow_heif = None
        try:
            import pillow_jxl      # JPEG XL (import만 하면 Pillow에 등록됨)
            IMAGE_EXTS.add(".jxl")
        except Exception:
            pillow_jxl = None
        if features.check("avif"):
            IMAGE_EXTS.add(".avif")
        _LIBS["ok"] = True
RAW_EXTS = {".nef", ".cr2", ".cr3", ".arw", ".dng", ".raf", ".orf", ".rw2"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tif", ".tiff",
              ".webp"} | RAW_EXTS       # HEIC/JXL/AVIF는 load_libs가 더한다
VIDEO_EXTS = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".wmv", ".asf",
              ".flv", ".mpg", ".mpeg", ".vob", ".ts", ".mts", ".m2ts",
              ".3gp", ".ogv"}
HEAD_BYTES = 128 * 1024
VIDEO_HEAD = 4 * 1024 * 1024    # 압축된 zip 속 동영상: 정보 확인용으로 풀 앞부분


def is_media(ext: str, size: int) -> bool:
    """목록에 넣을 파일인지. 작은 .ts/.mts는 TypeScript 소스로 보고 뺀다."""
    load_libs()
    if ext in (".ts", ".mts") and size < 2 ** 20:
        return False
    return ext in IMAGE_EXTS or ext in VIDEO_EXTS


DIR_CTYPE = -1   # Rec/ZipEntry.ctype: zip 항목이 아니라 폴더 안의 일반 파일


# ---------------------------------------------------------------- 동영상

def is_video(rec) -> bool:
    return rec.ext in VIDEO_EXTS


# ---------------------------------------------------------------- 자막

SUB_EXTS = {".srt", ".smi", ".sami", ".ass", ".ssa", ".vtt"}
