# -*- coding: utf-8 -*-
"""슬라이드쇼."""
from __future__ import annotations

import ctypes
import random
import time

import tkinter as tk

from .config import dbg
from .formats import is_video
from .widgets import _font


class SlidesMixin:
    """슬라이드쇼."""

    # ------------------------------------------------------------ 슬라이드쇼

    def _ss_menu(self, w):
        m = tk.Menu(self.root, tearoff=0, font=_font(9))
        self._ss_menu_items(m)
        m.tk_popup(w.winfo_rootx(), w.winfo_rooty() + w.winfo_height() + 2)

    def _ss_menu_items(self, m):
        save = self._state_deb
        m.add_command(label="슬라이드쇼 시작  (F5)", command=self.ss_start)
        m.add_separator()
        for s in self.SS_SECS:
            m.add_radiobutton(label="%d초마다 넘기기" % s, value=s,
                              variable=self._ss_sec, command=save)
        m.add_separator()
        m.add_checkbutton(label="무작위 순서", variable=self._ss_random, command=save)
        m.add_checkbutton(label="지금 폴더만 반복", variable=self._ss_folder,
                          command=save)

    def _awake_sync(self, closing=False):
        """동영상이 재생되거나 슬라이드쇼가 넘어가는 동안 절전, 화면 꺼짐, 화면 보호기를 막는다.
        멈춰 둔 동안에는 막지 않는다. 스레드마다 따로인 상태라 Tk 스레드에서만 부른다."""
        pl, ss = self._player, self._ss
        if closing:
            on = False
        elif pl is not None and not pl.ended:
            on = not pl.paused
        else:
            on = ss is not None and not ss["paused"]
        if on == self._awake:
            return
        self._awake = on
        try:
            f = ctypes.windll.kernel32.SetThreadExecutionState
            got = f(ctypes.c_uint(0x80000003 if on else 0x80000000))
            if not on:                 # 풀자마자 꺼지지 않게 쉬는 시간을 처음부터 다시 센다
                f(ctypes.c_uint(0x00000003))
            dbg("awake %s %s" % (on, "ok" if got else "FAIL"))
        except Exception as exc:
            dbg("awake FAIL %s" % exc)

    def ss_toggle(self):
        self.ss_stop() if self._ss else self.ss_start()

    def ss_start(self):
        if self._ss or not self.view_recs:
            return
        if self.preview is None:
            i = max(0, self.grid.sel)
            self._v_from = (self.view_recs[i].name, 0.0)     # 슬라이드쇼는 처음부터
            self.open_preview(i)
        pv = self.preview
        self._ss = {"t": None, "paused": False, "bag": [], "next": None,
                    "folder": pv["rec"].folder, "fs": pv["fs"],
                    "info": False, "after": None}
        self._pv_chrome()
        self._pv_cursor()
        self._pv_home()
        if not pv["fs"]:
            self._pv_toggle_fs()
        self._ss_plan()
        self._render_preview(strip=False)
        self._load_preview(pv["rec"])
        self._ss_tick()

    def ss_stop(self):
        ss, self._ss = self._ss, None
        if ss is None:
            return
        if ss["after"] is not None:
            self.root.after_cancel(ss["after"])
        pv = self.preview
        if pv is None:
            return
        self._pv_chrome()
        self._pv_cursor()
        if pv["fs"] and not ss["fs"]:
            self._pv_toggle_fs()
        self._render_preview()

    def _ss_plan(self):
        """다음에 보여 줄 것을 미리 정한다 (미리 읽어 두려고)."""
        ss, cur = self._ss, self.preview["rec"]
        pool = self.view_recs
        if self._ss_folder.get():
            pool = [r for r in pool if r.folder == ss["folder"]]
        nx = None
        if self._ss_random.get():      # 모두 한 번씩 나온 뒤에 다시 섞는다
            have = {r.name: r for r in pool}
            while nx is None and len(have) > 1:
                if not ss["bag"]:
                    ss["bag"] = list(have)
                    random.shuffle(ss["bag"])
                nx = have.get(ss["bag"].pop())
                if nx is not None and nx.name == cur.name:
                    nx = None
        elif pool:
            i = next((i for i, r in enumerate(pool) if r.name == cur.name), -1)
            nx = pool[(i + 1) % len(pool)]
            if nx.name == cur.name:
                nx = None
        ss["next"] = nx

    def _ss_tick(self):
        ss, pv = self._ss, self.preview
        if ss is None or pv is None:
            return
        ss["after"] = self.root.after(100, self._ss_tick)
        now, rec, pl = time.monotonic(), pv["rec"], self._player
        if is_video(rec) and not pv["err"]:
            if pl is not None and pl.ended:
                self._ss_next()        # 동영상은 끝까지 본 뒤에
        elif ss["paused"] or not (pv["err"] or pv["pil"] is not None and not pv["tmp"]):
            ss["t"] = None             # 다 읽은 뒤부터 시간을 센다
        elif ss["t"] is None:
            ss["t"] = now
        elif now - ss["t"] >= (2 if pv["err"] else self._ss_sec.get()):
            self._ss_next()

    def _ss_next(self):
        nx = self._ss["next"]
        if nx is None:                 # 하나뿐: 동영상이면 처음부터 다시
            self._ss["t"] = None
            if self._player is not None:
                self._player.set_paused(False)
            self._ss_plan()
            return
        for i, r in enumerate(self.view_recs):
            if r.name == nx.name:
                self.open_preview(i)
                return
        self._ss_plan()
