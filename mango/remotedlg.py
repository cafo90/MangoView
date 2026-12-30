# -*- coding: utf-8 -*-
"""원격 연결 창."""
from __future__ import annotations

import os
import queue
import re
import threading

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import mvremote
from .config import dbg
from .formats import is_media
from .ime import ime_text
from .theme import ACC, ACC_DARK, ACC_HOVER, DANGER_L, L_BG, L_BORDER, L_CARD, L_DIM, L_FG, L_HOVER
from .util import nat_key, trunc
from .widgets import _font, FlatButton


class RemoteDialog:
    """원격 연결 창: 서버에 연결하고, 폴더를 골라 연다."""
    ENC = (("자동", None), ("UTF-8", "utf-8"), ("한국어 (CP949)", "cp949"),
           ("일본어 (Shift-JIS)", "cp932"), ("중국어 (GBK)", "gbk"))
    NEW = "새 연결"

    def __init__(self, app, addr=None, note=""):
        self.app, self.target = app, addr
        self.srv, self.path, self.items = None, "/", []
        self.tok = None            # 지금 뒤에서 하는 일
        self.pins = {}             # 이 창에서 믿기로 한 지문 (비밀번호가 틀려도 다시 묻지 않게)
        self.q: "queue.Queue" = queue.Queue()
        win = self.win = tk.Toplevel(app.root)
        win.title("원격 연결")
        win.configure(bg=L_BG)
        win.transient(app.root)
        win.resizable(False, False)
        tk.Label(win, text="원격 연결", bg=L_BG, fg=L_FG, font=_font(14, "bold"),
                 anchor="w").pack(fill="x", padx=22, pady=(18, 2))
        tk.Label(win, text="서버의 폴더와 zip을 받지 않고 바로 봅니다 (읽기 전용)", bg=L_BG,
                 fg=L_DIM, font=_font(9), anchor="w").pack(fill="x", padx=22, pady=(0, 8))
        box = tk.Frame(win, bg=L_CARD, highlightthickness=1, highlightbackground=L_BORDER)
        box.pack(fill="x", padx=22)
        box.columnconfigure(1, weight=1)
        self.box, self.rows = box, {}
        wrap = int(560 * win.winfo_fpixels("1i") / 96)
        btn = self.btn = dict(bg=L_CARD, fg=L_FG, hover=L_HOVER, border=L_BORDER,
                              padx=12, pady=4)

        def row(key, name):
            i = len(self.rows)
            lb = tk.Label(box, text=name, bg=L_CARD, fg=L_FG, font=_font(9, "bold"), anchor="w")
            lb.grid(row=i, column=0, sticky="w", padx=(16, 14), pady=4)
            f = tk.Frame(box, bg=L_CARD)
            f.grid(row=i, column=1, sticky="ew", padx=(0, 16), pady=4)
            self.rows[key] = (lb, f)
            return f

        def entry(f, width=40, **kw):
            e = tk.Entry(f, width=width, bg=L_CARD, fg=L_FG, relief="flat",
                         insertbackground=L_FG, highlightthickness=1, font=_font(10),
                         highlightbackground=L_BORDER, highlightcolor=ACC, **kw)
            e.pack(side="left", ipady=4)
            e.bind("<Return>", lambda _e: self.connect())
            return e

        def combo(f, vals, width):
            cb = ttk.Combobox(f, values=vals, state="readonly", width=width, font=_font(9))
            cb.pack(side="left")
            cb.current(0)
            return cb

        f = row("saved", "저장된 연결")
        self.saved_cb = combo(f, [self.NEW], 46)
        self.saved_cb.bind("<<ComboboxSelected>>", lambda e: self.pick_saved())
        self.del_btn = FlatButton(f, "지우기", self.forget, **dict(btn, pady=2))
        self.del_btn.pack(side="left", padx=(8, 0))
        self.kind = combo(row("kind", "방식"), [t for _k, t in mvremote.LABELS], 26)
        self.kind.bind("<<ComboboxSelected>>", lambda e: self._kind_changed())
        f = row("host", "서버")
        self.host = entry(f, 36)
        tk.Label(f, text="포트", bg=L_CARD, fg=L_DIM, font=_font(9)).pack(
            side="left", padx=(12, 6))
        self.port = entry(f, 7)
        self.user = entry(row("user", "사용자"), 36)
        f = row("pw", "비밀번호")
        self.pw = entry(f, 24, show="•")
        self.keep = tk.BooleanVar(win, True)
        tk.Checkbutton(f, text="저장 (Windows로 암호화)", variable=self.keep, bg=L_CARD, fg=L_FG,
                       activebackground=L_CARD, selectcolor=L_CARD, font=_font(9)
                       ).pack(side="left", padx=(10, 0))
        f = row("key", "키 파일")
        self.keyf = entry(f, 36)
        FlatButton(f, "찾기…", self.pick_key, **dict(btn, pady=2)).pack(side="left", padx=(8, 0))
        self.dir = entry(row("dir", "폴더"), 50)
        f = row("opt", "동시 연결")
        self.conns = combo(f, [str(n) for n in (1, 2, 3, 4, 6, 8)], 4)
        self.conns.set(str(mvremote.CONNS))
        self.enc_lb = tk.Label(f, text="파일 이름 글자", bg=L_CARD, fg=L_DIM, font=_font(9))
        self.enc_lb.pack(side="left", padx=(18, 6))
        self.enc = combo(f, [t for t, _v in self.ENC], 18)
        self.warn = tk.Label(win, text="", bg=L_BG, fg=L_DIM, font=_font(9), anchor="w",
                             justify="left", wraplength=wrap)
        self.warn.pack(fill="x", padx=22, pady=(6, 0))
        self.note = tk.Label(win, text=note, bg=L_BG, fg=DANGER_L, font=_font(9), anchor="w",
                             justify="left", wraplength=wrap)
        self.note.pack(fill="x", padx=22, pady=(2, 4))
        # ---- 연결된 뒤: 폴더 고르기
        self.where = tk.Label(win, text="연결하면 여기에 폴더가 나옵니다", bg=L_BG, fg=L_FG,
                              font=_font(9, "bold"), anchor="w")
        self.where.pack(fill="x", padx=22)
        f = tk.Frame(win, bg=L_CARD, highlightthickness=1, highlightbackground=L_BORDER)
        f.pack(fill="both", padx=22, pady=(4, 0))
        self.lb = tk.Listbox(f, bg=L_CARD, fg=L_FG, font=_font(10), height=8, relief="flat",
                             bd=0, selectbackground=ACC, selectforeground="#ffffff",
                             activestyle="none", highlightthickness=0)
        sb = ttk.Scrollbar(f, orient="vertical", command=self.lb.yview,
                           style="ThinCard.Vertical.TScrollbar")
        self.lb.configure(yscrollcommand=sb.set)
        self.lb.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=6)
        sb.pack(side="right", fill="y", padx=3, pady=6)
        self.lb.bind("<Double-Button-1>", lambda e: self.enter())
        self.lb.bind("<Return>", lambda e: self.enter())
        tk.Checkbutton(win, text="하위 폴더까지 모두 보기 (폴더가 많으면 처음 여는 데 오래 걸립니다)",
                       variable=app._deep_var, bg=L_BG, fg=L_FG, activebackground=L_BG,
                       selectcolor=L_CARD, font=_font(9), anchor="w"
                       ).pack(fill="x", padx=18, pady=(6, 0))
        bar = tk.Frame(win, bg=L_BG)
        bar.pack(fill="x", padx=22, pady=(8, 16))
        self.go_btn = FlatButton(bar, "연결", self.connect, bg=ACC, fg="#ffffff",
                                 hover=ACC_HOVER, font=_font(9, "bold"), padx=20, pady=5)
        self.go_btn.pack(side="left")
        self.open_btn = FlatButton(bar, "이 폴더 열기", self.open, **btn)
        FlatButton(bar, "닫기", self.close, **btn).pack(side="right")
        win.bind("<Escape>", lambda e: self.close())
        win.protocol("WM_DELETE_WINDOW", self.close)
        self._fill_saved()
        if addr:
            self._load(addr)
        elif len(self.keys):
            self.saved_cb.current(1)
            self.pick_saved()
        else:
            self._kind_changed()
        win.update_idletasks()
        rt = app.root
        win.geometry("+%d+%d" % (
            max(0, rt.winfo_rootx() + (rt.winfo_width() - win.winfo_reqwidth()) // 2),
            max(0, rt.winfo_rooty() + (rt.winfo_height() - win.winfo_reqheight()) // 3)))
        (self.pw if addr else self.host).focus_set()
        self._tick()

    def say(self, text, bad=False):
        self.note.configure(text=text, fg=DANGER_L if bad else ACC_DARK)

    # ---- 입력칸
    def _fill_saved(self):
        d = mvremote.saved()
        self.keys = sorted(d, key=lambda k: -(d[k].get("used") or 0))
        self.saved_cb.configure(values=[self.NEW] + self.keys)

    def pick_saved(self):
        i = self.saved_cb.current()
        self.target = None
        if i > 0:
            k = self.keys[i - 1]
            self._load(mvremote.saved().get(k, {}).get("start") or k)
            return
        for e in (self.host, self.port, self.user, self.pw, self.keyf, self.dir):
            e.delete(0, "end")
        self.enc.current(0)
        self._kind_changed()

    def _load(self, addr):
        """주소와 저장해 둔 설정으로 칸을 채운다."""
        a = mvremote.parse(addr)
        k = mvremote.key_of(a)
        c = mvremote.saved().get(k, {})
        srv = mvremote.server(addr)
        self.saved_cb.set(k if k in self.keys else self.NEW)
        self.kind.current([x for x, _t in mvremote.LABELS].index(a.scheme))
        for e, v in ((self.host, a.host), (self.user, a.user), (self.pw, srv.pw or ""),
                     (self.keyf, srv.keyfile or ""), (self.dir, a.path),
                     (self.port, "" if a.port == mvremote.PORTS[a.scheme] else a.port)):
            e.delete(0, "end")
            e.insert(0, str(v))
        self.keep.set(srv.keep or not c)
        self.conns.set(str(srv.limit))
        self.enc.current(next((i for i, (_t, v) in enumerate(self.ENC) if v == srv.enc), 0))
        self._kind_changed()

    def scheme(self):
        return mvremote.LABELS[self.kind.current()][0]

    def _kind_changed(self):
        k = self.scheme()
        for w in self.rows["key"]:
            w.grid() if k == "sftp" else w.grid_remove()
        if k in ("ftp", "ftps"):
            self.enc_lb.pack(side="left", padx=(18, 6))
            self.enc.pack(side="left")
        else:
            self.enc_lb.pack_forget()
            self.enc.pack_forget()
        self.warn.configure(text="이 방식은 비밀번호와 파일이 암호화되지 않습니다. 집 안의 네트워크나 "
                            "VPN에서만 쓰세요." if k in mvremote.PLAIN else
                            "SFTP 라이브러리(paramiko)가 없어 연결할 수 없습니다."
                            if k == "sftp" and not mvremote.sftp_available() else "")

    def pick_key(self):
        p = filedialog.askopenfilename(parent=self.win, title="SSH 키 파일 선택")
        if p:
            self.keyf.delete(0, "end")
            self.keyf.insert(0, p)

    def forget(self):
        i = self.saved_cb.current()
        if i < 1:
            return
        k = self.keys[i - 1]
        if messagebox.askyesno("원격 연결", "저장된 연결을 지웁니다 (비밀번호 포함).\n"
                               "서버의 파일은 그대로입니다.\n\n%s" % k, parent=self.win):
            mvremote.forget(k)
            self._fill_saved()
            self.saved_cb.current(0)
            self.pick_saved()
            self.say("지웠습니다")

    def _addr(self):
        """칸에 적은 것 -> 주소. 서버 칸에 https://… 처럼 통째로 붙여 넣어도 된다."""
        host = ime_text(self.host).strip()
        m = re.match(r"^(https?|webdavs?|ftps?|sftp)://(.*)$", host, re.I)
        if m:
            k = {"http": "webdav", "https": "webdavs"}.get(m[1].lower(), m[1].lower())
            a = mvremote.parse("%s://%s" % (k, m[2]))
            self.kind.current([x for x, _t in mvremote.LABELS].index(k))
            self._kind_changed()
            for e, v in ((self.host, a.host), (self.dir, a.path if a.path != "/" else None),
                         (self.user, a.user or None),
                         (self.port, "" if a.port == mvremote.PORTS[k] else a.port)):
                if v is not None:
                    e.delete(0, "end")
                    e.insert(0, str(v))
            host = a.host
        if not host:
            raise ValueError("서버 주소를 적어 주세요")
        port = self.port.get().strip()
        if port and not port.isdigit():
            raise ValueError("포트는 숫자로 적어 주세요")
        if ":" in host and not port and host.count(":") == 1:
            host, port = host.split(":")
        a = mvremote.Addr(self.scheme(), ime_text(self.user).strip(), host.strip("[]"),
                          int(port or mvremote.PORTS[self.scheme()]), "/")
        return mvremote.norm(mvremote.key_of(a) + "/" + ime_text(self.dir).strip())

    # ---- 서버와 하는 일 (모두 뒤에서)
    def _bg(self, fn, done):
        tok = self.tok = object()

        def run():
            try:
                out, err = fn(lambda: tok is not self.tok), None
            except InterruptedError:
                return
            except Exception as exc:
                out, err = None, exc
            self.q.put((tok, done, out, err))

        threading.Thread(target=run, daemon=True).start()

    def _tick(self):
        try:
            while True:
                tok, done, out, err = self.q.get_nowait()
                if tok is self.tok:
                    self.tok = None
                    done(out, err)
        except queue.Empty:
            pass
        except tk.TclError:
            return
        if self.win.winfo_exists():
            self.win.after(80, self._tick)

    def connect(self, pin=None):
        try:
            addr = self._addr()
        except ValueError as exc:
            self.say(str(exc), True)
            return
        a = mvremote.parse(addr)
        if self.target and mvremote.key_of(mvremote.parse(self.target)) != mvremote.key_of(a):
            self.target = None
        pw = self.pw.get()
        old = mvremote.saved().get(mvremote.key_of(a), {})
        srv = mvremote.Server(
            a, pw if pw or not a.user else None, self.ENC[self.enc.current()][1],
            int(self.conns.get()), self.keyf.get().strip() if a.scheme == "sftp" else None,
            pin or self.pins.get(mvremote.key_of(a)) or old.get("pin"), self.keep.get())
        self.say("연결하는 중…")
        start = ime_text(self.dir).strip()

        def fn(stop):
            path = a.path if start else srv.call(lambda p: p.home(), stop)
            if path.lower().endswith(".zip"):
                path = mvremote.parse(mvremote.dirname(addr)).path
            return path, srv.ls(path, stop)

        def done(out, err):
            if isinstance(err, mvremote.CertError):
                srv.close()
                if messagebox.askyesno(
                        "원격 연결", "%s\n\n서버: %s\n지문: %s\n\n%s" % (
                            err, a.host, err.fp,
                            "서버를 새로 설치하지 않았는데 이 안내가 나오면 누군가 가운데서 엿보는 "
                            "것일 수 있습니다.\n그래도 이 서버를 믿을까요?" if err.changed else
                            "내 서버가 맞으면 '예'를 누르세요. 다음부터는 이 지문이 같은지 "
                            "확인합니다."), parent=self.win,
                        icon="warning" if err.changed else "question",
                        default="no" if err.changed else "yes"):
                    self.pins[srv.key] = err.fp
                    self.connect(err.fp)
                else:
                    self.say("연결하지 않았습니다", True)
                return
            if err is not None:
                srv.close()
                self.say(str(err), True)
                return
            mvremote.use(srv)
            self.srv = srv
            try:
                mvremote.remember(srv, srv.key + out[0])
                self._fill_saved()
                self.saved_cb.set(srv.key)
            except OSError as exc:
                dbg("remote save FAIL %s" % exc)
            if self.target:
                t, self.target = self.target, None
                self.close()
                self.app.open_zip(t)
                return
            self._show(*out)

        self._bg(fn, done)

    def _show(self, path, entries):
        self.path = path
        self.items = ([("..", True)] if path != "/" else []) + sorted(
            ((e.name, e.isdir) for e in entries
             if e.isdir or e.name.lower().endswith(".zip")),
            key=lambda x: (not x[1], nat_key(x[0])))
        self.lb.delete(0, "end")
        for name, isdir in self.items:
            self.lb.insert("end", "  ↑  상위 폴더" if name == ".." else
                           "  %s%s" % (name, "/" if isdir else ""))
        n = sum(1 for e in entries if is_media(os.path.splitext(e.name)[1].lower(), e.size))
        self.where.configure(text="%s   (사진·동영상 %s개)" % (trunc(path, 60), format(n, ",")))
        self.say("폴더를 두 번 누르면 들어가고, '이 폴더 열기'로 봅니다")
        self.open_btn.pack(side="left", padx=8)
        if self.items:
            self.lb.selection_set(0)
        self.lb.focus_set()

    def enter(self):
        sel = self.lb.curselection()
        if not sel or self.srv is None:
            return
        name, isdir = self.items[sel[0]]
        addr = self.srv.key + self.path
        addr = mvremote.dirname(addr) if name == ".." else mvremote.join(addr, name)
        if not isdir:
            self.close()
            self.app.open_zip(addr)
            return
        path, srv = mvremote.parse(addr).path, self.srv
        self.say("여는 중…")
        self._bg(lambda stop: srv.ls(path, stop),
                 lambda out, err: self.say(str(err), True) if err else self._show(path, out))

    def open(self):
        if self.srv is not None:
            addr = self.srv.key + self.path
            try:
                mvremote.remember(self.srv, addr)      # 다음에는 이 폴더부터
            except OSError:
                pass
            self.close()
            self.app.open_zip(addr)

    def close(self):
        self.tok = None
        if self.app._remwin is self:
            self.app._remwin = None
        try:
            self.win.destroy()
        except tk.TclError:
            pass
