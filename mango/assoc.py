# -*- coding: utf-8 -*-
"""파일 연결: 탐색기에서 파일을 망고뷰로 열 수 있게 이 사용자의 레지스트리에 등록한다.

기본 앱은 Windows가 사용자만 바꿀 수 있게 막아 둔다(UserChoice). 그래서 여기서는 후보로 등록만 하고
마지막 선택은 Windows 설정의 기본 앱 화면에서 한다. .jpg 같은 확장자의 기본값은 건드리지 않는다.
"""
from __future__ import annotations

import ctypes
import os
import sys
import winreg

from .config import APP_NAME, dbg
from .formats import IMAGE_EXTS, RAW_EXTS, VIDEO_EXTS

# 시험은 IV_ASSOC으로 다른 키에 쓴다 (실제 연결을 건드리지 않게)
ROOT = os.environ.get("IV_ASSOC") or "Software"
NAME = "MangoView"                 # RegisteredApplications의 이름이자 ProgID의 앞부분
CAP = ROOT + "\\" + NAME + "\\Capabilities"
CLASSES = ROOT + "\\Classes"
SETTINGS = "ms-settings:defaultapps?registeredAppUser=" + NAME
HKCU = winreg.HKEY_CURRENT_USER

# 라이브러리를 읽기 전에도 알아야 하므로 load_libs가 더하는 형식까지 적는다
PHOTOS = (IMAGE_EXTS - RAW_EXTS) | {".heic", ".heif", ".hif", ".jxl", ".avif"}
GROUPS = (("사진", tuple(sorted(PHOTOS))), ("카메라 RAW", tuple(sorted(RAW_EXTS))),
          ("동영상", tuple(sorted(VIDEO_EXTS))), ("압축 파일", (".zip",)))
MEDIA = frozenset(PHOTOS | RAW_EXTS | VIDEO_EXTS)
# 처음에 골라 두지 않는 것: .ts/.mts는 TypeScript 소스일 수 있고, zip은 압축 프로그램이 따로 있다
OFF = frozenset((".ts", ".mts", ".zip"))


def split_target(path):
    """켤 때 받은 경로 -> (열 폴더나 zip, 크게 띄울 파일 이름). 탐색기는 파일 경로를 준다."""
    if os.path.splitext(path)[1].lower() in MEDIA and os.path.isfile(path):
        return os.path.dirname(path), os.path.basename(path)
    return path, None


def can_register() -> bool:
    """exe만 등록한다. 소스로 켰으면 연결할 실행 파일이 없다."""
    return bool(getattr(sys, "frozen", False) or os.environ.get("IV_ASSOC"))


def _progid(ext):
    return NAME + ext


def _get(key, name=""):
    try:
        with winreg.OpenKey(HKCU, key) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


def _put(key, name, value):
    with winreg.CreateKeyEx(HKCU, key, 0, winreg.KEY_WRITE) as k:
        winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)


def _drop_value(key, name):
    try:
        with winreg.OpenKey(HKCU, key, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, name)
    except FileNotFoundError:
        pass


def _drop_tree(key):
    try:
        with winreg.OpenKey(HKCU, key) as k:
            subs = [winreg.EnumKey(k, i) for i in range(winreg.QueryInfoKey(k)[0])]
    except FileNotFoundError:
        return
    for s in subs:
        _drop_tree(key + "\\" + s)
    winreg.DeleteKey(HKCU, key)


def _drop_empty(key):
    """값도 하위 키도 없으면 지운다. 다른 프로그램이 쓰는 키는 남는다."""
    try:
        with winreg.OpenKey(HKCU, key) as k:
            used = any(winreg.QueryInfoKey(k)[:2])
        if not used:
            winreg.DeleteKey(HKCU, key)
    except FileNotFoundError:
        pass


def _changed():
    """탐색기에 연결이 바뀌었다고 알린다 (SHCNE_ASSOCCHANGED)."""
    ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)


def registered() -> set:
    """등록해 둔 확장자."""
    try:
        with winreg.OpenKey(HKCU, CAP + "\\FileAssociations") as k:
            return {winreg.EnumValue(k, i)[0] for i in range(winreg.QueryInfoKey(k)[1])}
    except OSError:
        return set()


def registered_exe() -> str:
    """등록된 실행 파일. 등록하지 않았으면 빈 글."""
    return _get(CAP, "Exe") or ""


def _write(exts):
    exe = os.path.abspath(sys.executable)
    for ext in sorted(exts):
        pid = CLASSES + "\\" + _progid(ext)
        _put(pid, "", ext[1:].upper() + " 파일")
        _put(pid + "\\DefaultIcon", "", '"%s",0' % exe)
        _put(pid + "\\shell\\open\\command", "", '"%s" "%%1"' % exe)
        _put(CLASSES + "\\" + ext + "\\OpenWithProgids", _progid(ext), "")
        _put(CAP + "\\FileAssociations", ext, _progid(ext))
    _put(CAP, "ApplicationName", APP_NAME)
    _put(CAP, "ApplicationDescription", "사진과 동영상, zip을 바로 보는 뷰어")
    _put(CAP, "ApplicationIcon", '"%s",0' % exe)
    _put(CAP, "Exe", exe)
    _put(ROOT + "\\RegisteredApplications", NAME, CAP)


def _remove(exts):
    for ext in exts:
        _drop_tree(CLASSES + "\\" + _progid(ext))
        _drop_value(CLASSES + "\\" + ext + "\\OpenWithProgids", _progid(ext))
        _drop_empty(CLASSES + "\\" + ext + "\\OpenWithProgids")
        _drop_empty(CLASSES + "\\" + ext)
        _drop_value(CAP + "\\FileAssociations", ext)


def register(exts):
    """고른 확장자만 등록한다. 예전에 등록했다가 이번에 뺀 것은 지운다."""
    exts = set(exts)
    _remove(registered() - exts)
    _write(exts)
    _changed()


def unregister():
    """등록한 것을 모두 지운다."""
    _remove(registered())
    _drop_value(ROOT + "\\RegisteredApplications", NAME)
    _drop_tree(CAP)
    _drop_empty(ROOT + "\\" + NAME)
    _changed()


def repair():
    """새 버전을 다른 폴더에 풀고 예전 폴더를 지웠으면 지금 exe로 고친다.
    등록된 exe가 아직 있으면 두 벌을 함께 쓰는 것일 수 있으니 그대로 둔다."""
    try:
        old = registered_exe()
        if can_register() and old and not os.path.exists(old):
            _write(registered())
            _changed()
            dbg("assoc repair %s" % old)
    except OSError as exc:
        dbg("assoc repair FAIL %s" % exc)


def defaults() -> set:
    """지금 더블클릭하면 망고뷰로 열리는 확장자."""
    fn = ctypes.windll.shlwapi.AssocQueryStringW
    out = set()
    for ext in registered():
        buf, n = ctypes.create_unicode_buffer(260), ctypes.c_uint(260)
        # 20: ASSOCSTR_PROGID
        if fn(0, 20, ctypes.c_wchar_p(ext), None, buf, ctypes.byref(n)) == 0 \
                and buf.value.lower() == _progid(ext).lower():
            out.add(ext)
    return out
