# -*- coding: utf-8 -*-
"""크게 보기: 화면, 위아래 바, 사진 불러오기."""
from __future__ import annotations

import ctypes
import io
import os
import time
from datetime import datetime

import tkinter as tk

from PIL import Image, ImageTk

from . import formats, mvremote
from .config import _cache_cfg, dbg
from .formats import is_video
from .images import decode_image, view_crop
from .info import exif_rows
from .names import NAMES
from .speech import ram_mb
from .theme import (
    ACC, FG, FG_DIM, FG_DIM2, FONT, HDR, HDR_BTN, HDR_BTN_HL, HDR_DIM, HDR_FG, HDR_LINE, L_BG,
    PV_BG, PV_PANEL, STRIP_BG)
from .thumbs import read_rec_bytes
from .util import _aspect_wh, fmt_bytes, fmt_dur
from .widgets import _font, _hex_rgb, _tkfont, dp, dpx, fit_text, FlatButton, FlatSlider, rrect, StripScroll


class PreviewMixin:
    """크게 보기: 화면, 위아래 바, 사진 불러오기."""

    # ------------------------------------------------------------ 미리보기

    STRIP_STEP = 76     # 필름스트립 칸 간격(px)

    def _build_preview(self, idx, rec):
        """다크 몰입형 미리보기 오버레이를 만든다 (밝은 툴바/상태바는 숨김)."""
        pf = tk.Frame(self.root, bg=PV_BG)
        # ---- 위: 목록으로 | 파일 정보 | 정보/회전/확대/슬라이드쇼/전체화면
        top = tk.Frame(pf, bg=HDR)
        top.pack(fill="x", side="top")
        FlatButton(top, "←  목록", self.close_preview, bg=HDR, fg=HDR_DIM,
                   hover=HDR_BTN_HL, hover_fg=HDR_FG, padx=10, pady=4
                   ).pack(side="left", padx=dp(12, 4), pady=dp(10))
        tk.Frame(top, bg=HDR_LINE, width=1).pack(side="left", fill="y",
                                                 pady=dp(14), padx=dp(6, 14))
        def tbtn(parent, txt, cmd, **kw):
            o = dict(bg=HDR, fg=HDR_DIM, hover=HDR_BTN_HL, hover_fg=HDR_FG,
                     padx=10, pady=4)
            o.update(kw)
            return FlatButton(parent, txt, cmd, **o)

        tbtn(top, "전체화면", self._pv_toggle_fs).pack(side="right", padx=dp(2, 12))
        ssb = tbtn(top, "슬라이드쇼 ▾", lambda: self._ss_menu(ssb))
        ssb.pack(side="right", padx=dp(2))
        zg = tk.Frame(top, bg=HDR_BTN)
        zg.pack(side="right", padx=dp(8))
        tbtn(zg, "−", lambda: self._pv_zoom(0.8), bg=HDR_BTN,
             font=_font(11), padx=9, pady=1).pack(side="left")
        pct = tk.Label(zg, text="", bg=HDR_BTN, fg=HDR_FG, width=5,
                       font=_font(9), cursor="hand2")
        pct.bind("<Button-1>", lambda e: self._pv_toggle_100())
        pct.pack(side="left")
        tbtn(zg, "+", lambda: self._pv_zoom(1.25), bg=HDR_BTN,
             font=_font(11), padx=9, pady=1).pack(side="left")
        fitb = tbtn(zg, "", lambda: self._fit_menu(fitb), bg=HDR_BTN, fg=HDR_FG,
                    width=11, padx=4)
        fitb.pack(side="left")
        rot = tk.Frame(top, bg=HDR)            # 사진일 때만 (_v_open)
        for txt, cmd in (("↺", lambda: self._pv_rotate(-1)),
                         ("↻", lambda: self._pv_rotate(1)), ("⇋", self._pv_flip)):
            tbtn(rot, txt, cmd, font=_font(11), padx=7, pady=2).pack(side="left")
        exb = tbtn(top, "ⓘ  정보", self._pv_toggle_exif)
        exb.pack(side="right", padx=dp(2))
        folder = tk.Label(top, text="", bg=HDR, fg=HDR_DIM, font=_font(10))
        folder.pack(side="left")
        name = tk.Label(top, text="", bg=HDR, fg=HDR_FG, anchor="w",
                        font=_font(10, "bold"))
        name.pack(side="left")
        meta = tk.Label(top, text="", bg=HDR, fg=HDR_DIM, anchor="w",
                        font=_font(9))
        meta.pack(side="left", padx=dp(14, 0))

        # ---- 아래: 위치/단축키 바, 그 위에 스크롤바와 필름스트립
        bot = tk.Frame(pf, bg=HDR)
        bot.pack(fill="x", side="bottom")
        cnt = tk.Label(bot, text="", bg=HDR, fg=HDR_FG, width=13, anchor="w",
                       font=_font(9, "bold"))
        cnt.pack(side="left", padx=dp(18, 4), pady=dp(7))
        hint = tk.Label(bot, text="← →  이동 · 5초    Shift+← →  이전 · 다음    Enter  전체화면    Space  재생 · 다음    "
                                  "Esc  닫기    ?  단축키 모두 보기",
                        bg=HDR, fg="#6f747c", font=_font(8), cursor="hand2")
        hint.bind("<Button-1>", lambda e: self._pv_help())
        hint.pack(side="right", padx=dp(18))
        job = tk.Label(bot, text="", bg=HDR, fg=ACC, font=_font(9))    # 자막 만들기 진행
        sc = StripScroll(pf, self.STRIP_STEP, from_=0, to=1, value=0, length=200,
                         height=14, bg=STRIP_BG, on_drag=self._pv_scale_drag,
                         on_release=self._pv_scale_release)
        sc.pack(fill="x", side="bottom")
        strip = tk.Canvas(pf, bg=STRIP_BG, height=82, highlightthickness=0)
        strip.pack(fill="x", side="bottom")
        line = tk.Frame(pf, bg="#1d2025", height=1)
        line.pack(fill="x", side="bottom")
        strip.bind("<Button-1>", self._strip_click)
        strip.bind("<Configure>", lambda e: self._draw_strip())

        # ---- 동영상 조작 줄 (동영상일 때만 필름스트립 위에 표시)
        vbar = tk.Frame(pf, bg=HDR)
        vplay = tbtn(vbar, "▶", self._v_toggle, fg=HDR_FG, width=3, padx=6)
        vplay.pack(side="left", padx=dp(14, 4), pady=dp(6))
        vtime = tk.Label(vbar, text="", bg=HDR, fg=HDR_FG, anchor="w",
                         font=_font(9))
        vtime.pack(side="left", padx=dp(2, 4))
        vvol = FlatSlider(vbar, from_=0, to=1, value=self._vol, length=90,
                          height=22, bg=HDR, track="#34373d", fill=HDR_FG,
                          knob=HDR_FG, knob_line=HDR, on_drag=self._v_volume,
                          on_release=self._v_volume)
        vvol.pack(side="right", padx=dp(0, 18))
        vmute = tbtn(vbar, "", self._v_mute, padx=8)
        vmute.pack(side="right", padx=dp(8, 2))
        vnote = tk.Label(vbar, text="", bg=HDR, fg=HDR_DIM, font=_font(8))
        vnote.pack(side="right")
        vshot = tbtn(vbar, "장면 저장", self._shot_save, padx=8)
        vshot.pack(side="right", padx=dp(4, 0))
        # 자막 메뉴 | 음성 인식 켜기 또는 켜짐/꺼짐 | 대사 목록 | 지금 자막 (_sub_row)
        sbar = tk.Frame(vbar, bg=HDR)
        sbar.pack(side="right")
        vsub = tbtn(sbar, "자막 ▾", lambda: self._sub_menu(vsub), bg=HDR_BTN, fg=HDR_FG)
        vsub.pack(side="left", padx=dp(0, 4))
        son = tbtn(sbar, "", None)
        clist = tbtn(sbar, "대사", self._cue_toggle, padx=8)
        sbox = tk.Frame(sbar, bg=HDR, width=1,       # 글이 바뀌어도 옆이 흔들리지 않게
                        height=max(26, _tkfont(_font(9)).metrics("linespace") + 6))
        sbox.pack_propagate(False)
        sinfo = tk.Label(sbox, text="", bg=HDR, fg=HDR_FG, anchor="w",
                         font=_font(9), cursor="hand2")
        sinfo.bind("<Button-1>", lambda e: self._sub_menu(vsub))
        sinfo.pack(side="left", fill="both", expand=True)
        vseek = FlatSlider(vbar, from_=0, to=1, value=0, length=200, height=22,
                           bg=HDR, track="#34373d", fill=ACC, knob=HDR_FG,
                           knob_line=HDR, on_drag=self._v_drag,
                           on_release=self._v_release, on_hover=self._tip_hover)
        vseek.pack(side="left", fill="x", expand=True, padx=dp(4, 12))
        tip = tk.Label(pf, bg="#1a1d22", fg=HDR_FG, font=_font(9, "bold"), compound="top",
                       bd=0, padx=dp(4), pady=dp(4), highlightthickness=1,
                       highlightbackground="#3a3f47")

        # ---- 가운데: 이미지 캔버스 (정보는 그 위에 겹쳐 그린다: _info_draw)
        body = tk.Frame(pf, bg=PV_BG)
        body.pack(fill="both", expand=True)
        cv = tk.Canvas(body, bg=PV_BG, highlightthickness=0)
        cv.pack(side="left", fill="both", expand=True)
        cv.bind("<Configure>", lambda e: (self._render_preview(), self._pv_help_fit()))
        cv.bind("<Button-1>", self._pv_press)
        cv.bind("<B1-Motion>", self._pv_motion)
        cv.bind("<ButtonRelease-1>", self._pv_release)
        cv.bind("<Double-Button-1>", self._pv_dblclick)
        cv.bind("<Motion>", self._cue_motion)
        cv.bind("<Leave>", self._cue_motion)
        cv.bind("<Button-2>", lambda e: self._pv_toggle_fs())
        cv.bind("<Button-3>", lambda e: self.show_menu(e, [self.preview["rec"]]))

        pv = {
            "frame": pf, "canvas": cv, "name": name, "folder": folder,
            "meta": meta, "count": cnt, "pct": pct, "fitb": fitb, "exif_btn": exb, "exif_on": False,
            "zs": None, "cx": 0.5, "cy": 0.5, "pan": None, "hq": None,
            "fs": False, "idx": idx, "rec": rec, "pil": None,
            "tmp": False, "photo": None, "drag": False, "sidx": idx,
            "sup": False, "top": top, "bot": bot, "strip": strip, "scale": sc,
            "line": line, "body": body, "vbar": vbar, "vplay": vplay, "vtime": vtime,
            "vseek": vseek, "vmute": vmute, "vshot": vshot, "vnote": vnote, "vdisp": None,
            "vvol": vvol, "chrome": None, "rtop": False, "rbot": False,
            "idle": False, "ptr": None, "toast": None, "toast_t": None,
            "hint": hint, "job": job,
            "help": None, "rot": rot, "sbar": sbar, "vsub": vsub, "son": son, "sbox": sbox, "sinfo": sinfo,
            "clist": clist, "cue": self._cue_new(), "sr_t": 0.0, "sub_txt": "", "sub_pick": None,
            "sub_enc": {}, "sp_note": "", "sp_t": 0.0,
            "tip": tip, "tip_t": None, "tip_im": None, "tip_ph": None}
        return pv

    def _pv_updown(self, d):
        """↑↓: 사진은 확대/축소, 동영상은 볼륨."""
        if self._pv_help_scroll(-d):
            return
        if not is_video(self.preview["rec"]):
            self._pv_zoom(1.25 if d > 0 else 0.8)
            return
        v = max(0.0, min(1.0, round(self._vol + 0.05 * d, 2)))
        self.preview["vvol"].set(v)
        self._v_volume(v)
        self._pv_toast("볼륨 %d%%" % round(v * 100))

    def _pv_arrow(self, d, sec):
        """←→: 동영상은 sec초 이동, 사진과 재생할 수 없는 동영상은 이전/다음."""
        pv = self.preview
        if is_video(pv["rec"]) and not pv.get("err"):
            self._v_skip(d * sec)
        else:
            self._nav_preview(d)

    def _pv_digit(self, n):
        """숫자 키: 동영상은 n/10 위치로, 사진은 1=100%, 0=맞춤."""
        pv = self.preview
        pl = self._player
        if is_video(pv["rec"]) and not pv.get("err"):
            if pl is not None and pl.duration:
                t = pl.duration * n / 10.0
                pl.seek(t)
                self._cue_follow()
                self._pv_toast("%d%%   %s" % (n * 10, fmt_dur(t)))
        elif n == 0:
            self._fit_set("fit")
        elif n == 1:
            self._pv_set_scale(1.0)

    def _pv_space(self):
        """재생/일시정지. 멈출 것이 없는 일반 사진은 다음으로."""
        if (self._ss is None and self._anim is None
                and not is_video(self.preview["rec"])):
            self._nav_preview(1)
        else:
            self._v_toggle()

    def open_preview(self, idx):
        if idx is None or idx < 0 or idx >= len(self.view_recs):
            return
        self.grid.hover_stop()
        rec = self.view_recs[idx]
        self.grid.sel = idx
        first = self.preview is None
        if first:
            self.preview = self._build_preview(idx, rec)
        pv = self.preview
        prev_idx = pv.get("idx")
        pv["dir"] = (-1 if (prev_idx is not None and idx < prev_idx)
                     else 1 if prev_idx is not None and idx > prev_idx
                     else pv.get("dir", 1))
        pv.update(idx=idx, rec=rec, pil=None, tmp=False, photo=None, err=None,
                  pan=None, oim=None, geo=None, vsize=None, vpaused=None)
        self._pv_home()
        self._v_open(rec)
        cached = self._pv_cache_get(rec.name)
        with self._pv_cv:
            pv["err"] = self._pv_failed.get(rec.name)
        if cached is not None:
            # 미리 읽어둔 원본이 있으면 바로 표시
            pv["pil"] = cached
            self._anim_start(rec, cached)
        else:
            # 원본을 읽는 동안 썸네일을 먼저 띄워 즉시 반응하게
            data = None
            try:
                _x, _y, w, h = self.grid.layout[idx]
                data = self.thumb_bytes.get((rec.name, (w, h)))
            except Exception:
                pass
            if data is None:
                # 그리드 크기 썸네일이 없으면 메모리에 있는 아무 크기나(큰 것 우선)
                best = -1
                for (nm, wh), d in self.thumb_bytes.items():
                    if nm == rec.name and wh[0] * wh[1] > best:
                        best, data = wh[0] * wh[1], d
            if data is not None:
                try:
                    im = Image.open(io.BytesIO(data))
                    im.load()
                    pv["pil"], pv["tmp"] = im, True
                except Exception:
                    pass
        if first:
            # 그리드 위에 한 겹 쌓기 (밝은 툴바/상태바는 숨겨 몰입감 유지).
            # 먼저 덮고 나서 치워야 그 사이 빈 창이 비치지 않는다
            self.root.configure(bg=PV_BG)
            pv["frame"].place(x=0, y=0, relwidth=1, relheight=1)

            def settle():
                if self.preview is pv:
                    for w in (self.chrome_top, self.chrome_bot, self.grid.frame):
                        w.pack_forget()
            self.root.after_idle(settle)
            pv["frame"].focus_set()
            if self._exif_pref:
                self._pv_toggle_exif()
        self.show_info(rec)
        self._set_preview_text(rec)
        self._render_preview()
        if self._ss is not None:
            self._ss["t"] = None
            self._ss_plan()
        self._load_preview(rec)
        self._pv_sync_scale(idx)
        self.grid.reveal_sel()

    def pv_guard(self):
        """한 번 눌러 연 직후: 습관대로 두 번 누른 것의 둘째가 새 화면의
        일시정지나 다른 버튼을 누르지 않게 더블클릭 시간만큼 마우스를 붙잡아 둔다."""
        pv = self.preview
        if pv is None:
            return
        w = tk.Frame(pv["frame"])      # 보이지 않는다. 미리보기가 닫히면 함께 사라진다
        w.place(x=-9, y=-9, width=1, height=1)
        w.update_idletasks()
        try:
            w.grab_set()
        except tk.TclError:
            w.destroy()
            return
        self.root.after(ctypes.windll.user32.GetDoubleClickTime(), w.destroy)

    def _pv_count_text(self, idx):
        return "%s / %s" % (format(idx + 1, ","), format(len(self.view_recs), ","))

    def _pv_sync_scale(self, idx):
        pv = self.preview
        if not pv:
            return
        n = len(self.view_recs)
        sc = pv.get("scale")
        if sc is not None and not sc.dragging:
            sc.set_range(0, max(0, n - 1))
            sc.set(idx)
        pv["count"].configure(text=self._pv_count_text(idx))

    def _pv_scale_drag(self, val):
        pv = self.preview
        if not pv:
            return
        idx = max(0, min(len(self.view_recs) - 1, int(round(val))))
        pv["drag"] = True
        pv["sidx"] = idx
        pv["count"].configure(text=self._pv_count_text(idx))

    def _pv_scale_release(self, val):
        pv = self.preview
        if not pv:
            return
        pv["drag"] = False
        idx = max(0, min(len(self.view_recs) - 1, int(round(val))))
        if idx != pv["idx"]:
            self.open_preview(idx)
        else:
            self._pv_sync_scale(idx)

    def _pv_jump(self, idx):
        pv = self.preview
        if not pv or idx == pv["idx"]:
            return
        self.open_preview(idx)

    def _set_preview_text(self, rec):
        pv = self.preview
        try:
            try:
                avail = max(240, self.root.winfo_width() - (820 if is_video(rec) else 910))
            except Exception:
                avail = 600
            pv["folder"].configure(text="%s  /  " % fit_text(
                _font(10), rec.folder or "(루트)", int(avail * 0.35)))
            pv["name"].configure(text=fit_text(_font(10, "bold"), rec.fname,
                                               int(avail * 0.65)))
            rw, rh = _aspect_wh(rec)
            parts = []
            if rw:
                parts.append("%d × %d" % (rw, rh))
            if is_video(rec) and rec.exif.get("duration"):
                parts.append(fmt_dur(rec.exif["duration"]))
            if rec.date_ts:
                parts.append(datetime.fromtimestamp(rec.date_ts).strftime("%Y-%m-%d"))
            parts.append(fmt_bytes(rec.size))
            pv["meta"].configure(text="   ·   ".join(parts))
            pv["count"].configure(text=self._pv_count_text(pv["idx"]))
        except Exception:
            pass

    def _info_draw(self):
        """정보를 그림 위 오른쪽에 반투명하게 겹쳐 그린다 (그림 크기는 바뀌지 않는다).
        "vid" 꼬리표를 함께 달아 클릭은 밑의 그림을 누른 것과 같다."""
        pv, ss = self.preview, self._ss
        cv, rec = pv["canvas"], pv["rec"]
        cv.delete("info")
        if not (ss["info"] if ss else pv["exif_on"]):
            return
        cw, ch = self._pv_area()
        if cw < 300:                   # 아직 자리가 잡히지 않았다: <Configure> 때 다시 그린다
            return
        em, pad = _tkfont(_font(9)).measure("가"), 16
        right = cw - (16 if ss else 76)          # 양옆 이동 화살표를 가리지 않게
        w = min(em * 28, right - 16)
        x, top = right - w, 14
        if pv["rtop"] and (pv["fs"] or ss):      # 겹쳐 나온 위 바에 가리지 않게
            top += pv["top"].winfo_reqheight()
        inner, col = w - 2 * pad, int(w * 0.34)
        bottom, y = ch - 14 - pad, top + pad
        tags = ("info", "vid")

        def put(px, text, width, fill, font):
            t = cv.create_text(px, y, text=text, width=width, fill=fill, font=font,
                               anchor="nw", tags=tags)
            return t, cv.bbox(t)[3]

        lines = [(None, rec.fname, FG, _font(10, "bold"), 0)]
        ko = NAMES.want(os.path.splitext(rec.fname)[0], name=True)
        if ko:
            lines.append((None, ko, ACC, _font(9), 0))
        lines.append((None, rec.folder or "(루트)", FG_DIM, _font(9), 0))
        for sec, rows in exif_rows(rec):
            lines.append((None, sec, ACC, _font(8, "bold"), 8))
            lines += [(k, str(v), FG, _font(9), 0) for k, v in rows] or [
                (None, "정보 없음", FG_DIM, _font(9), 0)]
        more = _tkfont(_font(9)).metrics("linespace")
        for i, (k, v, fill, font, gap) in enumerate(lines):
            y += gap
            ids = []
            if k is None:
                t, y1 = put(x + pad, v, inner, fill, font)
            else:
                t, y1 = put(x + pad, k, col - 8, FG_DIM, font)
                ids.append(t)
                t, y2 = put(x + pad + col, v, inner - col, fill, font)
                y1 = max(y1, y2)
            ids.append(t)
            # 창이 낮으면 들어가는 데까지만
            if y1 > bottom - (more + 4 if i < len(lines) - 1 else 0):
                cv.delete(*ids)
                y = put(x + pad, "… %d줄 더 있음 (우클릭: 정보 복사)" % (len(lines) - i),
                        inner, FG_DIM, _font(9))[1]
                break
            y = y1 + 4
        size = (w, max(1, y + pad - 4 - top))
        if pv.get("info_ph") is None or pv["info_ph"][0] != size:
            im = Image.new("RGBA", size, _hex_rgb("#1a1d22") + (210,))
            pv["info_ph"] = (size, ImageTk.PhotoImage(im))
        cv.create_rectangle(x, top, x + w - 1, top + size[1] - 1, outline="#3a3f47",
                            tags=tags)     # 그림 밖 여백에 걸쳐도 한 상자로 보이게
        cv.tag_lower(cv.create_image(x, top, image=pv["info_ph"][1], anchor="nw",
                                     tags=tags + ("info_bg",)), "info")

    def _pv_toggle_exif(self):
        pv = self.preview
        if not pv:
            return
        if self._ss is not None:       # 슬라이드쇼 동안만 잠깐 보기
            self._ss["info"] = not self._ss["info"]
            self._pv_chrome()
            return
        pv["exif_on"] = self._exif_pref = not pv["exif_on"]
        if pv["exif_on"]:
            pv["exif_btn"].set_colors(bg=HDR_BTN, fg=ACC, hover=HDR_BTN_HL,
                                      hover_fg=ACC)
        else:
            pv["exif_btn"].set_colors(bg=HDR, fg=HDR_DIM, hover=HDR_BTN_HL,
                                      hover_fg=HDR_FG)
        self._pv_chrome()

    # ---- 위아래 바 / 전체화면
    def _pv_chrome(self):
        """위아래 바와 정보를 지금 상태에 맞게 놓는다.

        평소에는 이미지 둘레에 두고, 전체화면에서는 숨겼다가 마우스를 끝으로 가져가면
        이미지 위에 겹쳐 보여 준다 (이미지 크기가 바뀌지 않게)."""
        pv = self.preview
        ss, vid = self._ss, is_video(pv["rec"])
        over = bool(pv["fs"] or ss)
        top = not over or (ss is None and pv["rtop"])
        bot = not over or (ss is None and pv["rbot"])
        info = ss["info"] if ss else pv["exif_on"]
        key = (over, top, bot, vid, info)
        if key == pv["chrome"]:
            return
        pv["chrome"] = key
        self._tip_hide()
        off = 0
        for k, on in (("top", top), ("bot", bot), ("scale", bot), ("strip", bot),
                      ("line", bot), ("vbar", bot and vid)):
            w = pv[k]
            if not on:
                w.pack_forget()
                w.place_forget()
            elif not over:
                w.place_forget()
                w.pack(fill="x", side="top" if k == "top" else "bottom",
                       before=pv["body"])
            else:
                w.pack_forget()
                if k == "top":
                    w.place(x=0, y=0, relwidth=1)
                else:
                    w.place(x=0, rely=1.0, y=-off, anchor="sw", relwidth=1)
                    off += w.winfo_reqheight()
                tk.Misc.tkraise(w)     # Canvas.lift는 그림 항목용이라 쓸 수 없음
        self._info_draw()
        self._cue_draw()
        self._sub_draw(True)           # 아래 바를 피해 자리를 옮긴다

    def _pv_cursor(self):
        pv = self.preview
        if pv:
            pv["canvas"].configure(cursor="none" if self._ss or (
                pv["fs"] and pv["idle"]) else "hand2" if pv["cue"]["hot"] >= 0 else "")

    def _pv_set_idle(self, on):
        """전체화면에서 마우스를 쓰지 않는 동안 커서와 양옆 화살표를 숨긴다."""
        pv = self.preview
        if pv["idle"] != on:
            pv["idle"] = on
            pv["canvas"].itemconfigure("chev", state="hidden" if on else "normal")
            self._pv_cursor()

    def _pv_fs_tick(self, pv):
        """전체화면: 마우스 위치를 보고 바와 커서를 보이거나 숨긴다."""
        if self.preview is not pv or not pv["fs"]:
            return
        pv["fs_after"] = self.root.after(80, self._pv_fs_tick, pv)
        if self._ss is not None or pv["pan"] or any(
                pv[k].dragging for k in ("scale", "vseek", "vvol")):
            return
        f, now = pv["frame"], time.monotonic()
        ptr = self.root.winfo_pointerxy()
        if ptr != pv["ptr"]:
            pv["ptr"], pv["ptr_t"] = ptr, now
        x, y = ptr[0] - f.winfo_rootx(), ptr[1] - f.winfo_rooty()
        h = f.winfo_height()
        inside = 0 <= x < f.winfo_width() and 0 <= y < h
        # 끝에 닿으면 나타나고, 바에서 조금 벗어날 때까지는 그대로 둔다
        th = pv["top"].winfo_reqheight() + 16 if pv["rtop"] else 4
        bars = ["bot", "scale", "strip", "line"] + ["vbar"] * is_video(pv["rec"])
        bh = (sum(pv[k].winfo_reqheight() for k in bars) + 16
              if pv["rbot"] else 4)
        pv["rtop"], pv["rbot"] = inside and y < th, inside and y >= h - bh
        self._pv_chrome()
        self._pv_set_idle(now - pv["ptr_t"] > 2
                          and not (pv["rtop"] or pv["rbot"]))

    def _pv_escape(self):
        """한 단계씩 나간다: 도움말 -> 슬라이드쇼 -> 전체화면 -> 목록."""
        if self.preview["help"] is not None:
            self._pv_help()
        elif self._ss:
            self.ss_stop()
        elif self.preview["fs"]:
            self._pv_toggle_fs()
        else:
            self.close_preview()

    def _pv_toast(self, text, ms=1200):
        """화면 위쪽에 잠깐 보이는 안내 (ms=None: 다음 안내까지 계속)."""
        pv = self.preview
        if pv is None:
            return
        if pv["toast_t"] is not None:
            self.root.after_cancel(pv["toast_t"])
            pv["toast_t"] = None
        pv["toast"] = text
        self._pv_toast_draw()

        def clear():
            pv["toast"] = pv["toast_t"] = None
            if self.preview is pv:
                pv["canvas"].delete("toast")

        if ms:
            pv["toast_t"] = self.root.after(ms, clear)

    def _pv_toast_draw(self):
        pv = self.preview
        cv = pv["canvas"]
        cv.delete("toast")
        if not pv["toast"]:
            return
        cx = self._pv_area()[0] // 2
        t = cv.create_text(cx, 88, text=pv["toast"], fill=FG, font=_font(11),
                           tags=("toast",))
        x0, y0, x1, y1 = cv.bbox(t)
        rrect(cv, x0 - 18, y0 - 9, x1 + 18, y1 + 9, 10, fill="#1a1d22",
              outline="#2b2f36", tags=("toast",))
        cv.tag_raise(t)

    PV_KEYS = (
        ("키보드", (
            ("← →", "사진 이전·다음 / 동영상 5초 이동"),
            ("Ctrl+← →", "동영상 30초 이동"),
            ("J / L", "동영상 10초 이동"),
            ("0 ~ 9", "동영상 그 비율 위치로 (0=처음, 5=절반)"),
            ("Shift+← →  /  PgUp PgDn", "이전 / 다음"),
            ("Home / End", "처음 / 마지막"),
            ("↑ ↓", "사진 확대·축소 / 동영상 볼륨"),
            ("Z / Shift+Z", "크기 맞춤 바꾸기 (화면·폭·높이·꽉·원래)"),
            ("W / A", "폭 맞춤 / 꽉 채우기 (한 번 더: 화면 맞춤)"),
            ("+ −", "확대·축소"),
            ("1 / 0", "사진 100% / 화면 맞춤"),
            ("R / Shift+R / H", "회전 / 반대로 / 좌우 반전"),
            ("Space / K", "재생·정지 (Space: 일반 사진은 다음)"),
            ("Backspace", "목록으로 (사진은 Alt+↑도)"),
            ("M", "음소거"),
            ("S", "자막 켜기·끄기"),
            ("D", "대사 목록 (누르면 그 대사로)"),
            ("[  ]", "자막 0.5초 빠르게 / 늦게"),
            ("Alt+← → ↑ ↓", "동영상 자막 위치 옮기기"),
            ("Alt+Insert / Alt+Del", "자막 크게 / 작게"),
            ("Ctrl+Shift+F", "대사 검색"),
            ("F / Enter / F11", "전체화면 (Alt+Enter도)"),
            ("T", "항상 위"),
            ("F5", "슬라이드쇼"),
            ("Tab / I", "정보 켜기·끄기"),
            ("Del", "지금 보는 파일 삭제"),
            ("Ctrl+C / Ctrl+E", "복사 / 내보내기"),
            ("Ctrl+Shift+C", "파일 경로 복사"),
            ("Ctrl+S", "동영상의 지금 장면 저장"),
            ("Esc", "한 단계씩 나가기"))),
        ("마우스", (
            ("휠", "이전 / 다음 (폭 맞춤한 긴 사진은 스크롤)"),
            ("Ctrl+휠", "커서 위치 확대·축소"),
            ("끌기", "화면보다 큰 사진·동영상 이동"),
            ("클릭", "동영상 재생·정지"),
            ("대사 목록에서", "클릭: 그 대사로 / 휠: 훑어보기"),
            ("재생 막대에 올리기", "그 시각의 장면 보기"),
            ("더블클릭", "사진 맞춤 ↔ 100% / 동영상 전체화면"),
            ("휠 클릭", "전체화면"),
            ("뒤로 버튼", "목록으로"),
            ("앞으로 버튼", "다음"),
            ("오른쪽 클릭", "메뉴"),
            ("전체화면 위·아래 끝", "바 보이기"))))

    def _pv_help(self):
        """단축키 도움말 켜기/끄기."""
        pv = self.preview
        if pv["help"] is not None:
            pv["help"].destroy()
            pv["help"] = None
            return
        # 글자마다 Label을 두면 Windows 창이 89개 생긴다. 창을 만들고 없애는 일은 PC 전체에서
        # 차례를 기다려서, 바쁠 때는 여닫는 데 오래 걸린다. 캔버스 하나에 모두 그린다
        box = pv["help"] = tk.Canvas(pv["frame"], bg=PV_PANEL, highlightthickness=1,
                                     highlightbackground=HDR_LINE)
        box.bind("<Button-1>", lambda e: pv["help"] and self._pv_help())
        self._pv_help_fit()
        box.place(relx=0.5, rely=0.5, anchor="center")
        tk.Misc.tkraise(box)       # Canvas의 tkraise는 안에 그린 것의 순서를 바꾼다

    @staticmethod
    def _pv_help_plan(cols, size):
        """도움말의 배치. cols: 칸마다 [(제목, 줄들)…] -> (폭, 높이, 줄 높이, [(x, y, 글, 색, 글꼴)…])"""
        f_title, f_key, f_text = _font(size + 1, "bold"), _font(size, "bold"), _font(size)
        gap = 3                    # 글자 둘레의 여백
        side, pad = (22, 16) if size == 9 else (12, 8)       # 양옆과 위아래. 줄인 모양은 좁게
        row = max(_tkfont(f).metrics("linespace") for f in (f_key, f_text)) + 2 * gap + 2
        x, bottom, out = 1, 0, []
        for col in cols:
            x, y = x + side + gap, 1 + pad + gap
            keys = [k for _t, rows in col for k, _v in rows]
            x2 = x + max(map(_tkfont(f_key).measure, keys)) + 2 * gap + 16
            for title, rows in col:
                out.append((x, y, title, ACC, f_title))
                y += _tkfont(f_title).metrics("linespace") + gap + 6 + 1 + gap
                for k, v in rows:
                    out += [(x, y, k, FG, f_key), (x2, y, v, FG_DIM, f_text)]
                    y += row
                bottom = max(bottom, y - gap - 1 + pad)
                y += 12
            x = x2 + max(_tkfont(f_text).measure(v) for _t, rows in col for _k, v in rows) \
                + gap + side
        return x + 1, bottom + 1, row, out

    def _pv_help_fit(self):
        """도움말을 지금 창에 들어가게 그린다. 원래 모양이 안 들어가면 칸을 다시 나누고 글자를
        조금 줄인다. 그래도 넘치는 작은 창에서는 휠과 ↑↓로 스크롤한다."""
        pv = self.preview
        box = pv and pv["help"]
        if not box:
            return
        room = cw, ch = pv["frame"].winfo_width(), pv["frame"].winfo_height()
        if getattr(box, "room", None) == room:
            return
        box.room = room
        (kt, kr), (mt, mr) = self.PV_KEYS
        n = (len(kr) + len(mr) + 2) // 2         # 두 칸의 높이가 비슷해지는 자리
        half = (len(kr) + 1) // 2
        two = [[(kt, kr[:n])], [("", kr[n:]), (mt, mr)]]
        shapes = ([[(kt, kr)], [(mt, mr)]], two,
                  [[(kt, kr[:half])], [("", kr[half:])], [(mt, mr)]])
        plans = (self._pv_help_plan(c, z) for z in (9, 8, 7) for c in shapes)
        plan = next((p for p in plans if p[0] <= cw and p[1] <= ch), None)
        if plan is None:
            small = [self._pv_help_plan(c, 7) for c in shapes + ([[(kt, kr), (mt, mr)]],)]
            plan = min((p for p in small if p[0] <= cw), key=lambda p: p[1], default=small[-1])
        w, h, row, items = plan
        box.delete("all")
        for x, y, tx, color, font in items:
            box.create_text(x, y, text=tx, anchor="nw", fill=color, font=font)
        box.over = h > ch
        box.configure(width=min(w, cw) - 2, height=min(h, ch) - 2,
                      yscrollincrement=row if box.over else 0,
                      scrollregion=(1, 1, w - 1, h - 1))      # 테두리 1픽셀 안쪽
        box.yview_moveto(0)
        self._pv_help_scroll(0)

    def _pv_help_scroll(self, n) -> bool:
        """넘치는 도움말을 n줄 스크롤한다. 도움말이 없거나 넘치지 않으면 False."""
        box = self.preview["help"]
        if box is None or not box.over:
            return False
        box.yview_scroll(n, "units")
        box.delete("bar")          # 얼마나 남았는지 오른쪽 끝에 보인다
        right = int(str(box.cget("scrollregion")).split()[2])
        view, (a, b) = box.winfo_reqheight(), box.yview()
        top = box.canvasy(0)
        box.create_rectangle(right - 7, top + a * view + 3, right - 3, top + b * view - 3,
                             fill=FG_DIM, width=0, tags="bar")
        return True

    # ---- 지금 보는 파일 삭제
    def _pv_after(self, gone):
        """gone을 지운 뒤 보여 줄 이름 후보: 지금 것, 그 뒤, 그 앞 순서."""
        pv = self.preview
        if pv is None:
            return []
        i, v = pv["idx"], self.view_recs
        return [r.name for r in [pv["rec"]] + v[i + 1:] + v[:i][::-1]
                if r.name not in gone]

    def _pv_delete(self):
        pv, g = self.preview, self.grid
        if self._ss is not None:
            return
        busy = ("스캔" if self._loading else self._job["label"] if self._job
                else "삭제" if self._zip_del else None)
        if busy:
            self._pv_toast("%s 중에는 삭제할 수 없습니다" % busy, 2000)
            return
        # 목록에서 골라 둔 것이 아니라 지금 보는 한 장만 지운다
        name, keep = pv["rec"].name, g.sel_set
        g.sel_set = {i for i, r in enumerate(g.recs) if r.name == name}
        try:
            self.delete_selected()
        finally:
            g.sel_set = keep
        if self._zip_del:
            self._pv_toast("zip에서 삭제하는 중…", None)

    def _pv_prerender(self):
        """창 크기를 바꾸기 전에 바뀐 뒤의 그림을 캔버스에 미리 놓는다. 실제로 그려지는 것은
        다음 update_idletasks 때라 지금 화면은 그대로다."""
        pv, full, im = self.preview, self._full, self._pv_src()
        if full is None or im is None or pv["err"]:
            return
        try:
            if pv["fs"]:
                x0, y0, x1, y1 = full.monitor()
                w, h = x1 - x0, y1 - y0
            elif full.saved:
                w, h = full.size
                h -= sum(pv[k].winfo_reqheight() for k in ["top", "bot", "scale", "strip", "line"]
                         + ["vbar"] * is_video(pv["rec"]))
            else:
                return
            pv["csz"] = (max(60, w), max(60, h))
            self._render_preview(strip=False)
        except Exception as exc:
            dbg("prerender FAIL %r" % exc)
        finally:
            pv["csz"] = None

    def _pv_toggle_fs(self):
        pv = self.preview
        if not pv:
            return
        pv["fs"] = not pv["fs"]
        pv.update(rtop=False, rbot=False, idle=False, ptr=None)
        self._pv_chrome()
        self._pv_cursor()
        self._pv_prerender()
        self._set_full(pv["fs"])
        if self._full is None:
            self._render_preview(strip=False)
        if pv.get("fs_after") is not None:
            self.root.after_cancel(pv["fs_after"])
            pv["fs_after"] = None
        self._pv_fs_tick(pv)

    def _strip_click(self, e):
        pv = self.preview
        if not pv:
            return
        st = pv.get("strip")
        try:
            sw = st.winfo_width()
        except Exception:
            return
        step = self.STRIP_STEP
        cur = pv["idx"]
        j = cur + int(round((e.x - sw // 2) / float(step)))
        j = max(0, min(len(self.view_recs) - 1, j))
        if j != cur:
            self.open_preview(j)

    def _draw_strip(self):
        """미리보기 하단 필름스트립: 현재 위치 중앙, 액센트 링 하이라이트."""
        pv = self.preview
        if not pv:
            return
        st = pv.get("strip")
        if st is None:
            return
        try:
            sw = max(80, st.winfo_width())
            sh = max(40, st.winfo_height())
        except Exception:
            return
        st.delete("all")
        n = len(self.view_recs)
        cur = pv["idx"]
        step = self.STRIP_STEP
        half = sw // step // 2 + 2
        lo = max(0, cur - half)
        hi = min(n, cur + half + 1)
        cx0 = sw // 2
        cy = sh // 2
        for j in range(lo, hi):
            cx = cx0 + (j - cur) * step
            rec = self.view_recs[j]
            key = (rec.name, (64, 64))
            data = self.thumb_bytes.get(key)
            ph = (self.grid.photos.get(key, data, r=5, bg=STRIP_BG)
                  if data is not None else None)
            if ph is not None:
                st.create_image(cx, cy, image=ph)
                iw, ih = ph.width(), ph.height()
            else:
                if data is None:
                    self.thumb_service.request(rec, (64, 64))
                rrect(st, cx - 26, cy - 30, cx + 26, cy + 30, 5,
                      fill="#1c1f24", outline="")
                iw, ih = 52, 60
            if is_video(rec):
                st.create_oval(cx - 10, cy - 10, cx + 10, cy + 10, fill=HDR,
                               outline="")
                st.create_polygon(cx - 3, cy - 5, cx - 3, cy + 5, cx + 5, cy,
                                  fill=HDR_FG)
            if j == cur:
                rrect(st, cx - iw / 2 - 5, cy - ih / 2 - 5, cx + iw / 2 + 5,
                      cy + ih / 2 + 5, 9, fill="", outline=ACC, width=2)

    # ---- 원본 캐시 / 미리 불러오기
    def _pv_cache_get(self, name):
        with self._pv_cv:
            ent = self._pv_cache.get(name)
            if ent is None:
                return None
            self._pv_cache.move_to_end(name)
            return ent[0]

    def _pv_cache_clear(self):
        with self._pv_cv:
            self._pv_gen += 1
            self._pv_cache.clear()
            self._pv_cache_bytes = 0
            self._pv_want = []
            self._pv_failed.clear()

    def _mem_apply(self):
        """메모리 캐시 한도를 나눈다: 원본 70%(움직이는 이미지 포함), 화면용 썸네일 25%,
        썸네일 파일 5%. 자동이면 전체 메모리의 1/16, 많아도 1GB."""
        self.mem_mb = _cache_cfg()[1] or max(256, min(1024, ram_mb()[0] // 16 or 512))
        self.grid.photos.cap_bytes = (self.mem_mb << 20) * 25 // 100
        self.grid.photos.trim()
        self._tb_trim()
        with self._pv_cv:
            self._pv_trim()

    def _tb_trim(self):
        size, cap = sum(map(len, self.thumb_bytes.values())), (self.mem_mb << 20) * 5 // 100
        while self.thumb_bytes and (len(self.thumb_bytes) > self.TB_CAP or size > cap):
            size -= len(self.thumb_bytes.popitem(last=False)[1])

    def _pv_cap(self):
        """디코딩한 원본에 쓸 수 있는 바이트. 동영상 장면 미리보기(약 20MB) 몫은 뺀다."""
        an = self._anim
        return (self.mem_mb << 20) * 70 // 100 - (20 << 20) - (an.cap if an else 0)

    def mem_used(self):
        return (self._pv_cache_bytes + sum(map(len, self.thumb_bytes.values()))
                + sum(p.width() * p.height() * 4 for p in self.grid.photos.d.values()))

    def _pv_cache_put(self, name, im, gen):
        # Pillow는 RGB도 한 점에 4바이트를 쓴다
        nb = im.width * im.height * (1 if im.mode in ("1", "L", "P") else
                                     2 if im.mode.startswith("I;16") else 4)
        with self._pv_cv:
            if gen != self._pv_gen:
                return
            old = self._pv_cache.pop(name, None)
            if old:
                self._pv_cache_bytes -= old[1]
            self._pv_cache[name] = (im, nb)
            self._pv_cache_bytes += nb
            self._pv_trim(name)

    def _pv_trim(self, name=None):
        """한도를 넘으면 오래된 원본부터 버린다. _pv_cv 안에서 부른다."""
        keep = {r.name for r in self._pv_want} | {name}
        cap = self._pv_cap()
        for k in list(self._pv_cache.keys()):
            if self._pv_cache_bytes <= cap or len(self._pv_cache) <= 2:
                break
            if k in keep:
                continue
            self._pv_cache_bytes -= self._pv_cache.pop(k)[1]

    def _load_preview(self, rec):
        """현재 이미지를 최우선으로, 진행 방향 앞뒤 몇 장을 미리 디코딩하도록 예약."""
        pv = self.preview
        if pv is None:
            return
        idx, d = pv["idx"], pv.get("dir", 1)
        order = [idx]
        for k in range(1, max(self.PV_AHEAD, self.PV_BEHIND) + 1):
            if k <= self.PV_AHEAD:
                order.append(idx + d * k)
            if k <= self.PV_BEHIND:
                order.append(idx - d * k)
        n = len(self.view_recs)
        want = [self.view_recs[j] for j in order
                if 0 <= j < n and not is_video(self.view_recs[j])]
        nx = self._ss and self._ss["next"]
        if nx and not is_video(nx):    # 슬라이드쇼: 다음에 보여 줄 것을 먼저
            want = [r for r in want if r is not nx]
            want.insert(0 if is_video(rec) else 1, nx)
        # 큰 이미지는 한도에 들어가는 만큼만 미리 읽는다 (지금 것과 다음 것은 늘)
        left, fit = self._pv_cap(), 0
        for r in want:
            left -= (r.width or 0) * (r.height or 0) * 4
            if left < 0 and fit >= 2:
                break
            fit += 1
        want = want[:fit]
        with self._pv_cv:
            self._pv_want = want
            self._pv_cv.notify_all()
        if not is_video(rec) and (pv.get("pil") is None or pv.get("tmp")):
            self.status("본 이미지 불러오는 중…")

    def _pv_worker(self):
        while True:
            with self._pv_cv:
                while True:
                    rec = next((r for r in self._pv_want
                                if r.name not in self._pv_cache
                                and r.name not in self._pv_inflight
                                and r.name not in self._pv_failed), None)
                    if rec is not None:
                        break
                    self._pv_cv.wait()
                self._pv_inflight.add(rec.name)
                gen = self._pv_gen
            try:
                self._preview_bg(rec, gen)
            except Exception:
                pass
            finally:
                with self._pv_cv:
                    self._pv_inflight.discard(rec.name)
                    self._pv_cv.notify_all()

    def _preview_bg(self, rec, gen):
        dbg("pv_bg start %s" % rec.name)
        try:
            data = read_rec_bytes(rec, self.zip_path,
                                  self.extract_dir if self.extracted else None,
                                  lambda: gen != self._pv_gen, True)
            im = decode_image(data, rec.ext)
            dbg("pv_bg ok %s mode=%s size=%s" % (rec.name, im.mode, im.size))
            self._pv_cache_put(rec.name, im, gen)
            self.events.put(("preview_img", rec.name, im))
        except Exception as exc:
            import traceback
            dbg("pv_bg FAIL %s: %s\n%s" % (rec.name, exc,
                                           traceback.format_exc()))
            msg = str(exc)
            if ("cannot identify image file" in msg
                    or formats.rawpy and isinstance(exc, formats.rawpy.LibRawError)):
                msg = "지원하지 않거나 손상된 형식입니다 (%s)" % (
                    (rec.ext or "?").lstrip(".").upper())
            with self._pv_cv:
                if gen != self._pv_gen:
                    return
                self._pv_failed[rec.name] = msg
            self.events.put(("preview_fail", rec.name, msg,
                             isinstance(exc, mvremote.NetError)))

    def _preview_img(self, name, im):
        pv = self.preview
        dbg("pv_img name=%s pv=%s rec=%s" % (
            name[-30:], "none" if pv is None else "set",
            "none" if pv is None else pv["rec"].name[-30:]))
        if pv is None or pv["rec"].name != name:
            return
        pv["pil"] = im
        pv["tmp"] = False
        self._anim_start(pv["rec"], im)
        self._render_preview()
        self.show_info(pv["rec"])

    def _pv_photo(self, im):
        """지금 크기에 맞는 pv["photo"]를 만들고 배율을 돌려준다. 같은 그림이면 다시 만들지 않는다."""
        pv = self.preview
        s, _fit, geo = self._pv_geometry()
        pv["geo"] = geo
        tw, th, cw, ch = geo[:4]
        if is_video(pv["rec"]):
            k = min(1.0, cw / float(tw), ch / float(th))
            if tw * th <= 2 * cw * ch:
                k = 1.0        # 일부만 보일 때도 그 배율로 받아 자르기만 한다 (빠르고 선명)
            elif k < 1.0:      # 너무 크면 원본 크기나 화면 2배 넓이까지
                k = max(k, min(pv["native"][0] / float(tw),
                               (2.0 * cw * ch / (tw * th)) ** 0.5))
            pv["vsize"] = (max(2, int(tw * k)), max(2, int(th * k)))
            if self._player is not None:
                self._player.size = pv["vsize"]
        flt = Image.BILINEAR if pv.get("tmp") else Image.LANCZOS
        key = pv.get("pkey")
        if pv["photo"] is None or not key or key[0] is not im or key[1:] != (geo, flt):
            pv["photo"] = ImageTk.PhotoImage(view_crop(im, geo, flt))
            pv["pkey"] = (im, geo, flt)
        return s

    def _render_preview(self, strip=True):
        pv = self.preview
        if not pv:
            return
        cv = pv["canvas"]
        try:
            cw, ch = self._pv_area()
        except Exception:
            return
        cv.delete("all")
        im = self._pv_src()
        rec = pv["rec"]
        if im is None and not pv.get("err"):
            cv.create_text(cw // 2, ch // 2, text="불러오는 중…",
                           fill=FG_DIM2, font=_font(10))
        elif im is None:
            pass
        else:
            try:
                s = self._pv_photo(im)
            except Exception:
                import traceback
                dbg("pv_render PhotoImage FAIL\n%s" % traceback.format_exc())
                return
            cv.create_image(cw // 2, ch // 2, image=pv["photo"], tags=("vid",))
            if is_video(rec) and not pv.get("err"):   # 화면 클릭: 재생/일시정지
                st = "normal" if pv.get("vpaused") else "hidden"
                cx, cy = cw // 2, ch // 2
                cv.create_oval(cx - 36, cy - 36, cx + 36, cy + 36, fill="#1a1d22",
                               outline="#e8eaed", width=2, state=st,
                               tags=("vplay",))
                cv.create_polygon(cx - 10, cy - 16, cx - 10, cy + 16, cx + 18, cy,
                                  fill=FG, state=st, tags=("vplay",))
            try:
                pv["pct"].configure(text="%d%%" % max(1, int(round(s * 100))))
                pv["fitb"].configure(text=(dict(self.FITS)[self._fit_mode()]
                                           if pv["zs"] is None else "직접 조절") + " ▾")
            except Exception:
                pass
            dbg("pv_render ok cw=%d ch=%d s=%.2f tmp=%s" % (cw, ch, s, pv.get("tmp")))
        if pv.get("err"):
            bw, hh = min(cw - 40, dpx(cv, 460)), dpx(cv, 44)
            x0, y0 = cw // 2 - bw // 2, ch // 2 - hh
            rrect(cv, x0, y0, x0 + bw, y0 + 2 * hh, 12, fill="#1d2025",
                  outline="#34383f")
            cv.create_text(cw // 2, y0 + dpx(cv, 30), text="이 동영상을 재생할 수 없습니다"
                           if is_video(rec) else "이 이미지를 열 수 없습니다",
                           fill=FG, font=_font(10, "bold"))
            cv.create_text(cw // 2, y0 + dpx(cv, 58),
                           text=fit_text(_font(8), pv["err"], bw - 32),
                           fill=FG_DIM2, font=_font(8))
        # 양옆 원형 화살표 (클릭으로 이동, 끝에서는 숨김)
        n = len(self.view_recs) if self._ss is None else 0
        if self._ss is not None and self._ss["paused"]:
            bw, hh = dpx(cv, 70), dpx(cv, 17)
            y0 = ch - 30 - 2 * hh
            rrect(cv, cw // 2 - bw, y0, cw // 2 + bw, ch - 30, 10,
                  fill="#1a1d22", outline="#2b2f36")
            cv.create_text(cw // 2, y0 + hh, text="❚❚  일시정지 (Space)", fill=FG,
                           font=_font(9))
        chev = "hidden" if pv["fs"] and pv["idle"] else "normal"
        for x, d in ((40, -1), (cw - 40, 1)):
            j = pv["idx"] + d
            if not (0 <= j < n):
                continue
            tag, otag = "chev%d" % d, "chevo%d" % d
            cv.create_oval(x - 22, ch // 2 - 22, x + 22, ch // 2 + 22,
                           fill="#1a1d22", outline="#2b2f36", state=chev,
                           tags=(tag, otag, "chev"))
            cv.create_text(x + (1 if d > 0 else -1), ch // 2 - 2,
                           text="›" if d > 0 else "‹", fill=FG,
                           font=(FONT, 20), state=chev, tags=(tag, "chev"))
            cv.tag_bind(tag, "<Button-1>", lambda e, dd=d: self._nav_preview(dd))
            cv.tag_bind(tag, "<Enter>", lambda e, t=otag: (
                cv.itemconfigure(t, fill="#2a2e35"), cv.configure(cursor="hand2")))
            cv.tag_bind(tag, "<Leave>", lambda e, t=otag: (
                cv.itemconfigure(t, fill="#1a1d22"), self._pv_cursor()))
        self._info_draw()
        self._cue_draw()
        self._sub_draw(True)
        self._pv_toast_draw()
        if strip:
            self._draw_strip()

    def _nav_preview(self, delta):
        pv = self.preview
        if not pv:
            return
        idx = pv["idx"] + delta
        if 0 <= idx < len(self.view_recs):
            self.grid.sel = idx
            self.show_info(self.view_recs[idx])
            self.open_preview(idx)

    def close_preview(self):
        dbg("close_preview")
        self.ss_stop()
        self._v_stop()
        pv = self.preview
        self.preview = None
        if pv:
            # 목록을 밑에 다 펼쳐 놓은 뒤에 덮고 있던 것을 치운다
            try:
                self.chrome_top.pack(fill="x", side="top")
                self.chrome_bot.pack(fill="x", side="bottom")
                self.grid.frame.pack(fill="both", expand=True)
                if pv.get("fs"):
                    self._set_full(False)
                self.root.update_idletasks()
                self.grid.render()
                self.grid.reveal_sel()
                self.root.update_idletasks()
            except Exception as exc:
                dbg("close_preview FAIL %r" % exc)
            try:
                pv["frame"].destroy()
                self.root.configure(bg=L_BG)
                self.grid.canvas.focus_set()
            except Exception:
                pass
