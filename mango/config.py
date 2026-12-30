# -*- coding: utf-8 -*-
"""설정과 캐시의 위치, JSON 저장, 디버그 기록.

CACHE_ROOT, SPEECH_DIR 등은 실행 중에 바뀌므로 config.CACHE_ROOT처럼 모듈로 읽는다
(from .config import CACHE_ROOT로 가져오면 옛 값이 남는다).
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time

from . import __version__, mvremote


APP_NAME = "망고뷰"
COPYRIGHT = "© 2026 sky"
SOURCE_URL = "https://github.com/cafo90/MangoView"      # GPL-3.0: 받은 사람이 소스를 찾는 곳


def _version() -> str:
    """배포판은 1.0.0, 그 밖의 exe는 1.0.0+커밋(build.py가 넣는다), 소스는 1.0.0+source."""
    if not getattr(sys, "frozen", False):
        return __version__ + "+source"
    try:
        with open(os.path.join(sys._MEIPASS, "version.txt"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return __version__ + "+unknown"


VERSION = _version()


def _app_dir() -> str:
    """설정/캐시 폴더. 예전 이름(ImageZipViewer)의 폴더가 있으면 새 이름으로 옮긴다."""
    root = os.environ.get("LOCALAPPDATA", os.path.expanduser("~"))
    new, old = os.path.join(root, "MangoView"), os.path.join(root, "ImageZipViewer")
    if not os.path.isdir(new) and os.path.isdir(old):
        try:
            os.rename(old, new)
        except OSError:        # 예전 버전이 실행 중: 이번에는 그대로 쓰고 다음에 옮김
            return old
    return new


APP_DIR = _app_dir()
if getattr(sys, "frozen", False):
    # PyInstaller exe: 실행 파일 폴더 기준 (image.zip, _carve/spool 함께 둠)
    HERE = os.path.dirname(os.path.abspath(sys.executable))
else:
    HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
mvremote.init(APP_DIR)
DEFAULT_ZIP = os.path.join(HERE, "image.zip")
DBG = os.path.join(HERE, "viewer_debug.log")
RECENT_FILE = os.path.join(APP_DIR, "recent_zips.json")
FAV_FILE = os.path.join(APP_DIR, "favorites_zips.json")
STATE_FILE = os.path.join(APP_DIR, "viewer_state.json")
POS_FILE = os.path.join(APP_DIR, "positions.json")   # zip/폴더별 보던 곳 (App._pos_view)
POS_CAP = 300
VPOS_FILE = os.path.join(APP_DIR, "video_pos.json")  # 동영상별 보던 곳 {video_key: [초, 길이]}
VPOS_CAP = 3000
RECENT_CAP = 20


def _load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save_json(path, obj):
    """다 쓴 뒤에 바꿔치기한다: 쓰다가 꺼져도 예전 내용은 남는다."""
    tmp = "%s.%d-%d.tmp" % (path, os.getpid(), threading.get_ident())
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        for k in range(6):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:    # 다른 스레드나 창이 읽는 중
                time.sleep(0.02 * (k + 1))
        os.remove(tmp)
        dbg("save_json busy %s" % path)
    except Exception as exc:
        dbg("save_json FAIL %s: %s" % (path, exc))
        try:
            os.remove(tmp)
        except OSError:
            pass


def dbg(msg):
    if not os.environ.get("IV_DBG"):
        return
    try:
        with open(DBG, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass


# ---------------------------------------------------------------- 캐시 설정 (크기, 위치)

CACHE_CFG = os.path.join(APP_DIR, "cache.json")   # {"dir", "disk_mb", "mem_mb"}
CACHE_SUB = "MangoViewCache"     # 고른 폴더 안에 만드는 전용 폴더 (사용자 파일과 섞이지 않게)
DISK_CHOICES = (256, 512, 1024, 2048, 5120, 10240, 20480)
MEM_CHOICES = (256, 512, 1024, 2048, 4096)


def set_cache_root(root: str):
    """캐시를 둘 폴더를 정한다. 설정과 최근 목록 등은 늘 APP_DIR에 있다."""
    global CACHE_ROOT, VIDEO_TMP, SPEECH_MODELS, SPEECH_DIR, TRANS_DIR
    CACHE_ROOT = root
    VIDEO_TMP = os.path.join(root, "video_tmp")      # 압축된 zip 속 동영상 재생용
    SPEECH_MODELS = os.path.join(root, "whisper")
    SPEECH_DIR = os.path.join(root, "speech")        # 알아들은 결과
    TRANS_DIR = os.path.join(root, "trans")


def _cache_cfg():
    """(한도 MB, 메모리 한도 MB(0: 자동), 위치(빈 값: 기본))"""
    d = _load_json(CACHE_CFG, {})
    d = d if isinstance(d, dict) else {}

    def num(k, default):
        v = d.get(k)
        ok = isinstance(v, int) and not isinstance(v, bool) and 256 <= v <= 1 << 20
        return v if ok else default

    p = d.get("dir")
    return num("disk_mb", 1024), num("mem_mb", 0), p if isinstance(p, str) else ""


def save_cache_cfg(**kw):
    disk, mem, root = _cache_cfg()
    d = dict({"disk_mb": disk, "mem_mb": mem, "dir": root}, **kw)
    _save_json(CACHE_CFG, d)
    if _load_json(CACHE_CFG, None) != d:
        raise OSError("캐시 설정을 저장하지 못했습니다 (%s)" % CACHE_CFG)


def _init_cache_root():
    """설정한 위치를 쓴다. 쓸 수 없으면(빠진 드라이브 등) 이번만 기본 위치 -> 못 쓴 위치."""
    root = _cache_cfg()[2]
    if root:
        try:
            os.makedirs(root, exist_ok=True)
            set_cache_root(root)
            return ""
        except OSError as exc:
            dbg("cache root FAIL %s" % exc)
    set_cache_root(APP_DIR)
    return root


CACHE_MISSING = _init_cache_root()


def _same_path(a, b) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))
