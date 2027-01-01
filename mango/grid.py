# -*- coding: utf-8 -*-
"""가상 스크롤 목록."""
from __future__ import annotations

from datetime import datetime

import tkinter as tk
from tkinter import ttk

from PIL import ImageTk

from .config import dbg
from .formats import is_video
from .theme import (
    ACC, HDR, HDR_FG, L_BG, L_BORDER, L_CARD, L_CARD_LINE, L_DIM, L_DIM2, L_FG, L_SKEL, ZIP_COL,
    ZIP_DARK)
from .thumbserv import HoverPlay, PhotoLRU, play_icon
from .util import _aspect_wh, fmt_bytes, fmt_dur
from .widgets import _font, _tkfont, dpx, fit_text, rrect
from .zipio import needs_extract


# ---------------------------------------------------------------- 가상 그리드

class GridView:
    """매스너리 그리드: 컬럼별 최소 높이로 배치, 썸네일은 아스펙트 비율로 생성.
    컬럼 블록은 창 가운데 정렬(썸네일 폭은 고정 -> 디스크 캐시 재사용)."""
    GAP = 18        # 컬럼/행 간격
    MARGIN = 24     # 좌우 최소 여백
    TOP = 20        # 위 여백
    CAP_H = 52      # 카드 캡션 높이 (100% 배율에서, __init__이 배율만큼 키운다)
    RAD = 10        # 카드 모서리 반지름
    DRAG_PX = 8     # 누른 채 이만큼 움직이면 끌기
    ZIP_RATIO = 0.62   # zip 타일 그림 칸의 높이 / 폭

    def __init__(self, parent, app):
        self.app = app
        self.recs = []
        self.sel = -1
        self.sel_set = set()
        self.anchor = -1
        self.items = []
        self.visible_keys = []
        self.layout = []
        self.total_h = 1
        self.total_w = 1
        self.hover = -1
        self._cards = {}
        self._jobs = {}          # 그려진 동영상 카드 번호 -> 자막 만들기 표시
        self.photos = PhotoLRU()
        self._deb = None
        self._lay_key = None
        self._col_h = []
        self.ztiles = ()     # 맨 위 폴더/zip 타일: (종류, 경로, 이름, 설명)
        self.zlayout = []
        self.zsel = -1
        self._tip = None         # 마우스를 올린 카드의 툴팁 창
        self._tip_job = None
        self._hv = None          # 마우스를 올린 동영상 재생 (HoverPlay)
        self._hv_job = None      # 재생 시작 대기
        self._hv_tick = None     # 프레임 붙이기 타이머
        self._plays = {}         # 카드 번호 -> 그려진 재생 버튼 (가운데 x, y, 지름)
        self._hot = None         # 마우스가 올라간 재생 버튼의 카드 번호
        self._press = None       # 눌렀지만 아직 떼지 않은 재생 버튼의 카드 번호
        self._slots = {}         # 카드 번호 -> 그림 칸의 캔버스 항목 (재생 화면을 그 위에)
        self._drag = None        # 누른 카드: (x, y, 카드 번호, 누르기 전의 선택)
        self.frame = tk.Frame(parent, bg=L_BG)
        # 글꼴은 화면 배율만큼 커지므로 글자가 들어가는 자리도 같이 키운다
        self.CAP_H = self._px(self.CAP_H)
        self.canvas = tk.Canvas(self.frame, bg=L_BG, highlightthickness=0)
        self.vbar = ttk.Scrollbar(self.frame, orient="vertical",
                                  style="Thin.Vertical.TScrollbar",
                                  command=self._on_scrollbar)
        self.canvas.configure(yscrollcommand=self.vbar.set)
        self.vbar.pack(side="right", fill="y", padx=(0, 3), pady=3)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.bind("<Configure>", self._on_configure)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Button-1>", self._on_click)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Double-Button-1>", self._on_dblclick)
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", lambda e: (self._set_hot(None), self._set_hover(-1)))
        for keysym, dxy in (("<Key-Down>", (0, 1)), ("<Key-Up>", (0, -1)),
                            ("<Key-Right>", (1, 0)), ("<Key-Left>", (-1, 0))):
            self.canvas.bind(keysym, lambda e, d=dxy: self.move_sel(d[0], d[1]))
        self.canvas.bind("<Alt-Up>", lambda e: None if self.app.preview else (
            self.app.go_up(), "break")[1])     # 위의 <Key-Up>보다 먼저 맞는다
        self.canvas.bind("<Prior>", lambda e: self.move_sel(0, -10))
        self.canvas.bind("<Next>", lambda e: self.move_sel(0, 10))
        self.canvas.bind("<Return>", lambda e: (
            self.open_zip_tile() if self.zsel >= 0 else self.app.open_preview(self.sel),
            "break")[1])
        # break(위 Return도): 같은 키 입력이 root의 크게 보기 단축키로 이어지지 않게
        self.canvas.bind("<space>",
                         lambda e: (self.app.open_preview(self.sel), "break")[1])
        self.canvas.bind("<Key-Delete>", lambda e: self.app.delete_selected())
        self.canvas.bind("<Key-Escape>", lambda e: self.clear_sel())
        self.canvas.bind("<Button-3>", self._on_menu)
        for seq in ("<Control-c>", "<Control-C>"):
            self.canvas.bind(seq, lambda e: self.app.copy_recs())
        for seq in ("<Control-e>", "<Control-E>"):
            self.canvas.bind(seq, lambda e: self.app.export_recs())
        # Ctrl+Shift+C: 위의 Ctrl+C보다 먼저 맞으므로 따로 (Caps Lock이면 소문자)
        for seq in ("<Control-Shift-C>", "<Control-Shift-c>"):
            self.canvas.bind(seq, lambda e: (self.app.copy_paths(), "break")[1])
        for seq in ("<Control-a>", "<Control-A>"):
            self.canvas.bind(seq, lambda e: self.select_all())
        self.canvas.bind("<Home>", lambda e: self.go_sel(0))
        self.canvas.bind("<End>", lambda e: self.go_sel(len(self.recs) - 1))
        for seq in ("<Control-plus>", "<Control-equal>", "<Control-KP_Add>"):
            self.canvas.bind(seq, lambda e: self.app._dens_step(40))
        for seq in ("<Control-minus>", "<Control-KP_Subtract>"):
            self.canvas.bind(seq, lambda e: self.app._dens_step(-40))
        for seq in ("<Key-t>", "<Key-T>"):
            self.canvas.bind(seq, lambda e: self.app.toggle_topmost())

    def _px(self, n):
        """100% 배율의 픽셀 수 -> 지금 화면 배율의 픽셀 수"""
        return dpx(self.frame, n)

    def _dur_mark(self, rec):
        """동영상 길이 표시: (글자, 폭)"""
        dur = rec.exif.get("duration")
        tx = "▶ " + fmt_dur(dur) if dur else "▶"
        return tx, max(14 + 7 * len(tx), _tkfont(_font(8, "bold")).measure(tx) + self._px(14))

    def attach(self):
        self.frame.pack(fill="both", expand=True)
        # 레이아웃 확정 후 재렌더(초기 캔버스 크기 고정으로 일부 행만 그려지는 문제)
        self.frame.after(300, self._safe_render)
        self.frame.after(900, self._safe_render)

    def _ensure_layout(self):
        try:
            wpx = self.canvas.winfo_width() or 1280
        except Exception:
            wpx = 1280
        tw = self.app.thumb_size
        g = self.GAP
        avail = max(1, wpx - 2 * self.MARGIN)
        cols = max(1, (avail + g) // (tw + g))
        block = cols * tw + (cols - 1) * g
        x0 = max(self.MARGIN, (wpx - block) // 2)
        zt = self.app.zip_tiles()
        key = (id(self.recs), tw, cols, x0, zt)
        if key == self._lay_key and len(self.layout) == len(self.recs):
            return
        if key == self._lay_key and len(self.layout) < len(self.recs):
            layout, col_h = self.layout, self._col_h     # 뒤에 붙은 것만 이어서 배치
        else:
            # 맨 위에 폴더와 zip 파일(과 돌아가기) 타일을 반듯한 줄로, 그 아래에 사진
            cur = self.ztiles[self.zsel][1] if 0 <= self.zsel < len(self.ztiles) else None
            self.ztiles = zt           # 고른 타일은 번호가 아니라 경로로 이어 간다
            self.zsel = next((i for i, t in enumerate(zt) if t[1] == cur), -1)
            zh = int(tw * self.ZIP_RATIO)
            self.zlayout = [(x0 + (i % cols) * (tw + g),
                             self.TOP + (i // cols) * (zh + self.CAP_H + g), tw, zh)
                            for i in range(len(zt))]
            rows = (len(zt) + cols - 1) // cols
            top = self.TOP + rows * (zh + self.CAP_H + g) + (8 if rows else 0)
            layout, col_h = [], [top] * cols
        self._lay_key = key
        self._col_h = col_h
        for r in self.recs[len(layout):]:
            rw, rh = _aspect_wh(r)
            h = max(48, int(round(tw * rh / float(rw)))) if (rw and rh) else tw
            c = min(range(cols), key=col_h.__getitem__)
            layout.append((x0 + c * (tw + g), col_h[c], tw, h))
            col_h[c] += h + self.CAP_H + g
        self.layout = layout
        self.total_w = x0 + block + self.MARGIN
        self.total_h = max(col_h) + 28

    def append_records(self, recs):
        """스크롤/선택을 유지한 채 뒤에 이어 붙인다."""
        self._ensure_layout()
        old_bottom = min(self._col_h)
        self.recs.extend(recs)
        self._ensure_layout()
        c = self.canvas
        c.configure(scrollregion=(0, 0, self.total_w, self.total_h))
        if old_bottom <= c.canvasy(c.winfo_height() or 1) + 60:
            self.render()          # 새 카드가 화면에 들어올 때만 다시 그림

    def replace_keep_view(self, recs):
        """순서만 바뀐 목록으로 교체. 화면 위치와 선택은 이미지 기준으로 유지."""
        self._ensure_layout()
        c = self.canvas
        y0 = c.canvasy(0)
        y1 = y0 + (c.winfo_height() or 1)
        old = self.recs
        pin = None
        if y0 > self.TOP:          # 맨 위를 보고 있으면 그대로 맨 위
            vis = [i for i, (_x, y, _w, h) in enumerate(self.layout)
                   if y + h > y0 and y < y1]
            if vis:
                i = self.sel if self.sel in vis else \
                    min(vis, key=lambda k: self.layout[k][1])
                pin = (old[i].name, self.layout[i][1] - y0)
        pos = {r.name: i for i, r in enumerate(recs)}
        stay = None
        if pin and any(old[i].name not in pos for i in vis):
            # 보이던 것이 옮겨지거나 지워짐: 앞쪽이 그대로면 스크롤도 그대로 둔다
            first = min(vis)
            if [r.name for r in old[:first]] == [r.name for r in recs[:first]]:
                stay = y0
            else:
                left = [i for i in vis if old[i].name in pos]
                if left:
                    i = min(left, key=lambda k: self.layout[k][1])
                    pin = (old[i].name, self.layout[i][1] - y0)
                else:
                    stay = y0

        def moved(i):
            return pos.get(old[i].name, -1) if 0 <= i < len(old) else -1

        self.sel, self.anchor = moved(self.sel), moved(self.anchor)
        self.sel_set = {moved(i) for i in self.sel_set} - {-1}
        self.hover = -1
        self.hover_stop()
        self.recs = recs
        self._lay_key = None
        self._ensure_layout()
        c.configure(scrollregion=(0, 0, self.total_w, self.total_h))
        y = 0.0
        if stay is not None:
            y = stay
        elif pin and pin[0] in pos:
            y = max(0.0, self.layout[pos[pin[0]]][1] - pin[1])
        c.yview_moveto(y / max(1.0, float(self.total_h)))
        self.render()

    def set_records(self, recs, keep_sel_name=None):
        self.hover_stop()
        self.recs = recs
        self.sel = -1
        self.sel_set = set()
        self.anchor = -1
        self.hover = -1
        self._lay_key = None
        try:
            self.app.update_sel_label()
        except Exception:
            pass
        if keep_sel_name:
            for i, r in enumerate(recs):
                if r.name == keep_sel_name:
                    self.sel = i
                    break
        self.canvas.configure(scrollregion=(0, 0, 1, 1))
        self.canvas.yview_moveto(0)
        self.render()

    def _draw_empty(self):
        c = self.canvas
        try:
            w = c.winfo_width() or 1280
            h = c.winfo_height() or 800
        except Exception:
            w, h = 1280, 800
        title, sub = self.app.empty_message()
        cx, cy = w // 2, int(h * 0.42)
        # 빈 그리드 아이콘
        for i in range(3):
            for j in range(3):
                x = cx - 33 + i * 23
                y = cy - 92 + j * 23
                rrect(c, x, y, x + 19, y + 19, 4, fill=L_BORDER if (i + j) % 2
                      else "#e4e1db", outline="")
        c.create_text(cx, cy, text=title, fill=L_FG, font=_font(13, "bold"))
        c.create_text(cx, cy + self._px(30), text=sub, fill=L_DIM, font=_font(9),
                      justify="center")

    def render(self):
        c = self.canvas
        c.delete("all")
        self.items = []
        self.visible_keys = []
        self._cards = {}
        self._jobs = {}          # 그려진 동영상 카드 번호 -> 자막 만들기 표시
        self._slots = {}
        self._plays = {}
        self._ensure_layout()
        hv = self._hv
        if hv is not None:
            hv.item = None
            i = hv.idx
            if not (0 <= i < len(self.layout) and self.recs[i] is hv.rec
                    and tuple(self.layout[i][2:]) == hv.box):
                self.hover_stop()      # 목록이나 크기가 바뀜
                hv = None
        c.configure(scrollregion=(0, 0, self.total_w, self.total_h))
        if not self.recs and not self.ztiles:
            c.configure(scrollregion=(0, 0, 1, 1))
            self._draw_empty()
            self.photos.mark_inuse([])
            return
        try:
            y0 = c.canvasy(0)
            y1 = c.canvasy(c.winfo_height() or 1)
        except Exception:
            y0, y1 = 0, 0
        f_name = _font(9)
        f_meta = _font(8)
        R = self.RAD
        CH = self.CAP_H
        for i, (x, y, w, h) in enumerate(self.zlayout):
            if y + h + CH >= y0 - 60 and y <= y1 + 60:
                self._draw_zip(i, x, y, w, h, f_name, f_meta)
        for idx, (x, y, w, h) in enumerate(self.layout):
            if y + h + CH < y0 - 60 or y > y1 + 60:
                continue
            rec = self.recs[idx]
            sel = (idx == self.sel)
            multi = idx in self.sel_set
            if sel or multi:
                rrect(c, x - 5, y - 5, x + w + 5, y + h + CH + 5, R + 5,
                      fill="", outline=ACC, width=2)
            rrect(c, x, y, x + w, y + h + CH, R, fill=L_CARD, outline="")
            key = (rec.name, (w, h))
            data = self.app.thumb_bytes.get(key)
            ph = None
            if data is not None:
                ph = self.photos.get(key, data, r=R, bg=L_BG,
                                     corners=(True, True, False, False))
            if ph is not None:
                self._slots[idx] = c.create_image(x, y, image=ph, anchor="nw")
                self.visible_keys.append(key)
            elif key in self.app.thumb_service.failed:
                rrect(c, x + 6, y + 6, x + w - 6, y + h - 6, 6,
                      fill=L_SKEL, outline="")
                self._slots[idx] = c.create_text(
                    x + w // 2, y + h // 2,
                    text="미리보기 없음\n%s" % (rec.ext or "").lstrip(".").upper(),
                    fill=L_DIM2, font=_font(8), justify="center")
            else:
                if data is None:
                    self.app.thumb_service.request(rec, (w, h))
                self._slots[idx] = rrect(c, x + 6, y + 6, x + w - 6, y + h - 6, 6,
                                         fill=L_SKEL, outline="")
            playing = hv is not None and hv.idx == idx and hv.photo is not None
            if playing:
                hv.item = c.create_image(x, y, image=hv.photo, anchor="nw")
            if is_video(rec) and ph is not None:    # 가운데 재생 버튼
                d = max(40, min(80, int(min(w, h) * 0.30)))
                self._plays[idx] = (x + w / 2.0, y + h / 2.0, d)
                c.create_image(x + w / 2.0, y + h / 2.0,
                               image=play_icon(d, idx == self._hot),
                               state="hidden" if playing else "normal",
                               tags=("playicon%d" % idx,))
            if is_video(rec):      # 재생 표시 + 길이
                tx, bw = self._dur_mark(rec)
                rrect(c, x + w - 8 - bw, y + h - 8 - self._px(20), x + w - 8, y + h - 8, 6,
                      fill=HDR, outline="")
                c.create_text(x + w - 8 - bw / 2, y + h - 8 - self._px(10), text=tx,
                              fill=HDR_FG, font=_font(8, "bold"))
                self._draw_mark(idx)
                seen = self.app.seen_part(rec)
                if seen:           # 보다 만 동영상: 본 만큼
                    c.create_rectangle(x, y + h - 4, x + w, y + h, fill=HDR, outline="")
                    c.create_rectangle(x, y + h - 4, x + max(4, int(w * seen)), y + h,
                                       fill=ACC, outline="")
            # 카드 테두리(호버 시 진하게): 이미지 위에 얹어 가장자리 정리
            self._cards[idx] = rrect(
                c, x, y, x + w, y + h + CH, R, fill="",
                outline=L_DIM2 if idx == self.hover else L_CARD_LINE)
            tpx = w - 24
            c.create_text(x + 12, y + h + self._px(10), text=fit_text(f_name, self.app.card_name(rec), tpx),
                          anchor="nw", fill=L_FG, font=f_name)
            parts = []
            rw, rh = _aspect_wh(rec)
            if rw:
                parts.append("%d×%d" % (rw, rh))
            if rec.date_ts:
                parts.append(datetime.fromtimestamp(rec.date_ts).strftime("%Y-%m-%d"))
            parts.append(fmt_bytes(rec.size))
            c.create_text(x + 12, y + h + self._px(29), text=fit_text(f_meta, "  ·  ".join(parts), tpx),
                          anchor="nw", fill=L_DIM, font=f_meta)
            dup = self.app.dup.get(rec.name)
            if dup:                # 중복 찾기 결과: 묶음 번호
                tx = "묶음 %d · %s" % (dup[0], "추천" if dup[1] == 0 else "사본")
                t = c.create_text(x + w - 16, y + 8 + self._px(11), text=tx, anchor="e",
                                  fill="#ffffff", font=_font(8, "bold"))
                rrect(c, c.bbox(t)[0] - 8, y + 8, x + w - 8, y + 8 + self._px(22), 6,
                      fill=ACC if dup[1] == 0 else HDR, outline="")
                c.tag_raise(t)
            if multi:
                bx, by, d = x + 10, y + 10, self._px(24)
                c.create_oval(bx, by, bx + d, by + d, fill=ACC,
                              outline="#ffffff", width=2)
                c.create_text(bx + d / 2, by + d / 2, text="✓", fill="#ffffff",
                              font=_font(10, "bold"))
        self.photos.mark_inuse(self.visible_keys)

    def _draw_mark(self, idx):
        """왼쪽 아래의 자막 표시: 만드는 중이면 어디까지 했는지, 아니면 자막이 있는지."""
        c, rec, tag = self.canvas, self.recs[idx], "submark%d" % idx
        x, y, w, h = self.layout[idx]
        job = self._jobs[idx] = self.app.sub_jobs.get(rec.name)
        c.delete(tag)
        mark = self.app.sub_marks.get(rec)
        text, now = job or (mark[0] if mark else "", False)
        if not text:
            return
        f = _font(8, "bold")
        t = c.create_text(x + 15, y + h - 8 - self._px(10), text=fit_text(f, text, w - 30), anchor="w",
                          fill="#ffffff" if now else HDR_FG, font=f, tags=(tag,))
        bw = self._dur_mark(rec)[1]
        x1 = c.bbox(t)[2] + 7
        up = self._px(24) if x1 > x + w - 12 - bw else 0      # 좁으면 길이 위로
        c.move(t, 0, -up)
        rrect(c, x + 8, y + h - 8 - self._px(20) - up, x1, y + h - 8 - up, 6,
              fill=ACC if now else HDR, outline="", tags=(tag,))
        c.tag_raise(t)

    def jobs_refresh(self):
        """자막 만들기 표시가 달라진 카드만 고쳐 그린다."""
        for idx, old in list(self._jobs.items()):
            if idx < len(self.recs) and idx < len(self.layout) \
                    and self.app.sub_jobs.get(self.recs[idx].name) != old:
                self._draw_mark(idx)
        self.tip_refresh()

    def _draw_zip(self, i, x, y, w, h, f_name, f_meta):
        """폴더나 zip 파일(또는 '폴더로 돌아가기') 타일: 큰 아이콘 + 이름."""
        c, R, CH = self.canvas, self.RAD, self.CAP_H
        kind, _path, name, meta = self.ztiles[i]
        if i == self.zsel:
            rrect(c, x - 5, y - 5, x + w + 5, y + h + CH + 5, R + 5,
                  fill="", outline=ACC, width=2)
        rrect(c, x, y, x + w, y + h + CH, R, fill=L_CARD, outline="")
        rrect(c, x + 6, y + 6, x + w - 6, y + h - 6, 6, fill=L_SKEL, outline="")
        s = min(w, h) * 0.62
        cx, cy = x + w / 2.0, y + h / 2.0 + s * 0.04
        if kind == "back":
            # 왼쪽 화살표
            a = s * 0.42
            c.create_polygon(cx - a, cy, cx, cy - a, cx, cy - a * 0.45,
                             cx + a, cy - a * 0.45, cx + a, cy + a * 0.45,
                             cx, cy + a * 0.45, cx, cy + a,
                             fill=L_DIM, outline="")
        else:
            bw, bh = s * 1.15, s * 0.82
            bx, by = cx - bw / 2.0, cy - bh / 2.0
            rrect(c, bx, by - s * 0.12, bx + bw * 0.42, by + s * 0.12, 5,
                  fill=ZIP_DARK, outline="")                       # 폴더 탭
            rrect(c, bx, by, bx + bw, by + bh, 7, fill=ZIP_COL, outline="")
            if kind == "zip":
                zw = max(6.0, s * 0.10)                                 # 지퍼
                zx = cx - zw / 2.0
                zy1 = by + bh * 0.52
                c.create_rectangle(zx, by, zx + zw, zy1, fill=ZIP_DARK, outline="")
                step = max(3.0, zw / 2.0)
                k, yy = 0, by
                while yy + step <= zy1:
                    ox = zx if k % 2 == 0 else zx + zw / 2.0
                    c.create_rectangle(ox, yy, ox + zw / 2.0, yy + step,
                                       fill="#fff4dc", outline="")
                    yy += step
                    k += 1
                rrect(c, zx - zw * 0.25, zy1, zx + zw * 1.25, zy1 + zw * 1.5, 3,
                      fill=ZIP_DARK, outline="")                       # 손잡이
                c.create_text(cx, by + bh * 0.80, text="ZIP", fill="#ffffff",
                              font=_font(-int(max(8, int(s / 7)) * 4 / 3), "bold"))
        tpx = w - 24
        c.create_text(x + 12, y + h + self._px(10), text=fit_text(f_name, name, tpx),
                      anchor="nw", fill=L_FG, font=f_name)
        c.create_text(x + 12, y + h + self._px(29), text=fit_text(f_meta, meta, tpx),
                      anchor="nw", fill=L_DIM, font=f_meta)
        self._cards[("z", i)] = rrect(
            c, x, y, x + w, y + h + CH, R, fill="",
            outline=L_DIM2 if self.hover == ("z", i) else L_CARD_LINE)

    def _zip_at(self, x, y):
        for i, (zx, zy, w, h) in enumerate(self.zlayout):
            if zx - 5 <= x <= zx + w + 5 and zy - 5 <= y <= zy + h + self.CAP_H + 5:
                return i
        return None

    def _schedule_render(self, delay=120):
        if self._deb:
            try:
                self.frame.after_cancel(self._deb)
            except Exception:
                pass
        self._deb = self.frame.after(delay, self._safe_render)

    def _safe_render(self):
        self._deb = None
        try:
            self.render()
        except Exception:
            import traceback
            traceback.print_exc()

    def _on_configure(self, _e):
        self._schedule_render()

    def view_pos(self):
        """지금 화면 위치: (맨 위에 보이는 카드 이름, 그 카드가 화면 위에서 떨어진 픽셀, 스크롤).
        보이는 카드가 없으면(zip 타일뿐) 이름은 빈 값."""
        self._ensure_layout()
        c = self.canvas
        y0 = c.canvasy(0)
        y1 = y0 + (c.winfo_height() or 1)
        vis = [(y, i) for i, (_x, y, _w, h) in enumerate(self.layout)
               if y + h + self.CAP_H > y0 and y < y1]
        if not vis:
            return "", 0, int(y0)
        y, i = min(vis)
        return self.recs[i].name, int(y - y0), int(y0)

    def go_pos(self, name, dy, y):
        """view_pos()의 자리로. 카드가 없어졌으면 스크롤 값으로."""
        self._ensure_layout()
        for i, r in enumerate(self.recs):
            if name and r.name == name:
                y = self.layout[i][1] - dy
                break
        self.canvas.configure(scrollregion=(0, 0, self.total_w, self.total_h))
        self.canvas.yview_moveto(max(0.0, y) / max(1.0, float(self.total_h)))
        self.render()

    def _on_scrollbar(self, *a):
        self._tip_hide()
        self.app.pos_touch()
        self.canvas.yview(*a)
        self._schedule_render(16)

    def _on_wheel(self, e):
        self._tip_hide()
        if e.state & 0x4:              # Ctrl+휠: 썸네일 크기
            self.app._dens_step(40 if e.delta > 0 else -40)
            return
        self.canvas.yview_scroll(int(-e.delta / 120) * 3, "units")
        self.app.pos_touch()
        self._schedule_render(16)

    def _hit(self, x, y, idxs):
        CH = self.CAP_H
        for idx in idxs:
            if not isinstance(idx, int) or not (0 <= idx < len(self.layout)):
                continue
            cx, cy, w, h = self.layout[idx]
            if cx - 5 <= x <= cx + w + 5 and cy - 5 <= y <= cy + h + CH + 5:
                return idx
        return None

    def _cell_at(self, x: float, y: float):
        return self._hit(x, y, range(len(self.layout)))

    def _set_hover(self, idx):
        if idx is None:
            idx = -1
        if idx == self.hover:
            return
        old, self.hover = self.hover, idx
        for i, col in ((old, L_CARD_LINE), (idx, L_DIM2)):
            it = self._cards.get(i)
            if it is not None:
                try:
                    self.canvas.itemconfigure(it, outline=col)
                except Exception:
                    pass
        self.canvas.configure(cursor="hand2" if idx != -1 else "")
        self._tip_hide()
        self.hover_stop()
        if idx != -1:
            self._tip_job = self.canvas.after(550, lambda: self._tip_show(idx))
            if isinstance(idx, int) and 0 <= idx < len(self.recs) \
                    and is_video(self.recs[idx]):
                self._hv_job = self.canvas.after(300, lambda: self._hover_play(idx))

    # ---- 마우스를 올린 동영상 재생
    def hover_stop(self, wait=0.0):
        """재생을 멈추고 썸네일로 돌아간다. wait: 파일을 놓을 때까지 기다릴 초."""
        for name in ("_hv_job", "_hv_tick"):
            job = getattr(self, name)
            if job:
                try:
                    self.canvas.after_cancel(job)
                except Exception:
                    pass
                setattr(self, name, None)
        hv, self._hv = self._hv, None
        if hv is not None:
            hv.close(wait)
            try:
                if hv.item is not None:
                    self.canvas.delete(hv.item)
                self.canvas.itemconfigure("playicon%d" % hv.idx, state="normal")
            except Exception:
                pass

    def _hover_play(self, idx):
        self._hv_job = None
        app = self.app
        if (idx != self.hover or not (0 <= idx < len(self.layout))
                or app.preview is not None or app._zip_del):
            return
        rec = self.recs[idx]
        # 압축된 zip 속 동영상은 통째로 풀어야 해서 올려 보기에는 쓰지 않는다
        if needs_extract(rec, app.extracted):
            return
        try:
            if not self.canvas.winfo_viewable():
                return
        except Exception:
            return
        w, h = self.layout[idx][2:]
        self._hv = HoverPlay(idx, rec, (w, h), app.zip_path,
                             app.extract_dir if app.extracted else None,
                             self.RAD, L_BG)
        self._hv_tick = self.canvas.after(15, self._hover_tick)

    def _hover_tick(self):
        self._hv_tick = None
        hv = self._hv
        if hv is None:
            return
        if hv.failed:
            self.hover_stop()
            return
        try:
            im = hv.tick()
            if im is not None:
                if hv.photo is None:
                    hv.photo = ImageTk.PhotoImage(im)
                else:
                    hv.photo.paste(im)
                if hv.item is None and 0 <= hv.idx < len(self.layout):
                    x, y = self.layout[hv.idx][:2]
                    c = self.canvas
                    hv.item = c.create_image(x, y, image=hv.photo, anchor="nw")
                    slot = self._slots.get(hv.idx)
                    if slot is not None:   # 길이 표시·테두리 아래에
                        c.tag_raise(hv.item, slot)
                    # 재생되는 동안 가운데 버튼은 숨긴다 (그 자리를 누르면 열리는 것은 그대로)
                    c.itemconfigure("playicon%d" % hv.idx, state="hidden")
        except Exception as exc:
            dbg("hover tick FAIL %s" % exc)
            self.hover_stop()
            return
        self._hv_tick = self.canvas.after(15, self._hover_tick)

    def _tip_hide(self):
        if self._tip_job:
            try:
                self.canvas.after_cancel(self._tip_job)
            except Exception:
                pass
            self._tip_job = None
        if self._tip is not None:
            try:
                self._tip.destroy()
            except Exception:
                pass
            self._tip = None

    def _tip_show(self, idx):
        """마우스를 올린 사진/zip의 위치와 정보를 작은 창으로."""
        self._tip_job = None
        if idx != self.hover:
            return
        try:
            if isinstance(idx, tuple):
                text = self.app.zip_tip(self.ztiles[idx[1]])
            else:
                text = self.app.rec_tip(self.recs[idx])
        except Exception:
            return
        if not text:
            return
        tw = self._tip = tk.Toplevel(self.canvas)
        tw.overrideredirect(True)
        try:
            tw.attributes("-topmost", True)    # '항상 위' 창보다도 위에
        except Exception:
            pass
        self._tip_lab = tk.Label(tw, text=text, justify="left", bg=HDR, fg=HDR_FG,
                                 font=_font(9), padx=10, pady=7,
                                 wraplength=self._px(640))
        self._tip_lab.pack()
        self._tip_idx = idx
        self._tip_place()

    def tip_refresh(self):
        """번역이 와서 툴팁 글이 바뀌었을 수 있다."""
        idx = getattr(self, "_tip_idx", None)
        if self._tip is None or isinstance(idx, tuple) or idx is None \
                or not 0 <= idx < len(self.recs):
            return
        try:
            text = self.app.rec_tip(self.recs[idx])
            if text != self._tip_lab.cget("text"):
                self._tip_lab.configure(text=text)
                self._tip_place()
        except Exception:
            pass

    def _tip_place(self):
        tw = self._tip
        tw.update_idletasks()
        px, py = self.canvas.winfo_pointerxy()
        w, h = tw.winfo_reqwidth(), tw.winfo_reqheight()
        sw, sh = tw.winfo_screenwidth(), tw.winfo_screenheight()
        x = px + 16 if px + 16 + w <= sw else max(0, px - 8 - w)
        y = py + 20 if py + 20 + h <= sh else max(0, py - 8 - h)
        tw.geometry("+%d+%d" % (x, y))

    def _on_motion(self, e):
        x, y = self.canvas.canvasx(e.x), self.canvas.canvasy(e.y)
        z = self._zip_at(x, y)
        self._set_hover(("z", z) if z is not None else self._hit(x, y, self._cards))
        self._set_hot(self._play_at(x, y))

    # ---- 동영상 카드 가운데의 재생 버튼
    def _play_at(self, x, y):
        """재생 버튼 위인지: 카드 번호 (아니면 None)."""
        for idx, (cx, cy, d) in self._plays.items():
            if (x - cx) ** 2 + (y - cy) ** 2 <= (d / 2.0) ** 2:
                return idx
        return None

    def _set_hot(self, idx):
        if idx == self._hot:
            return
        old, self._hot = self._hot, idx
        for i in (old, idx):
            if i in self._plays:
                self.canvas.itemconfigure("playicon%d" % i,
                                          image=play_icon(self._plays[i][2], i == idx))

    def _on_release(self, e):
        """재생 버튼은 뗄 때 연다 (누를 때 열면 떼는 것이 새 화면의 버튼에 간다)."""
        idx, self._press, self._drag = self._press, None, None
        if idx is not None and idx == self._play_at(self.canvas.canvasx(e.x),
                                                    self.canvas.canvasy(e.y)):
            self._set_hot(None)
            self.app.open_preview(idx)
            self.app.pv_guard()

    def _on_drag(self, e):
        """누른 채 끌면 파일을 밖(탐색기 등)으로: 선택한 카드면 선택한 것 모두, 아니면 그 하나."""
        if self._drag is None:
            self._on_motion(e)
            return
        x, y, idx, before = self._drag
        if max(abs(e.x - x), abs(e.y - y)) < self.DRAG_PX:
            return
        self._drag = self._press = None
        if not 0 <= idx < len(self.recs):
            return
        if idx in before and idx not in self.sel_set:
            self.sel_set = before      # Ctrl을 누르고 끌기(복사): 누를 때 풀린 선택을 되돌린다
        self.sel, self.zsel = idx, -1
        self.render()
        self.app.update_sel_label()
        self._set_hot(None)
        self._set_hover(-1)
        self.app.drag_out(self.app.target_recs() if idx in self.sel_set
                          else [self.recs[idx]])

    def _zip_event(self, e):
        """zip 타일 위에서 누름: 그 번호를 고르고 돌려준다 (아니면 None)."""
        z = self._zip_at(self.canvas.canvasx(e.x), self.canvas.canvasy(e.y))
        if z is not None:
            self.zsel = z
            self.canvas.focus_set()
            self.render()
        return z

    def open_zip_tile(self, z=None):
        z = self.zsel if z is None else z
        if 0 <= z < len(self.ztiles):
            self.app.open_sub(self.ztiles[z][1])

    def _on_click(self, e):
        self._tip_hide()
        self._drag = None
        if self._zip_event(e) is not None:
            return
        x, y = self.canvas.canvasx(e.x), self.canvas.canvasy(e.y)
        idx = self._cell_at(x, y)
        self._press = None
        if idx is None:
            return
        self.zsel = -1
        self._drag = (e.x, e.y, idx, set(self.sel_set))
        ctrl = bool(e.state & 0x4)
        shift = bool(e.state & 0x1)
        if not ctrl and not shift and self._play_at(x, y) == idx:
            self._press = idx      # 재생 버튼: 떼면 재생. 버튼 밖은 선택
            return
        if ctrl:
            if idx in self.sel_set:
                self.sel_set.discard(idx)
            else:
                self.sel_set.add(idx)
            self.anchor = idx
        elif shift and self.anchor >= 0:
            lo, hi = sorted((self.anchor, idx))
            self.sel_set.update(range(lo, hi + 1))
        else:
            self.anchor = idx
        self.sel = idx
        self.canvas.focus_set()
        self.render()
        self.app.show_info(self.recs[idx])
        self.app.update_sel_label()

    def _on_menu(self, e):
        self._tip_hide()
        z = self._zip_event(e)
        if z is not None:
            self.app.show_zip_menu(e, self.ztiles[z])
            return
        idx = self._cell_at(self.canvas.canvasx(e.x), self.canvas.canvasy(e.y))
        if idx is None:
            self.app.show_blank_menu(e)
            return
        self.zsel = -1
        self.sel = idx
        self.canvas.focus_set()
        self.render()
        # 여러 장 선택한 것 위에서 누르면 선택 전체, 아니면 그 한 장
        self.app.show_menu(e, self.app.target_recs() if idx in self.sel_set
                           else [self.recs[idx]])

    def _on_dblclick(self, e):
        self._tip_hide()
        z = self._zip_at(self.canvas.canvasx(e.x), self.canvas.canvasy(e.y))
        if z is not None:
            self.open_zip_tile(z)
            return
        idx = self._cell_at(self.canvas.canvasx(e.x), self.canvas.canvasy(e.y))
        if idx is not None:
            self.sel = idx
            self.app.open_preview(idx)

    def pick_tile(self, path):
        """그 경로의 타일을 고른다. 있으면 True."""
        self._ensure_layout()
        k = self.app._pos_key(path)
        for i, t in enumerate(self.ztiles):
            if t[0] != "back" and self.app._pos_key(t[1]) == k:
                self.zsel = i
                self.render()
                return True
        return False

    def reveal_tile(self):
        """고른 타일이 화면 밖이면 보일 만큼만 스크롤."""
        self._ensure_layout()
        if not 0 <= self.zsel < len(self.zlayout):
            return
        c = self.canvas
        _x, y, _w, h = self.zlayout[self.zsel]
        y0, vh = c.canvasy(0), c.winfo_height() or 1
        top, end = y - self.TOP, y + h + self.CAP_H + self.GAP
        to = top if top < y0 else min(top, end - vh) if end > y0 + vh else None
        if to is not None:
            c.configure(scrollregion=(0, 0, self.total_w, self.total_h))
            c.yview_moveto(max(0.0, to) / max(1.0, float(self.total_h)))
        self.render()

    def _move_tile(self, dx, dy) -> bool:
        """화살표로 폴더/zip 타일 사이를 옮긴다. 사진 쪽에서 할 일이면 False."""
        self._ensure_layout()
        n, z = len(self.ztiles), self.zsel
        if not n or not (dx or dy):
            return False
        if z < 0:
            if self.sel < 0 and (not self.recs or self.app.dirs):
                z = 0                  # 아직 고른 것이 없다: 첫 타일부터
            elif self.sel == 0 and dx + dy < 0:
                z = n - 1              # 첫 사진에서 앞으로
            else:
                return False
        else:
            cols = sum(1 for t in self.zlayout if t[1] == self.zlayout[0][1])
            to = z + dx + dy * cols
            if to >= n and (dx or z // cols == (n - 1) // cols):
                if self.recs:          # 마지막 타일 다음은 첫 사진
                    self.sel = -1
                    return False
                to = z
            z = min(to, n - 1) if to >= 0 else (z if abs(dy) == 1 else 0)
        self.sel, self.zsel = -1, z
        self.reveal_tile()
        self.app.pos_touch()
        return True

    def move_sel(self, dx: int, dy: int):
        if self._move_tile(dx, dy) or not self.recs:
            return
        idx = 0 if self.sel < 0 else \
            max(0, min(len(self.recs) - 1, self.sel + dx + dy))
        self.sel = idx
        self.zsel = -1
        self.reveal_sel()
        self.render()
        self.app.show_info(self.recs[idx])

    def go_sel(self, idx):
        """Home/End: 처음/마지막으로."""
        if self.recs:
            self.sel = max(0, min(len(self.recs) - 1, idx))
            self.move_sel(0, 0)

    def select_all(self):
        if not self.recs:
            return
        self.sel_set = set(range(len(self.recs)))
        if self.sel < 0:
            self.sel = 0
        self.render()
        self.app.update_sel_label()

    def clear_sel(self):
        self.sel_set.clear()
        self.render()
        self.app.update_sel_label()

    def reveal_sel(self):
        """선택 셀이 보이도록 스크롤 (미리보기 이동 따라가기)."""
        if self.sel < 0 or not (0 <= self.sel < len(self.layout)):
            return
        _, y, _, _ = self.layout[self.sel]
        y = max(0.0, float(y - 60))
        self.canvas.yview_moveto(min(1.0, y / max(1.0, float(self.total_h))))
        self._schedule_render()
