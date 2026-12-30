# -*- coding: utf-8 -*-
"""Tk 창의 HWND 찾기, 입력기 떼기, 드래그앤드롭 API 준비."""
from __future__ import annotations

import ctypes
import os
import sys


def _tk_hwnds(title):
    """프로세스의 보이는 TkTopLevel 창 HWND 목록(제목 일치 우선)."""
    u = ctypes.windll.user32
    proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    found = []

    def cb(hwnd, _lp):
        pid = ctypes.c_uint()
        u.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
        if pid.value == os.getpid():
            cls = ctypes.create_unicode_buffer(64)
            u.GetClassNameW(ctypes.c_void_p(hwnd), cls, 64)
            if cls.value == "TkTopLevel" and \
                    u.IsWindowVisible(ctypes.c_void_p(hwnd)):
                ttl = ctypes.create_unicode_buffer(512)
                u.GetWindowTextW(ctypes.c_void_p(hwnd), ttl, 512)
                found.append((hwnd, ttl.value))
        return True

    try:
        u.EnumWindows(proc(cb), None)
    except Exception:
        return []
    return [h for h, t in found if t == title] or [h for h, t in found]


def _tk_hwnd(title):
    hs = _tk_hwnds(title)
    return hs[0] if hs else None


# 글자를 입력받는 위젯은 한글 입력기를 그대로 둔다
_IME_KEEP = {"Entry", "TEntry", "TCombobox", "Text", "Spinbox", "TSpinbox"}


def ime_guard(root):
    """글자 입력칸이 아닌 곳에 포커스가 있으면 입력기(IME)를 떼어 둔다.
    한글 입력 상태에서는 F/M/S 같은 글자 키가 입력기로 들어가 조합 글자(ㄹ, ㅡ…)가
    되므로 단축키가 듣지 않는다. Tk는 위젯마다 포커스를 옮겨도 Windows 키보드 포커스는
    창(toplevel)의 HWND 하나에 두므로, 포커스가 바뀔 때마다 그 창의 입력기를
    입력칸이면 되돌리고(IACE_DEFAULT) 아니면 뗀다. 한/영 상태 자체는 바꾸지 않는다."""
    if sys.platform != "win32":
        return
    try:
        imm = ctypes.windll.imm32
        imm.ImmAssociateContext.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
        imm.ImmAssociateContext.restype = ctypes.c_void_p
        imm.ImmAssociateContextEx.argtypes = (ctypes.c_void_p, ctypes.c_void_p,
                                              ctypes.c_uint)
    except Exception:
        return
    state = {}                  # 창 HWND -> 입력기를 뗐는지

    def on_focus(e):
        try:
            off = e.widget.winfo_class() not in _IME_KEEP
            h = e.widget.winfo_toplevel().winfo_id()
        except Exception:
            return              # 문자열 위젯 이름(메뉴 등)이나 이미 없어진 위젯
        if state.get(h) == off:
            return
        try:
            if off:
                imm.ImmAssociateContext(ctypes.c_void_p(h), None)
            else:
                imm.ImmAssociateContextEx(ctypes.c_void_p(h), None, 0x10)  # IACE_DEFAULT
            state[h] = off
        except Exception:
            pass

    root.bind_all("<FocusIn>", on_focus, add="+")


GWLP_WNDPROC = -4
_DND_PROC_CB = None


def _dnd_api():
    """드래그앤드롭 ctypes 프로토타입 설정(1회)."""
    global _DND_PROC_CB
    if _DND_PROC_CB is not None:
        return
    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                       ctypes.c_void_p, ctypes.c_uint]
    shell32.DragQueryFileW.restype = ctypes.c_uint
    user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                         ctypes.c_void_p]
    user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.GetWindowLongPtrW.restype = ctypes.c_void_p
    user32.CallWindowProcW.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                       ctypes.c_uint, ctypes.c_void_p,
                                       ctypes.c_void_p]
    user32.CallWindowProcW.restype = ctypes.c_void_p
    user32.FindWindowExW.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                     ctypes.c_void_p, ctypes.c_void_p]
    user32.FindWindowExW.restype = ctypes.c_void_p
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p,
                                                ctypes.POINTER(ctypes.c_uint)]
    _DND_PROC_CB = ctypes.WINFUNCTYPE(
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
        ctypes.c_void_p, ctypes.c_void_p)
