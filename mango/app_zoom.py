# -*- coding: utf-8 -*-
"""크게 보기의 확대, 이동, 회전, 크기 맞춤."""
from __future__ import annotations

import tkinter as tk

from .config import dbg
from .formats import is_video
from .images import orient_image
from .util import _aspect_wh
from .widgets import _font


class ZoomMixin:
    """크게 보기의 확대, 이동, 회전, 크기 맞춤."""

    # ---- 확대/이동/회전
    def _pv_src(self):
        """지금 보여 줄 그림 (보기용 회전/반전 적용)."""
        pv = self.preview
        im, op = pv.get("pil"), self._rot.get(pv["rec"].name)
        if im is None or not op or is_video(pv["rec"]):
            return im
        c = pv.get("oim")
        if c is None or c[0] is not im or c[1] != op:
            c = pv["oim"] = (im, op, orient_image(im, op))
        return c[2]

    def _pv_full(self):
        """캔버스 전체 크기."""
        cv = self.preview["canvas"]
        return self.preview.get("csz") or (max(60, cv.winfo_width()),
                                           max(60, cv.winfo_height()))

    def _pv_area(self):
        """그림을 놓을 자리의 크기: 대사 목록이 있으면 그 왼쪽만 (늘 왼쪽 위부터)."""
        cw, ch = self._pv_full()
        return (cw - self._cue_width(cw, ch) if self._cue_room() else cw), ch

    def _pv_geometry(self):
        """(배율, 고른 맞춤 방식의 배율, view_crop용 geo). 그릴 것이 없으면 None."""
        pv = self.preview
        im = self._pv_src()
        if im is None:
            return None
        rec, (cw, ch) = pv["rec"], self._pv_area()
        rw, rh = im.size
        if pv.get("tmp"):          # 썸네일/동영상 장면: 실제 크기 기준으로 계산
            aw, ah = pv["vdisp"] or _aspect_wh(rec)
            if not is_video(rec) and self._rot.get(rec.name, (0, 0))[0] % 2:
                aw, ah = ah, aw
            if aw and ah:
                rw, rh = aw, ah
        padx, pady = (76 if cw > 700 and not self._cue_room() else 12), 14
        if self._ss is not None or pv["fs"]:
            padx = pady = 0
        # 작은 사진은 3배까지만 키운다 (동영상은 화면에 꽉 차게)
        whole = max(0.001, min((cw - 2 * padx) / float(rw), (ch - 2 * pady) / float(rh),
                               1e9 if is_video(rec) else 3.0))
        kw, kh, mode = cw / float(rw), ch / float(rh), self._fit_mode()
        if self._ss is not None and mode != "fill":    # 슬라이드쇼에서는 일부만 보이지 않게
            mode = "fit"
        fit = {"width": kw, "height": kh, "fill": max(kw, kh), "orig": 1.0}.get(mode, whole)
        pv["whole"], pv["native"] = whole, (rw, rh)
        s = pv["zs"] or fit
        tw, th = max(1, int(round(rw * s))), max(1, int(round(rh * s)))

        def org(c, t, v):          # 확대된 그림에서 화면 왼쪽(위) 끝의 위치
            if t <= v:
                return -((v - t) // 2)
            return int(max(0, min(t - v, round(c * t - v / 2.0))))

        return s, fit, (tw, th, cw, ch, org(pv["cx"], tw, cw),
                        org(pv["cy"], th, ch))

    def _pv_set_scale(self, s, x=None, y=None):
        """배율 변경 (None=고른 맞춤 방식, 1.0=100%). x, y: 그대로 둘 화면 위치."""
        pv = self.preview
        g = self._pv_geometry() if pv else None
        if g is None:
            return
        _old, fit, (tw, th, cw, ch, x0, y0) = g
        if s is not None:
            s = max(min(fit, pv["whole"], 1.0) * 0.25, min(max(8.0, fit * 4), s))
            if abs(s / fit - 1) < 0.01:
                s = None
        x = cw / 2.0 if x is None else x
        y = ch / 2.0 if y is None else y
        k = (s or fit) / float(_old)
        ntw, nth = tw * k, th * k
        pv["cx"] = ((x0 + x) * k - x + cw / 2.0) / ntw if ntw > cw else 0.5
        pv["cy"] = ((y0 + y) * k - y + ch / 2.0) / nth if nth > ch else 0.5
        pv["zs"] = s
        self._render_preview(strip=False)

    def _pv_zoom(self, k, x=None, y=None):
        g = self._pv_geometry() if self.preview else None
        if g:
            self._pv_set_scale(g[0] * k, x, y)

    def _pv_toggle_100(self, x=None, y=None):
        """고른 맞춤 방식 <-> 100% (이미 100%면 화면 맞춤이나 200%)."""
        pv = self.preview
        g = self._pv_geometry() if pv else None
        if g is None:
            return
        if pv["zs"] is not None:
            self._pv_set_scale(None)
        else:
            w = pv["whole"]
            self._pv_set_scale(1.0 if abs(g[1] - 1) >= 0.01 else
                               w if abs(w - 1) >= 0.01 else 2.0, x, y)

    # ---- 크기 맞춤 방식 (다음 파일에도 그대로 쓰고, 사진과 동영상을 따로 기억한다)
    FITS = (("fit", "화면 맞춤"), ("width", "폭 맞춤"), ("height", "높이 맞춤"),
            ("fill", "꽉 채우기"), ("orig", "원래 크기"))

    def _fit_kind(self):
        return "vid" if is_video(self.preview["rec"]) else "img"

    def _fit_mode(self):
        return self._fit[self._fit_kind()]

    def _pv_home(self):
        """맞춤 방식대로 처음 자리에: 폭에 맞춘 긴 사진은 맨 위부터."""
        top = self._fit_mode() == "width" and self._fit_kind() == "img"
        self.preview.update(zs=None, cx=0.5, cy=0.0 if top else 0.5)

    def _fit_set(self, mode):
        pv = self.preview
        if not pv or self._ss is not None:
            return
        self._fit[self._fit_kind()] = mode
        self._pv_home()
        self._render_preview(strip=False)
        self._state_deb()
        g = self._pv_geometry()
        self._pv_toast(dict(self.FITS)[mode] + (
            "   %d%%" % max(1, round(g[0] * 100)) if g else ""))

    def _fit_key(self, e, mode):
        """Z: 차례로 바꾸기(Shift: 거꾸로), W/A: 그 방식 <-> 화면 맞춤."""
        if e.state & 0x4:              # Ctrl+Z/W/A는 이 단축키가 아니다
            return
        cur = self._fit_mode()
        if mode is None:
            ms = [m for m, _t in self.FITS]
            mode = ms[(ms.index(cur) + (-1 if e.state & 1 else 1)) % len(ms)]
        elif mode == cur and self.preview["zs"] is None:
            mode = "fit"
        self._fit_set(mode)

    def _fit_menu(self, w):
        m = tk.Menu(self.root, tearoff=0, font=_font(9))
        self._fit_menu_items(m)
        m.tk_popup(w.winfo_rootx(), w.winfo_rooty() + w.winfo_height() + 2)

    def _fit_menu_items(self, m):
        pv = self.preview
        self._fit_var.set(self._fit_mode() if pv["zs"] is None else "")
        for (v, t), h in zip(self.FITS, (
                "전체가 보이게", "좌우를 꽉 차게  (W)", "위아래를 꽉 차게",
                "빈 곳 없이, 넘치는 쪽은 잘림  (A)", "100%")):
            m.add_radiobutton(label="%s - %s" % (t, h), value=v, variable=self._fit_var,
                              command=lambda v=v: self._fit_set(v))
        m.add_separator()
        z = tk.Menu(m, tearoff=0, font=_font(9))
        for p in (25, 50, 100, 150, 200, 300, 400):
            z.add_command(label="%d%%" % p,
                          command=lambda p=p: self._pv_set_scale(p / 100.0))
        m.add_cascade(label="지금 파일만 확대·축소", menu=z)
        m.add_command(label="전체화면 끄기  (F)" if pv["fs"] else "전체화면  (F)",
                      command=self._pv_toggle_fs)

    def _pv_scroll(self, d):
        """폭에 맞춘 긴 사진을 휠로 위아래로 (d: 화면 높이 비율). 끝이면 False."""
        pv = self.preview
        if (self._ss is not None or pv["zs"] is not None or self._fit_kind() == "vid"
                or self._fit_mode() != "width"):
            return False
        g = self._pv_geometry()
        if g is None:
            return False
        _tw, th, _cw, ch, _x0, y0 = g[2]
        y = max(0, min(th - ch, y0 + int(ch * d)))
        if th <= ch or y == y0:
            return False
        pv["cy"] = (y + ch / 2.0) / th
        self._pv_moved()
        return True

    def _pv_wheel(self, e):
        pv = self.preview
        if not pv:
            return
        if self._pv_help_scroll(-3 if e.delta > 0 else 3):
            return
        if e.state & 0x4:          # Ctrl+휠: 마우스 위치를 중심으로 확대
            cv = pv["canvas"]
            self._pv_zoom(1.2 ** (e.delta / 120.0),
                          e.x_root - cv.winfo_rootx(),
                          e.y_root - cv.winfo_rooty())
        elif self._cue_at(e.x_root - pv["canvas"].winfo_rootx(),
                          e.y_root - pv["canvas"].winfo_rooty()) is not None:
            pv["cue"]["ptr"] = (e.x_root - pv["canvas"].winfo_rootx(),
                                e.y_root - pv["canvas"].winfo_rooty())
            self._cue_scroll(pv["cue"]["top"] + (-3 if e.delta > 0 else 3))
        elif not self._pv_scroll(-e.delta / 120.0 * 0.2):
            self._nav_preview(-1 if e.delta > 0 else 1)

    def _pv_rotate(self, d):
        self._pv_orient(lambda q, f: ((q + d) % 4, f))

    def _pv_flip(self):
        # 지금 보이는 모습 그대로 좌우를 뒤집는다 (회전한 뒤에도)
        self._pv_orient(lambda q, f: (-q % 4, not f))

    def _pv_orient(self, fn):
        pv = self.preview
        if not pv:
            return
        rec = pv["rec"]
        if is_video(rec):
            self.status("동영상은 회전/반전할 수 없습니다")
            return
        op = fn(*self._rot.get(rec.name, (0, False)))
        if op == (0, False):
            self._rot.pop(rec.name, None)
        else:
            self._rot[rec.name] = op
        self._pv_home()
        self._render_preview(strip=False)

    def _pv_on_arrow(self, e):
        """양옆 이동 화살표 자리인지. 넘기면서 화살표를 다시 그리므로 좌표로 본다."""
        pv = self.preview
        if self._ss is not None or (pv["fs"] and pv["idle"]):
            return False
        cv = pv["canvas"]
        return (abs(e.y - cv.winfo_height() // 2) <= 24
                and min(abs(e.x - 40), abs(e.x - self._pv_area()[0] + 40)) <= 24)

    def _pv_press(self, e):
        pv = self.preview
        if not pv or self._pv_on_arrow(e) or self._cue_press(e):
            return
        g = self._pv_geometry()
        pv["pan"] = {"x": e.x, "y": e.y, "geo": g and g[2], "moved": False,
                     "vid": bool({"vid", "vplay"}
                                 & set(pv["canvas"].gettags("current")))}

    def _pv_motion(self, e):
        pv = self.preview
        p = pv and pv.get("pan")
        if p and p.get("cue") == "bar":
            self._cue_bar(e.y, p["grab"])
        if not p or not p["geo"]:
            return
        dx, dy = e.x - p["x"], e.y - p["y"]
        if not p["moved"] and abs(dx) + abs(dy) < 5:
            return
        p["moved"] = True
        tw, th, cw, ch, x0, y0 = p["geo"]
        if tw <= cw and th <= ch:
            return
        if tw > cw:
            pv["cx"] = (max(0, min(tw - cw, x0 - dx)) + cw / 2.0) / tw
        if th > ch:
            pv["cy"] = (max(0, min(th - ch, y0 - dy)) + ch / 2.0) / th
        pv["canvas"].configure(cursor="fleur")
        self._pv_moved()

    def _pv_moved(self):
        """보이는 자리(cx, cy)가 바뀐 뒤 다시 그린다."""
        pv = self.preview
        # 끄는 동안은 빠르게, 멈추면 선명하게
        pv["geo"] = self._pv_geometry()[2]
        if not self._v_paste(self._pv_src()):
            self._render_preview(strip=False)
        if pv["hq"]:
            self.root.after_cancel(pv["hq"])
        pv["hq"] = self.root.after(120, self._pv_sharpen)

    def _pv_sharpen(self):
        pv = self.preview
        if pv:
            pv["hq"] = None
            self._render_preview(strip=False)

    def _pv_release(self, e):
        pv = self.preview
        p = pv and pv.get("pan")
        if not p:
            return
        pv["pan"] = None
        self._pv_cursor()
        if isinstance(p.get("cue"), tuple):
            q, at = pv["cue"], self._cue_at(e.x, e.y)
            if isinstance(at, int) and at >= 0 and q["cues"][at] == p["cue"]:
                self._cue_go(p["cue"])
        if not p["moved"] and p["vid"] and is_video(pv["rec"]):
            self._v_toggle()           # 동영상 클릭: 재생/일시정지

    def _pv_dblclick(self, e):
        pv = self.preview
        if not pv or self._pv_on_arrow(e) or self._cue_at(e.x, e.y) is not None:
            return
        if is_video(pv["rec"]):
            # 첫 클릭이 바꾼 재생/일시정지를 되돌리고(두 번째 클릭) 전체화면
            self._pv_press(e)
            self._pv_toggle_fs()
        else:
            self._pv_toggle_100(e.x, e.y)

    def _set_full(self, on):
        try:
            if self._full is not None:
                self._full.set(on)
            else:
                self.root.attributes("-fullscreen", on)
        except Exception as exc:
            dbg("fullscreen FAIL %r" % exc)
        # 크기가 바뀐 것을 안쪽 위젯에 바로 알려, 새 크기로 놓는 일을 미루지 않게 한다
        self.root.event_generate("<Configure>")
        self.root.update_idletasks()
