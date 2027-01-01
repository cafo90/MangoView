# -*- coding: utf-8 -*-
"""망고뷰 정보, PC 진단, 이름 겹침, 번역 서버 주소, 캐시, 파일 연결, 대사 검색 창."""
from __future__ import annotations

import os
import sys
import threading
import webbrowser
from datetime import datetime

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import ImageTk

from . import assoc, config, translate
from .config import (
    _cache_cfg, _same_path, APP_DIR, CACHE_SUB, dbg, DISK_CHOICES, MEM_CHOICES, save_cache_cfg)
from .diag import diag_text, diagnose, llm_online
from .fileops import same_content
from .formats import is_video
from .ime import ime_text
from .speech import ram_mb, SPEECH, SPEECH_LIGHT, SPEECH_MODEL
from .store import _rmtree, cache_usage, DISK
from .subjobs import dialog_lines, find_lines
from .tinyasr import TINY
from .theme import ACC, ACC_DARK, ACC_HOVER, DANGER_L, L_BG, L_BORDER, L_CARD, L_DIM, L_FG, L_HOVER
from .translate import addr_text, LLM_DEFAULT, parse_addr, save_llm_addr
from .tune import ModelTask, Tuner
from .util import fmt_bytes, fmt_dur, nat_key
from .widgets import _font, dp, dpx, fit_text, FlatButton, FlatCheck, place_win
from .window import mango_icon


class AboutWindow:
    """망고뷰 정보 창: 버전, 저작권, 라이선스, 소스 주소."""

    def __init__(self, app):
        self.app = app
        win = self.win = tk.Toplevel(app.root)
        win.title("망고뷰 정보")
        win.configure(bg=L_BG)
        win.transient(app.root)
        win.resizable(False, False)
        self.icon = ImageTk.PhotoImage(mango_icon(72), master=win)
        tk.Label(win, image=self.icon, bg=L_BG).pack(pady=dp(24, 8))

        def line(text, size=9, fg=L_DIM, pady=0, weight="normal"):
            tk.Label(win, text=text, bg=L_BG, fg=fg, font=_font(size, weight)).pack(
                padx=dp(36), pady=pady)

        line("망고뷰", 16, L_FG, weight="bold")
        line("버전 " + config.VERSION, 10, L_FG, (2, 12))
        line("큰 zip과 폴더의 사진과 동영상을 풀지 않고 바로 보는 뷰어", fg=L_FG, pady=(0, 12))
        line(config.COPYRIGHT)
        line("GPL-3.0 라이선스 · 어떤 보증도 없습니다")
        src = tk.Label(win, text=config.SOURCE_URL.split("//")[1], bg=L_BG, fg=ACC_DARK,
                       font=_font(9), cursor="hand2")
        src.pack(pady=dp(2, 16))
        src.bind("<Button-1>", lambda e: webbrowser.open(config.SOURCE_URL))
        FlatButton(win, "닫기", self.close, bg=L_CARD, fg=L_FG, hover=L_HOVER, border=L_BORDER,
                   padx=18, pady=5).pack(pady=dp(0, 20))
        for k in ("<Escape>", "<Return>"):
            win.bind(k, lambda e: self.close())
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.update_idletasks()
        r = app.root
        win.geometry("+%d+%d" % (
            max(0, r.winfo_rootx() + (r.winfo_width() - win.winfo_reqwidth()) // 2),
            max(0, r.winfo_rooty() + (r.winfo_height() - win.winfo_reqheight()) // 3)))
        win.focus_set()

    def close(self):
        self.app._about = None
        self.win.destroy()


class DoctorWindow:
    """PC 진단 창. 검사와 받기는 뒤에서 하고 여기서는 상태만 읽어 그린다."""
    MARK = {"ok": ("✔", "#3d8b54"), "warn": ("!", DANGER_L), "info": ("·", L_DIM)}
    ACTS = {"cublas": "받기", "model": "받기", "tune": "최적 설정 찾기",
            "light": "가벼운 모델로", "full": "정확한 모델로", "tiny": "TinyASR로", "server": "서버 주소…",
            "cache": "위치 바꾸기…"}

    def __init__(self, app):
        self.app = app
        self.rows = []
        self.task = None           # Tuner 또는 ModelTask
        self.msg = ""
        self._found = None         # 검사 스레드가 남긴 결과
        self._auto = True          # 열었을 때 한 번은 알아서 잰다
        win = self.win = tk.Toplevel(app.root)
        win.title("PC 진단")
        win.configure(bg=L_BG)
        win.transient(app.root)
        head = tk.Frame(win, bg=L_BG)
        head.pack(fill="x", padx=dp(22), pady=dp(18, 8))
        tk.Label(head, text="PC 진단 · 최적 설정", bg=L_BG, fg=L_FG, font=_font(14, "bold"),
                 anchor="w").pack(side="left")
        about = tk.Frame(head, bg=L_BG)
        about.pack(side="right")
        tk.Label(about, text="망고뷰 %s · %s" % (config.VERSION, config.COPYRIGHT), bg=L_BG,
                 fg=L_DIM, font=_font(9)).pack(anchor="e")
        src = tk.Label(about, text="GPL-3.0 · 보증 없음 · 소스 보기", bg=L_BG, fg=ACC_DARK,
                       font=_font(9), cursor="hand2")
        src.pack(anchor="e")
        src.bind("<Button-1>", lambda e: webbrowser.open(config.SOURCE_URL))
        bar = tk.Frame(win, bg=L_BG)
        bar.pack(fill="x", side="bottom", padx=dp(22), pady=dp(10, 16))
        self.box = tk.Frame(win, bg=L_CARD, highlightthickness=1,
                            highlightbackground=L_BORDER)
        self.box.pack(fill="both", expand=True, padx=dp(22))
        self.box.columnconfigure(2, weight=1)
        btn = dict(bg=L_CARD, fg=L_FG, hover=L_HOVER, border=L_BORDER, padx=14, pady=5)
        FlatButton(bar, "닫기", self.close, **btn).pack(side="right")
        FlatButton(bar, "결과 복사", self.copy, **btn).pack(side="right", padx=dp(8))
        FlatButton(bar, "다시 검사", self.check, **btn).pack(side="right")
        self.stop_btn = FlatButton(bar, "취소", self.cancel, **btn)
        self.note = tk.Label(bar, text="", bg=L_BG, fg=ACC_DARK, font=_font(9), anchor="w")
        self.note.pack(side="left", fill="x", expand=True)
        win.bind("<Escape>", lambda e: self.close())
        win.protocol("WM_DELETE_WINDOW", self.close)
        place_win(win, app.root, 800, 600, 3)
        win.minsize(dpx(win, 640), dpx(win, 480))
        win.focus_set()
        self.check()
        self._tick()

    def check(self):
        mb = self.app.mem_mb
        self._found, self.checking = None, True

        def run():
            try:
                self._found = diagnose(mb)
            except Exception as exc:
                dbg("doctor FAIL %r" % exc)
                self._found = [("warn", "진단", "검사하지 못했습니다: %s" % exc, "")]

        threading.Thread(target=run, daemon=True).start()

    def _draw(self):
        for w in self.box.winfo_children():
            w.destroy()
        o = dict(bg=L_CARD, anchor="nw", justify="left")
        for i, (st, name, text, act) in enumerate(self.rows):
            mark, col = self.MARK[st]
            tk.Label(self.box, text=mark, fg=col, font=_font(11, "bold"), width=2, **o).grid(
                row=i, column=0, sticky="nw", padx=dp(10, 0), pady=dp(5))
            tk.Label(self.box, text=name, fg=L_FG, font=_font(9, "bold"), **o).grid(
                row=i, column=1, sticky="nw", padx=dp(2, 14), pady=dp(7))
            tk.Label(self.box, text=text, fg=col if st != "ok" else L_FG, font=_font(9),
                     wraplength=dpx(self.win, 460), **o).grid(row=i, column=2, sticky="nw", pady=dp(7))
            if not act:
                continue
            f = tk.Frame(self.box, bg=L_CARD)      # 할 일이 여럿이면 세로로 놓는다
            f.grid(row=i, column=3, sticky="ne", padx=dp(12), pady=dp(5))
            for j, a in enumerate(act.split()):   # "!"로 시작하면 권하는 일
                hot, a = a.startswith("!"), a.lstrip("!")
                again = a == "tune" and st != "info"
                main = hot or (j == 0 and st != "ok" and not again
                               and a not in ("server", "cache"))
                FlatButton(f, "다시 재기" if again else self.ACTS[a],
                           lambda a=a: self.act(a),
                           bg=ACC if main else L_CARD, fg="#ffffff" if main else L_FG,
                           hover=ACC_HOVER if main else L_HOVER, border=L_BORDER,
                           padx=12, pady=3).pack(fill="x", pady=(0 if j == 0 else 4, 0))

    def act(self, a):
        if a == "server":
            self.app.ask_llm_addr(self.win, self.check)
        elif a == "cache":
            self.app.show_cache()
        elif self.task or self.app._cublas or self.app._sp_task:
            self.app.root.bell()   # 하던 일이 먼저 (진행 상황은 아래에 나온다)
        elif a == "cublas":
            self.msg = ""
            self.app.get_cublas()
        elif SPEECH.busy():
            self.msg = "동영상의 음성 인식을 끈 뒤에 다시 눌러 주세요"
        elif a == "tune":
            self._start(Tuner())
        else:
            self._start(ModelTask(
                {"light": SPEECH_LIGHT, "full": SPEECH_MODEL, "tiny": TINY}.get(a)))

    def _start(self, task):
        self.msg, self.task = "", task
        task.start()

    def cancel(self):
        for t in (self.task, self.app._cublas):
            if t and t.stop:
                t.stop.set()

    def fetched(self, f):
        """cuBLAS 받기가 끝났다."""
        self.msg = "cuBLAS를 받았습니다" if f.ok else f.error
        self._auto = f.ok          # GPU를 쓸 수 있게 되었으니 새로 잰다
        self.check()

    def _tick(self):
        if self._found is not None:
            self.rows, self._found, self.checking = self._found, None, False
            self._draw()
            if self._auto and not self.task and not self.app._cublas and not self.app._sp_task:
                self._auto = False
                if not SPEECH.busy() and any(
                        r[3] == "tune" and r[0] == "info" for r in self.rows):
                    self._start(Tuner())
        t = self.task
        if t is not None and not t.is_alive():
            self.task = None
            self.msg = t.error or ("이 PC에 맞는 설정을 저장했습니다"
                                   if isinstance(t, Tuner) else "")
            self._auto = t.ok and isinstance(t, ModelTask)    # 새 모델로 다시 잰다
            self.check()
        t = self.task or self.app._cublas
        text = (("cuBLAS " if t is self.app._cublas else "") + t.note if t
                else "검사하는 중…" if self.checking else self.msg)
        if self.note.cget("text") != text:
            self.note.configure(text=text)
        can = bool(t and t.stop)
        if can != bool(self.stop_btn.winfo_manager()):
            if can:
                self.stop_btn.pack(side="right", padx=dp(0, 8))
            else:
                self.stop_btn.pack_forget()
        self._after = self.win.after(150, self._tick)

    def copy(self):
        if self.rows:
            self.win.clipboard_clear()
            self.win.clipboard_append(diag_text(self.rows))
            self.msg = "결과를 복사했습니다"

    def close(self):
        """재던 것은 그만둔다. cuBLAS와 모델 받기는 뒤에서 계속된다."""
        if isinstance(self.task, Tuner):
            self.task.stop.set()
            self.task.join(2)      # 재던 프로세스를 끝낼 시간
        self.win.after_cancel(self._after)
        self.app._doctor = None
        self.win.destroy()


class ClashDialog:
    """끌어 놓은 폴더에 같은 이름이 있을 때 어떻게 할지 묻는 창. 같은 파일인지도 비교해 보여 준다."""

    def __init__(self, app, paths, dest, copy, clash, note=None):
        self.app, self.args, self.clash = app, (paths, dest, copy, clash), clash
        self.note = note           # App.place에 그대로 넘긴다
        self.known = {}            # 원본 -> 내용이 같은지 (읽지 못하면 "?")
        self.stop = threading.Event()
        self.job, self.shown = None, -1
        root = app.root
        win = self.win = tk.Toplevel(root)
        win.title("같은 이름의 파일")
        win.configure(bg=L_BG)
        win.transient(root)
        win.resizable(False, False)
        what = "복사" if copy else "이동"
        tk.Label(win, text="같은 이름의 파일이 %d개 있습니다" % len(clash), bg=L_BG, fg=L_FG,
                 font=_font(14, "bold"), anchor="w").pack(fill="x", padx=dp(22), pady=dp(18, 4))
        tk.Label(win, text="%d개를 %s할 폴더: %s" % (len(paths), what, dest), bg=L_BG, fg=L_DIM,
                 font=_font(9), justify="left", anchor="w", wraplength=dpx(win, 560)
                 ).pack(fill="x", padx=dp(22))
        box = tk.Frame(win, bg=L_CARD, highlightthickness=1, highlightbackground=L_BORDER)
        box.pack(fill="x", padx=dp(22), pady=dp(10, 6))
        self.text = tk.Text(box, bg=L_CARD, fg=L_FG, font=_font(9), relief="flat", bd=0,
                            width=80, height=min(12, 2 * len(clash) + 1), padx=10, pady=8,
                            wrap="none", cursor="arrow", takefocus=0)
        bar = ttk.Scrollbar(box, orient="vertical", style="Thin.Vertical.TScrollbar",
                            command=self.text.yview)
        self.text.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self.text.tag_configure("name", font=_font(9, "bold"))
        self.text.tag_configure("same", foreground=ACC_DARK)
        self.text.tag_configure("dim", foreground=L_DIM)
        self.skip_same = tk.BooleanVar(win, True)
        FlatCheck(win, "내용까지 같은 파일은 건너뛰기 (원본은 그대로 둡니다)", self.skip_same,
                  anchor="w").pack(fill="x", padx=dp(18))
        if any(os.path.isdir(p) for p in clash):
            tk.Label(win, text="폴더는 '덮어쓰기'를 골라도 합치지 않고 다른 이름으로 저장합니다",
                     bg=L_BG, fg=L_DIM, font=_font(9), anchor="w").pack(fill="x", padx=dp(22))
        row = tk.Frame(win, bg=L_BG)
        row.pack(fill="x", padx=dp(22), pady=dp(10, 16))
        btn = dict(bg=L_CARD, fg=L_FG, hover=L_HOVER, border=L_BORDER, padx=14, pady=5)
        FlatButton(row, "다른 이름으로 저장", lambda: self.go("rename"), bg=ACC, fg="#ffffff",
                   hover=ACC_HOVER, border=L_BORDER, padx=14, pady=5).pack(side="left")
        FlatButton(row, "덮어쓰기", lambda: self.go("over"), **btn).pack(side="left", padx=dp(8))
        FlatButton(row, "겹치는 것은 건너뛰기", lambda: self.go("skip"), **btn).pack(side="left")
        FlatButton(row, "취소", self.close, **btn).pack(side="right")
        win.bind("<Return>", lambda e: self.go("rename"))
        win.bind("<Escape>", lambda e: self.close())
        win.protocol("WM_DELETE_WINDOW", self.close)
        self._info = {p: (self._about(p), self._about(old)) for p, old in clash.items()}
        self._tick()
        win.update_idletasks()
        win.geometry("+%d+%d" % (
            max(0, root.winfo_rootx() + (root.winfo_width() - win.winfo_reqwidth()) // 2),
            max(0, root.winfo_rooty() + (root.winfo_height() - win.winfo_reqheight()) // 3)))
        win.grab_set()
        win.lift()
        win.focus_force()              # 방금까지 탐색기 위에 있었다
        threading.Thread(target=self._compare, daemon=True).start()

    @staticmethod
    def _about(p):
        try:
            st = os.stat(p)
            return "%s, %s" % ("폴더" if os.path.isdir(p) else fmt_bytes(st.st_size), datetime.fromtimestamp(
                st.st_mtime).strftime("%Y-%m-%d %H:%M"))
        except (OSError, ValueError, OverflowError):
            return "?"

    def _compare(self):
        for p, old in self.clash.items():
            try:
                self.known[p] = same_content(p, old, self.stop.is_set)
            except InterruptedError:
                return
            except OSError:
                self.known[p] = "?"

    def _tick(self):
        if len(self.known) != self.shown:
            self.shown = len(self.known)
            t, top = self.text, self.text.yview()[0]
            t.configure(state="normal")
            t.delete("1.0", "end")
            for p, old in self.clash.items():
                ok = self.known.get(p)
                word = {None: "비교하는 중…", True: "같은 파일 (내용까지 같음)",
                        False: "이름만 같은 다른 파일"}.get(ok, "비교하지 못함")
                t.insert("end", fit_text(_font(9, "bold"), os.path.basename(p), 360), "name")
                t.insert("end", "   " + word + "\n", "same" if ok is True else "")
                here = os.path.dirname(old) == self.args[1]
                t.insert("end", "    끌어온 것 %s   ·   %s %s\n" % (
                    self._info[p][0], "있던 것" if here else "함께 끈 것",
                    self._info[p][1]), "dim")
            t.configure(state="disabled")
            t.yview_moveto(top)
        self.job = None if self.shown == len(self.clash) else self.win.after(150, self._tick)

    def go(self, mode):
        known = {p: v is True for p, v in list(self.known.items())}
        skip = self.skip_same.get()
        self.close(say=False)
        self.app.place(*self.args, mode, known if skip else None, self.note)

    def close(self, say=True):
        self.stop.set()
        if self.job:
            self.win.after_cancel(self.job)
        self.win.grab_release()
        self.win.destroy()
        if say:
            self.app.status("끌어 놓기를 취소했습니다")


class LlmAddrDialog:
    """번역 서버(amperite) 주소를 바꾸는 작은 창."""

    def __init__(self, parent, done):
        self.done = done
        self._found = None         # 연결 확인 스레드가 남긴 (주소, 결과)
        win = self.win = tk.Toplevel(parent)
        win.title("번역 서버 주소")
        win.configure(bg=L_BG)
        win.transient(parent)
        win.resizable(False, False)
        tk.Label(win, text="번역 서버 주소", bg=L_BG, fg=L_FG, font=_font(14, "bold"),
                 anchor="w").pack(fill="x", padx=dp(22), pady=dp(18, 4))
        tk.Label(win, text="amperite가 켜진 PC의 주소와 포트입니다. 다른 PC의 서버를 쓰려면 "
                 "192.168.0.10:8080처럼 적습니다.\n비우거나 '기본값'을 누르면 이 PC(%s)입니다."
                 % addr_text(LLM_DEFAULT), bg=L_BG, fg=L_DIM, font=_font(9),
                 justify="left", anchor="w", wraplength=dpx(win, 440)).pack(fill="x", padx=dp(22))
        self.var = tk.StringVar(win, addr_text(translate.LLM_ADDR))
        self.ent = tk.Entry(win, textvariable=self.var, bg=L_CARD, fg=L_FG, relief="flat",
                            insertbackground=L_FG, highlightthickness=1, font=_font(11),
                            highlightbackground=L_BORDER, highlightcolor=ACC, width=36)
        self.ent.pack(fill="x", padx=dp(22), pady=dp(10, 4), ipady=dp(5))
        self.note = tk.Label(win, text="", bg=L_BG, fg=ACC_DARK, font=_font(9), anchor="w",
                             justify="left", wraplength=dpx(win, 440))
        self.note.pack(fill="x", padx=dp(22))
        bar = tk.Frame(win, bg=L_BG)
        bar.pack(fill="x", padx=dp(22), pady=dp(10, 16))
        btn = dict(bg=L_CARD, fg=L_FG, hover=L_HOVER, border=L_BORDER, padx=14, pady=5)
        FlatButton(bar, "연결 확인", self.test, **btn).pack(side="left")
        FlatButton(bar, "기본값", lambda: self.var.set(addr_text(LLM_DEFAULT)),
                   **btn).pack(side="left", padx=dp(8))
        FlatButton(bar, "취소", self.close, **btn).pack(side="right")
        FlatButton(bar, "저장", self.save, bg=ACC, fg="#ffffff", hover=ACC_HOVER,
                   border=L_BORDER, padx=14, pady=5).pack(side="right", padx=dp(8))
        win.bind("<Return>", lambda e: self.save())
        win.bind("<Escape>", lambda e: self.close())
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.update_idletasks()
        win.geometry("+%d+%d" % (
            max(0, parent.winfo_rootx() + (parent.winfo_width() - win.winfo_reqwidth()) // 2),
            max(0, parent.winfo_rooty() + (parent.winfo_height() - win.winfo_reqheight()) // 3)))
        win.grab_set()
        self.ent.focus_set()
        self.ent.select_range(0, "end")
        self._after = None

    def say(self, text, bad=False):
        self.note.configure(text=text, fg=DANGER_L if bad else ACC_DARK)

    def _addr(self):
        try:
            return parse_addr(self.var.get())
        except ValueError as exc:
            self.say(str(exc), True)
            return None

    def test(self):
        a = self._addr()
        if a is None or self._after:
            return
        self.say("%s에 연결하는 중…" % addr_text(a))

        def run():
            self._found = (a, llm_online(a))

        threading.Thread(target=run, daemon=True).start()
        self._poll()

    def _poll(self):
        if self._found is None:
            self._after = self.win.after(100, self._poll)
            return
        self._after = None
        (a, ok), self._found = self._found, None
        self.say("%s: amperite 연결됨" % addr_text(a) if ok else
                 "%s: 연결하지 못했습니다 (꺼져 있거나 모델을 불러오는 중). 저장은 할 수 있습니다"
                 % addr_text(a), not ok)

    def save(self):
        a = self._addr()
        if a is None:
            return
        try:
            if a != translate.LLM_ADDR:
                save_llm_addr(a)
        except OSError as exc:
            self.say(str(exc), True)
            return
        self.close()
        self.done()

    def close(self):
        if self._after:
            self.win.after_cancel(self._after)
        self.win.grab_release()
        self.win.destroy()


class CacheWindow:
    """캐시 설정 창: 한도, 위치, 지금 쓰는 양."""
    ROWS = (("cache", "썸네일 · 파일 정보"), ("text", "음성 인식 · 번역 결과"),
            ("tmp", "재생용 임시 파일"), ("model", "음성 모델"),
            ("extract", "디스크에 푼 파일"))

    def __init__(self, app):
        self.app = app
        self._found = None         # 재는 스레드가 남긴 결과
        self._reading = False
        self.use = None
        self._n = 0
        win = self.win = tk.Toplevel(app.root)
        win.title("캐시 설정")
        win.configure(bg=L_BG)
        win.transient(app.root)
        win.resizable(False, False)
        tk.Label(win, text="캐시 설정", bg=L_BG, fg=L_FG, font=_font(14, "bold"),
                 anchor="w").pack(fill="x", padx=dp(22), pady=dp(18, 8))
        bar = tk.Frame(win, bg=L_BG)
        bar.pack(fill="x", side="bottom", padx=dp(22), pady=dp(10, 16))
        box = tk.Frame(win, bg=L_CARD, highlightthickness=1, highlightbackground=L_BORDER)
        box.pack(fill="both", expand=True, padx=dp(22))
        box.columnconfigure(1, weight=1, minsize=dpx(win, 480))
        btn = dict(bg=L_CARD, fg=L_FG, hover=L_HOVER, border=L_BORDER, padx=12, pady=4)
        head = dict(bg=L_CARD, fg=L_FG, font=_font(9, "bold"), anchor="nw")
        dim = dict(bg=L_CARD, fg=L_DIM, font=_font(9), anchor="nw", justify="left",
                   wraplength=dpx(win, 460))

        def combo(row, name, vals, cur, cmd):
            tk.Label(box, text=name, **head).grid(row=row, column=0, sticky="nw",
                                                  padx=dp(16, 14), pady=dp(14, 0))
            cb = ttk.Combobox(box, values=[t for t, _v in vals], state="readonly",
                              width=22, font=_font(9))
            cb.grid(row=row, column=1, sticky="w", pady=dp(12, 0))
            cb.current([v for _t, v in vals].index(cur))
            cb.bind("<<ComboboxSelected>>", lambda e: cmd(vals[cb.current()][1]))
            lb = tk.Label(box, text="", **dim)
            lb.grid(row=row + 1, column=1, sticky="w", pady=dp(3, 0), padx=dp(0, 16))
            return cb, lb

        def label(mb):
            return "%g GB" % (mb / 1024) if mb >= 1024 else "%d MB" % mb

        mem, ram = _cache_cfg()[1], ram_mb()[0]
        disks = sorted(set(DISK_CHOICES) | {DISK.mb})
        mems = sorted({m for m in MEM_CHOICES if not ram or m <= ram // 2}
                      | ({mem} if mem else set()))
        self.disk_cb, self.disk_lb = combo(
            0, "디스크 한도", [(label(m), m) for m in disks], DISK.mb, self.set_disk)
        self.mem_cb, self.mem_lb = combo(
            2, "메모리 한도", [("자동 (최대 1 GB)", 0)] + [(label(m), m) for m in mems],
            mem, self.set_mem)
        tk.Label(box, text="위치", **head).grid(row=4, column=0, sticky="nw",
                                              padx=dp(16, 14), pady=dp(16, 0))
        self.dir_lb = tk.Label(box, **dict(dim, fg=L_FG))
        self.dir_lb.grid(row=4, column=1, sticky="w", pady=dp(16, 0), padx=dp(0, 16))
        f = tk.Frame(box, bg=L_CARD)
        f.grid(row=5, column=1, sticky="w", pady=dp(6, 0))
        FlatButton(f, "바꾸기…", self.pick, **btn).pack(side="left")
        FlatButton(f, "기본 위치로", lambda: self.move(APP_DIR), **btn).pack(
            side="left", padx=dp(8))
        FlatButton(f, "폴더 열기", self.reveal, **btn).pack(side="left")
        tk.Label(box, text="지금 쓰는 양", **head).grid(row=6, column=0, sticky="nw",
                                                  padx=dp(16, 14), pady=dp(16, 14))
        g = tk.Frame(box, bg=L_CARD)
        g.grid(row=6, column=1, sticky="w", pady=dp(16, 14))
        self.size_lb = {}
        for i, (k, name) in enumerate(self.ROWS):
            note = "" if k in ("cache", "text") else "  (한도와 별개)"
            tk.Label(g, text=name + note, bg=L_CARD, fg=L_FG, font=_font(9),
                     anchor="w").grid(row=i, column=0, sticky="w", pady=dp(2))
            lb = self.size_lb[k] = tk.Label(g, text="…", bg=L_CARD, fg=L_FG,
                                            font=_font(9), anchor="e", width=12)
            lb.grid(row=i, column=1, sticky="e", padx=dp(16, 10))
        self.ex_btn = FlatButton(g, "지우기", self.drop_extract, **dict(btn, pady=1))
        FlatButton(bar, "닫기", self.close, **btn).pack(side="right")
        FlatButton(bar, "캐시 비우기", self.clear, **btn).pack(side="right", padx=dp(8))
        self.stop_btn = FlatButton(bar, "취소", self.cancel, **btn)
        self.note = tk.Label(bar, text="", bg=L_BG, fg=ACC_DARK, font=_font(9), anchor="w",
                             justify="left", wraplength=dpx(win, 360))
        self.note.pack(side="left", fill="x", expand=True)
        win.bind("<Escape>", lambda e: self.close())
        win.protocol("WM_DELETE_WINDOW", self.close)
        self._show()
        win.update_idletasks()
        r = app.root
        win.geometry("+%d+%d" % (
            max(0, r.winfo_rootx() + (r.winfo_width() - win.winfo_reqwidth()) // 2),
            max(0, r.winfo_rooty() + (r.winfo_height() - win.winfo_reqheight()) // 3)))
        win.focus_set()
        self._tick()

    def read(self):
        if self._reading or self.app._moving:
            return
        self._reading = True

        def run():
            try:
                self._found = cache_usage()
            except Exception as exc:
                dbg("cache_usage FAIL %r" % exc)
            self._reading = False

        threading.Thread(target=run, daemon=True).start()

    def say(self, text, bad=False):
        self.note.configure(text=text, fg=DANGER_L if bad else ACC_DARK)

    def _show(self):
        u, app = self.use, self.app
        if u:
            for k, lb in self.size_lb.items():
                lb.configure(text=fmt_bytes(u[k]))
            if u["extract"] and not app._extracting:
                self.ex_btn.grid(row=len(self.ROWS) - 1, column=2)
            else:
                self.ex_btn.grid_remove()
        self.disk_lb.configure(text="%s 사용 중 · 넘으면 오래 안 본 것부터 지웁니다"
                               % (fmt_bytes(u["cache"] + u["text"]) if u else "…"))
        self.mem_lb.configure(text="%s / %s 사용 중 · 크게 보기 원본과 화면의 썸네일"
                              % (fmt_bytes(app.mem_used()), fmt_bytes(app.mem_mb << 20)))
        self.dir_lb.configure(
            text=config.CACHE_ROOT + ("\n정해 둔 위치(%s)를 쓸 수 없어 기본 위치를 쓰고 있습니다"
                               % config.CACHE_MISSING if config.CACHE_MISSING else ""),
            fg=DANGER_L if config.CACHE_MISSING else L_FG)

    def _tick(self):
        if self._found is not None:
            self.use, self._found = self._found, None
        mv = self.app._moving
        if mv:
            self.say("캐시를 옮기는 중… %d%%" % (mv["frac"] * 100))
        else:
            if self._n % 10 == 0:      # 3초마다 다시 잰다
                self.read()
            self._show()
        self._n += 1
        self._after = self.win.after(300, self._tick)

    def _save(self, **kw):
        try:
            save_cache_cfg(**kw)
        except OSError as exc:
            self.say(str(exc), True)
            return False
        self.say("저장했습니다")
        return True

    def set_disk(self, mb):
        if self._save(disk_mb=mb):
            DISK.mb = mb
            DISK.clean()           # 줄였으면 바로 맞춘다

    def set_mem(self, mb):
        if self._save(mem_mb=mb):
            self.app._mem_apply()

    def clear(self):
        if not self.app._moving:
            self.app.clear_cache(self.win)

    def pick(self):
        if self.app._moving:
            return
        d = filedialog.askdirectory(parent=self.win, title="캐시를 둘 폴더",
                                    initialdir=config.CACHE_ROOT, mustexist=True)
        if d:
            d = os.path.abspath(d)
            if os.path.basename(d).lower() != CACHE_SUB.lower():
                d = os.path.join(d, CACHE_SUB)
            self.move(d)

    def move(self, new):
        why = self.app.cache_busy()
        inside = os.path.normcase(os.path.abspath(new)) + os.sep
        if _same_path(new, config.CACHE_ROOT):
            if config.CACHE_MISSING and not why:      # 빠진 위치를 잊고 기본 위치를 계속 쓴다
                self._forget_missing()
                return
            why = why or "지금 쓰는 위치입니다"
        elif any(inside.startswith(os.path.normcase(os.path.abspath(p)) + os.sep)
                 and not _same_path(new, p) for p in (APP_DIR, config.CACHE_ROOT)):
            why = "지금 캐시 폴더의 안쪽으로는 옮길 수 없습니다"
        if why:
            self.say(why, True)
            return
        if not messagebox.askyesno(
                "캐시 위치 바꾸기", "캐시와 음성 모델, 디스크에 푼 파일을 모두 옮깁니다.\n"
                "옮기는 동안은 망고뷰를 쓸 수 없습니다.\n\n새 위치: %s" % new,
                parent=self.win):
            return
        why = self.app.cache_busy()    # 묻는 동안 시작된 작업이 있을 수 있다
        if why:
            self.say(why, True)
            return
        self.stop_btn.pack(side="right", padx=dp(0, 8))
        self.win.grab_set()
        self.app.cache_relocate(new)

    def _forget_missing(self):
        if self._save(dir=""):
            config.CACHE_MISSING = ""

    def moved(self, msg, failed):
        self.win.grab_release()
        self.stop_btn.pack_forget()
        self.say(msg, failed)
        self._n = 0
        if self.app._doctor is not None:
            self.app._doctor.check()   # 진단 창의 '캐시 디스크' 줄도 새 위치로

    def cancel(self):
        if self.app._moving:
            self.app._moving["stop"].set()

    def reveal(self):
        try:
            os.startfile(config.CACHE_ROOT)
        except OSError as exc:
            self.say(str(exc), True)

    def drop_extract(self):
        app, d = self.app, os.path.join(config.CACHE_ROOT, "extract")
        if app._extracting or app._moving or not messagebox.askyesno(
                "디스크에 푼 파일", "'디스크에 풀기'로 푼 파일을 지웁니다.\n"
                "원본 zip은 그대로이고, 다시 zip에서 읽습니다.\n\n위치: %s" % d,
                parent=self.win):
            return
        app.extracted, app.extract_dir = False, None

        def run():
            _rmtree(d)
            self._found = cache_usage()

        threading.Thread(target=run, daemon=True).start()

    def close(self):
        if self.app._moving:
            self.win.bell()
            return
        self.win.after_cancel(self._after)
        self.app._cachewin = None
        self.win.destroy()


class AssocWindow:
    """파일 연결 창: 탐색기에서 망고뷰로 열 확장자를 고른다."""
    COLS = 7

    def __init__(self, app):
        self.app = app
        self._shown = None
        win = self.win = tk.Toplevel(app.root)
        win.title("파일 연결")
        win.configure(bg=L_BG)
        win.transient(app.root)
        win.resizable(False, False)
        tk.Label(win, text="파일 연결", bg=L_BG, fg=L_FG, font=_font(14, "bold"),
                 anchor="w").pack(fill="x", padx=dp(22), pady=dp(18, 4))
        text = dict(bg=L_BG, font=_font(9), anchor="w", justify="left", wraplength=dpx(win, 560))
        tk.Label(win, text="탐색기에서 더블클릭하면 망고뷰로 열 형식을 고르세요. 기본 앱은 Windows가 "
                 "직접 고르게 하므로, 등록한 뒤 열리는 Windows 설정에서 형식마다 망고뷰를 골라야 "
                 "끝납니다.", fg=L_DIM, **text).pack(fill="x", padx=dp(22), pady=dp(0, 10))
        bar = tk.Frame(win, bg=L_BG)
        bar.pack(fill="x", side="bottom", padx=dp(22), pady=dp(10, 16))
        self.note = tk.Label(win, text="", fg=ACC_DARK, **text)
        self.note.pack(fill="x", side="bottom", padx=dp(22))
        self.state = tk.Label(win, text="", fg=L_FG, **text)
        self.state.pack(fill="x", side="bottom", padx=dp(22), pady=dp(10, 4))
        box = tk.Frame(win, bg=L_CARD, highlightthickness=1, highlightbackground=L_BORDER)
        box.pack(fill="both", expand=True, padx=dp(22))
        have = assoc.registered()
        self.vars, self.heads, row = {}, [], 0
        for name, exts in assoc.GROUPS:
            head = tk.BooleanVar(win)
            self.heads.append((head, exts))
            FlatCheck(box, name, head, bg=L_CARD, font=_font(9, "bold"),
                      command=lambda h=head, x=exts: self._all(h, x)).grid(
                row=row, column=0, columnspan=self.COLS, sticky="w", padx=dp(14), pady=dp(10, 2))
            for i, ext in enumerate(exts):
                v = self.vars[ext] = tk.BooleanVar(
                    win, ext in have if have else ext not in assoc.OFF)
                FlatCheck(box, ext[1:].upper(), v, bg=L_CARD, command=self._heads).grid(
                    row=row + 1 + i // self.COLS, column=i % self.COLS, sticky="w",
                    padx=(dp(32 if i % self.COLS == 0 else 4), dp(8)), pady=dp(2))
            row += 2 + (len(exts) - 1) // self.COLS
        box.rowconfigure(row, minsize=dp(10))
        self._heads()
        btn = dict(bg=L_CARD, fg=L_FG, hover=L_HOVER, border=L_BORDER, padx=12, pady=4)
        FlatButton(bar, "닫기", self.close, **btn).pack(side="right")
        FlatButton(bar, "연결 해제", self.drop, **btn).pack(side="right", padx=dp(8))
        FlatButton(bar, "등록하고 Windows 설정 열기", self.apply,
                   **dict(btn, bg=ACC, fg="#ffffff", hover=ACC_HOVER)).pack(side="right")
        win.bind("<Escape>", lambda e: self.close())
        win.protocol("WM_DELETE_WINDOW", self.close)
        if not assoc.can_register():
            self.say("파일 연결은 MangoView.exe로 켰을 때만 할 수 있습니다", True)
        self._tick()
        win.update_idletasks()
        r = app.root
        win.geometry("+%d+%d" % (
            max(0, r.winfo_rootx() + (r.winfo_width() - win.winfo_reqwidth()) // 2),
            max(0, r.winfo_rooty() + (r.winfo_height() - win.winfo_reqheight()) // 3)))
        win.focus_set()

    def say(self, text, bad=False):
        self.note.configure(text=text, fg=DANGER_L if bad else ACC_DARK)

    def _all(self, head, exts):
        for x in exts:
            self.vars[x].set(head.get())

    def _heads(self):
        for head, exts in self.heads:
            head.set(all(self.vars[x].get() for x in exts))

    def _tick(self):
        """Windows 설정에서 고르고 돌아오면 바로 보이게 1.5초마다 다시 읽는다."""
        have, now, exe = assoc.registered(), assoc.defaults(), assoc.registered_exe()
        if (have, now, exe) != self._shown:
            self._shown = have, now, exe
            text = "아직 등록하지 않았습니다"
            if have:
                text = "등록한 형식 %d개 · 지금 망고뷰로 열리는 형식: %s" % (
                    len(have), ", ".join(x[1:].upper() for x in sorted(now)) or "없음")
                if not _same_path(exe, sys.executable):
                    text += "\n다른 위치의 망고뷰로 등록되어 있습니다: " + exe
            self.state.configure(text=text)
        self._after = self.win.after(1500, self._tick)

    def _refresh(self):
        self.win.after_cancel(self._after)
        self._tick()

    def apply(self):
        exts = [x for x, v in self.vars.items() if v.get()]
        if not assoc.can_register():
            self.win.bell()
            return
        if not exts:
            self.say("형식을 하나 이상 고르세요. 모두 빼려면 '연결 해제'를 누르세요", True)
            return
        try:
            assoc.register(exts)
        except OSError as exc:
            dbg("assoc FAIL %s" % exc)
            self.say("등록하지 못했습니다: %s" % exc, True)
            return
        self._refresh()
        try:
            os.startfile(assoc.SETTINGS)
            self.say("등록했습니다. 열린 Windows 설정에서 형식마다 망고뷰를 골라 주세요")
        except OSError:
            self.say("등록했습니다. Windows 설정 > 앱 > 기본 앱에서 망고뷰를 골라 주세요")

    def drop(self):
        if not assoc.can_register():
            self.win.bell()
            return
        if not assoc.registered():
            self.say("등록한 것이 없습니다")
            return
        try:
            assoc.unregister()
        except OSError as exc:
            dbg("assoc FAIL %s" % exc)
            self.say("해제하지 못했습니다: %s" % exc, True)
            return
        self._refresh()
        self.say("연결을 해제했습니다. 망고뷰로 열리던 형식은 다음에 열 때 Windows가 앱을 다시 묻습니다")

    def close(self):
        self.win.after_cancel(self._after)
        self.app._assocwin = None
        self.win.destroy()


class DialogWindow:
    """대사 검색 창. 지금 연 zip/폴더의 동영상에서 저장된 대사를 찾아 그 장면으로 간다."""

    def __init__(self, app):
        self.app = app
        self.index, self.hits = [], []
        self._deb = None
        self._new = None           # 읽는 스레드가 남긴 [(rec, 줄들)]
        self._stop = threading.Event()
        self.reading = False
        self._again = False        # 읽는 동안 대사가 더 생겼음
        self.n = (0, 0)
        win = self.win = tk.Toplevel(app.root)
        win.title("대사 검색")
        win.configure(bg=L_BG)
        win.transient(app.root)
        top = tk.Frame(win, bg=L_BG)
        top.pack(fill="x", padx=dp(18), pady=dp(16, 8))
        self.var = tk.StringVar()
        self.ent = tk.Entry(top, textvariable=self.var, bg=L_CARD, fg=L_FG, relief="flat",
                            insertbackground=L_FG, highlightthickness=1, font=_font(11),
                            highlightbackground=L_BORDER, highlightcolor=ACC)
        self.ent.pack(side="left", fill="x", expand=True, ipady=dp(6))
        FlatButton(top, "닫기", self.close, bg=L_CARD, fg=L_FG, hover=L_HOVER,
                   border=L_BORDER, padx=14, pady=5).pack(side="right", padx=dp(8, 0))
        self.note = tk.Label(win, text="", bg=L_BG, fg=L_DIM, font=_font(9), anchor="w",
                             justify="left")
        self.note.pack(fill="x", side="bottom", padx=dp(20), pady=dp(6, 12))
        box = tk.Frame(win, bg=L_CARD, highlightthickness=1, highlightbackground=L_BORDER)
        box.pack(fill="both", expand=True, padx=dp(18))
        from tkinter import font as tkfont
        st = ttk.Style(win)
        st.configure("Dialog.Treeview", font=_font(9), background=L_CARD, foreground=L_FG,
                     fieldbackground=L_CARD, borderwidth=0,
                     rowheight=tkfont.Font(font=_font(9)).metrics("linespace") + 10)
        st.configure("Dialog.Treeview.Heading", font=_font(9))
        st.map("Dialog.Treeview", background=[("selected", ACC)],
               foreground=[("selected", "#ffffff")])
        tv = self.tv = ttk.Treeview(box, columns=("t", "text", "file"), show="headings",
                                    style="Dialog.Treeview", selectmode="browse")
        for c, label, w, stretch in (("t", "시각", 70, False), ("text", "대사", 480, True),
                                     ("file", "동영상", 220, False)):
            tv.heading(c, text=label, anchor="w")
            tv.column(c, width=dpx(win, w), stretch=stretch, anchor="w")
        sb = ttk.Scrollbar(box, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        tv.pack(side="left", fill="both", expand=True)
        self.ent.bind("<KeyRelease>", self._typed)
        self.ent.bind("<<ImeChange>>", self._typed)
        self.ent.bind("<Return>", lambda e: (self.search(), self.go()))
        self.ent.bind("<Down>", lambda e: self._to_list())
        tv.bind("<Return>", lambda e: self.go())
        tv.bind("<Double-Button-1>", lambda e: tv.identify_row(e.y) and self.go())
        for seq, d, sec in (("<Left>", -1, 5), ("<Right>", 1, 5),
                            ("<Control-Left>", -1, 30), ("<Control-Right>", 1, 30)):
            tv.bind(seq, lambda e, d=d, sec=sec: self._skip(d * sec))
        win.bind("<Escape>", lambda e: self.close())
        win.protocol("WM_DELETE_WINDOW", self.close)
        r = app.root
        place_win(win, r, 840, 520)
        win.minsize(dpx(win, 520), dpx(win, 300))
        self.focus()
        self.read()
        self._tick()

    def focus(self):
        self.ent.focus_set()
        self.ent.select_range(0, "end")

    def read(self):
        """저장된 대사를 뒤에서 읽는다. 이미 읽는 중이면 끝난 뒤 한 번 더."""
        if self.reading:
            self._again = True
            return
        self.reading, self._again = True, False
        src, stop = self.app.zip_path, self._stop
        recs = sorted(filter(is_video, self.app.records),
                      key=lambda r: (nat_key(r.folder), nat_key(r.fname)))

        def run():
            out, dirs = [], {}
            for i, r in enumerate(recs):
                if stop.is_set():
                    return
                try:
                    lines = [(t, a, b, (a + "\n" + b).lower())
                             for t, a, b in dialog_lines(r, src, dirs)]
                except Exception as exc:
                    dbg("dialog FAIL %s: %r" % (r.name, exc))
                    lines = []
                if lines:
                    out.append((r, lines))
                self.n = (i + 1, len(recs))
            self._new = out

        self.n = (0, len(recs))
        threading.Thread(target=run, daemon=True).start()

    def _typed(self, e):
        if e.keysym in ("Return", "Escape", "Up", "Down", "Left", "Right"):
            return
        if self._deb:
            self.win.after_cancel(self._deb)
        self._deb = self.win.after(200, self.search)

    def search(self):
        if self._deb:
            self.win.after_cancel(self._deb)
            self._deb = None
        old = self.hits
        self.hits, more = find_lines(self.index, ime_text(self.ent))
        self.more = more
        if [(r.name, x) for r, x in old] != [(r.name, x) for r, x in self.hits]:
            tv = self.tv
            tv.delete(*tv.get_children())
            for i, (r, (t, a, b, _l)) in enumerate(self.hits):
                tx = " ".join((b + "   ·   " + a if b else a).split())
                tv.insert("", "end", iid=str(i), values=(fmt_dur(t), tx, r.fname))
            if self.hits:
                tv.selection_set("0")
                tv.focus("0")
        self._say()

    def _say(self):
        if self.reading and not self.index:
            tx = "대사를 읽는 중… %d/%d" % self.n
        elif not self.index:
            tx = ("아직 검색할 대사가 없습니다. 자막 파일이 옆에 있거나 음성 인식을 해 둔 동영상에서 "
                  "찾습니다.\n⋯ 메뉴의 '자막 한꺼번에 만들기'로 미리 만들어 둘 수 있습니다.")
        elif not ime_text(self.ent).strip():
            tx = "대사가 있는 동영상 %d개 · 대사 %s줄   (원문과 번역에서 찾습니다)" % (
                len(self.index), format(sum(len(x) for _r, x in self.index), ","))
        elif self.hits:
            tx = "%s줄 찾음%s   ·   Enter 또는 더블클릭: 그 장면으로" % (
                format(len(self.hits), ","), " (더 있습니다. 낱말을 더해 보세요)"
                if self.more else "")
        else:
            tx = "찾는 대사가 없습니다 (동영상 %d개 확인)" % len(self.index)
        if self.note.cget("text") != tx:
            self.note.configure(text=tx)

    def _skip(self, d):
        """결과 목록의 ←→: 크게 보기처럼 재생 중인 동영상을 옮긴다."""
        self.app._v_skip(d)
        return "break"             # 표가 옆으로 밀리지 않게

    def _to_list(self):
        if self.hits:
            self.tv.focus_set()

    def go(self):
        sel = self.tv.selection()
        if sel and int(sel[0]) < len(self.hits):
            r, ln = self.hits[int(sel[0])]
            self.app.jump_to(r.name, ln[0])

    def _tick(self):
        if self._new is not None:
            self.index, self._new, self.reading = self._new, None, False
            self.search()
            if self._again:
                self.read()
        elif self.reading:
            self._say()
        self._after = self.win.after(150, self._tick)

    def close(self):
        self._stop.set()
        self.win.after_cancel(self._after)
        if self._deb:
            self.win.after_cancel(self._deb)
        self.app._dialog = None
        self.win.destroy()
