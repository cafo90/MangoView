# -*- coding: utf-8 -*-
"""크게 보기의 동영상 재생."""
from __future__ import annotations

import os
import queue
import time

from tkinter import filedialog

from PIL import Image, ImageTk

from .formats import is_video
from .images import view_crop
from .player import AnimPlayer, VideoPlayer
from .speechjob import SceneReader
from .theme import ACC, HDR_DIM
from .util import _unlink, fmt_dur, safe_name


class VideoMixin:
    """크게 보기의 동영상 재생."""

    # ---- 탐색 막대의 장면 미리보기
    def _tip_hover(self, t, x):
        pv, pl = self.preview, self._player
        if pv is None:
            return
        if t is None or pl is None or pv["vdisp"] is None or not pl.duration:
            self._tip_hide()
            return
        tip, w = pv["tip"], pl.disp
        k = min(SceneReader.BOX[0] / float(w[0]), SceneReader.BOX[1] / float(w[1]))
        size = (max(2, int(w[0] * k)), max(2, int(w[1] * k)))
        if pv["tip_ph"] is None or (pv["tip_ph"].width(), pv["tip_ph"].height()) != size:
            # 장면이 오기 전에도 같은 크기로 자리를 잡아 흔들리지 않게
            pv["tip_ph"] = ImageTk.PhotoImage(Image.new("RGB", size, "#0b0c0e"))
            pv["tip_im"] = None
            tip.configure(image=pv["tip_ph"])
        pv["tip_t"] = t
        tip.configure(text=fmt_dur(t))
        f, s = pv["frame"], pv["vseek"]
        half = tip.winfo_reqwidth() // 2 + 6
        cx = s.winfo_rootx() - f.winfo_rootx() + x
        tip.place(x=max(half, min(f.winfo_width() - half, cx)),
                  y=pv["vbar"].winfo_rooty() - f.winfo_rooty() - 4, anchor="s")
        tip.lift()
        self._tip_tick()

    def _tip_hide(self):
        pv = self.preview
        if pv is not None and pv["tip_t"] is not None:
            pv["tip_t"] = None
            pv["tip"].place_forget()

    def _tip_tick(self):
        """부탁한 장면이 다 되었으면 붙인다."""
        pv, pl = self.preview, self._player
        if pv is None or pl is None or pv["tip_t"] is None:
            return
        sc = pl.scenes()
        im = sc and sc.peek(pv["tip_t"])
        if im is not None and im is not pv["tip_im"]:
            pv["tip_im"] = im
            ph = pv["tip_ph"]
            ph.paste(im if im.size == (ph.width(), ph.height())
                     else im.resize((ph.width(), ph.height())))

    # ---- 지금 장면 저장
    def _shot_folder(self):
        """장면을 둘 폴더. 처음에는 묻고, 고른 곳을 기억한다."""
        pics = os.path.join(os.path.expanduser("~"), "Pictures")
        d = filedialog.askdirectory(
            parent=self.root, mustexist=True, title="장면을 저장할 폴더 선택 (다음부터는 묻지 않습니다)",
            initialdir=self._shot_dir or (pics if os.path.isdir(pics) else None))
        if d:
            self._shot_dir = os.path.normpath(d)
            self._state_deb()
        return bool(d)

    def _shot_save(self):
        """화면에 보이는 장면을 원래 크기의 PNG로."""
        pl, pv = self._player, self.preview
        if pl is None or pv is None or pv["vdisp"] is None:
            return
        t, rec, op = pl.shown_t, pv["rec"], self._rot.get(pv["rec"].name)
        if not os.path.isdir(self._shot_dir or "") and not self._shot_folder():
            return
        sc = pl.scenes()
        if sc is None or pl is not self._player:
            return                     # 폴더를 고르는 동안 닫혔음
        ms = int(round(t * 1000))
        stem = "%s %d-%02d-%02d.%03d" % (
            safe_name(os.path.splitext(rec.fname)[0])[:120], ms // 3600000,
            ms // 60000 % 60, ms // 1000 % 60, ms % 1000)
        p, n = os.path.join(self._shot_dir, stem + ".png"), 1
        while True:
            try:
                open(p, "xb").close()      # 이름을 먼저 차지한다 (예전 것을 덮지 않게)
                break
            except FileExistsError:
                n += 1
                p = os.path.join(self._shot_dir, "%s (%d).png" % (stem, n))
            except OSError as exc:
                self._pv_toast("저장 실패: %s" % exc, 4000)
                self._shot_dir = ""        # 다음에 다시 고르게
                return

        def done(err):
            if err:
                _unlink(p)
            self.events.put(("toast", "장면 저장 실패: %s" % err if err
                             else "장면을 저장했습니다: %s" % p))
        sc.shot(t, p, op, done)

    # ---- 동영상 재생
    def _v_open(self, rec):
        """미리보기 대상이 바뀜: 이전 재생을 멈추고, 동영상이면 잠시 뒤 재생 시작
        (화살표로 빠르게 넘길 때 지나가는 동영상은 열지 않는다)."""
        self._v_stop()
        pv = self.preview
        pv["vdisp"] = None
        pv.update(sub_pick=None, sub_enc={}, sp_note="", cue=self._cue_new())
        if is_video(rec):
            pv["sbox"].configure(width=1)
            pv["sub_st"] = None
            self._sub_row(True)
            pv["rot"].pack_forget()    # 동영상은 회전할 수 없다
        else:
            pv["rot"].pack(side="right", before=pv["exif_btn"])
        self._pv_chrome()
        go, self._v_from = self._v_from, None
        if not is_video(rec):
            return
        start, resumed = 0.0, False
        if go and go[0] == rec.name:
            start = go[1]
        elif self._ss is None:         # 슬라이드쇼는 처음부터
            p = self._vpos_get(rec)
            start, resumed = (p[0], True) if p else (0.0, False)
        pv["vseek"].set_range(0, rec.exif.get("duration") or 1)
        pv["vseek"].set(start)
        pv["vnote"].configure(text="")
        self._v_sync_mute()
        self._v_time(start, rec.exif.get("duration"))
        self._v_after = self.root.after(150, self._v_start, rec, start, resumed)

    GPU_LABEL = "비디오카드로 동영상 재생 (끄면 CPU)"

    def _gpu_apply(self):
        """'비디오카드로 재생'을 바꿨다: 저장하고, 재생 중이면 그 자리에서 바꾼다."""
        self._save_state()
        on, pl = self._gpu_var.get(), self._player
        if pl is not None:
            self._gpu_say = True       # 실제로 어디서 푸는지는 첫 장면이 나와야 안다
            pl.set_gpu(on)
        else:
            self.status("동영상을 %s로 재생합니다" % ("비디오카드" if on else "CPU"))

    def _v_start(self, rec, start=0.0, resumed=False):
        self._v_after = None
        pv = self.preview
        if pv is None or pv["rec"] is not rec:
            return
        if self._zip_del:          # 지금 zip을 열면 삭제한 zip으로 바꿀 수 없다
            return
        cv = pv["canvas"]
        size = pv.get("vsize") or (max(60, cv.winfo_width()),
                                   max(60, cv.winfo_height()))
        self._player = VideoPlayer(rec, self.zip_path,
                                   self.extract_dir if self.extracted else None,
                                   size, 0.0 if self._muted else self._vol,
                                   start=start, gpu=self._gpu_var.get())
        self._player.keep_pos = self._ss is None
        if self._batch is not None:
            self._batch.leave(self._player.key)
        pv["vnoted"] = time.monotonic()
        self._player.start()
        if resumed:
            self._pv_toast("%s부터 이어 봅니다   (0: 처음부터)"
                           % fmt_dur(start), 3000)
        self._v_tick()

    def _anim_start(self, rec, im):
        """움직이는 이미지면 장면 넘기기를 시작한다."""
        if not im.info.get("anim") or self._anim is not None:
            return
        self._anim = AnimPlayer(rec, self.zip_path,
                                self.extract_dir if self.extracted else None,
                                (self.mem_mb << 20) * 15 // 100)
        with self._pv_cv:
            self._pv_trim()
        self._anim.start()
        self._anim_tick()

    def _anim_tick(self):
        self._anim_after = None
        an, pv = self._anim, self.preview
        if an is None or pv is None:
            return
        now = time.monotonic()
        if not an.paused and now >= an.due:
            try:
                im, sec = an.q.get_nowait()
            except queue.Empty:
                pass
            else:
                # 밀리면 따라잡으려 하지 않고 지금부터 다시 센다
                an.due = (an.due if now - an.due < 0.1 else now) + sec
                pv["pil"], pv["tmp"] = im, False
                if not self._v_paste(self._pv_src()):
                    self._render_preview(strip=False)
        wait = int((an.due - time.monotonic()) * 1000)
        self._anim_after = self.root.after(max(5, min(100, wait)),
                                           self._anim_tick)

    def _v_stop(self):
        if self._anim_after is not None:
            self.root.after_cancel(self._anim_after)
            self._anim_after = None
        if self._anim is not None:
            self._anim.stop()
            self._anim = None
        if self._v_after is not None:
            self.root.after_cancel(self._v_after)
            self._v_after = None
        self._tip_hide()
        pl, self._player = self._player, None
        if pl is not None:
            self._vpos_note(pl)        # 멈추면 시계도 사라지므로 먼저
            pl.stop()
            self._old_player = pl

    def _v_tick(self):
        """프레임 표시 루프 (_poll의 80ms보다 촘촘해야 부드럽다)."""
        self._v_after = None
        pl, pv = self._player, self.preview
        if pl is None or pv is None:
            return
        self._v_after = self.root.after(50, self._v_tick)      # 아래에서 오류가 나도 이어지게
        if pl.error:
            self._v_stop()
            pv["err"] = pl.error
            pv["vplay"].configure(text="▶")
            self.status("재생 실패: %s" % pl.error)
            self._render_preview()
            return
        if self._gpu_say and pl.gpu_on is not None:
            self._gpu_say = False
            self._pv_toast("비디오카드로 재생합니다" if pl.gpu_on
                           else "CPU로 재생합니다" if not self._gpu_var.get()
                           else "이 영상은 비디오카드로 풀 수 없어 CPU로 재생합니다", 3000)
        im = pl.take_frame()
        first = im is not None and pv["vdisp"] is None
        if im is not None:
            pv["pil"], pv["tmp"], pv["vdisp"] = im, True, pl.disp
            if first or not self._v_paste(im):
                self._render_preview()
        if pv["vdisp"] is None:        # 첫 장면이 나오기 전
            u = pl.unzip
            pv["vnote"].configure(text="여는 중…" if u is None
                                  else "압축 푸는 중 %d%%" % (u * 100))
        elif first:
            pv["vnote"].configure(text="")
        if pv["vdisp"] is not None:
            self._speech_tick(pl, pv)
        self._cue_tick()
        self._sub_draw()
        self._sub_row()
        if pl.paused != pv.get("vpaused"):
            pv["vpaused"] = pl.paused
            pv["vplay"].configure(text="▶" if pl.paused else "❚❚")
            pv["canvas"].itemconfigure(
                "vplay", state="normal" if pl.paused else "hidden")
        if pl.audio_error and not pv["vnote"].cget("text"):
            pv["vnote"].configure(text="소리 장치 없음")
        if time.monotonic() - pv["vnoted"] > 15:   # 갑자기 꺼져도 조금만 잃게
            pv["vnoted"] = time.monotonic()
            self._vpos_note(pl)
        self._tip_tick()
        if not pv["vseek"].dragging:
            t, now = pl.position(), time.monotonic()
            if now - pv.get("vsync", 0) > 0.1:
                pv["vsync"] = now
                if pl.duration and pv["vseek"].hi != pl.duration:
                    pv["vseek"].set_range(0, pl.duration)
                if pl.duration:
                    pv["vseek"].set(t)
                self._v_time(t, pl.duration)
        # 다음 확인이 밀려 있으면 Tk가 그리기를 뒤로 미루므로 여기서 바로 그린다
        self.root.update_idletasks()
        if self._player is not pl or self.preview is not pv:
            return
        # Tk 타이머는 약 15ms 단위라 60fps를 놓친다: 재생 중에는 짧게 쉬며 프레임 시각에 맞춘다
        if not pl.paused:
            time.sleep(pl.frame_wait(0.003))
        self.root.after_cancel(self._v_after)
        self._v_after = self.root.after(10 if pl.paused else 1, self._v_tick)

    def _v_time(self, t, dur):
        tx = "%s / %s" % (fmt_dur(t), fmt_dur(dur) if dur else "--:--")
        lb = self.preview["vtime"]
        if lb.cget("text") != tx:
            lb.configure(text=tx)

    def _v_paste(self, im):
        """화면을 다시 그리지 않고 사진 내용만 교체. 할 수 없으면 False."""
        pv = self.preview
        geo, ph = pv.get("geo"), pv.get("photo")
        if not geo or ph is None:
            return False
        shown = view_crop(im, geo, Image.BILINEAR)
        if (ph.width(), ph.height()) != shown.size:
            return False
        ph.paste(shown)
        pv["pkey"] = (im, geo, Image.BILINEAR)
        return True

    def _v_toggle(self):
        pl = self._player
        if self.preview is None:
            return
        if pl is not None:
            pl.set_paused(not pl.paused)
        elif self._ss is not None:
            self._ss.update(paused=not self._ss["paused"], t=None)
            self._render_preview(strip=False)
        elif self._anim is not None:
            self._anim.paused = not self._anim.paused

    def _v_skip(self, d):
        pl = self._player
        if self.preview is not None and pl is not None:
            pl.seek(pl.position() + d)
            self._cue_follow()
            self._pv_toast("%s %d초   %s" % ("▶▶" if d > 0 else "◀◀", abs(d),
                                            fmt_dur(pl.position())))

    def _v_drag(self, t):
        pl = self._player
        if pl is None or not pl.duration:
            return
        self._v_time(t, pl.duration)
        if pl.ready():             # 앞선 탐색의 장면이 나온 뒤에만 (끌면 따라오게)
            pl.seek(t)

    def _v_release(self, t):
        if self._player is not None and self._player.duration:
            self._player.seek(t)

    def _v_volume(self, v):
        self._vol, self._muted = v, False
        self._v_sync_mute()
        self._state_deb()

    def _v_mute(self):
        self._muted = not self._muted
        self._v_sync_mute()
        self._state_deb()

    def _v_sync_mute(self):
        off = self._muted or self._vol <= 0
        self.preview["vmute"].configure(text="음소거" if off else "소리")
        self.preview["vmute"].set_colors(fg=ACC if off else HDR_DIM)
        if self._player is not None:
            self._player.set_volume(0.0 if self._muted else self._vol)
