# -*- coding: utf-8 -*-
"""버튼, 슬라이더 같은 위젯과 그리기 함수."""
from __future__ import annotations

import tkinter as tk

from PIL import Image, ImageDraw, ImageTk

from .theme import ACC, FONT, L_BG, L_BORDER, L_CARD, L_DIM2, L_FG, L_PANEL


# ---------------------------------------------------------------- UI 헬퍼/위젯

def _font(size=9, weight="normal"):
    return (FONT, size, weight)


_FONTS: dict = {}


def _tkfont(font):
    f = _FONTS.get(font)
    if f is None:
        from tkinter import font as tkfont
        f = _FONTS[font] = tkfont.Font(family=font[0], size=font[1],
                                       weight=font[2] if len(font) > 2 else "normal")
    return f


def dpx(w, n):
    """100% 배율의 픽셀 수 -> 지금 배율의 픽셀 수. 글꼴은 배율만큼 커지므로 글자가 들어가는
    자리의 크기는 이것으로 정한다."""
    return int(round(n * max(1.0, w.winfo_fpixels("1i") / 96.0)))


def dp(*n):
    """dpx와 같지만 위젯 없이 여백에 쓴다: dp(8) -> 16, dp(12, 4) -> (24, 8)"""
    r = tuple(dpx(tk._default_root, x) for x in n)
    return r if len(r) > 1 else r[0]


def place_win(win, root, w, h, part=2):
    """창을 100% 배율 기준 w×h로(화면보다 크지 않게) root의 가운데에 놓는다. part: 위쪽 여백의 몫"""
    w = min(dpx(win, w), win.winfo_screenwidth() - 40)
    h = min(dpx(win, h), win.winfo_screenheight() - 120)
    win.geometry("%dx%d+%d+%d" % (
        w, h, max(0, root.winfo_rootx() + (root.winfo_width() - w) // 2),
        max(0, root.winfo_rooty() + (root.winfo_height() - h) // part)))


def fit_text(font, text: str, px: int) -> str:
    """font로 그렸을 때 px 폭 안에 들어가도록 말줄임(한글 폭도 정확히)."""
    f = _tkfont(font)
    if px <= 0:
        return ""
    if f.measure(text) <= px:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if f.measure(text[:mid] + "…") <= px:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo] + "…"


def _hex_rgb(c: str):
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


_CORNERS: dict = {}


def _corner_patch(r: int):
    """반지름 r의 좌상단 모서리 알파 패치(4배 슈퍼샘플링으로 매끈하게)."""
    p = _CORNERS.get(r)
    if p is None:
        from PIL import ImageDraw
        k = 4
        big = Image.new("L", (r * k, r * k), 0)
        ImageDraw.Draw(big).ellipse((0, 0, 2 * r * k - 1, 2 * r * k - 1), fill=255)
        p = _CORNERS[r] = big.resize((r, r), Image.LANCZOS)
    return p


def round_image(im, r: int, bg: str, corners=(True, True, True, True)):
    """모서리 둥근 이미지(바깥은 bg 색). corners = (좌상, 우상, 우하, 좌하)."""
    if im.mode != "RGB":
        im = im.convert("RGB")
    w, h = im.size
    r = max(1, min(int(r), w // 2, h // 2))
    patch = _corner_patch(r)
    mask = Image.new("L", (w, h), 255)
    if corners[0]:
        mask.paste(patch, (0, 0))
    if corners[1]:
        mask.paste(patch.transpose(Image.FLIP_LEFT_RIGHT), (w - r, 0))
    if corners[2]:
        mask.paste(patch.transpose(Image.ROTATE_180), (w - r, h - r))
    if corners[3]:
        mask.paste(patch.transpose(Image.FLIP_TOP_BOTTOM), (0, h - r))
    base = Image.new("RGB", (w, h), _hex_rgb(bg))
    base.paste(im, (0, 0), mask)
    return base


def rrect(c, x0, y0, x1, y1, r, **kw):
    """캔버스에 둥근 사각형(스무스 폴리곤)."""
    r = max(0.0, min(float(r), (x1 - x0) / 2.0, (y1 - y0) / 2.0))
    p = [x0 + r, y0, x0 + r, y0, x1 - r, y0, x1 - r, y0, x1, y0,
         x1, y0 + r, x1, y0 + r, x1, y1 - r, x1, y1 - r, x1, y1,
         x1 - r, y1, x1 - r, y1, x0 + r, y1, x0 + r, y1, x0, y1,
         x0, y1 - r, x0, y1 - r, x0, y0 + r, x0, y0 + r, x0, y0]
    return c.create_polygon(p, smooth=True, **kw)


class FlatButton(tk.Label):
    """평평한 버튼(호버 색 변화). Windows tk.Button보다 색 제어가 정확하다."""

    def __init__(self, parent, text, command=None, bg=L_CARD, fg=L_FG,
                 hover=None, hover_fg=None, font=None, padx=12, pady=5,
                 border=None, **kw):
        if border:
            kw.setdefault("highlightthickness", 1)
            kw.setdefault("highlightbackground", border)
            kw.setdefault("highlightcolor", border)
        else:
            kw.setdefault("highlightthickness", 0)
        super().__init__(parent, text=text, bg=bg, fg=fg,
                         font=font or _font(9), padx=dp(padx), pady=dp(pady),
                         cursor="hand2", bd=0, **kw)
        self.command = command
        self._c = (bg, fg, hover or bg, hover_fg or fg)
        self._in = False
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self.bind("<ButtonRelease-1>", self._click)

    def set_colors(self, bg=None, fg=None, hover=None, hover_fg=None):
        b, f, h, hf = self._c
        self._c = (bg or b, fg or f, hover or h, hover_fg or hf)
        self._paint()

    def _paint(self):
        b, f, h, hf = self._c
        self.configure(bg=h if self._in else b, fg=hf if self._in else f)

    def _enter(self, _e):
        self._in = True
        self._paint()

    def _leave(self, _e):
        self._in = False
        self._paint()

    def _click(self, e):
        if self.command and 0 <= e.x < self.winfo_width() \
                and 0 <= e.y < self.winfo_height():
            self.command()


class FlatCheck(tk.Checkbutton):
    """체크 칸을 글자 크기에 맞게 그린 Checkbutton. Windows의 것은 배율이 높아도 13픽셀 그대로다."""
    _imgs: dict = {}

    def __init__(self, parent, text, variable, bg=L_BG, **kw):
        o = dict(bg=bg, fg=L_FG, activebackground=bg, activeforeground=L_FG, selectcolor=bg,
                 disabledforeground=L_DIM2, font=_font(9), cursor="hand2")
        o.update(kw)
        super().__init__(parent, text=text, variable=variable, indicatoron=False,
                         image=self._img(False), selectimage=self._img(True), compound="left",
                         relief="flat", offrelief="flat", overrelief="flat", bd=0,
                         highlightthickness=0, **o)

    @classmethod
    def _img(cls, on):
        z, root = dp(14), tk._default_root
        im = cls._imgs.get((root, z, on))
        if im is None:
            k = 4                  # 크게 그려 줄인다
            a = Image.new("RGBA", ((z + dp(6)) * k, z * k), (0, 0, 0, 0))      # 오른쪽은 글자와의 간격
            d, e = ImageDraw.Draw(a), z * k - 1
            d.rounded_rectangle((0, 0, e, e), e * 0.2, fill=ACC if on else L_CARD,
                                outline=ACC if on else L_DIM2, width=max(k, e // 14))
            if on:
                d.line([(e * x, e * y) for x, y in ((.24, .52), (.43, .70), (.77, .32))],
                       fill="#ffffff", width=e // 8, joint="curve")
            im = cls._imgs[root, z, on] = ImageTk.PhotoImage(
                a.resize((z + dp(6), z), Image.LANCZOS), master=root)
        return im


class FlatSlider(tk.Canvas):
    """얇은 트랙 + 둥근 노브 슬라이더. on_drag(v) 드래그 중, on_release(v) 놓을 때."""
    PAD = 9

    def __init__(self, parent, from_=0, to=100, value=0, length=120,
                 height=22, bg=L_PANEL, track=L_BORDER, fill=ACC,
                 knob="#ffffff", knob_line=L_BORDER, step=0,
                 on_drag=None, on_release=None, on_hover=None):
        self.PAD = dp(self.PAD)
        super().__init__(parent, width=dp(length), height=dp(height), bg=bg,
                         highlightthickness=0, bd=0, cursor="hand2")
        self.lo, self.hi = float(from_), float(to)
        self.step = step
        self.val = float(value)
        self.cols = (track, fill, knob, knob_line)
        self.on_drag = on_drag
        self.on_release = on_release
        self.dragging = False
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._move)
        self.bind("<ButtonRelease-1>", self._release)
        if on_hover:               # on_hover(값, x): 누르지 않고 올려 둠, 벗어나면 (None, 0)
            self.bind("<Motion>", lambda e: on_hover(self._x2v(e.x), e.x))
            self.bind("<Leave>", lambda e: on_hover(None, 0))
            self.bind("<Button-1>", lambda e: on_hover(None, 0), add="+")

    def get(self):
        return self.val

    def set(self, v):
        self.val = self._clamp(float(v))
        self._draw()

    def set_range(self, from_, to):
        self.lo, self.hi = float(from_), float(to)
        self.val = self._clamp(self.val)
        self._draw()

    def _clamp(self, v):
        v = max(self.lo, min(self.hi, v))
        if self.step:
            v = self.lo + round((v - self.lo) / self.step) * self.step
            v = max(self.lo, min(self.hi, v))
        return v

    def _x2v(self, x):
        w = max(1, self.winfo_width() - 2 * self.PAD)
        t = max(0.0, min(1.0, (x - self.PAD) / float(w)))
        return self._clamp(self.lo + t * (self.hi - self.lo))

    def _draw(self):
        self.delete("all")
        try:
            W = self.winfo_width()
            H = self.winfo_height()
        except Exception:
            return
        if W <= 2 * self.PAD:
            return
        track, fill, knob, line = self.cols
        y = H / 2.0
        span = (self.hi - self.lo) or 1.0
        kx = self.PAD + (self.val - self.lo) / span * (W - 2 * self.PAD)
        self.create_line(self.PAD, y, W - self.PAD, y, width=dp(4), fill=track,
                         capstyle="round")
        if kx > self.PAD + 1:
            self.create_line(self.PAD, y, kx, y, width=dp(4), fill=fill,
                             capstyle="round")
        r = dp(7)
        self.create_oval(kx - r, y - r, kx + r, y + r, fill=knob,
                         outline=line, width=1)

    def _press(self, e):
        self.dragging = True
        self._move(e)

    def _move(self, e):
        v = self._x2v(e.x)
        if v != self.val:
            self.val = v
            self._draw()
            if self.on_drag:
                self.on_drag(v)

    def _release(self, e):
        self.dragging = False
        self.val = self._x2v(e.x)
        self._draw()
        if self.on_release:
            self.on_release(self.val)


class StripScroll(FlatSlider):
    """필름스트립 아래의 스크롤바. 동영상 진행 줄과 헷갈리지 않게 회색 막대만 그린다.
    어느 파일에서도 필름스트립에 전부 보이면 비워 둔다 (높이는 그대로: 그림이 흔들리지 않게)."""
    MIN = 44

    def __init__(self, parent, cell, **kw):
        self.cell = cell           # 필름스트립 칸 간격(px)
        self.grab_x = 0            # 막대 안에서 잡은 자리
        self.over = False
        super().__init__(parent, **kw)
        self.bind("<Enter>", lambda e: self._hover(True))
        self.bind("<Leave>", lambda e: self._hover(False))

    def _hover(self, on):
        self.over = on
        self._draw()

    def _bar(self):
        """(막대 왼쪽 x, 막대 길이, 움직일 수 있는 거리). 필요 없으면 None."""
        W, n = self.winfo_width(), self.hi - self.lo + 1
        # 지금 파일이 늘 가운데라, 끝 파일에서도 다 보이려면 절반에 n칸이 들어가야 한다
        if W <= 2 * self.PAD or (2 * n - 1) * self.cell <= W:
            return None
        room = W - 2 * self.PAD
        w = min(room * 0.8, max(self.MIN, room * W / (self.cell * n)))
        t = (self.val - self.lo) / ((self.hi - self.lo) or 1.0)
        return self.PAD + t * (room - w), w, room - w

    def _x2v(self, x):
        b = self._bar()
        if b is None:
            return self.val
        t = (x - self.grab_x - self.PAD) / b[2]
        return self._clamp(self.lo + max(0.0, min(1.0, t)) * (self.hi - self.lo))

    def _draw(self):
        self.delete("all")
        b = self._bar()
        self.configure(cursor="hand2" if b else "")
        if b is None:
            return
        hot = self.over or self.dragging
        y, h = self.winfo_height() / 2.0, dp(4 if hot else 3)
        rrect(self, b[0], y - h, b[0] + b[1], y + h, h,
              fill="#8b919b" if hot else "#4a4f58", outline="")

    def _press(self, e):
        b = self._bar()
        if b is None:
            return
        # 막대를 잡으면 그 자리에서 끌고, 빈 곳을 누르면 막대 가운데가 그리로 온다
        on = b[0] <= e.x <= b[0] + b[1]
        self.grab_x = e.x - b[0] if on else b[1] / 2.0
        super()._press(e)
        self._draw()

    def _move(self, e):
        if self.dragging:
            super()._move(e)

    def _release(self, e):
        if self.dragging:
            super()._release(e)
