# -*- coding: utf-8 -*-
"""툴바, 필터 줄, 상태 줄."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from PIL import ImageTk

from . import mvremote
from .config import _load_json, _save_json, APP_NAME, dbg, STATE_FILE
from .filters import camera_of, FLT_CAM, FLT_DUR, FLT_KIND, FLT_PX, parse_day, SORT_LABELS
from .ime import ime_text
from .sources import _menu_label, is_source, src_isdir, src_label
from .theme import (
    ACC, ACC_DARK, ACC_HOVER, DANGER_L, HDR, HDR_BTN, HDR_BTN_HL, HDR_DIM, HDR_FG, HDR_LINE, L_BG,
    L_BORDER, L_CARD, L_DIM, L_DIM2, L_FG, L_HOVER, L_PANEL)
from .util import nat_key, trunc
from .widgets import _font, dp, FlatButton, FlatCheck, FlatSlider, rrect
from .window import mango_icon


class ToolbarMixin:
    """툴바, 필터 줄, 상태 줄."""

    # ------------------------------------------------------------ toolbar/status

    def _setup_style(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TCombobox", fieldbackground=L_CARD, background=L_CARD,
                        foreground=L_FG, arrowcolor=L_DIM, bordercolor=L_BORDER,
                        lightcolor=L_CARD, darkcolor=L_CARD, padding=dp(6, 4),
                        arrowsize=dp(13))
        style.map("TCombobox", fieldbackground=[("readonly", L_CARD)],
                  foreground=[("readonly", L_FG)],
                  bordercolor=[("focus", ACC), ("hover", L_DIM2)],
                  selectbackground=[("readonly", L_CARD)],
                  selectforeground=[("readonly", L_FG)])
        self.root.option_add("*TCombobox*Listbox.font", _font(9))
        self.root.option_add("*TCombobox*Listbox.background", L_CARD)
        self.root.option_add("*TCombobox*Listbox.foreground", L_FG)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACC)
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
        self.root.option_add("*TCombobox*Listbox.relief", "flat")
        style.configure("Thin.Horizontal.TProgressbar", thickness=dp(6),
                        background=ACC, troughcolor=L_BORDER,
                        bordercolor=L_PANEL, lightcolor=ACC, darkcolor=ACC)
        style.configure("TProgressbar", background=ACC, troughcolor=L_BORDER,
                        bordercolor=L_PANEL)
        # 화살표 없는 얇은 스크롤바
        for name, trough in (("Thin.Vertical.TScrollbar", "#e8e5df"),
                             ("ThinCard.Vertical.TScrollbar", L_CARD)):
            style.layout(name, [("Vertical.Scrollbar.trough", {
                "sticky": "ns", "children": [("Vertical.Scrollbar.thumb", {
                    "expand": "1", "sticky": "nswe"})]})])
            style.configure(name, troughcolor=trough, background="#cdcac4",
                            bordercolor=trough, lightcolor="#cdcac4",
                            darkcolor="#cdcac4", arrowsize=9, gripcount=0,
                            relief="flat")
            style.map(name, background=[("active", "#b3b0aa")],
                      lightcolor=[("active", "#b3b0aa")],
                      darkcolor=[("active", "#b3b0aa")])
        style.configure("Vertical.TScrollbar", background="#cdcac4",
                        troughcolor=L_BG, bordercolor=L_BG, arrowcolor=L_DIM)

    @staticmethod
    def _grid_icon(parent, dense, bg=L_PANEL):
        z = dp(18)
        ic = tk.Canvas(parent, width=z, height=z, bg=bg,
                       highlightthickness=0, cursor="hand2")
        n = 3 if dense else 2
        gap = dp(2)
        cell = (z - gap * (n - 1)) / n
        for i in range(n):
            for j in range(n):
                x = i * (cell + gap)
                y = j * (cell + gap)
                rrect(ic, x, y, x + cell, y + cell, 1.5, fill=L_DIM, outline="")
        return ic

    def _dens_apply(self, _e=None):
        try:
            v = int(round(self.dens_scale.get()))
        except Exception:
            return
        v = max(140, min(640, v))
        if v == self.thumb_size:
            return
        self.thumb_size = v
        self.grid._lay_key = None
        self.grid.render()
        self._save_state()

    def _dens_step(self, d):
        v = int(round(self.dens_scale.get() / 20.0)) * 20 + d
        self.dens_scale.set(max(140, min(640, v)))
        self._dens_apply()

    def _save_state(self):
        try:
            _save_json(STATE_FILE, {
                "geom": self._full.geom if self._full and self._full.saved
                else self.root.geometry(),
                "thumb": self.thumb_size,
                "sort": {"by": self.sort_var.get(), "rev": self.rev_var.get()}
                if hasattr(self, "rev_var") else {},
                "vol": self._vol, "muted": self._muted, "fit": self._fit,
                "shots": self._shot_dir,
                "sub": {"on": self._sub_on.get(), "size": self._sub_size.get(),
                        "pos": self._sub_pos,
                        "speech": self._sp_auto.get(), "tr": self._tr_mode.get()},
                "ss": {"sec": self._ss_sec.get(), "random": self._ss_random.get(),
                       "folder": self._ss_folder.get()},
                "ko_names": self._ko_names.get(), "deep": self._deep_var.get(),
                "gpu": self._gpu_var.get()})
        except Exception:
            pass

    def _state_deb(self, _e=None):
        if self._state_after:
            try:
                self.root.after_cancel(self._state_after)
            except Exception:
                pass
        self._state_after = self.root.after(800, self._save_state)

    def _build_toolbar(self):
        top = self.chrome_top = tk.Frame(self.root, bg=HDR)
        top.pack(fill="x", side="top")

        # ---- 1줄: 다크 헤더 (로고, zip 전환, 검색, 개수 | 열기, ⋯)
        hdr = tk.Frame(top, bg=HDR)
        hdr.pack(fill="x")
        logo = tk.Canvas(hdr, width=dp(22), height=dp(22), bg=HDR, highlightthickness=0)
        self._logo = ImageTk.PhotoImage(mango_icon(dp(22), tile=False))
        logo.create_image(0, 0, image=self._logo, anchor="nw")
        logo.pack(side="left", padx=dp(18, 8), pady=dp(13))

        self.up_btn = FlatButton(hdr, "↑ 상위 폴더", self.go_up, bg=HDR, fg=HDR_FG,
                                 hover=HDR_BTN_HL, padx=8, pady=5)
        self.up_btn.pack(side="left", padx=dp(0, 4))

        # 최근/즐겨찾기 메뉴 (zip 이름 버튼에서 열림)
        self.recent_menu = tk.Menu(self.root, tearoff=0, font=_font(9))

        def _fill_recent_menu():
            m = self.recent_menu
            m.delete(0, "end")
            for p in self.favorites:
                m.add_command(label="★  %s" % _menu_label(p),
                              command=lambda p=p: self.open_zip(p))
            rest = [p for p in self.recent if p not in self.favorites]
            if self.favorites and rest:
                m.add_separator()
            for p in rest:
                m.add_command(label="     %s" % _menu_label(p),
                              command=lambda p=p: self.open_zip(p))
            if self.favorites or rest:
                m.add_separator()
            m.add_command(label="목록 관리…",
                          command=lambda: self.show_recent_picker())

        def _show_recent_menu():
            _fill_recent_menu()
            w = self.recent_btn
            self.recent_menu.post(w.winfo_rootx(),
                                  w.winfo_rooty() + w.winfo_height() + 2)

        self.more_menu = mm = tk.Menu(self.root, tearoff=0, font=_font(9))
        mm.add_command(label="새로고침  (Ctrl+R)", command=self.refresh)
        ssm = tk.Menu(mm, tearoff=0, font=_font(9))
        self._ss_menu_items(ssm)
        mm.add_cascade(label="슬라이드쇼", menu=ssm)
        mm.add_separator()
        mm.add_command(label="대사 검색…  (Ctrl+Shift+F)", command=self.show_dialog)
        mm.add_command(label="똑같은 파일 찾기", command=lambda: self.find_dups(False))
        mm.add_command(label="비슷한 사진 찾기", command=lambda: self.find_dups(True))
        mm.add_command(label="자막 한꺼번에 만들기… (선택한 동영상, 없으면 목록 전체)",
                       command=self.make_subs)
        mm.add_separator()
        st0 = _load_json(STATE_FILE, {})
        self._ko_names = tk.BooleanVar(value=bool(
            isinstance(st0, dict) and st0.get("ko_names")))
        mm.add_checkbutton(label="한국어 이름으로 보기", variable=self._ko_names,
                           command=lambda: (self.grid.render(), self._save_state()))
        self._top_var = tk.BooleanVar(value=False)
        mm.add_checkbutton(label="항상 위  (T)", variable=self._top_var,
                           command=lambda: self.toggle_topmost(self._top_var.get()))
        mm.add_separator()
        src = tk.Menu(mm, tearoff=0, font=_font(9))
        src.add_command(label="디스크에 풀기 (이후 더 빠르게 읽기)", command=self.extract_all)
        src.add_command(label="이름·제목 번역 다시 하기", command=self.retranslate_names)
        src.add_command(label="처음부터 다시 스캔…", command=self.rescan_ask)
        mm.add_cascade(label="이 zip·폴더 관리", menu=src)
        opt = tk.Menu(mm, tearoff=0, font=_font(9))
        opt.add_checkbutton(label=self.GPU_LABEL, variable=self._gpu_var,
                            command=self._gpu_apply)
        opt.add_command(label="장면 저장 폴더…", command=self._shot_folder)
        opt.add_separator()
        opt.add_command(label="파일 연결… (더블클릭으로 열기)", command=self.show_assoc)
        opt.add_command(label="캐시 설정… (크기 · 위치)", command=self.show_cache)
        opt.add_command(label="캐시 비우기…", command=self.clear_cache)
        mm.add_cascade(label="설정", menu=opt)
        mm.add_command(label="PC 진단 · 최적 설정…", command=self.show_doctor)
        mm.add_command(label="망고뷰 정보…", command=self.show_about)

        def _show_more():
            w = self.more_btn
            self.more_menu.post(w.winfo_rootx(),
                                w.winfo_rooty() + w.winfo_height() + 2)

        self.more_btn = FlatButton(hdr, "⋯", _show_more, bg=HDR, fg=HDR_DIM,
                                   hover=HDR_BTN_HL, hover_fg=HDR_FG,
                                   font=_font(12, "bold"), padx=10, pady=0)
        self.more_btn.pack(side="right", padx=dp(0, 10))
        self.open_btn = FlatButton(hdr, "열기  ▾", self._open_menu, bg=ACC, fg="#ffffff",
                                   hover=ACC_HOVER, font=_font(9, "bold"), padx=16, pady=5)
        self.open_btn.pack(side="right", padx=dp(6, 6))

        self.recent_btn = FlatButton(
            hdr, APP_NAME + "  ▾", _show_recent_menu, bg=HDR, fg=HDR_FG,
            hover=HDR_BTN_HL, font=_font(11, "bold"), padx=8, pady=3)
        self.recent_btn.pack(side="left")
        self.fav_btn = FlatButton(hdr, "☆", lambda: self.toggle_favorite(),
                                  bg=HDR, fg=HDR_DIM, hover=HDR_BTN_HL,
                                  hover_fg=ACC, font=_font(12), padx=6, pady=1)
        self.fav_btn.pack(side="left", padx=dp(2, 12))
        self.count_label = tk.Label(hdr, text="", bg=HDR, fg=HDR_FG,
                                    font=_font(9, "bold"))
        self.count_label.pack(side="left")
        self.fcount_label = tk.Label(hdr, text="", bg=HDR, fg=HDR_DIM,
                                     font=_font(9))
        self.fcount_label.pack(side="left", padx=dp(6, 0))
        self.names_lbl = tk.Label(hdr, text="", bg=HDR, fg=HDR_DIM, font=_font(9))

        # ---- 2줄: 밝은 필터 바 (검색 | 정렬·방향 | 폴더 ……… 썸네일 크기)
        bar = tk.Frame(top, bg=L_PANEL)
        bar.pack(fill="x")
        self._build_filter(top)
        tk.Frame(top, bg=L_BORDER, height=1).pack(fill="x")

        # ---- 중복 찾기 결과 줄 (결과를 보는 동안만 표시)
        db = self.dup_bar = tk.Frame(top, bg="#fbe9e2")
        self.dup_lbl = tk.Label(db, text="", bg="#fbe9e2", fg=ACC_DARK,
                                font=_font(9, "bold"))
        self.dup_lbl.pack(side="left", padx=dp(18, 12), pady=dp(7))
        FlatButton(db, "사본 모두 선택", self.dup_select, bg=L_CARD, fg=L_FG,
                   hover=L_HOVER, border=L_BORDER, padx=10, pady=2).pack(side="left")
        FlatButton(db, "✕  전체 목록으로", self.dup_close, bg="#fbe9e2", fg=L_FG,
                   hover=L_HOVER, padx=10, pady=2).pack(side="right", padx=dp(0, 14))
        tk.Label(db, text="'추천'은 묶음에서 해상도와 파일 크기가 가장 큰 것입니다",
                 bg="#fbe9e2", fg=L_DIM, font=_font(8), anchor="w").pack(side="left", padx=dp(12))

        # ---- 자막 한꺼번에 만들기 진행 줄 (하는 동안만 표시)
        bb = self.batch_bar = tk.Frame(top, bg="#e6ecdf")
        track = tk.Frame(bb, bg="#cfd9c4", height=dp(4))
        track.pack(side="bottom", fill="x")
        self.batch_fill = tk.Frame(track, bg="#6f9a4d")
        self.batch_btn = FlatButton(bb, "중지", self._batch_btn, bg=L_CARD, fg=L_FG,
                                    hover=L_HOVER, border=L_BORDER, padx=12, pady=2)
        self.batch_btn.pack(side="right", padx=dp(6, 18), pady=dp(5))
        self.batch_res = FlatButton(bb, "결과 보기", self._batch_results, bg=L_CARD, fg=L_FG,
                                    hover=L_HOVER, border=L_BORDER, padx=12, pady=2)
        self.batch_lbl = tk.Label(bb, text="", bg="#e6ecdf", fg="#3f5a2c", anchor="w",
                                  font=_font(9, "bold"))
        self.batch_lbl.pack(side="left", fill="x", expand=True, padx=dp(18, 12), pady=dp(7))

        def lbl(text):
            return tk.Label(bar, text=text, bg=L_PANEL, fg=L_DIM, font=_font(9))

        # 검색 상자: 맨 위 어두운 줄 (돋보기 + 입력 + 지우기, 자리표시자)
        self.search_var = tk.StringVar()
        S_BG, S_LINE = HDR_BTN, HDR_LINE
        sbox = tk.Frame(hdr, bg=S_BG, highlightthickness=1,
                        highlightbackground=S_LINE, highlightcolor=S_LINE)
        # 장수 표시 앞에 둔다: 뒤에 두면 검색 결과로 장수 글자 폭이 바뀔 때마다 칸이 밀려
        # 한글 조합 창이 엉뚱한 자리에 남는다
        sbox.pack(side="left", padx=dp(12, 18), pady=dp(9), before=self.count_label)
        mg = tk.Canvas(sbox, width=dp(16), height=dp(16), bg=S_BG, highlightthickness=0)
        mg.create_oval(2, 2, 11, 11, outline=HDR_DIM, width=dp(16) / 10)
        mg.create_line(10, 10, 14, 14, fill=HDR_DIM, width=dp(2), capstyle="round")
        mg.scale("all", 0, 0, dp(16) / 16, dp(16) / 16)
        mg.pack(side="left", padx=dp(9, 4))
        se = tk.Entry(sbox, textvariable=self.search_var, width=34,
                      bg=S_BG, fg=HDR_FG, insertbackground=HDR_FG, relief="flat",
                      bd=0, highlightthickness=0, font=_font(9))
        se.pack(side="left", ipady=dp(5))
        self.search_entry = se
        ph = tk.Label(sbox, text="파일명·제목·폴더 검색 (한글 번역도)", bg=S_BG,
                      fg=HDR_DIM, font=_font(9), cursor="xterm")
        clr = FlatButton(sbox, "✕", lambda: (self.search_var.set(""),
                                             self.apply_sort()),
                         bg=S_BG, fg=HDR_DIM, hover=S_BG, hover_fg=HDR_FG,
                         font=_font(8), padx=8, pady=0)

        def _sync_search(*_a):
            if self.search_var.get():
                clr.pack(side="left")
            else:
                clr.pack_forget()
            # 입력 중에는 자리표시자를 숨긴다 (한글 조합 글자와 겹치지 않게)
            try:
                focused = self.root.focus_get() is se
            except (KeyError, tk.TclError):    # 콤보 목록 같은 곳에 포커스
                focused = False
            if self.search_var.get() or focused:
                ph.place_forget()
            else:
                ph.place(in_=se, x=1, rely=0.5, anchor="w")

        def _focus(on):
            c = ACC if on else S_LINE
            sbox.configure(highlightbackground=c, highlightcolor=c)
            self.root.after_idle(_sync_search)
        self.search_var.trace_add("write", _sync_search)
        ph.bind("<Button-1>", lambda e: se.focus_set())
        se.bind("<FocusIn>", lambda e: _focus(True))
        se.bind("<FocusOut>", lambda e: _focus(False))
        se.bind("<Return>", lambda e: self.apply_sort())
        se.bind("<KeyRelease>", self._search_debounce)
        se.bind("<<ImeChange>>", self._search_debounce)
        se.bind("<Escape>", lambda e: (self.search_var.set(""),
                                       self.apply_sort(),
                                       self.grid.canvas.focus_set()))
        tk.Frame(sbox, width=dp(8), bg=S_BG).pack(side="right")
        self.root.after(50, _sync_search)
        tk.Frame(bar, bg=L_PANEL, width=dp(18), height=dp(44)).pack(side="left")
        self.filter_row = bar
        self._narrow = False       # _bar_fit

        # 정렬 + 방향
        lbl("정렬").pack(side="left", padx=dp(0, 6))
        saved = _load_json(STATE_FILE, {}).get("sort")     # 지난번 정렬 기준
        saved = saved if isinstance(saved, dict) else {}
        self.sort_var = tk.StringVar(value=saved.get("by") if saved.get("by")
                                     in SORT_LABELS else SORT_LABELS[0])
        cb = ttk.Combobox(bar, textvariable=self.sort_var, values=SORT_LABELS,
                          state="readonly", width=13, font=_font(9))
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda e: (self.apply_sort(), self._save_state()))
        self.sort_cb = cb
        st = ttk.Style()           # 스캔 중 잠긴 정렬 상자는 흐리게
        st.map("TCombobox", foreground=[("disabled", L_DIM2)] + [
            m for m in st.map("TCombobox", "foreground") if "disabled" not in m])
        self.rev_var = tk.BooleanVar(value=bool(saved.get("rev")))

        def _toggle_rev():
            if self._loading:      # 스캔 중에는 정렬하지 않음
                return
            self.rev_var.set(not self.rev_var.get())
            self._sync_rev()
            self.apply_sort()
            self._save_state()
        self.rev_btn = FlatButton(bar, "", _toggle_rev, bg=L_PANEL, fg=L_FG,
                                  hover=L_HOVER, padx=10, pady=4)
        self.rev_btn.pack(side="left", padx=dp(4, 12))
        self._sync_rev()

        # 폴더
        lbl("폴더").pack(side="left", padx=dp(0, 6))
        self.folder_var = tk.StringVar(value="전체 폴더")
        self.folder_cb = ttk.Combobox(bar, textvariable=self.folder_var,
                                      values=["전체 폴더"], state="readonly",
                                      width=15, font=_font(9))
        self.folder_cb.pack(side="left")
        self.folder_cb.bind("<<ComboboxSelected>>", lambda e: self._folder_pick())
        self.folder_cb.configure(postcommand=self._refresh_folders)
        self.deep_cb = FlatCheck(
            bar, "하위 폴더 포함", self._deep_var, bg=L_PANEL, command=self._deep_toggle,
            takefocus=0)
        self.deep_cb.pack(side="left", padx=dp(8, 0))
        self.flt_btn = FlatButton(bar, "필터  ▾", self._flt_toggle, bg=L_PANEL, fg=L_FG,
                                  hover=L_HOVER, padx=10, pady=4)
        self.flt_btn.pack(side="left", padx=dp(8, 0))

        # 썸네일 크기 (오른쪽 끝: 작게 ▦ —●— ▣ 크게)
        big = self._grid_icon(bar, False)
        big.pack(side="right", padx=dp(4, 18))
        big.bind("<Button-1>", lambda e: self._dens_step(40))
        self.dens_scale = FlatSlider(bar, from_=140, to=640,
                                     value=self.thumb_size, length=100,
                                     bg=L_PANEL, step=20,
                                     on_release=self._dens_apply)
        self.dens_scale.pack(side="right")
        small = self._grid_icon(bar, True)
        small.pack(side="right", padx=dp(8, 4))
        small.bind("<Button-1>", lambda e: self._dens_step(-40))

        bar.bind("<Configure>", lambda e: self._bar_fit(e.width < dp(900)))

        self.root.bind("<Control-f>", lambda e: self.preview or (se.focus_set(),
                                                 se.select_range(0, "end")))
        for seq in ("<Control-Shift-F>", "<Control-Shift-f>"):
            self.root.bind(seq, lambda e: self.show_dialog())
        self.root.bind("<Control-o>", lambda e: self.pick_zip())
        for seq in ("<Control-r>", "<Control-R>"):
            self.root.bind(seq, lambda e: self.refresh())
        for seq in ("<Control-Shift-O>", "<Control-Shift-o>"):
            self.root.bind(seq, lambda e: self.pick_folder())

    def _bar_fit(self, narrow):
        """배율에 비해 창이 좁으면 검색 칸과 선택 상자를 줄여 오른쪽 끝까지 보이게 한다."""
        if narrow != self._narrow:
            self._narrow = narrow
            self.search_entry.configure(width=20 if narrow else 34)
            self.sort_cb.configure(width=8 if narrow else 13)
            self.folder_cb.configure(width=10 if narrow else 15)

    def _open_menu(self):
        w, m = self.open_btn, tk.Menu(self.root, tearoff=0, font=_font(9))
        self._open_menu_items(m)
        m.tk_popup(w.winfo_rootx(), w.winfo_rooty() + w.winfo_height() + 2)

    def _open_menu_items(self, m):
        m.add_command(label="zip 열기…  (Ctrl+O)", command=self.pick_zip)
        m.add_command(label="폴더 열기…  (Ctrl+Shift+O)", command=self.pick_folder)
        m.add_command(label="원격 연결… (WebDAV · FTP · SFTP)", command=self.show_remote)

    def _deep_toggle(self):
        """'하위 폴더 포함'을 바꿈: 지금 연 폴더를 그대로 다시 연다."""
        if self._moving:
            self._deep_var.set(not self._deep_var.get())
            self.status("캐시를 옮기는 중입니다. 끝난 뒤에 바꿔 주세요")
            return
        self._save_state()
        if src_isdir(self.zip_path or ""):
            self.open_zip(self.zip_path)

    # ---- 필터 줄 ('필터 ▾'로 펼친다)
    def _build_filter(self, top):
        fb = self.flt_bar = tk.Frame(top, bg=L_PANEL)
        self.flt = {}              # match_filter에 넘길, 지금 걸린 조건
        self._flt_vars = {}

        def combo(key, values, width):
            v = self._flt_vars[key] = tk.StringVar(value=values[0])
            cb = ttk.Combobox(fb, textvariable=v, values=values, state="readonly",
                              width=width, font=_font(9))
            cb.pack(side="left", padx=dp(0, 8), pady=dp(0, 9))
            cb.bind("<<ComboboxSelected>>", lambda e: self._flt_apply())
            return cb

        FlatButton(fb, "초기화", lambda: (self._flt_reset(), self.apply_sort()),
                   bg=L_PANEL, fg=L_FG, hover=L_HOVER, padx=10, pady=3).pack(
                       side="right", padx=dp(6, 14), pady=dp(0, 9))
        tk.Frame(fb, bg=L_PANEL, width=dp(18)).pack(side="left")
        combo("kind", [x[0] for x in FLT_KIND], 12)
        combo("px", [x[0] for x in FLT_PX], 10)
        combo("dur", [x[0] for x in FLT_DUR], 10)
        cam = combo("cam", [FLT_CAM], 15)
        cam.configure(postcommand=lambda: cam.configure(values=[FLT_CAM] + sorted(
            {camera_of(r) for r in self.records} - {""}, key=nat_key)))
        tk.Label(fb, text="날짜", bg=L_PANEL, fg=L_DIM, font=_font(9)).pack(
            side="left", padx=dp(4, 6), pady=dp(0, 9))
        self._flt_days = {}
        for key in ("d0", "d1"):
            if key == "d1":
                tk.Label(fb, text="~", bg=L_PANEL, fg=L_DIM, font=_font(9)).pack(
                    side="left", padx=dp(5), pady=dp(0, 9))
            v = self._flt_vars[key] = tk.StringVar()
            e = self._flt_days[key] = tk.Entry(
                fb, textvariable=v, width=11, bg=L_CARD, fg=L_FG, relief="flat", bd=0,
                insertbackground=L_FG, highlightthickness=1, font=_font(9),
                highlightbackground=L_BORDER, highlightcolor=ACC)
            e.pack(side="left", ipady=dp(4), pady=dp(0, 9))
            e.bind("<Return>", lambda _e: self._flt_apply())
            e.bind("<KeyRelease>", self._flt_debounce)
            e.bind("<Escape>", lambda _e, v=v: (v.set(""), self._flt_apply(),
                                                self.grid.canvas.focus_set()))
        tk.Label(fb, text="예: 2024-05", bg=L_PANEL, fg=L_DIM2, font=_font(8)).pack(
            side="left", padx=dp(6, 0), pady=dp(0, 9))
        self._flt_deb = None

    def _flt_toggle(self):
        if self.flt_bar.winfo_manager():
            self.flt_bar.pack_forget()
        else:
            self.flt_bar.pack(fill="x", after=self.filter_row)
        self._flt_sync()

    def _flt_sync(self):
        n = len({"d0" if k == "d1" else k for k in self.flt})
        self.flt_btn.configure(text="필터%s  %s" % (
            " %d" % n if n else "", "▴" if self.flt_bar.winfo_manager() else "▾"))
        self.flt_btn.set_colors(fg=ACC_DARK if n else L_FG)

    def _flt_debounce(self, e):
        if e.keysym in ("Return", "Escape", "Tab", "Left", "Right"):
            return
        if self._flt_deb:
            self.root.after_cancel(self._flt_deb)
        self._flt_deb = self.root.after(600, self._flt_apply)

    def _flt_read(self):
        """입력한 조건을 self.flt로. 날짜가 아닌 글은 빨갛게 표시하고 무시한다."""
        v, f = self._flt_vars, {}
        for key, opts in (("kind", FLT_KIND), ("px", FLT_PX), ("dur", FLT_DUR)):
            x = dict(opts).get(v[key].get())
            if x:
                f[key] = x
        if v["cam"].get() != FLT_CAM:
            f["cam"] = v["cam"].get()
        for key, e in self._flt_days.items():
            bad = False
            try:
                x = parse_day(v[key].get(), end=key == "d1")
                if x is not None:
                    f[key] = x
            except ValueError:
                bad = True
            e.configure(highlightbackground=DANGER_L if bad else L_BORDER,
                        highlightcolor=DANGER_L if bad else ACC)
        self.flt = f
        self._flt_sync()

    def _flt_apply(self):
        if self._flt_deb:
            self.root.after_cancel(self._flt_deb)
            self._flt_deb = None
        old = self.flt
        self._flt_read()
        if self.flt != old:
            self.apply_sort()

    def _flt_reset(self):
        v = self._flt_vars
        for key, first in (("kind", FLT_KIND[0][0]), ("px", FLT_PX[0][0]),
                           ("dur", FLT_DUR[0][0]), ("cam", FLT_CAM), ("d0", ""), ("d1", "")):
            v[key].set(first)
        self._flt_read()

    def _show_all(self):
        """검색/폴더/필터를 모두 푼다."""
        self.search_var.set("")
        self.folder_var.set("전체 폴더")
        self._flt_reset()
        self.apply_sort()

    def _sync_scan_ui(self):
        """스캔 중: 정렬 잠금 + '중지'. 중지된 뒤: '이어서 스캔'."""
        self.sort_cb.configure(state="disabled" if self._loading else "readonly")
        self.rev_btn.set_colors(fg=L_DIM2 if self._loading else L_FG)
        self.scan_btn.pack_forget()
        text = ("중지" if self._scanning or self._job else
                "이어서 스캔" if self._scan_left and not self._loading else "")
        if text:
            self.scan_btn.configure(text=text)
            self.scan_btn.pack(side="left", padx=dp(10, 0), before=self.status_lbl)

    def _scan_btn_click(self):
        if self._scanning:
            self._scan_stop.set()
            self.status("스캔 중지하는 중…")
        elif self._job:
            self._job["stop"].set()
            self.status("%s 중지하는 중…" % self._job["label"])
        elif self._scan_left and not self._loading:
            self._loading = True
            self._start_scan(self._scan_left)

    def _sync_rev(self):
        try:
            self.rev_btn.configure(
                text="↓  내림차순" if self.rev_var.get() else "↑  오름차순")
        except Exception:
            pass

    def _set_title(self, path):
        name = src_label(path) if path else APP_NAME
        try:
            self.recent_btn.configure(text="%s  ▾" % trunc(name, 48))
            # 켜는 중에는 디스크를 건드리지 않는다: 잠들어 있으면 창이 멈춘다
            up = not self._warming and self._up_target() is not None
            self.up_btn.set_colors(fg=HDR_FG if up else HDR_DIM,
                                   hover=HDR_BTN_HL if up else HDR,
                                   hover_fg=HDR_FG if up else HDR_DIM)
            self.up_btn.configure(cursor="hand2" if up else "")
            self._sync_fav()
        except Exception:
            pass

    def _sync_fav(self):
        try:
            if self._warming or is_source(self.zip_path):
                if not self.fav_btn.winfo_manager():
                    self.fav_btn.pack(side="left", padx=dp(2, 12),
                                      after=self.recent_btn)
            else:
                self.fav_btn.pack_forget()
            on = bool(self.zip_path) and self.zip_path in self.favorites
            self.fav_btn.configure(text="★" if on else "☆")
            self.fav_btn.set_colors(fg=ACC if on else HDR_DIM)
        except Exception:
            pass

    def _build_status(self):
        bottom = self.chrome_bot = tk.Frame(self.root, bg=L_PANEL)
        bottom.pack(fill="x", side="bottom")
        tk.Frame(bottom, bg=L_BORDER, height=1).pack(fill="x", side="top")
        inner = tk.Frame(bottom, bg=L_PANEL)
        inner.pack(fill="x")
        self.prog = ttk.Progressbar(inner, mode="determinate", length=dp(160),
                                    style="Thin.Horizontal.TProgressbar")
        self._prog_shown = False
        self.status_var = tk.StringVar(value="준비")
        self.hint_lbl = tk.Label(
            inner, text="더블클릭·Enter  크게 보기     Ctrl/Shift+클릭  여러 장 선택     끌기  파일 이동",
            bg=L_PANEL, fg=L_DIM2, font=_font(8))
        self.hint_lbl.pack(side="right", padx=dp(8, 18))
        # 선택 칩 (선택이 있을 때만 표시)
        self.sel_box = tk.Frame(inner, bg=L_PANEL)
        self.sel_label = tk.Label(self.sel_box, text="", bg=L_PANEL,
                                  fg=ACC_DARK, font=_font(9, "bold"))
        self.sel_label.pack(side="left", padx=dp(0, 8))
        FlatButton(self.sel_box, "선택 해제", self.grid.clear_sel, bg=L_PANEL,
                   fg=L_FG, hover=L_HOVER, padx=10, pady=2,
                   ).pack(side="left", padx=dp(2))
        FlatButton(self.sel_box, "내보내기", self.export_recs, bg=L_PANEL,
                   fg=L_FG, hover=L_HOVER, padx=10, pady=2,
                   ).pack(side="left", padx=dp(2))
        FlatButton(self.sel_box, "삭제", self.delete_selected, bg=L_PANEL,
                   fg=DANGER_L, hover="#f6dcd5", padx=10, pady=2,
                   ).pack(side="left", padx=dp(2))
        self.scan_btn = FlatButton(inner, "중지", self._scan_btn_click, bg=L_CARD,
                                   fg=L_FG, hover=L_HOVER, border=L_BORDER,
                                   font=_font(8), padx=10, pady=1)
        self.status_lbl = tk.Label(inner, textvariable=self.status_var,
                                   bg=L_PANEL, fg=L_DIM, anchor="w",
                                   font=_font(9))
        self.status_lbl.pack(side="left", fill="x", expand=True,
                             padx=dp(18, 8), pady=dp(6))

    def _prog_on(self):
        if not self._prog_shown:
            self._prog_shown = True
            self.prog.pack(side="left", padx=dp(18, 0), before=self.status_lbl)
            self.status_lbl.pack_configure(padx=dp(10, 8))

    def _prog_off(self):
        if self._prog_shown:
            self._prog_shown = False
            self.prog.pack_forget()
            self.status_lbl.pack_configure(padx=dp(18, 8))
        try:
            self.prog.configure(value=0)
        except Exception:
            pass

    def empty_message(self):
        if self.records and not self.view_recs:
            return ("조건에 맞는 이미지/동영상이 없습니다",
                    "검색어를 지우거나 폴더를 '전체 폴더'로 바꿔 보세요."
                    + ("\n필터도 걸려 있습니다: '필터'를 눌러 '초기화'할 수 있습니다."
                       if self.flt else ""))
        if self._warming:
            return ("여는 중…", "%s\n디스크가 잠들어 있었으면 몇 초 걸릴 수 있습니다."
                    % src_label(self.zip_path))
        if self._loading:
            return ("불러오는 중…",
                    "처음 여는 zip/폴더는 메타데이터를 스캔합니다. 다음부터는 캐시로 바로 열립니다.")
        if self.store is not None and not self.records and (self.zips or self.dirs):
            return ("이미지/동영상이 없습니다",
                    "%s 있지만 검색어에 맞는 것이 없습니다." % ", ".join(
                        "%s %d개가" % (k, len(v)) for k, v in
                        (("하위 폴더", self.dirs), ("zip 파일", self.zips)) if v))
        if self.store is not None and not self.records:
            return ("이미지/동영상이 없습니다",
                    "%s 안에서 이미지나 동영상 파일을 찾지 못했습니다." % src_label(self.zip_path)
                    + ("" if self._deep else
                       "\n하위 폴더도 보려면 위의 '하위 폴더 포함'을 켜세요.")
                    + ("" if mvremote.is_remote(self.zip_path) else
                       "\n파일을 Shift(이동)나 Ctrl(복사)을 누른 채 끌어다 놓으면 "
                       "이 폴더로 가져옵니다."))
        return ("zip 파일이나 폴더를 열어 주세요",
                "탐색기에서 zip, 폴더, 이미지/동영상 파일을 이 창으로 끌어다 놓거나, "
                "오른쪽 위 열기 버튼을 누르세요.")

    def status(self, text):
        dbg("status: %s" % text)
        self.status_var.set(text)

    def _query(self) -> str:
        return ime_text(self.search_entry).strip().lower()

    def _search_debounce(self, _e=None):
        if self._search_deb:
            try:
                self.root.after_cancel(self._search_deb)
            except Exception:
                pass
        self._search_deb = self.root.after(350, self.apply_sort)
