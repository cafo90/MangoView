# -*- coding: utf-8 -*-
"""전체화면, 창 머리줄, 아이콘."""
from __future__ import annotations

import ctypes

from PIL import Image, ImageDraw, ImageFilter, ImageOps, ImageTk

from .config import dbg
from .winapi import _tk_hwnd


def mango_icon(size: int, tile: bool = True):
    """앱 아이콘: 어두운 타일 위의 망고 (app.ico, 창 아이콘, 헤더 로고 공용)."""
    S = 512
    body = Image.new("L", (S, S), 0)
    d = ImageDraw.Draw(body)
    d.ellipse((96, 150, 366, 420), fill=255)         # 통통한 아래쪽
    d.ellipse((196, 120, 416, 340), fill=255)        # 꼭지 쪽
    d.polygon([(136, 190), (270, 124), (410, 270), (326, 380)], fill=255)
    body = body.filter(ImageFilter.GaussianBlur(30)).point(   # 이음매를 둥글게
        lambda v: max(0, min(255, (v - 118) * 12)))
    fill = Image.linear_gradient("L").rotate(35, expand=True, resample=Image.BICUBIC)
    w = fill.width
    fill = fill.crop((w // 5, w // 5, w - w // 5, w - w // 5)).resize((S, S))
    skin = ImageOps.colorize(fill, "#ffc93f", "#e8603c", mid="#ff9a3c")
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    if tile:
        d.rounded_rectangle((8, 8, S - 8, S - 8), radius=104, fill="#24262a")
    im.paste(skin, (0, 0), body)
    leaf = Image.new("L", (S, S), 0)                 # 두 원이 겹친 부분 = 잎
    a, b = Image.new("L", (S, S), 0), Image.new("L", (S, S), 0)
    ImageDraw.Draw(a).ellipse((190, -62, 420, 168), fill=255)
    ImageDraw.Draw(b).ellipse((250, 40, 480, 270), fill=255)
    leaf.paste(a, (0, 0), b)
    im.paste("#7cc05a", (0, 0), leaf)
    if not tile:
        im = im.crop((76, 30, 436, 430))
        sq = Image.new("RGBA", (400, 400), (0, 0, 0, 0))
        sq.paste(im, (20, 0))
        im = sq
    return im.resize((size, size), Image.LANCZOS)


class WinFull:
    """창을 새로 만들지 않는 전체화면. Tk의 -fullscreen은 창(HWND)을 없앴다가 다시 만들어
    그 사이 바탕화면이 비친다. 여기서는 같은 창의 테두리만 떼고 모니터 크기로 바꾼다."""
    FRAME = 0x00C40000                 # WS_CAPTION | WS_THICKFRAME

    def __init__(self, root):
        self.root = root
        self.saved = None              # 전체화면 전의 (창 위치, 테두리 스타일)
        self.geom = self.size = None   # 전체화면 전의 root.geometry()와 안쪽 크기
        self.bar = None
        self.u = u = ctypes.WinDLL("user32")
        vp, ci = ctypes.c_void_p, ctypes.c_int
        u.GetWindowLongPtrW.argtypes, u.GetWindowLongPtrW.restype = (vp, ci), ctypes.c_ssize_t
        u.SetWindowLongPtrW.argtypes = (vp, ci, ctypes.c_ssize_t)
        u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        u.SetWindowPos.argtypes = (vp, vp, ci, ci, ci, ci, ctypes.c_uint)
        u.GetWindowRect.argtypes = (vp, vp)
        u.MonitorFromWindow.argtypes, u.MonitorFromWindow.restype = (vp, ctypes.c_uint), vp
        u.GetMonitorInfoW.argtypes = (vp, vp)

    def _hwnd(self):
        return int(self.root.wm_frame(), 16)

    def monitor(self):
        """창이 있는 모니터의 (왼쪽, 위, 오른쪽, 아래)."""
        mi = (ctypes.c_uint32 * 10)(40)
        if not self.u.GetMonitorInfoW(self.u.MonitorFromWindow(self._hwnd(), 2), mi):
            raise OSError("GetMonitorInfo")
        return tuple(ctypes.c_int32(v).value for v in mi[1:5])

    def set(self, on):
        if on == (self.saved is not None):
            return
        u, h = self.u, self._hwnd()
        style = u.GetWindowLongPtrW(h, -16)
        if on:
            r = (ctypes.c_int32 * 4)()
            u.GetWindowRect(h, r)
            box = self.monitor()
            self.geom = self.root.geometry()
            self.size = self.root.winfo_width(), self.root.winfo_height()
            self.saved = tuple(r), style & self.FRAME
            # 최대화 표시(WS_MAXIMIZE)는 남겨야 최대화 전의 크기를 잃지 않는다
            style &= ~self.FRAME
        else:
            (box, frame), self.saved = self.saved, None
            style |= frame
        u.SetWindowLongPtrW(h, -16, style)
        self._taskbar(h, on)
        u.SetWindowPos(h, None, box[0], box[1], box[2] - box[0], box[3] - box[1],
                       0x0034)         # NOZORDER | NOACTIVATE | FRAMECHANGED

    def _taskbar(self, h, on):
        """작업 표시줄에 전체화면이라고 알린다 (ITaskbarList2::MarkFullscreenWindow)."""
        try:
            fn = lambda i, *a: ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *a)(
                ctypes.cast(ctypes.cast(self.bar, ctypes.POINTER(ctypes.c_void_p))[0],
                            ctypes.POINTER(ctypes.c_void_p))[i])
            if self.bar is None:
                ole = ctypes.windll.ole32
                ole.CoInitialize(None)
                ids = [(ctypes.c_byte * 16)() for _ in range(2)]
                for g, t in zip(ids, ("{56FDF344-FD6D-11D0-958A-006097C9A090}",
                                      "{602D4995-B13A-429B-A66E-1935E44F4317}")):
                    ole.CLSIDFromString(ctypes.c_wchar_p(t), g)
                bar = ctypes.c_void_p()
                if ole.CoCreateInstance(ids[0], None, 1, ids[1], ctypes.byref(bar)) or not bar:
                    return
                self.bar = bar
                fn(3)(bar)             # HrInit
            fn(8, ctypes.c_void_p, ctypes.c_int)(self.bar, h, int(on))
        except Exception as exc:
            dbg("taskbar FAIL %r" % exc)


def _win_chrome(root, title, icon=False):
    """어두운 타이틀바 + 창 아이콘 (Windows DWM)."""
    try:
        root.update_idletasks()
        hwnd = _tk_hwnd(title)
        if hwnd is not None:
            dwm = ctypes.windll.dwmapi
            val = ctypes.c_int(1)
            for attr in (20, 19):
                try:
                    dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), attr,
                                              ctypes.byref(val),
                                              ctypes.sizeof(val))
                except Exception:
                    pass
    except Exception:
        pass
    if icon:
        try:
            root._icon = [ImageTk.PhotoImage(mango_icon(n)) for n in (64, 32, 16)]
            root.iconphoto(True, *root._icon)
        except Exception:
            pass
