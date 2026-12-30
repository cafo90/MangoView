# -*- coding: utf-8 -*-
"""연 대상의 경로: 원격 주소와 이 PC의 경로를 같은 방식으로 다룬다."""
from __future__ import annotations

import os

from . import mvremote


def is_source(p) -> bool:
    """열 수 있는 대상(zip 파일 또는 폴더)이 실제로 있는지."""
    if mvremote.is_remote(p):      # 서버에 물으면 오래 걸린다: 열 때 확인한다
        return True
    return bool(p) and (os.path.isfile(p) or os.path.isdir(p))


# ---- 연 대상의 경로: 원격 주소(webdavs://…)면 mvremote가, 아니면 os.path가 다룬다

def src_isdir(p) -> bool:
    return mvremote.isdir(p) if mvremote.is_remote(p) else os.path.isdir(p)


def src_abs(p: str) -> str:
    return mvremote.norm(p) if mvremote.is_remote(p) else os.path.abspath(p)


def src_key(p: str) -> str:
    """같은 대상인지 비교할 이름. 원격은 대소문자를 구별한다."""
    return mvremote.norm(p) if mvremote.is_remote(p) else os.path.normcase(os.path.abspath(p))


def src_norm(p: str) -> str:
    return mvremote.norm(p) if mvremote.is_remote(p) else os.path.normpath(p)


def src_join(p: str, *rel) -> str:
    return mvremote.join(p, *rel) if mvremote.is_remote(p) else os.path.join(p, *rel)


def src_dirname(p: str) -> str:
    return mvremote.dirname(p) if mvremote.is_remote(p) else os.path.dirname(p)


def src_open(p, stop=None, prio=False):
    """읽기용으로 연다. prio: 보고 있는 것이라 원격 연결을 먼저 쓴다."""
    return mvremote.open_file(p, stop, prio) if mvremote.is_remote(p) else open(p, "rb")


def local_dir(p) -> str | None:
    """파일 고르는 창이 처음 보일 폴더. 원격이면 없다."""
    if not p or mvremote.is_remote(p):
        return None
    return (p if os.path.isdir(p) else os.path.dirname(p)) or None


def src_label(p: str) -> str:
    """표시용 이름. 드라이브 루트(D:\\)는 basename이 비므로 경로 그대로."""
    return mvremote.label(p) if mvremote.is_remote(p) else os.path.basename(p) or p


def _menu_label(p: str) -> str:
    base = src_label(p)
    if mvremote.is_remote(p):
        return "%s  [%s]" % (base, mvremote.parse(p).host)
    par = os.path.basename(os.path.dirname(p))
    return "%s  [%s]" % (base, par) if par else base
