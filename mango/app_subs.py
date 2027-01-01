# -*- coding: utf-8 -*-
"""자막, 음성 인식, 번역의 메뉴와 표시."""
from __future__ import annotations

import os
import time

import tkinter as tk
from tkinter import filedialog, messagebox

from . import mvremote, translate
from .dialogs import AboutWindow, AssocWindow, CacheWindow, DialogWindow, DoctorWindow, LlmAddrDialog
from .formats import is_video, SUB_EXTS
from .speech import (
    CublasFetch, find_cublas, gpu_info, SPEECH, speech_available, SPEECH_LANGS, SPEECH_MODEL,
    SPEECH_NAMES)
from .subjobs import SubBatch
from .subs import guess_lang, LANG_NAMES, SUB_ENCODINGS, SUB_MAX_BYTES
from .theme import ACC, ACC_HOVER, FONT, HDR, HDR_BTN, HDR_BTN_HL, HDR_DIM, HDR_FG
from .tinyasr import TINY
from .translate import addr_text, needs_trans, srt_text, TRANS_MODES
from .tune import ModelTask
from .util import fmt_bytes, fmt_dur, left_text, safe_name, trunc
from .widgets import _font, dp, fit_text


class SubsMixin:
    """자막, 음성 인식, 번역의 메뉴와 표시."""

    # ---- 자막
    def _sub_track(self):
        """지금 보여 줄 SubTrack: 고른 것, 없으면 자동. 자막이 없으면 None."""
        pl = self._player
        if pl is None or not pl.subs:
            return None
        pick = self.preview["sub_pick"]
        return next((t for t in pl.subs if t.key == pick), None) or min(
            pl.subs, key=lambda t: t.rank)

    # ---- 음성 인식 자막
    def _speech_tick(self, pl, pv):
        """필요할 때만 듣게 하고 진행 상황을 재생 줄에 보여 준다."""
        now = time.monotonic()
        if now - pv["sp_t"] < 0.2:
            return
        pv["sp_t"] = now
        if pl.side_done and not pl.looked:
            pl.saved_speech()
        d = pl.speech_data
        want = self._sp_task is None and self._sub_on.get() and pl.has_audio and not (d and d.full(pl.duration)) and (
            pv["sub_pick"] == "speech"
            or pv["sub_pick"] is None and self._sp_auto.get() and self._ss is None
            and pl.side_done and SPEECH.ready() and speech_available()
            and all(t.key == "speech" for t in pl.subs))
        sp, note = pl.speech, ""
        if want and sp is None:
            pl.start_speech(self._sp_whole.get())
        elif not want and sp is not None:
            pl.stop_speech()
        elif sp is not None:
            sp.whole = self._sp_whole.get()
            if sp.error:
                note = "음성 인식 실패"
            elif sp.note:
                note = sp.note
            elif not pl.speech_data.heard(pl.position()):
                note = "음성 인식 중…" + (" (CPU)" if SPEECH.on_cpu else "")
            if self._cublas and not sp.error:
                note = " · ".join(x for x in (note, "cuBLAS " + self._cublas.note) if x)
        if self._sp_task:
            note = self._sp_task.note
        note = note or self._trans_tick(pl)
        if note != pv["sp_note"]:
            pv["sp_note"] = note
            self._sub_row(True)
            if sp is not None and sp.error:
                self._pv_toast("음성 인식 실패: %s" % sp.error[:120], 4000)

    def _trans_tick(self, pl):
        """필요할 때만 번역하게 하고, 재생 줄에 보여 줄 말을 돌려준다."""
        tr, tw = self._sub_track(), pl.trans
        if not (self._sub_on.get() and self._tr_mode.get() != "off"
                and tr is not None and tr.lang != "ko"):
            if tw is not None:
                pl.stop_trans()
            return ""
        if tw is None or tw.track is not tr:
            pl.start_trans(tr, self._tr_whole.get())
            return ""
        tw.whole = self._tr_whole.get()
        if tw.online is False and not tw.skip and len(tr):
            return "번역 서버 꺼짐"
        return "번역 중…" if tw.waiting(pl.position() - self._sub_offset()) else ""

    def _trans_menu(self, m, tr):
        tw = self._player.trans
        t = tk.Menu(m, tearoff=0, font=_font(9))
        for v, label in TRANS_MODES:
            t.add_radiobutton(label=label, value=v, variable=self._tr_mode,
                              command=self._sub_changed)
        t.add_separator()
        t.add_checkbutton(label="끝까지 미리 번역", variable=self._tr_whole)
        t.add_command(label="번역을 SRT로 저장…", command=self._trans_save,
                      state="normal" if tw and tw.data.ko else "disabled")
        t.add_separator()
        t.add_command(label="번역 서버 주소… (%s)" % addr_text(translate.LLM_ADDR),
                      command=lambda: self.ask_llm_addr(self.root))
        if tw is not None and tw.online is not None:
            t.add_command(state="disabled", label="amperite 연결됨" if tw.online
                          else "amperite가 꺼져 있어 원문을 보여 줍니다")
        m.add_cascade(label="한국어로 번역", menu=t)

    def _trans_save(self):
        tw = self._player and self._player.trans
        if tw is None:
            return
        cues = tw.track.cues()
        out = [(a, b, tw.data.ko.get(tw.data.key((a, b, tx)), tx)) for a, b, tx in cues]
        self._srt_save(out, "ko", any(map(tw._todo, cues)) or (
            tw.track.key == "speech" and self._speech_part()))

    def _speech_part(self):
        """아직 듣지 않은 곳이 있는지."""
        pl = self._player
        return bool(pl.duration
                    and pl.speech_data.gap(0.0)[0] < pl.duration - 0.5)

    def _speech_ok(self):
        """음성 인식을 쓸 수 있는지. 모델이 없으면 받을지 묻는다."""
        if not speech_available():
            messagebox.showinfo("음성 인식 자막", "faster-whisper와 numpy가 필요합니다.\n\n"
                                "pip install faster-whisper nvidia-cublas-cu12")
            return False
        what, size = SPEECH.need()
        if size and not messagebox.askyesno(
                "음성 인식 자막", "음성 인식 %s(약 %s)을 처음 한 번 받아야 합니다.\n"
                "인식은 이 PC 안에서만 하고 소리는 밖으로 보내지 않습니다.\n\n지금 받을까요?"
                % (what, fmt_bytes(size))):
            return False
        if (not SPEECH.tiny and not self._cublas and not SPEECH.tune.get("no_cublas")
                and not find_cublas() and gpu_info()):
            if messagebox.askyesno(
                    "음성 인식 자막", "GPU로 빠르게 인식하려면 NVIDIA cuBLAS가 필요합니다.\n"
                    "약 530MB를 받아 망고뷰 옆의 cublas 폴더에 둡니다(약 735MB).\n"
                    "받는 동안에는 CPU로 인식합니다.\n\n지금 받을까요?"):
                self.get_cublas()
            else:                  # 다시 묻지 않는다. PC 진단에서 언제든 받을 수 있다
                SPEECH.save_tune(no_cublas=True)
        return True

    def get_cublas(self):
        if self._cublas is None:
            self._cublas = CublasFetch()
            self._cublas.start()
            self.root.after(300, self._cublas_tick)

    def _cublas_tick(self):
        """받기가 끝나면 알린다. 진행률은 진단 창과 재생 줄이 직접 읽는다."""
        f = self._cublas
        if f.is_alive():
            self.root.after(300, self._cublas_tick)
            return
        self._cublas = None
        msg = ("cuBLAS를 받았습니다. 이제 GPU로 음성을 인식합니다" if f.ok
               else "cuBLAS: %s" % f.error)
        self.status(msg)
        if self.preview is not None:
            self._pv_toast(msg, 4000)
        if self._doctor is not None:
            self._doctor.fetched(f)

    def show_about(self):
        if self._about is not None:
            self._about.win.lift()
            self._about.win.focus_force()
        else:
            self._about = AboutWindow(self)

    def show_doctor(self):
        if self._doctor is not None:
            self._doctor.win.lift()
            self._doctor.win.focus_force()
        else:
            self._doctor = DoctorWindow(self)

    def ask_llm_addr(self, parent, done=None):
        def changed():
            tw = self._player and self._player.trans
            if tw is not None:
                tw.online = None   # 새 주소로 켜져 있는지부터 다시 본다
            if done:
                done()
        LlmAddrDialog(parent, changed)

    def show_cache(self):
        if self._cachewin is not None:
            self._cachewin.win.lift()
            self._cachewin.win.focus_force()
        else:
            self._cachewin = CacheWindow(self)

    def show_assoc(self):
        if self._assocwin is not None:
            self._assocwin.win.lift()
            self._assocwin.win.focus_force()
        else:
            self._assocwin = AssocWindow(self)

    def show_dialog(self):
        if self._dialog is not None:
            self._dialog.win.lift()
            self._dialog.focus()
        elif self.store is None or self._loading:
            self.status("스캔이 끝난 뒤에 대사를 검색할 수 있습니다")
            self._pv_toast("스캔이 끝난 뒤에 대사를 검색할 수 있습니다", 2000)
        else:
            self._dialog = DialogWindow(self)

    # ---- 자막 한꺼번에 만들기
    def make_subs(self, recs=None):
        if self._loading or self.store is None:
            self.status("스캔이 끝난 뒤에 자막을 만들 수 있습니다")
            return
        if recs is None:
            g = self.grid
            recs = [g.recs[i] for i in sorted(g.sel_set) if 0 <= i < len(g.recs)]
            recs = recs or self.view_recs
        recs = [r for r in recs if is_video(r)]
        if not recs:
            self.status("자막을 만들 동영상이 없습니다")
            return
        sec = sum(r.exif.get("duration") or 0 for r in recs)
        if len(recs) > 1 and not messagebox.askyesno(
                "자막 한꺼번에 만들기",
                "동영상 %d개(모두 %s)의 자막을 차례로 만듭니다.\n\n"
                "· 자막이 이미 있는 동영상은 다시 만들지 않습니다.\n"
                "· 외국어는 amperite가 켜져 있으면 한국어로 번역합니다.\n"
                "· 하는 동안에도 다른 파일을 볼 수 있고, 멈춰도 한 데까지 남습니다.\n\n"
                "시작할까요?" % (len(recs), fmt_dur(sec))):
            return
        if not self._speech_ok():
            return
        src, exdir = self.zip_path, self.extract_dir if self.extracted else None
        b = self._batch
        n = b.add(recs, src, exdir) if b is not None else None
        if n is None:                  # 하고 있는 것이 없으면 새로
            b = self._batch = SubBatch(self._tr_mode.get() != "off", lambda: self._player)
            self._batch_seen = 0
            n = b.add(recs, src, exdir)
            b.start()
            self.batch_res.pack_forget()
            self.batch_btn.configure(text="중지")
            self.batch_bar.pack(fill="x")
            self._batch_tick(b)
        self.status("동영상 %d개를 자막 만들기에 넣었습니다" % n if n
                    else "이미 자막 만들기에 들어 있습니다")

    def _batch_tick(self, b):
        if b is not self._batch:
            return
        jobs = b.states(self.zip_path) if b.is_alive() else {}
        if jobs != self.sub_jobs:
            self.sub_jobs = jobs
            if self.preview is None:       # 크게 보기를 닫으면 어차피 다시 그린다
                self.grid.jobs_refresh()
        if len(b.results) > self._batch_seen:
            self._batch_seen = len(b.results)
            if self._dialog is not None:
                self._dialog.read()    # 새로 생긴 대사도 찾게
        if b.is_alive():
            cur, stopping = b.cur, b.stop.is_set()
            tx = "자막 만들기  %d / %d" % (min(len(b.results) + 1, b.total()), b.total())
            f, eta = b.overall()
            self.batch_fill.place(x=0, y=0, relheight=1, relwidth=f)
            short = tx + "   ·   " + ("멈추는 중…" if stopping else b.step())
            if stopping:
                tx += "   ·   멈추는 중…"
            else:
                tx += "".join("   ·   " + x for x in (
                    "전체 %d%%" % min(99, f * 100),
                    "%s 남음" % left_text(eta) if eta is not None else "",
                    b.step(), trunc(cur[1].fname, 50) if cur else "") if x)
            if self.batch_lbl.cget("text") != tx:
                self.batch_lbl.configure(text=tx)
            self._batch_pv(short)
            self.root.after(300, self._batch_tick, b)
            return
        n = {}
        for _r, _s, st, _tx in b.results:
            n[st] = n.get(st, 0) + 1
        tx = "자막 만들기 %s   ·   " % ("멈춤" if b.stop.is_set() else "끝") + ", ".join(
            "%s %d개" % (label, n[st]) for st, label in (
                ("ok", "만듦"), ("warn", "번역 못 함"), ("skip", "건너뜀"), ("fail", "실패"))
            if st in n)
        self._batch_pv("")
        if not b.stop.is_set():
            self.batch_fill.place(x=0, y=0, relheight=1, relwidth=1)
        self.batch_lbl.configure(text=tx.rstrip(" ·"))
        self.batch_btn.configure(text="닫기")
        if b.results:
            self.batch_res.pack(side="right", before=self.batch_lbl)
        self.status(tx.rstrip(" ·"))
        if self.preview is not None:
            self._pv_toast(tx.rstrip(" ·"), 4000)

    def _batch_pv(self, tx):
        """크게 보기에서는 진행 줄이 가려지므로 아래 바에 짧게 (단축키 안내 자리)."""
        pv = self.preview
        if pv is None or pv["job"].cget("text") == tx:
            return
        pv["job"].configure(text=tx)
        if tx and not pv["job"].winfo_manager():
            pv["hint"].pack_forget()
            pv["job"].pack(side="right", padx=dp(18))
        elif not tx:
            pv["job"].pack_forget()
            pv["hint"].pack(side="right", padx=dp(18))

    def _batch_btn(self):
        b = self._batch
        if b is not None and b.is_alive():
            b.stop.set()
            return
        self._batch = None
        self.batch_bar.pack_forget()

    def _batch_results(self):
        if self._batch is None:
            return
        order = {"fail": 0, "warn": 1, "ok": 2, "skip": 3}
        rows = sorted(self._batch.results, key=lambda x: order[x[2]])
        tx = "\n".join("%s\n    %s" % (r.fname, how) for r, _s, _st, how in rows[:20])
        if len(rows) > 20:
            tx += "\n… 그 밖에 %d개" % (len(rows) - 20)
        messagebox.showinfo("자막 만들기 결과", tx)

    def jump_to(self, name, t):
        """동영상을 열어 t초부터 재생한다."""
        t, pl = max(0.0, t - 0.3), self._player       # 첫마디가 잘리지 않게
        if pl is not None and self.preview["rec"].name == name:
            pl.seek(t)
            pl.set_paused(False)
            return
        if self._ss is not None:
            self.ss_stop()
        if not any(r.name == name for r in self.view_recs):
            self._show_all()
        for i, r in enumerate(self.view_recs):
            if r.name == name:
                self._v_from = (name, t)
                self.open_preview(i)
                return
        self.status("목록에 없는 동영상입니다: %s" % name)

    def _speech_choose(self):
        pl = self._player
        if pl is None or not self._speech_ok() or pl is not self._player:
            return
        self._sub_choose("speech")

    def _speech_auto(self):
        if self._sp_auto.get() and not self._speech_ok():
            self._sp_auto.set(False)
        elif self._sp_auto.get() and not SPEECH.ready():
            if self._player is not None:
                self._sub_choose("speech")    # 이 동영상부터 시작하면서 모델을 받는다
        self._state_deb()

    def _speech_lang(self, v):
        """말하는 언어를 정해 처음부터 다시 듣는다."""
        if self._player is not None:
            self.preview["sub_pick"] = "speech"
            self._player.start_speech(self._sp_whole.get(), v)
            self._sub_draw(True)

    def _speech_model(self):
        """음성 인식에 쓸 모델을 메뉴에서 고른 것으로 바꾼다. 없으면 뒤에서 받는다."""
        m, now = self._sp_model.get(), SPEECH.model
        self._sp_model.set(now)        # 다 바꾼 뒤에 표시를 옮긴다
        if m == now or not speech_available():
            return
        if self._sp_task or self._cublas or self._doctor and self._doctor.task or (
                self._batch and self._batch.is_alive()):
            self._pv_toast("하던 받기나 자막 만들기가 끝난 뒤에 바꿔 주세요", 3000)
            return
        what, size = SPEECH.need(m)
        if size and not messagebox.askyesno(
                "음성 인식 모델", "%s의 %s(약 %s)을 처음 한 번 받아야 합니다.\n"
                "인식은 이 PC 안에서만 하고 소리는 밖으로 보내지 않습니다.\n\n지금 받을까요?"
                % (SPEECH_NAMES[m], what, fmt_bytes(size))):
            return
        self._sp_task = ModelTask(m)   # 듣던 것은 _speech_tick이 멈췄다가 다시 시작한다
        self._sp_task.start()
        self.root.after(200, self._speech_model_tick)

    def _speech_model_tick(self):
        t = self._sp_task
        if t.is_alive():
            self.root.after(200, self._speech_model_tick)
            return
        self._sp_task = None
        msg = t.error or "음성 인식 모델을 바꿨습니다: %s" % SPEECH_NAMES[SPEECH.model]
        self.status(msg)
        if self.preview is not None:
            tr = self._sub_track()
            self._pv_toast(msg + ("\n이미 알아들은 곳은 '이 동영상 다시 인식'을 누르면 새로 합니다"
                                  if t.ok and tr is not None and tr.key == "speech" else ""), 4000)
        if self._doctor is not None:
            self._doctor.check()

    def _speech_save(self):
        """알아들은 자막을 원문 그대로 저장."""
        pl = self._player
        if pl is not None and pl.speech_data is not None:
            d = pl.speech_data
            self._srt_save(d.track.cues(), d.lang, self._speech_part())

    def _srt_save(self, cues, lang, part):
        rec, src = self.preview["rec"], self.zip_path
        stem = os.path.splitext(rec.fname)[0]
        p = filedialog.asksaveasfilename(
            parent=self.root, title="자막 저장", defaultextension=".srt",
            initialdir=None if mvremote.is_remote(src) else os.path.dirname(
                os.path.join(src, rec.name) if os.path.isdir(src) else src) or None,
            initialfile=safe_name(stem + ("." + lang if lang else "") + ".srt"),
            filetypes=[("SRT 자막", "*.srt")])
        if not p:
            return
        try:
            with open(p, "w", encoding="utf-8-sig") as f:
                f.write(srt_text(cues))
        except OSError as exc:
            self._pv_toast("저장 실패: %s" % exc, 3000)
            return
        self._pv_toast("지금까지 준비된 부분만 저장했습니다" if part
                       else "자막을 저장했습니다", 2500)

    def _speech_menu(self, m):
        pl = self._player
        m.add_checkbutton(label="자막 없는 동영상은 자동으로 음성 인식",
                          variable=self._sp_auto, command=self._speech_auto)
        md = tk.Menu(m, tearoff=0, font=_font(9))
        self._sp_model.set(SPEECH.model)
        for v, name in SPEECH_NAMES.items():
            size = SPEECH.need(v)[1]
            md.add_radiobutton(label="%s%s%s" % (
                name if v == TINY else "Whisper " + name,
                " (GPU 권장)" if v == SPEECH_MODEL else " (CPU)" if v == TINY else "",
                " · 처음에 %s 받음" % fmt_bytes(size) if size else ""),
                value=v, variable=self._sp_model, command=self._speech_model)
        m.add_cascade(label="음성 인식 모델", menu=md)
        if self._sub_track() is None or self._sub_track().key != "speech":
            return
        lg = tk.Menu(m, tearoff=0, font=_font(9))
        self._sp_lang.set(pl.speech_data.want)
        for v, label in [("", "자동")] + [(k, LANG_NAMES[k]) for k in SPEECH_LANGS]:
            lg.add_radiobutton(label=label, value=v, variable=self._sp_lang,
                               command=lambda v=v: self._speech_lang(v))
        m.add_cascade(label="말하는 언어 (다시 인식)", menu=lg)
        m.add_command(label="이 동영상 다시 인식",
                      command=lambda: self._speech_lang(pl.speech_data.want))
        m.add_checkbutton(label="끝까지 미리 인식", variable=self._sp_whole)
        m.add_command(label="SRT로 저장…", command=self._speech_save,
                      state="normal" if len(pl.speech_data.track) else "disabled")

    def _sub_offset(self):
        return self._sub_off.get((self.zip_path, self.preview["rec"].name), 0.0)

    def _sub_info(self):
        """재생 줄에 보여 줄 지금 자막의 설명."""
        pv, pl = self.preview, self._player
        tr = self._sub_track()
        if tr is None:
            if pl is None or pv["vdisp"] is None or not pl.side_done:
                mark = self.sub_marks.get(pv["rec"])     # 열기 전: 목록에서 알아본 것
                return ("확인하는 중…" if not mark else
                        "자막 없음" if mark[1] == "없음" else mark[1])
            if pl.sub_bitmap:
                return "그림으로 된 자막만 있음 (지원 안 함)"
            return "자막 없음"
        out = [self._sub_made(pl, tr), self._sub_trans(pl, tr)]
        text = "  →  ".join(x for x in out if x)
        if self._sub_offset():
            text += "  ·  싱크 %+.1f초" % self._sub_offset()
        return text

    def _sub_made(self, pl, tr):
        """어떤 자막이고 무슨 언어인지. 음성 인식이면 어디까지 했는지도."""
        lang = LANG_NAMES.get(tr.lang or guess_lang(tr.cues()))
        if tr.key != "speech":
            return "%s · %s" % ("영상 자막" if tr.embedded else "자막 파일", lang or "언어 모름")
        sp, d = pl.speech, pl.speech_data
        if self._cublas:
            return "cuBLAS " + self._cublas.note
        if sp is not None and (sp.error or sp.note):
            return "음성 인식 실패" if sp.error else sp.note
        tx = "음성 인식 · %s " % (lang or "언어 확인 중")
        if d.full(pl.duration):
            return tx + "완료"
        if pl.duration:
            tx += "%d%%" % min(99, d.part(pl.duration) * 100)
        return tx + (" 멈춤" if sp is None else " 쉬는 중" if sp.idle else "")

    def _sub_trans(self, pl, tr):
        """번역을 하는지, 몇 줄이나 했는지."""
        tw = pl.trans
        if tr.lang == "ko" or tw is not None and tw.track is tr and tw.skip and len(tr):
            return ""                  # 이미 한국어
        if self._tr_mode.get() == "off":
            return "번역 안 함"
        if tw is None or tw.track is not tr:
            return "번역 멈춤" if not self._sub_on.get() else ""
        if not tw.online:
            return "번역 서버 꺼짐" if tw.online is False else "번역 준비 중"
        # 줄 수는 달라졌을 때만 다시 센다
        key = (tr.key, len(tr), len(tw.data.ko), sum(tw.data.tries.copy().values()))
        if self._tr_count[0] != key:
            need = [c for c in tr.cues() if needs_trans(c[2])]
            self._tr_count = key, sum(not tw._todo(c) for c in need), len(need)
        _key, done, total = self._tr_count
        if not total:
            return "번역 대기"
        if done == total and tr.whole and (
                tr.key != "speech" or pl.speech_data.full(pl.duration)):
            return "한국어 번역 완료"
        # 영상 전체에 대한 비율: 아직 듣거나 읽지 않은 뒷부분은 하지 않은 것으로 친다
        f = done / float(total)
        if tr.key == "speech":
            f *= pl.speech_data.part(pl.duration)
        elif not tr.whole and pl.duration:
            f *= min(1.0, tr.cues()[-1][1] / pl.duration)
        return "한국어 번역%s %d%% (%d/%d줄)" % (
            " 중" if tw.since else "", min(99, f * 100), done, total)

    def _sub_row(self, force=False):
        """재생 줄의 자막 부분을 지금 상태로 (재생 중 계속 불리므로 달라진 것만)."""
        pv, now = self.preview, time.monotonic()
        if not force and now - pv["sr_t"] < 0.2:
            return
        pv["sr_t"] = now
        pl, has, on = self._player, self._sub_track() is not None, self._sub_on.get()
        # 자막이 없는 동영상이면 한 번 눌러 음성 인식을 시작하는 버튼이 된다
        hear = bool(not has and pl is not None and pv["vdisp"] is not None
                    and pl.side_done and pl.has_audio)
        # 버튼들을 뺀 자리를 재생 막대와 나눈다. 버튼 폭은 화면 배율에 따라 다르므로 잰다
        free = self.root.winfo_width() - dp(70) - sum(pv[k].winfo_reqwidth() for k in (
            "vplay", "vtime", "vsub", "son", "clist", "vshot", "vnote", "vmute", "vvol"))
        room = min(dp(420), int(free * 0.45)) // 20 * 20
        room = room if room >= dp(120) else -1 if free < dp(100) else 0      # -1: 장면 저장도 뺀다
        st = (self._sub_info(), has, on, hear, bool(pv["sp_note"]), room,
              pv["vdisp"] is not None, self._cue_on.get())
        if st == pv.get("sub_st"):
            return
        pv["sub_st"] = st
        son, box, f = pv["son"], pv["sbox"], _font(9)
        if has or hear:
            son.configure(text="음성 인식 켜기" if hear else "자막 켜짐" if on else "자막 꺼짐")
            son.command = self._speech_choose if hear else self._sub_toggle
            son.set_colors(bg=ACC if hear else HDR, fg="#ffffff" if hear else ACC if on else HDR_DIM,
                           hover=ACC_HOVER if hear else HDR_BTN_HL)
            son.pack(side="left", padx=dp(4), after=pv["vsub"])
        else:
            son.pack_forget()
        if has:
            pv["clist"].set_colors(bg=HDR_BTN if self._cue_on.get() else HDR,
                                   fg=ACC if self._cue_on.get() else HDR_DIM,
                                   hover=HDR_BTN_HL)
            pv["clist"].pack(side="left", padx=dp(0, 4), after=son)
        else:
            pv["clist"].pack_forget()
        if room < 0:                   # 오른쪽 메뉴와 Ctrl+S로 할 수 있다
            pv["vshot"].pack_forget()
        elif not pv["vshot"].winfo_manager():
            pv["vshot"].pack(side="right", padx=dp(4, 0), before=pv["sbar"])
        if room <= 0:                  # 좁은 창: 자막 메뉴의 첫 줄에서 볼 수 있다
            box.pack_forget()
            return
        text = fit_text(f, st[0], room - 8)
        pv["sinfo"].configure(text=text, fg=ACC if pv["sp_note"] else
                              HDR_FG if has and on else HDR_DIM)
        need = pv["sinfo"].winfo_reqwidth() + 4
        box.configure(width=min(room, max(need, int(box.cget("width")))))
        box.pack(side="left", padx=dp(4, 6))

    def _sub_draw(self, force=False):
        """자막을 그린다. 글이 그대로면 아무것도 하지 않는다 (재생 중 계속 불림)."""
        pv, pl = self.preview, self._player
        text, tr = "", None
        if pl is not None and pv["vdisp"] is not None:
            tr = self._sub_track()
            if tr is not None and self._sub_on.get():
                tw, mode = pl.trans, self._tr_mode.get()
                text = tr.active(
                    pl.position() - self._sub_offset(),
                    (lambda c: tw.show(c, mode)) if mode != "off"
                    and tw is not None and tw.track is tr else None)
        if text == pv["sub_txt"] and not force:
            return
        pv["sub_txt"] = text
        cv, geo = pv["canvas"], pv.get("geo")
        cv.delete("sub")
        if not text or not geo:
            return
        tw, th, cw, ch = geo[:4]
        vw, vh = min(tw, cw), min(th, ch)
        px = max(13, int(min(vh, vw * 0.75) * 0.055 * self._sub_size.get() / 100))
        y = (ch + vh) // 2 - max(8, int(vh * 0.04)) + int(vh * self._sub_pos[1])
        x = cw // 2 + int(vw * self._sub_pos[0])
        if pv["fs"] and pv["rbot"]:    # 겹쳐 나온 아래 바에 가리지 않게
            y = min(y, ch - 8 - sum(pv[k].winfo_reqheight()
                                    for k in ("bot", "scale", "strip", "line", "vbar")))
        y = max(px + 4, min(ch - 4, y))
        o = dict(text=text, anchor="s", justify="center", tags=("sub",),
                 font=(FONT, -px, "bold"),
                 width=int(max(vw * 0.92, min(cw * 0.92, 420))))
        d = max(1, int(round(px / 14.0)))
        for dx, dy in ((-d, 0), (d, 0), (0, -d), (0, d),
                       (-d, -d), (d, -d), (-d, d), (d, d)):
            cv.create_text(x + dx, y + dy, fill="#000000", **o)
        cv.create_text(x, y, fill="#ffffff", **o)
        cv.tag_raise("toast")

    def _sub_changed(self):
        self._state_deb()
        if self.preview is not None:
            self._sub_draw(True)

    def _sub_none(self):
        """보여 줄 자막이 없으면 이유를 알린다."""
        if self._player is None or self._sub_track() is not None:
            return False
        self._pv_toast("그림으로 된 자막(PGS/VobSub)은 보여 줄 수 없습니다"
                       if self._player.sub_bitmap else "자막이 없습니다"
                       "  (위의 '음성 인식 켜기'로 만들 수 있습니다)"
                       if self._player.has_audio else "자막이 없습니다", 2500)
        return True

    def _sub_toggle(self):
        if self._player is None or self._sub_none():
            return
        self._sub_on.set(not self._sub_on.get())
        self._sub_changed()
        self._pv_toast("자막 켜기" if self._sub_on.get() else "자막 끄기")

    def _sub_shift(self, d):
        """싱크 조절 (d=None: 되돌리기)."""
        if self._player is None or self._sub_none():
            return
        k = (self.zip_path, self.preview["rec"].name)
        v = self._sub_off[k] = 0.0 if d is None else round(self._sub_offset() + d, 1)
        self._sub_draw(True)
        self._pv_toast("자막 싱크 %+.1f초" % v if v else "자막 싱크 원래대로")

    def _sub_move(self, dx, dy):
        """Alt+화살표: 자막 위치 옮기기. 기본 자리로 돌아오면 알린다."""
        if self._player is None or self._sub_none():
            return
        p, m = self._sub_pos, self.SUB_MOVE
        p[0] = round(max(-self.SUB_DX, min(self.SUB_DX, p[0] + dx * m)), 2)
        p[1] = round(max(-self.SUB_DY, min(0.05, p[1] + dy * m)), 2)
        self._sub_changed()
        self._pv_toast("자막 위치 원래대로" if p == [0.0, 0.0] else
                       "자막 위치  가로 %+d%%  세로 %+d%%"
                       % (round(p[0] * 100), round(-p[1] * 100)), 1200)

    def _sub_move_reset(self):
        self._sub_pos[:] = [0.0, 0.0]
        self._sub_changed()

    def _sub_resize(self, d):
        """Alt+Insert/Delete: 자막 글자 크기."""
        if self._player is None or self._sub_none():
            return
        v = max(self.SUB_MIN, min(self.SUB_MAX, self._sub_size.get() + d * self.SUB_STEP))
        self._sub_size.set(v)
        self._sub_changed()
        self._pv_toast("자막 크기 %d%%" % v, 1200)

    def _sub_choose(self, key):
        self.preview["sub_pick"] = key
        self._sub_on.set(True)
        self._sub_changed()

    def _sub_reload(self, name, enc):
        """자막 파일을 다른 인코딩으로 다시 읽는다."""
        pl, pv = self._player, self.preview
        if pl is None or name not in pl.sub_files:
            return
        pv["sub_enc"][name] = enc
        lang, data = pl.sub_files[name]
        if not pl.add_sub_file(name, lang, data, enc):
            self._pv_toast("이 인코딩으로는 읽을 수 없어 자동으로 되돌렸습니다", 2500)
            pv["sub_enc"][name] = ""
            pl.add_sub_file(name, lang, data)
        self._sub_draw(True)

    def _sub_open(self):
        """이름이 다른 자막 파일을 직접 고른다."""
        pl, rec = self._player, self.preview["rec"]
        src = self.zip_path
        p = filedialog.askopenfilename(
            parent=self.root, title="자막 파일 선택",
            initialdir=None if mvremote.is_remote(src) else os.path.dirname(
                os.path.join(src, rec.name) if os.path.isdir(src) else src) or None,
            filetypes=[("자막", " ".join("*" + x for x in sorted(SUB_EXTS))),
                       ("모든 파일", "*.*")])
        if not p or pl is None or pl is not self._player:
            return
        try:
            if os.path.getsize(p) > SUB_MAX_BYTES:
                raise ValueError("파일이 너무 큽니다")
            with open(p, "rb") as f:
                new = pl.add_sub_file(os.path.basename(p), "", f.read())
            if not new:
                raise ValueError("자막을 찾지 못했습니다")
        except (OSError, ValueError) as exc:
            self._pv_toast("자막을 열 수 없습니다: %s" % exc, 3000)
            return
        self._sub_choose(min(new, key=lambda t: t.rank).key)

    def _sub_menu(self, w):
        if self._player is None:
            return
        m = tk.Menu(self.root, tearoff=0, font=_font(9))
        self._sub_menu_items(m)
        m.update_idletasks()           # 버튼이 아래쪽에 있으므로 위로 펼친다
        m.tk_popup(w.winfo_rootx(), max(0, w.winfo_rooty() - m.winfo_reqheight() - 2))

    def _sub_menu_items(self, m):
        pl, tr = self._player, self._sub_track()
        self._sub_key.set(tr.key if tr else "")
        if tr is not None:             # 재생 줄에서 잘렸을 수 있으므로 다 보여 준다
            m.add_command(label=self._sub_info(), state="disabled")
            m.add_separator()
        for t in sorted(pl.subs, key=lambda t: t.rank):
            if t.key == "speech":
                continue
            m.add_radiobutton(label=t.label, value=t.key, variable=self._sub_key,
                              command=lambda k=t.key: self._sub_choose(k))
        if tr is None:
            m.add_command(label="그림으로 된 자막만 있음 (지원 안 함)" if pl.sub_bitmap
                          else "자막 없음", state="disabled")
        if pl.has_audio:
            m.add_radiobutton(
                label=tr.label if tr and tr.key == "speech" else "음성 인식",
                value="speech", variable=self._sub_key, command=self._speech_choose)
        m.add_command(label="자막 파일 열기…", command=self._sub_open)
        m.add_separator()
        on = "normal" if tr else "disabled"
        m.add_checkbutton(label="자막 보이기  (S)", variable=self._sub_on,
                          command=self._sub_changed, state=on)
        m.add_checkbutton(label="대사 목록  (D)", variable=self._cue_on,
                          command=self._cue_apply, state=on)
        m.add_command(label="대사 검색…  (Ctrl+Shift+F)", command=self.show_dialog)
        m.add_separator()
        if pl.has_audio:
            sp = tk.Menu(m, tearoff=0, font=_font(9))
            self._speech_menu(sp)
            m.add_cascade(label="음성 인식 설정", menu=sp)
        if tr is not None:
            self._trans_menu(m, tr)
        off = self._sub_offset()
        sy = tk.Menu(m, tearoff=0, font=_font(9))
        sy.add_command(label="0.5초 빠르게  ([)", command=lambda: self._sub_shift(-0.5))
        sy.add_command(label="0.5초 늦게  (])", command=lambda: self._sub_shift(0.5))
        sy.add_command(label="되돌리기", command=lambda: self._sub_shift(None),
                       state="normal" if off else "disabled")
        m.add_cascade(label="싱크" + ("  (지금 %+.1f초)" % off if off else ""),
                      menu=sy, state=on)
        sz = tk.Menu(m, tearoff=0, font=_font(9))
        for v, label in self.SUB_SIZES:
            sz.add_radiobutton(label=label, value=v, variable=self._sub_size,
                               command=self._sub_changed)
        sz.add_separator()
        sz.add_command(label="크게  (Alt+Insert)", command=lambda: self._sub_resize(1))
        sz.add_command(label="작게  (Alt+Delete)", command=lambda: self._sub_resize(-1))
        sz.add_separator()
        sz.add_command(label="위치 되돌리기  (Alt+화살표로 옮김)", command=self._sub_move_reset,
                       state="disabled" if self._sub_pos == [0.0, 0.0] else "normal")
        m.add_cascade(label="크기·위치  (지금 %d%%)" % self._sub_size.get(), menu=sz)
        if tr is not None and tr.src:
            self._sub_enc.set(self.preview["sub_enc"].get(tr.src, ""))
            en = tk.Menu(m, tearoff=0, font=_font(9))
            for label, v in SUB_ENCODINGS:
                en.add_radiobutton(label=label, value=v, variable=self._sub_enc,
                                   command=lambda v=v: self._sub_reload(tr.src, v))
            m.add_cascade(label="글자가 깨질 때 (인코딩)", menu=en)
