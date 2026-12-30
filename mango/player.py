# -*- coding: utf-8 -*-
"""동영상과 움직이는 그림 재생."""
from __future__ import annotations

import io
import os
import queue
import threading
import time

from PIL import Image, ImageOps

from . import config, formats
from .config import dbg
from .speechjob import SceneReader, SpeechData, SpeechWorker, SubScan, video_key
from .subs import (
    LANG_NAMES, parse_sub, read_sidecars, read_sub_packet, sub_lang, SUB_TEXT_CODECS, SubTrack)
from .thumbs import read_rec_bytes
from .translate import TransData, TransWorker
from .video import (
    _awake_time, _disp_size, _video_dur, _video_stream, AudioConv, av_open, frame_image,
    open_video, SEEK_BACK, WaveOut)


class VideoPlayer(threading.Thread):
    """동영상 하나를 재생한다. 디코딩/소리는 이 스레드가, 그리기는 UI가 맡는다.

    UI는 take_frame()으로 '지금 보여 줄' 프레임만 가져간다. 소리가 있으면 소리의
    재생 위치가 시계가 되고, 없거나 먼저 끝나면 실제 시간으로 이어 간다."""
    MAX_BYTES = 160 * 2 ** 20   # 미리 만들어 둘 프레임 한도
    AHEAD = 6                   # 평소 미리 만들어 둘 프레임 수

    def __init__(self, rec, src, extract_dir, size, volume=1.0, paused=False,
                 start=0.0, gpu=False):
        super().__init__(daemon=True)
        self.rec, self.src, self.extract_dir = rec, src, extract_dir
        self.key = video_key(rec, src)
        self.gpu = gpu          # 비디오카드로 풀지 (재생 중에도 set_gpu로 바꾼다)
        self.gpu_on = None      # 실제로 비디오카드가 풀고 있는지 (첫 장면 전에는 None)
        self.keep_pos = True    # 보던 곳을 기억할지 (슬라이드쇼로 튼 것은 아님)
        self.size = size        # 화면 표시 상한 (w, h): UI가 바꾼다
        self.paused = paused
        self.error = None
        self.audio_error = None
        self.duration = float(rec.exif.get("duration") or 0)
        self.disp = None        # 실제 표시 비율 (w, h)
        self.ended = False
        self.unzip = None       # 압축 푸는 중이면 진행률 0~1
        self._vol = volume
        self._quit = threading.Event()
        self._cv = threading.Condition(threading.RLock())
        self._frames = []       # [(시각, 이미지)]
        self._fbytes = 0
        self._last_t = 0.0
        self._seek = start or None     # 이어 볼 자리부터
        self._target = 0.0
        self._eof = False
        self._primed = False
        self._show_now = True   # 시작/탐색 직후 첫 프레임은 시계와 무관하게 표시
        self._pos = 0.0         # 멈춰 있을 때의 위치
        self._anchor = None     # (영상 시각, 실제 시각): 소리 없는 시계
        self._dev = None
        self._dev_bad = None    # 소리 장치가 멎었거나 사라졌으면 그 까닭
        self._dev_seen = (0.0, 0.0)    # (재생을 마친 길이, 그것이 마지막으로 바뀐 때)
        self._dev_redo = -1e9   # 장치를 마지막으로 다시 연 때
        self._abuf = bytearray()
        self._abase = None      # 장치 위치 0에 해당하는 영상 시각
        self._anext = 0.0       # 다음에 이어 붙일 소리의 시각
        self.subs = []          # [SubTrack] (바꿀 때는 새 목록으로 교체)
        self.sub_files = {}     # 이름 -> (언어, 내용)
        self.sub_bitmap = False # 지원하지 않는 그림 자막이 들어 있는지
        self.side_done = False  # 옆의 자막 파일을 다 찾아봤는지
        self.has_audio = False
        self.media = None       # 연 파일 경로 (zip 안을 바로 읽는 중이면 None)
        self.shown_t = 0.0      # 화면에 나온 장면의 시각
        self.scene = None       # 탐색 막대의 SceneReader
        self.scan = None        # 영상에 든 자막을 끝까지 읽는 SubScan
        self.hold = None        # 음성 인식/번역을 잠시 미뤄야 하는지 묻는 함수 (SubBatch)
        self.speech = None      # 듣는 중인 SpeechWorker
        self.speech_data = None
        self.looked = False     # 전에 끝까지 알아들은 결과가 있는지 찾아봤는지
        self.trans = None       # 번역 중인 TransWorker
        self.trans_data = None

    # ---- UI에서 부르는 것들
    def stop(self):
        with self._cv:
            self._quit.set()
            self._abuf.clear()
            if self._dev is not None:
                self._dev.reset()      # 소리는 즉시 멈춘다
            self._frames.clear()
            self._cv.notify_all()

    def seek(self, t):
        with self._cv:
            if self.duration:
                t = min(t, self.duration)
            self._seek = max(0.0, t)
            self._cv.notify_all()

    def set_gpu(self, on):
        """푸는 곳을 바꾼다: 재생 스레드가 지금 자리에서 다시 연다."""
        with self._cv:
            if on != self.gpu:
                self.gpu, self.gpu_on = on, None
                self._cv.notify_all()

    def ready(self):
        """마지막 탐색의 첫 장면까지 표시했는지."""
        with self._cv:
            return self._seek is None and not self._show_now

    def set_paused(self, on):
        with self._cv:
            if on == self.paused:
                return
            if not on and self.ended and self._seek is None:
                self.seek(0.0)
            self._pos = self._clock()
            self.paused = on
            self._anchor = None if on else (self._pos, _awake_time())
            if self._dev is not None:
                (self._dev.pause if on else self._dev.resume)()
            self._cv.notify_all()

    def set_volume(self, v):
        with self._cv:
            self._vol = v
            if self._dev is not None:
                self._dev.volume(v)

    def add_sub_file(self, name, lang, data, enc=""):
        """자막 파일을 넣는다 (같은 이름이면 다시 읽어 교체). 넣은 SubTrack 목록."""
        new = parse_sub(name, data, enc, lang)
        with self._cv:
            self.sub_files[name] = (lang, data)
            self.subs = [t for t in self.subs if t.src != name] + new
        return new

    def _load_sidecars(self):
        try:
            for name, lang, data in read_sidecars(self.rec, self.src):
                if self._quit.is_set():
                    return
                self.add_sub_file(name, lang, data)
        except Exception as exc:       # 자막 때문에 재생이 멈추지 않게
            dbg("sidecar FAIL %s: %s" % (self.rec.name, exc))
        self.side_done = True

    def scenes(self):
        """SceneReader (처음 부를 때 띄운다). 닫는 중이면 None."""
        with self._cv:
            if self.scene is None and not self._quit.is_set():
                self.scene = SceneReader(self)
                self.scene.start()
            return self.scene

    def scan_subs(self):
        """영상에 든 자막을 끝까지 읽기 시작한다 (한 번만)."""
        with self._cv:
            if self.scan is None and not self._quit.is_set():
                self.scan = SubScan(self)
                self.scan.start()

    def start_speech(self, whole=False, lang=None):
        """음성 인식을 시작한다. lang을 주면 그 언어로(빈 값: 자동) 처음부터 다시."""
        self.stop_speech()
        with self._cv:
            if self._quit.is_set():
                return
            if self.speech_data is None or lang is not None:
                d = SpeechData(self.rec, self.src, lang or "", fresh=lang is not None)
                self.speech_data = d
                self.subs = [t for t in self.subs if t.key != "speech"] + [d.track]
            self.speech = SpeechWorker(self, self.speech_data, whole)
            self.speech.start()

    def saved_speech(self):
        """전에 끝까지 알아들은 자막이 있으면 다시 듣지 않고 쓴다."""
        self.looked = True
        with self._cv:
            if self.speech_data is None and os.path.isfile(
                    os.path.join(config.SPEECH_DIR, self.key + ".json")):
                d = SpeechData(self.rec, self.src)
                if d.full(self.duration) and len(d.track):
                    self.speech_data = d
                    self.subs = self.subs + [d.track]

    def stop_speech(self):
        with self._cv:
            sp, self.speech = self.speech, None
        if sp is not None:
            sp.release()               # 계산이 남았어도 파일은 바로 놓는다

    def start_trans(self, track, whole=False):
        self.stop_trans()
        with self._cv:
            if self._quit.is_set():
                return
            if self.trans_data is None:
                self.trans_data = TransData(self.rec, self.src)
            self.trans = TransWorker(self, track, self.trans_data, whole)
            self.trans.start()

    def stop_trans(self):
        with self._cv:
            tw, self.trans = self.trans, None
        if tw is not None:
            tw.release()

    def _open_subs(self, c):
        """영상에 든 글자 자막 -> {스트림 번호: (스트림, SubTrack)}"""
        out = {}
        old = {t.key: t for t in self.subs}    # 다시 연 것이면 읽어 둔 자막을 이어 쓴다
        for n, st in enumerate(c.streams.subtitles, 1):
            try:
                codec = st.codec_context.name
                if codec not in SUB_TEXT_CODECS:
                    self.sub_bitmap = True
                    continue
                lang, flags = sub_lang(st.language), int(st.disposition)
                label = " · ".join(filter(None, (
                    "내장 %d" % n, LANG_NAMES.get(lang) or st.language,
                    st.metadata.get("title"))))
                out[st.index] = (st, old.get("in:%d" % st.index) or SubTrack(
                    "in:%d" % st.index, label, lang, embedded=True,
                    default=bool(flags & 1), forced=bool(flags & 0x40)))
            except Exception as exc:   # 자막 때문에 재생이 멈추지 않게
                dbg("sub stream FAIL %s" % exc)
        with self._cv:
            self.subs = self.subs + [t for _s, t in out.values() if t.key not in old]
        return out

    def position(self):
        with self._cv:
            if self._seek is not None:
                return self._seek
            p = self._clock()
            return min(p, self.duration) if self.duration else p

    def take_frame(self):
        """지금 보여 줄 새 프레임(없으면 None). 늦은 프레임은 건너뛴다."""
        with self._cv:
            if self._seek is not None or self._quit.is_set():
                return None
            im = None
            if self._frames and self._show_now:
                self._show_now = False
                im = self._pop()
            if self._primed and not self.paused:
                now = self._clock()
                while self._frames and self._frames[0][0] <= now:
                    im = self._pop()
                if (self._eof and not self._frames and now >= self._last_t
                        and (self._abase is None or self._audio_done())):
                    self._pos = self.duration or now
                    self.ended = self.paused = True
                    self._anchor = None
            if im is not None:
                self._cv.notify_all()
            return im

    def frame_wait(self, most) -> float:
        """다음 프레임을 보여 줄 때까지 남은 시간 (길어도 most초)."""
        with self._cv:
            if self._frames and self._primed:
                return max(0.0, min(most, self._frames[0][0] - self._clock()))
        return most

    # ---- 내부 (모두 _cv 안에서)
    def _pop(self):
        self.shown_t, im = self._frames.pop(0)
        self._fbytes -= im.width * im.height * 3
        return im

    def _audio_done(self):
        return self._eof and not self._abuf and (
            self._dev is None or self._dev.pending() <= 0)

    def _clock(self):
        if not self._primed or self.paused:
            return self._pos
        if self._dev is not None and self._abase is not None:
            p = self._abase + self._dev.position()
            if not self._audio_done():
                return p
            self._abase = None         # 소리가 먼저 끝남 -> 실제 시간으로 이어 감
            self._anchor = (p, _awake_time())
        if self._anchor is None:
            return self._pos
        return self._anchor[0] + _awake_time() - self._anchor[1]

    def _buffered(self):
        n = len(self._abuf) / float(WaveOut.RATE * WaveOut.FRAME)
        return n + self._dev.pending()

    def _redo_audio(self):
        """멎었거나 사라진 소리 장치를 지금 자리에서 다시 연다 (재생 스레드에서, 잠그지 않고).
        다시 열 수 없거나 금세 또 멎으면 소리 없이 계속 재생한다."""
        now = _awake_time()
        with self._cv:
            exc, self._dev_bad = self._dev_bad, None
            self._pos = self._clock()
            dev, self._dev, self._abase = self._dev, None, None
            self._abuf.clear()
            self._anchor = None if self.paused else (self._pos, _awake_time())
        dbg("audio lost: %s" % exc)
        if dev is not None:
            dev.close()
        if now - self._dev_redo > 10:
            self._dev_redo = now
            try:
                dev = WaveOut()
                dev.volume(self._vol)
                with self._cv:
                    if self._seek is None:
                        self._seek = self._clock()
                    self._dev = dev
                return
            except OSError as e:
                exc = e
        self.audio_error = str(exc)

    def _feed(self):
        if self._dev is None or not self._primed or self._quit.is_set():
            return
        step = WaveOut.RATE // 25 * WaveOut.FRAME          # 40ms씩
        now, done = _awake_time(), self._dev.done()
        if self.paused or done != self._dev_seen[0] or self._dev.pending() <= 0:
            self._dev_seen = (done, now)
        elif now - self._dev_seen[1] > 3:
            self._dev_bad = "소리 장치가 멎었습니다"
            return
        try:
            while self._abuf and self._dev.pending() < 0.3:
                if len(self._abuf) < step and not self._eof:
                    break
                self._dev.write(bytes(self._abuf[:step]))
                del self._abuf[:step]
        except OSError as exc:
            self._dev_bad = str(exc)

    def _add_audio(self, t, data):
        """소리를 시각에 맞춰 잇는다: 빈틈은 무음으로 채우고 겹치면 잘라 낸다."""
        gap = t - self._anext
        rate, fr = WaveOut.RATE, WaveOut.FRAME
        if gap > 0.04:
            n = int(min(gap, 30.0) * rate)
            self._abuf += bytes(n * fr)
            self._anext += n / float(rate)
        elif gap < -0.04:
            data = data[int(-gap * rate) * fr:]
        self._abuf += data
        self._anext += len(data) / float(rate * fr)

    def _prime(self):
        """첫 프레임이 준비되면 시계를 출발시킨다."""
        if self._primed or not (self._frames or self._eof):
            return
        if (self._dev is not None and not self._eof
                and len(self._frames) < self.AHEAD and self._buffered() < 0.1):
            return
        self._primed = True
        self._pos = self._target
        if self._dev is not None:
            self._abase = self._target
            if self.paused:
                self._dev.pause()
        self._anchor = None if self.paused else (self._pos, _awake_time())

    def _want_more(self):
        if self._eof or self._fbytes >= self.MAX_BYTES:
            return False
        return (len(self._frames) < self.AHEAD
                or self._dev is not None and self._buffered() < 0.3)

    # ---- 재생 스레드
    def run(self):
        done = []
        # 큰 zip은 자막 찾기가 오래 걸릴 수 있어 재생과 나란히. 이 스레드가 끝나면
        # 파일을 모두 놓은 것이어야 하므로(삭제가 기다림) 아래에서 join 한다
        side = threading.Thread(target=self._load_sidecars, daemon=True)
        side.start()
        try:
            gpu = self.gpu
            c, end = open_video(self.rec, self.src, self.extract_dir,
                                self._quit.is_set,
                                lambda f: setattr(self, "unzip", f), gpu, prio=True)
            done.append(end)
            self.unzip = None
            if os.path.isfile(c.name or ""):
                self.media = c.name
            while self._play(c, gpu):  # 푸는 곳이 바뀌었다: 보던 자리에서 다시 연다
                with self._cv:
                    if self._seek is None:
                        self._seek = self._clock()
                    gpu = self.gpu
                c.close()              # 비디오카드 메모리를 바로 돌려준다
                if self.media:         # 임시 파일은 자막 읽기 등도 쓰므로 그대로 둔다
                    c = av_open(self.media, gpu)
                    done.append(c.close)
                else:
                    c, end = open_video(self.rec, self.src, self.extract_dir,
                                        self._quit.is_set, gpu=gpu, prio=True)
                    done.append(end)
        except Exception as exc:
            if not self._quit.is_set():
                dbg("player FAIL %s: %s" % (self.rec.name, exc))
                self.error = ("지원하지 않거나 손상된 형식입니다 (%s)"
                              % self.rec.ext.lstrip(".").upper()
                              if isinstance(exc, formats.av.error.InvalidDataError)
                              else str(exc))
        finally:
            with self._cv:
                self._quit.set()       # 오류로 끝나도 장면 읽기 등을 새로 시작하지 않게
                dev, self._dev = self._dev, None
                if dev is not None:
                    dev.close()
            self.stop_speech()         # 같은 파일을 쓰고 있으므로 먼저 놓게 한다
            self.stop_trans()
            for w in (self.scene, self.scan):
                if w is not None:
                    w.release()
            for end in reversed(done):
                end()
            side.join()

    def _play(self, c, gpu):
        """끝까지(멈출 때까지) 재생한다. 푸는 곳을 바꿔 다시 열어야 하면 True."""
        vs = _video_stream(c)
        vs.thread_type = "AUTO"
        aus = c.streams.best("audio")
        if aus is not None:
            self.has_audio = True
            try:
                if self.audio_error:       # 다시 열었는데 앞에서 이미 소리가 안 됐다
                    aus = None
                elif self._dev is None:
                    dev = WaveOut()
                    dev.volume(self._vol)
                    with self._cv:
                        self._dev = dev
            except OSError as exc:
                self.audio_error = str(exc)
                aus = None
        subs = self._open_subs(c)
        streams = ([vs] + ([aus] if aus is not None else [])
                   + [s for s, _t in subs.values()])
        start = (c.start_time or 0) / 1e6
        self.duration = _video_dur(c, vs) or self.duration

        def resampler():
            return AudioConv("s16", "stereo", WaveOut.RATE)

        rs = resampler()
        packets = c.demux(streams)
        last_raw, last_conv, errs, rot = None, 0.0, 0, 0
        seen = False               # 이 컨테이너에서 장면이 나왔는지
        fresh, backs = False, []   # 탐색 뒤 아직 첫 장면이 없는지, 남은 SEEK_BACK

        def push(t, f):
            nonlocal last_conv
            w, h = self.disp
            k = min(self.size[0] / float(w), self.size[1] / float(h))
            size = (w * k, h * k)
            if max(abs(a - b) for a, b in zip(size, self.size)) < 1.5:
                size = self.size       # 반올림 1픽셀 차이로 그릴 때 또 바꾸지 않게
            im = frame_image(f, size, rot)
            last_conv = time.perf_counter()
            with self._cv:
                if self._quit.is_set() or self._seek is not None:
                    return
                self._frames.append((t, im))
                self._fbytes += im.width * im.height * 3
                self._last_t = t

        def seek_before():
            """탐색이 목표를 지나쳤다: 더 앞에서부터 다시 읽는다."""
            nonlocal rs, packets
            with self._cv:
                self._abuf.clear()
                self._anext = self._target
            try:
                c.seek(int((max(0.0, self._target - backs.pop(0)) + start) * 1e6))
            except formats.av.error.FFmpegError as exc:
                dbg("seek FAIL %s" % exc)
            rs = resampler()
            packets = c.demux(streams)

        while not self._quit.is_set():
            if self.gpu != gpu:
                return True
            with self._cv:
                target, self._seek = self._seek, None
                if target is not None:
                    self._frames.clear()
                    self._fbytes = 0
                    self._abuf.clear()
                    if self._dev is not None:
                        self._dev.reset()
                    self._abase = self._anchor = None
                    self._target = self._pos = self._anext = target
                    self._last_t = target
                    self._eof = self._primed = self.ended = False
                    self._show_now = True
            if target is not None:
                try:
                    c.seek(int((target + start) * 1e6))
                except formats.av.error.FFmpegError as exc:
                    dbg("seek FAIL %s" % exc)
                rs = resampler()
                packets = c.demux(streams)
                last_raw = None
                fresh, backs = True, list(SEEK_BACK) if target > 0 else []
            if self._dev_bad:
                self._redo_audio()
                continue
            with self._cv:
                self._prime()
                self._feed()
                if self._dev_bad:
                    continue
                # 영상은 쌓였는데 소리가 없으면(늦거나 비어 있음) 무음으로 시계를 잇는다
                if (self._dev is not None and not self._eof and self._frames
                        and self._buffered() < 0.1
                        and (self._fbytes >= self.MAX_BYTES
                             or self._frames[-1][0] > self._anext + 1.0)):
                    self._add_audio(self._anext + 0.5, b"")
                    continue
                if not self._want_more():
                    if self._seek is None and not self._quit.is_set():
                        self._cv.wait(0.01)
                    continue
            try:
                pkt = next(packets)
            except (StopIteration, formats.av.error.FFmpegError):
                if fresh and backs:
                    seek_before()
                    continue
                if last_raw is not None and not self._frames and self._show_now:
                    push(*last_raw)            # 맨 끝으로 탐색: 마지막 장면
                with self._cv:
                    self._eof = True
                continue
            if pkt.stream.index in subs:
                read_sub_packet(pkt, subs[pkt.stream.index][1], start)
                continue
            try:
                frames = pkt.decode()
                errs = 0 if frames else errs
            except formats.av.error.FFmpegError:
                errs += 1
                if gpu and errs > 10:      # 비디오카드 메모리 부족 등: CPU로 이어 간다
                    dbg("hw decode FAIL %s" % self.rec.name)
                    self.set_gpu(False)
                elif errs > 200:
                    raise
                continue
            for f in frames:
                if self._quit.is_set() or self._seek is not None:
                    break
                t = (f.time - start) if f.time is not None else None
                if pkt.stream is aus:
                    for a in rs.resample(f):
                        with self._cv:
                            if self._dev is None:
                                break
                            self._add_audio(
                                self._anext if t is None else t,
                                bytes(a.planes[0])[:a.samples * WaveOut.FRAME])
                        t = None               # 나머지는 바로 이어 붙임
                    continue
                if t is None:
                    t = self._last_t + 1.0 / float(vs.average_rate or 25)
                if not seen:
                    seen, rot = True, f.rotation
                    self.disp = _disp_size(vs, f.width, f.height, rot)
                    if self.gpu == gpu:    # 비디오카드가 푼 것은 nv12/p010으로 온다
                        self.gpu_on = gpu and f.format.name.startswith(("nv", "p0"))
                if fresh and backs and t > self._target + 0.3:
                    seek_before()
                    break
                fresh = False
                if t < self._target - 0.001 and self._show_now:
                    last_raw = (t, f)          # 탐색 지점 전: 디코딩만
                    continue
                with self._cv:
                    late = (self._primed and not self.paused
                            and t < self._clock() - 0.05)
                if late and time.perf_counter() - last_conv < 0.2:
                    self._last_t = t
                    continue                   # 따라잡는 중: 변환 생략
                push(t, f)


class AnimPlayer(threading.Thread):
    """움직이는 GIF/WebP 등의 장면을 순서대로 만들어 둔다 (끝나면 처음부터 반복).
    전부 담아도 작으면 기억해 두고, 크면 몇 장씩만 만들며 계속 다시 디코딩한다."""
    KEEP_BYTES = 150 * 2 ** 20

    def __init__(self, rec, src, extract_dir, cap=KEEP_BYTES):
        super().__init__(daemon=True)
        self.rec, self.src, self.extract_dir = rec, src, extract_dir
        self.cap = min(cap, self.KEEP_BYTES)     # 기억해 둘 장면의 한도
        self.q: "queue.Queue" = queue.Queue(maxsize=3)
        self.paused = False
        self.due = 0.0             # 다음 장면을 보여 줄 시각
        self._quit = threading.Event()

    def stop(self):
        self._quit.set()

    def _put(self, item):
        while not self._quit.is_set():
            try:
                self.q.put(item, timeout=0.2)
                return
            except queue.Full:
                pass

    def run(self):
        try:
            im = Image.open(io.BytesIO(read_rec_bytes(
                self.rec, self.src, self.extract_dir, self._quit.is_set, True)))
            ori = im.getexif().get(0x0112, 1)
            keep, size, n = [], 0, im.n_frames
            while not self._quit.is_set():
                for i in range(n):
                    if self._quit.is_set():
                        return
                    im.seek(i)
                    ms = im.info.get("duration") or 0
                    fr = im.convert("RGBA")
                    if ori != 1:
                        fr.getexif()[0x0112] = ori
                        fr = ImageOps.exif_transpose(fr)
                    # 10ms 이하는 브라우저들처럼 100ms로 본다
                    item = (fr, (ms if ms > 10 else 100) / 1000.0)
                    if keep is not None:
                        size += fr.width * fr.height * 4
                        keep = keep + [item] if size <= self.cap else None
                    self._put(item)
                while keep and not self._quit.is_set():
                    for item in keep:
                        self._put(item)
        except Exception as exc:       # 손상된 파일: 나온 데까지만 보여 준다
            dbg("anim FAIL %s: %s" % (self.rec.name, exc))
