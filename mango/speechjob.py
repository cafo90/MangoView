# -*- coding: utf-8 -*-
"""재생 중인 동영상의 음성 인식, 영상에 든 자막과 장면 읽기."""
from __future__ import annotations

import hashlib
import os
import threading
import time
from collections import OrderedDict

from . import config, formats
from .config import _load_json, _save_json, dbg
from .images import orient_image
from .sources import src_abs
from .speech import (
    SPEECH, SPEECH_AHEAD, SPEECH_FIRST, SPEECH_KEEP, SPEECH_MB, SPEECH_SR, SPEECH_WIN)
from .subs import LANG_NAMES, read_sub_packet, SubTrack
from .util import _unlink
from .video import _disp_size, _video_stream, AudioConv, frame_image, open_video, SEEK_BACK


def video_key(rec, src) -> str:
    """동영상마다 다른 저장 이름 (파일이 바뀌면 달라진다)."""
    k = "%s|%s|%d|%d" % (src_abs(src), rec.name, rec.size, int(rec.mtime))
    return hashlib.sha1(k.encode("utf-8", "replace")).hexdigest()[:20]


def save_capped(path, obj):
    """저장하고, 같은 폴더의 오래된 것은 SPEECH_KEEP개만 남긴다."""
    d = os.path.dirname(path)
    try:
        os.makedirs(d, exist_ok=True)
        _save_json(path, obj)
        old = sorted((os.path.join(d, n) for n in os.listdir(d)), key=os.path.getmtime)
        for p in old[:-SPEECH_KEEP]:
            _unlink(p)
    except OSError as exc:
        dbg("save FAIL %s" % exc)


class SpeechData:
    """동영상 하나를 알아들은 결과와 이미 들은 구간. 디스크에 남겨 다음에 다시 쓴다."""
    on_save = None                 # 저장한 뒤 부른다 (저장한 스레드에서)

    def __init__(self, rec, src, lang="", fresh=False):
        self.path = os.path.join(config.SPEECH_DIR, video_key(rec, src) + ".json")
        self.want = lang           # 사용자가 정한 언어 (빈 값: 자동)
        self.lang = lang           # 정해졌거나 알아낸 언어
        self.done = []             # 들은 구간 [(시작, 끝)] 순서대로, 겹치지 않게
        self.dirty = False
        self._lock = threading.Lock()
        self.track = SubTrack("speech", "음성 인식")
        self.track.rank = (4, False, False)      # 다른 자막이 있으면 그쪽이 먼저
        d = {} if fresh else _load_json(self.path, {})
        try:
            if d.get("model") in SPEECH_MB:
                for a, b, tx in d["cues"]:
                    self.track.add(float(a), float(b), str(tx))
                self.done = [(float(a), float(b)) for a, b in d["done"]]
                self.want, self.lang = str(d["want"]), str(d["lang"])
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            dbg("speech cache FAIL %s" % exc)
        self._label()

    def _label(self):
        self.track.lang = self.lang
        self.track.label = "음성 인식" + (
            " · " + LANG_NAMES[self.lang] if self.lang in LANG_NAMES else "")

    def full(self, dur) -> bool:
        """끝까지 다 들었는지."""
        return bool(dur) and self.gap(0.0)[0] >= dur - 0.5

    def part(self, dur) -> float:
        """영상 가운데 들은 비율."""
        return min(1.0, sum(b - a for a, b in list(self.done)) / dur) if dur else 0.0

    def heard(self, t) -> bool:
        return any(a <= t < b for a, b in list(self.done))

    def gap(self, t):
        """t부터 아직 듣지 않은 첫 자리와, 그 뒤 이미 들은 구간이 시작하는 자리."""
        with self._lock:
            for a, b in self.done:
                if a - 0.5 <= t < b:
                    t = b
                elif a > t:
                    return t, a
        return t, float("inf")

    def put(self, t0, t1, cues, lang=""):
        for c in cues:
            self.track.add(*c)
        with self._lock:
            out = []
            for a, b in sorted(self.done + [(t0, t1)]):
                if out and a <= out[-1][1] + 0.5:
                    out[-1] = (out[-1][0], max(b, out[-1][1]))
                else:
                    out.append((a, b))
            self.done, self.dirty = out, True
            if lang:
                self.lang = lang
                self._label()

    def save(self):
        with self._lock:
            if not self.dirty:
                return
            self.dirty = False
            d = {"model": SPEECH.model, "want": self.want, "lang": self.lang,
                 "done": self.done, "cues": self.track.cues()}
        save_capped(self.path, d)
        if SpeechData.on_save:
            SpeechData.on_save()


class SideReader(threading.Thread):
    """재생 중인 동영상을 따로 열어 앞부분을 읽는 스레드."""

    def __init__(self, player):
        super().__init__(daemon=True)
        self.pl = player
        self._quit = threading.Event()
        self._alock = threading.Lock()     # 파일을 쓰거나 닫는 동안
        self._c = self._done = self._it = None

    def _open(self):
        """_alock 안에서 부른다."""
        if self._c is None:
            if self.pl.media:      # 재생용으로 푼 임시 파일도 함께 쓴다
                self._c = formats.av.open(self.pl.media)
                self._done = self._c.close
            else:
                self._c, self._done = open_video(self.pl.rec, self.pl.src,
                                                 stop=self._quit.is_set)
        return self._c

    def release(self):
        """파일을 놓는다 (하던 계산이 끝나기를 기다리지 않는다)."""
        self._quit.set()
        with self._alock:
            done, self._done, self._it = self._done, None, None
            if done:
                done()


class SubScan(SideReader):
    """영상에 든 글자 자막을 처음부터 끝까지 읽어 SubTrack들을 채운다 (대사 목록용).
    재생과 디스크를 나눠 쓰므로 조금씩 읽고 쉰다."""

    def __init__(self, player):
        super().__init__(player)
        self.part = 0.0            # 읽은 비율
        self.error = False

    def run(self):
        pl = self.pl
        try:
            with self._alock:
                if self._quit.is_set():
                    return
                c = self._open()
                tracks = {int(t.key[3:]): t for t in pl.subs if t.key.startswith("in:")}
                start = (c.start_time or 0) / 1e6
                if "mp4" in c.format.name:     # 색인이 있어 자막 자리만 골라 읽을 수 있다
                    for st in c.streams:
                        if st.index not in tracks:
                            st.discard = 48        # AVDISCARD_ALL
                # 그 밖에는 영상도 함께 훑어야 자막이 드문 곳에서 오래 붙잡히지 않는다
                it = c.demux()
            while not self._quit.is_set():
                if pl.hold is not None and pl.hold():
                    self._quit.wait(0.2)
                    continue
                with self._alock:
                    t0 = time.monotonic()
                    while not self._quit.is_set() and time.monotonic() - t0 < 0.02:
                        pkt = next(it, None)
                        if pkt is None:
                            for t in tracks.values():
                                t.whole = True
                            return
                        if pkt.pts is None:
                            continue
                        if pkt.stream.index in tracks:
                            read_sub_packet(pkt, tracks[pkt.stream.index], start)
                        if pl.duration:
                            self.part = max(self.part, min(1.0, (
                                float(pkt.pts * pkt.time_base) - start) / pl.duration))
                # 재생 중에는 양보하고, 재생이 밀리면 더 오래 쉰다
                self._quit.wait(0.001 if pl.paused else 0.02 if len(pl._frames) > 2 else 0.1)
        except Exception as exc:
            if not self._quit.is_set():
                self.error = True
                dbg("sub scan all FAIL %s" % exc)
        finally:
            self.release()


class SceneReader(SideReader):
    """탐색 막대 위에 띄울 작은 장면을 만들고, 지금 장면을 원래 크기로 저장한다.
    장면은 마지막으로 부탁한 것만 만든다."""
    BOX = (208, 156)
    KEEP = 150                 # 기억해 둘 장면 수
    LOOK = 0.12                # 키프레임부터 그 자리까지 찾아가는 데 쓸 시간(초)

    def __init__(self, player):
        super().__init__(player)
        self._wcv = threading.Condition()
        self._want = None
        self._shots = []
        self._made = OrderedDict()
        self._busy = None          # 만드는 중인 장면
        self._bad = set()          # 만들 수 없었던 장면

    def _key(self, t):
        return round(t / max(0.5, self.pl.duration / 400.0))

    def peek(self, t):
        """t의 장면. 아직 없으면 만들어 달라고 하고 None."""
        with self._wcv:
            k = self._key(t)
            im = self._made.get(k)
            if im is None and self._busy != k and k not in self._bad:
                self._want = t
                self._wcv.notify()
            elif im is not None:
                self._want = None
            return im

    def shot(self, t, path, op, done):
        """t에 나온 장면을 path에 PNG로 저장하고 done(오류 또는 None)을 부른다."""
        with self._wcv:
            self._shots.append((t, path, op, done))
            self._wcv.notify()

    def release(self):
        self._quit.set()
        with self._wcv:
            self._wcv.notify()
        super().release()

    def run(self):
        try:
            while not self._quit.is_set():
                with self._wcv:
                    if not self._shots and self._want is None:
                        self._wcv.wait(1.0)
                        continue
                    job = self._shots.pop(0) if self._shots else None
                    t = None
                    if job is None:
                        t, self._want = self._want, None
                        self._busy = self._key(t)
                if job is not None:
                    self._save(*job)
                    continue
                try:
                    im = self._scene(t)
                except (formats.av.error.FFmpegError, OSError, ValueError) as exc:
                    dbg("scene FAIL %.1f %s" % (t, exc))
                    im = None
                with self._wcv:
                    self._busy = None
                    if im is None:
                        self._bad.add(self._key(t))
                        continue
                    self._made[self._key(t)] = im
                    while len(self._made) > self.KEEP:
                        self._made.popitem(last=False)
        except Exception as exc:
            dbg("scene thread FAIL %r" % exc)
        finally:
            self.release()
            for job in self._shots:
                job[3]("동영상이 닫혔습니다")

    def _find(self, t, limit=None, newer=False):
        """t에 나오는 프레임 (앞의 키프레임부터 찾아간다). _alock 안에서 부른다."""
        c = self._open()
        vs = _video_stream(c)
        start = (c.start_time or 0) / 1e6
        end, best = time.monotonic() + (limit or 1e9), None
        for back in (0.0,) + SEEK_BACK:
            c.seek(int((max(0.0, t - back) + start) * 1e6))
            f, late = None, False
            for g in c.decode(vs):
                over = g.time is not None and g.time - start > t + 0.0005
                if f is not None and over:
                    break          # 지나쳤다: 바로 앞의 것이 t에 나오는 장면
                f, late = g, over
                if late or limit and (time.monotonic() > end
                                      or newer and self._want is not None):
                    break
            best = f or best
            if f is not None and not late or t <= back or self._quit.is_set():
                break
        if best is None:
            raise ValueError("장면이 없습니다")
        return best, _disp_size(vs, best.width, best.height, best.rotation)

    def _scene(self, t):
        with self._alock:
            if self._quit.is_set():
                return None
            f, (w, h) = self._find(t, self.LOOK, True)
            k = min(self.BOX[0] / float(w), self.BOX[1] / float(h))
            return frame_image(f, (w * k, h * k), f.rotation)

    def _save(self, t, path, op, done):
        err = None
        try:
            with self._alock:
                if self._quit.is_set():
                    raise ValueError("동영상이 닫혔습니다")
                f, size = self._find(t)
                im = frame_image(f, size, f.rotation)
            if op:
                im = orient_image(im, op)
            try:
                im.save(path, "PNG", compress_level=4)
            except BaseException:
                _unlink(path)
                raise
        except Exception as exc:
            err = str(exc) or type(exc).__name__
        done(err)


class SpeechWorker(SideReader):
    """재생 위치보다 앞선 소리를 듣고 SpeechData를 채운다."""

    def __init__(self, player, data, whole=False):
        super().__init__(player)
        self.data = data
        self.whole = whole         # 앞부분만이 아니라 끝까지
        self.note = "음성 모델 준비 중…"
        self.error = None
        self.idle = False          # 들을 만큼 들어 쉬는 중
    # ---- 소리 읽기
    def _read(self, t, sec):
        """t부터 sec초의 소리 (끝이면 짧다). 그만두는 중이면 None."""
        import numpy as np
        with self._alock:
            if self._quit.is_set():
                return None
            c = self._open()
            self._st = c.streams.best("audio")
            self._start = (c.start_time or 0) / 1e6
            end = self._t0 + len(self._buf) / SPEECH_SR if self._it else 0
            if self._it is None or t < self._t0 - 0.01 or t > end + 5:
                self._c.seek(int((t + self._start) * 1e6))
                self._it = self._frames()
                self._buf, self._t0 = np.zeros(0, np.float32), None
            parts, n = [self._buf], len(self._buf)
            while self._t0 is None or self._t0 + n / SPEECH_SR < t + sec:
                if self._quit.is_set():
                    return None
                got = next(self._it, None)
                if got is None:
                    break
                ft, x = got
                if self._t0 is None:
                    self._t0 = ft
                d = int((ft - self._t0) * SPEECH_SR) - n
                if d > SPEECH_SR // 25:          # 빈틈은 무음으로
                    parts.append(np.zeros(min(d, 600 * SPEECH_SR), np.float32))
                    n += len(parts[-1])
                elif d < -SPEECH_SR // 25:       # 겹침은 잘라 냄
                    x = x[-d:]
                parts.append(x)
                n += len(x)
                if n > 60 * SPEECH_SR and self._t0 + n / SPEECH_SR < t:
                    parts, self._t0, n = [], self._t0 + n / SPEECH_SR, 0
            buf = np.concatenate(parts) if parts else np.zeros(0, np.float32)
            if self._t0 is None:
                self._t0 = t
            k = max(0, min(len(buf), int((t - self._t0) * SPEECH_SR)))
            self._buf, self._t0 = buf[k:], self._t0 + k / SPEECH_SR
            lead = int(max(0.0, self._t0 - t) * SPEECH_SR)   # 소리가 늦게 시작함
            out = self._buf[:max(0, int(sec * SPEECH_SR) - lead)]
            return np.concatenate([np.zeros(min(lead, int(sec * SPEECH_SR)),
                                            np.float32), out]) if lead else out

    def _frames(self):
        import numpy as np
        rs = AudioConv("s16", "mono", SPEECH_SR)
        for pkt in self._c.demux(self._st):
            try:
                frames = pkt.decode()
            except formats.av.error.FFmpegError:
                continue
            for f in frames:
                t = f.time
                if t is None:
                    continue
                for r in rs.resample(f):
                    x = np.frombuffer(bytes(r.planes[0])[:r.samples * 2], np.int16)
                    yield t - self._start, x.astype(np.float32) / 32768.0
                    t += len(x) / SPEECH_SR

    # ---- 듣기
    def run(self):
        SPEECH.enter()
        try:
            SPEECH.prepare(lambda s: setattr(self, "note", s))
            self.note = None
            self._listen()
        except Exception as exc:
            if not self._quit.is_set():
                import traceback
                dbg("speech FAIL %s" % traceback.format_exc())
                self.error = str(exc) or type(exc).__name__
        finally:
            self.release()
            self.data.save()
            SPEECH.leave()

    def _next(self, pos, dur):
        """다음에 들을 (시작, 들을 수 있는 끝). 지금은 없으면 None."""
        data = self.data
        t, limit = data.gap(pos)
        if t == pos:               # 처음이거나 탐색한 자리: 하던 말부터 듣게 조금 앞에서
            t = max([0.0, pos - 2.0] + [b for _a, b in data.done if b <= pos])
        if t < dur - 0.3 and (self.whole or t < pos + SPEECH_AHEAD):
            return t, min(limit, dur)
        if self.whole:             # 뒤를 다 들었으면 건너뛴 앞부분
            t, limit = data.gap(0.0)
            if t < dur - 0.3:
                return t, min(limit, dur)
        return None

    def _listen(self):
        data, sec, saved, prev = self.data, SPEECH_FIRST, time.monotonic(), None
        guess = ""                 # 두 번 이어서 같은 언어로 들려야 그 언어로 정한다
        while not self._quit.is_set():
            dur = self.pl.duration or float("inf")
            job = self._next(self.pl.position(), dur)
            self.idle = job is None
            if job is None or time.monotonic() - saved > 30:
                data.save()
                saved = time.monotonic()
            if job is None or self.pl.hold is not None and self.pl.hold():
                self._quit.wait(0.2)
                continue
            t, limit = job
            tw = self.pl.trans
            if tw is not None and tw.urgent and t > self.pl.position() + 40:
                self._quit.wait(0.1)   # 급한 번역이 있으면 GPU를 양보한다
                continue
            if t != prev:
                sec = SPEECH_FIRST
            want = min(sec, max(0.5, limit - t))
            audio = self._read(t, want)
            if audio is None:
                return
            n = len(audio) / float(SPEECH_SR)
            eof = n < want - 0.1
            got = SPEECH.transcribe(audio, data.lang, self._quit.is_set) \
                if n >= 0.3 else (data.lang, False, [])
            if got is None:
                return
            lang, sure, cues = got
            end = t + n
            if cues and not eof and end < limit - 0.1 and cues[-1][1] > n - 1.0:
                # 말하는 도중에 잘렸다: 그 말은 다음 번에 처음부터 다시 듣는다
                if cues[-1][0] > 1.0:
                    end = t + cues.pop()[0]
                elif sec < SPEECH_WIN:
                    sec, prev = SPEECH_WIN, t
                    continue
            if eof:
                end = dur if dur < float("inf") else end + 3600
            agreed = sure and cues and lang == guess
            if sure and cues:
                guess = lang
            data.put(t, end, [(t + a, t + b, x) for a, b, x in cues],
                     lang if agreed else "")
            sec, prev = SPEECH_WIN, data.gap(t)[0]
