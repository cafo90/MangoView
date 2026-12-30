# -*- coding: utf-8 -*-
"""한글 조합 글자를 입력칸 안에 그리기."""
from __future__ import annotations

import ctypes
import re
import sys

import tkinter as tk

from . import winapi
from .config import dbg
from .winapi import _dnd_api, GWLP_WNDPROC


# ---- 한글 조합 글자를 입력칸 안에 그리기
# Tk는 조합 중인 글자를 그리지 않아 Windows 입력기가 흰 상자를 따로 띄운다. 그 상자를 끄고
# (_ime_msg) 조합 글자를 칸과 같은 색/글꼴로 직접 그린다(ImeInline).
_IME = {"hwnd": None, "ent": None, "text": ""}   # 직접 그리는 칸과 그 창, 조합 중인 글자


def _ime_msg(h, msg, lp) -> bool:
    """WndProc에서 부른다(Tcl은 부르면 안 된다). 참이면 메시지를 넘기지 않는다."""
    if msg == 0x010D:                  # WM_IME_STARTCOMPOSITION: 흰 상자를 띄우지 않는다
        _IME["text"] = ""
        return True
    if msg == 0x010E:                  # WM_IME_ENDCOMPOSITION
        _IME["text"] = ""
        return False
    imm, text = ctypes.windll.imm32, ""        # WM_IME_COMPOSITION
    ctx = imm.ImmGetContext(ctypes.c_void_p(h))
    if ctx:
        n = imm.ImmGetCompositionStringW(ctypes.c_void_p(ctx), 0x8, None, 0)   # GCS_COMPSTR
        if n > 0:
            buf = ctypes.create_string_buffer(n)
            imm.ImmGetCompositionStringW(ctypes.c_void_p(ctx), 0x8, buf, n)
            text = buf.raw.decode("utf-16-le", "ignore")
        imm.ImmReleaseContext(ctypes.c_void_p(h), ctypes.c_void_p(ctx))
    _IME["text"] = text
    return not (lp or 0) & 0x800       # GCS_RESULTSTR(다 된 글자)는 Tk가 넣는다


class ImeInline:
    """포커스가 있는 Entry에 조합 중인 글자를 그린다. 바뀌면 칸에 <<ImeChange>>를 보낸다."""

    def __init__(self, root, app):
        self.root, self.app = root, app
        self.ent = self.box = self.job = None
        self.shown = ""
        if sys.platform != "win32":
            return
        imm = ctypes.windll.imm32
        imm.ImmGetContext.argtypes = (ctypes.c_void_p,)
        imm.ImmGetContext.restype = ctypes.c_void_p
        imm.ImmReleaseContext.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
        imm.ImmGetCompositionStringW.argtypes = (ctypes.c_void_p, ctypes.c_uint,
                                                 ctypes.c_void_p, ctypes.c_uint)
        root.bind_class("Entry", "<FocusIn>", self._in, add="+")
        root.bind_class("Entry", "<FocusOut>", self._out, add="+")

    def _in(self, e):
        self._out()
        try:
            h = e.widget.winfo_toplevel().winfo_id()
            _ime_arm(self.root, h)   # 메시지는 이 WndProc 하나로 받는다
        except Exception as exc:
            dbg("ime FAIL %r" % exc)
            return
        self.ent = e.widget
        _IME.update(hwnd=h, ent=e.widget, text="")
        self._tick()

    def _out(self, _e=None):
        if self.job:
            self.root.after_cancel(self.job)
        _IME.update(hwnd=None, ent=None, text="")
        self._hide()
        self.ent = self.job = None

    def _hide(self):
        self.shown = ""
        if self.box is not None:
            try:
                self.box.destroy()
            except tk.TclError:
                pass
            self.box = None
            try:
                self.ent.configure(insertbackground=self.caret)
            except tk.TclError:
                pass

    def _tick(self):
        self.job = None
        try:
            if _IME["text"] != self.shown:
                self._draw(_IME["text"])
                self.ent.event_generate("<<ImeChange>>")
        except tk.TclError:            # 창이 닫혔다
            self._out()
            return
        self.job = self.root.after(15, self._tick)

    def _draw(self, text):
        self._hide()
        if not text:
            return
        from tkinter import font as tkfont
        e = self.ent
        if e.selection_present():      # 고른 글자 위에 치면 바꿔 쓴다
            e.delete("sel.first", "sel.last")
        i, end = e.index("insert"), e.index("end")
        # e.bbox()는 tkinter에서 grid bbox라 Tk 명령을 직접 부른다
        x, y, w, _h = e.tk.splitlist(e.tk.call(e._w, "bbox", "insert"))
        x, y, w = int(x), int(y), int(w)
        if i == end and end:           # 맨 끝이면 마지막 글자의 자리를 준다
            x += w
        self.font = tkfont.Font(root=e, font=e.cget("font")).copy()
        self.font.configure(underline=True)
        col = dict(bg=e.cget("bg"), bd=0, padx=0, pady=0, highlightthickness=0)
        box = self.box = tk.Frame(e, bg=col["bg"])
        tk.Label(box, text=text, font=self.font, fg=e.cget("fg"), **col).pack(side="left")
        self.caret = e.cget("insertbackground")
        tk.Frame(box, bg=self.caret, width=1).pack(side="left", fill="y")
        e.configure(insertbackground=col["bg"])    # 원래 커서는 조합하는 동안 숨긴다
        if i < end:                    # 가운데에 넣는 중이면 뒷글자를 밀어 보여 준다
            tk.Label(box, text=e.get()[i:], font=e.cget("font"), fg=e.cget("fg"),
                     **col).pack(side="left")
        else:
            box.update_idletasks()
            x = max(0, min(x, e.winfo_width() - box.winfo_reqwidth() - 2))
        box.place(x=x, y=y, bordermode="outside")
        self.shown = text


def ime_text(ent) -> str:
    """입력칸의 글에 조합 중인 글자를 더한 것 (아직 자음/모음뿐이면 뺀다)."""
    s = ent.get()
    if _IME["text"] and _IME["ent"] is ent:
        i = ent.index("insert")
        s = s[:i] + re.sub("[\u3131-\u318e]", "", _IME["text"]) + s[i:]
    return s


def _ime_arm(root, hwnd):
    """창 하나의 WndProc을 바꿔 한글 조합 메시지를 먼저 본다(_ime_msg).
    WndProc 유실/HWND 재사용 시에도 재설치된다(expect 비교)."""
    _dnd_api()
    user32 = ctypes.windll.user32
    info = root.__dict__.setdefault("_ime_armed", {})
    cur = user32.GetWindowLongPtrW(ctypes.c_void_p(hwnd), GWLP_WNDPROC)
    rec = info.get(hwnd)
    if rec is not None and cur and rec.get("expect") == cur:
        return  # 이미 우리 WndProc 설치됨
    holder = {}

    def proc(h, msg, wp, lp):
        if 0x010D <= msg <= 0x010F and h == _IME["hwnd"] and _ime_msg(h, msg, lp):
            return 0
        return user32.CallWindowProcW(holder.get("old"), h, msg, wp, lp)

    pcb = winapi._DND_PROC_CB(proc)
    holder["old"] = user32.SetWindowLongPtrW(
        ctypes.c_void_p(hwnd), GWLP_WNDPROC, pcb)
    now = user32.GetWindowLongPtrW(ctypes.c_void_p(hwnd), GWLP_WNDPROC)
    info[hwnd] = {"pcb": pcb, "holder": holder, "expect": now}
