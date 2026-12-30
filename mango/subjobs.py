# -*- coding: utf-8 -*-
"""자막 한꺼번에 만들기, 자막 표시, 대사 검색."""
from __future__ import annotations

import ctypes
import os
import threading
import time
from collections import OrderedDict

from . import config, formats
from .config import _load_json, dbg
from .diag import llm_online
from .player import VideoPlayer
from .speech import SPEECH, SPEECH_MB
from .speechjob import SpeechData, video_key
from .subs import find_sidecars, parse_sub, read_sidecars, read_sub_packet, sub_names
from .translate import needs_trans, TRANS_VER, TransData
from .video import _video_dur, _video_stream, open_video


class SubBatch(threading.Thread):
    """여러 동영상의 자막을 차례로 만들어 저장해 둔다.

    재생할 때와 같은 순서로 자막을 고른다: 자막 파일이나 영상에 든 자막이 있으면 그것을,
    없으면 음성을 알아듣는다. 외국어면 번역 서버가 켜져 있을 때만 번역한다.
    보고 있는 동영상은 건드리지 않고, 재생 쪽이 음성 인식/번역을 쓰는 동안은 양보한다."""
    OFF_SEC = 15.0             # 번역 서버가 이만큼 꺼져 있으면 원문만 남기고 넘어간다

    def __init__(self, trans, player):
        super().__init__(daemon=True)
        self.trans = trans         # 번역도 할지
        self.player = player       # 지금 재생 중인 VideoPlayer를 돌려주는 함수
        self.todo = []             # [(video_key, rec, src, extract_dir)]
        self.cur = None            # 하고 있는 것
        self.results = []          # [(rec, src, "ok"/"skip"/"warn"/"fail", 설명)]
        self.note, self.frac = "준비 중", None
        self.part = None           # 지금 동영상을 한 비율 (인식과 번역을 합쳐, 모르면 None)
        # 남은 시간 어림에: 실제로 한 양(영상 초), 처음 시작한 때, 마지막으로 나아간 때
        self.did, self.t0, self.t1 = 0.0, None, None
        self.over = False
        self.stop = threading.Event()
        self._skip = threading.Event()     # 지금 것만 그만둔다
        self._again = False                # 그만둔 것을 나중에 다시 할지
        self._lock = threading.Lock()

    # ---- UI에서 부르는 것들
    def add(self, recs, src, extract_dir):
        """할 일을 더한다 -> 더한 수. 이미 끝났으면 None."""
        with self._lock:
            if self.over or self.stop.is_set():
                return None
            have = {x[0] for x in self.todo + [self.cur] if x}
            new = [x for x in ((video_key(r, src), r, src, extract_dir) for r in recs)
                   if x[0] not in have]
            self.todo += new
            return len(new)

    def total(self):
        with self._lock:
            return len(self.results) + len(self.todo) + bool(self.cur)

    def states(self, src):
        """src에서 하고 있거나 기다리는 것 {이름: (짧은 글, 하는 중인지)}: 썸네일에 표시."""
        with self._lock:
            out = {x[1].name: ("자막 대기", False) for x in self.todo if x[2] == src}
            if self.cur and self.cur[2] == src:
                out[self.cur[1].name] = ("멈추는 중" if self.stop.is_set() else self.step(), True)
        return out

    def step(self):
        f = self.frac
        return self.note + (" %d%%" % (f * 100) if f is not None else "")

    def overall(self):
        """-> (전체 가운데 한 비율, 남은 초 또는 아직 모르면 None). 영상 길이로 셈한다."""
        def sec(rec):
            return rec.exif.get("duration") or 60.0
        with self._lock:
            done = sum(sec(x[0]) for x in self.results)
            left = sum(sec(x[1]) for x in self.todo)
            if self.cur:
                d = sec(self.cur[1])
                done += d * (self.part or 0.0)
                left += d * (1.0 - (self.part or 0.0))
        eta = None
        if self.did >= 60 or self.did and self.results:     # 처음 조금은 들쭉날쭉하다
            # 한 덩어리씩 나아가므로 마지막으로 나아간 때까지의 빠르기로 셈하고, 그 뒤는 뺀다
            all_ = left * (self.t1 - self.t0) / self.did
            eta = max(all_ * 0.5, all_ - (time.monotonic() - self.t1))
        return done / max(1e-6, done + left), eta

    def _at(self, f):
        """지금 동영상을 f만큼 했다. 처음 값은 전에 해 둔 만큼이라 한 양에 넣지 않는다."""
        self.t0 = self.t0 or time.monotonic()
        if self.part is not None and f > self.part:
            self.t1 = time.monotonic()
            self.did += (f - self.part) * (self.cur[1].exif.get("duration") or 60.0)
        self.part = max(f, self.part or 0.0)

    def doing(self, keys):
        with self._lock:
            return bool(self.cur and self.cur[0] in keys)

    def uses(self, src):
        with self._lock:
            return any(x and x[2] == src for x in self.todo + [self.cur])

    def leave(self, key):
        """곧 재생할 동영상이면 손을 떼고 나중에 이어서 한다."""
        with self._lock:
            if self.cur and self.cur[0] == key and not self._skip.is_set():
                self._again = True
                self._skip.set()

    def drop(self, keys):
        """지울 파일은 할 일에서 뺀다."""
        with self._lock:
            self.todo = [x for x in self.todo if x[0] not in keys]
            if self.cur and self.cur[0] in keys:
                self._again = False
                self._skip.set()

    # ---- 일하는 스레드
    def _quitting(self):
        return self.stop.is_set() or self._skip.is_set()

    def _hold(self):
        """재생 쪽이 음성 인식이나 번역을 하고 있는지."""
        pl = self.player()
        sp, tw = (pl.speech, pl.trans) if pl is not None else (None, None)
        return bool(sp is not None and sp.is_alive() and not sp.idle and not sp.error
                    or tw is not None and tw.is_alive() and tw.since is not None)

    def _pick(self):
        """다음 것을 self.cur에. 남은 것이 보고 있는 동영상뿐이면 False, 다 했으면 None."""
        pl = self.player()
        with self._lock:
            if not self.todo:
                self.over = True
                return None
            i = next((i for i, x in enumerate(self.todo)
                      if pl is None or x[0] != pl.key), None)
            if i is None:
                return False
            self.cur = self.todo.pop(i)
            self.note, self.frac, self.part = "여는 중", None, None
            self._skip.clear()
            self._again = False
            return True

    def run(self):
        try:                           # 하는 동안 절전으로 들어가지 않게 (끝나면 저절로 풀린다)
            ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(0x80000001))
        except Exception:
            pass
        while not self.stop.is_set():
            got = self._pick()
            if got is None:
                break
            if not got:
                self.note, self.frac = "보고 있는 동영상은 닫은 뒤에 합니다", None
                self.stop.wait(0.5)
                continue
            _key, rec, src, exdir = self.cur
            try:
                res = self._one(rec, src, exdir)
            except InterruptedError:
                res = None
            except Exception as exc:
                dbg("batch FAIL %s: %r" % (rec.name, exc))
                res = None if self._quitting() else (
                    "fail", "지원하지 않거나 손상된 파일입니다"
                    if isinstance(exc, formats.av.error.InvalidDataError)
                    else str(exc) or type(exc).__name__)
            with self._lock:
                if res is not None:
                    self.results.append((rec, src) + res)
                elif self._again:
                    self.todo.append(self.cur)
                self.cur = None
        with self._lock:
            self.over = True

    def _check(self):
        if self._quitting():
            raise InterruptedError

    def _one(self, rec, src, exdir):
        self.note, self.frac = "여는 중", None
        pl, done = VideoPlayer(rec, src, exdir, (2, 2), paused=True), None   # 재생하지는 않는다
        pl.hold = self._hold
        workers = []
        try:
            def prog(f):
                self.note, self.frac = "압축 푸는 중", f

            pl._load_sidecars()
            c, done = open_video(rec, src, exdir, self._quitting, prog)
            if os.path.isfile(c.name or ""):
                pl.media = c.name
            pl.duration = _video_dur(c, _video_stream(c)) or pl.duration
            pl.has_audio = c.streams.best("audio") is not None
            pl._open_subs(c)
            tr, st, how = self._own_sub(pl, c), "skip", "자막이 이미 있습니다"
            if tr is None:
                if not pl.has_audio:
                    return "skip", "소리가 없습니다"
                if not pl.duration:
                    return "fail", "영상 길이를 알 수 없습니다"
                tr, new = self._listen(pl, workers)
                if not len(tr):
                    return "skip", "말소리가 없습니다"
                st, how = ("ok", "음성 인식") if new else ("skip", "이미 만들어 두었습니다")
            got = self._translate(pl, tr, workers) if self.trans else None
            if got:
                st, how = got[0], how + " · " + got[1]
            return st, how
        finally:
            pl.stop()
            pl.stop_speech()
            pl.stop_trans()
            if done:
                done()
            for w in workers:          # 결과를 저장할 때까지
                w.join(3 if self._quitting() else 30)

    def _own_sub(self, pl, c):
        """자막 파일이나 영상에 든 자막. 없으면 None."""
        for tr in sorted(pl.subs, key=lambda t: t.rank):
            if tr.embedded:
                self.note, self.frac = "영상에 든 자막 읽는 중", None
                st, start = c.streams[int(tr.key[3:])], (c.start_time or 0)
                c.seek(start)
                for pkt in c.demux(st):
                    self._check()
                    read_sub_packet(pkt, tr, start / 1e6)
                tr.embedded, tr.whole = False, True    # 다 읽었으니 번역하는 쪽이 또 읽지 않게
            if len(tr):
                return tr
        return None

    def _listen(self, pl, workers):
        """-> (SubTrack, 새로 들었는지)"""
        d = pl.speech_data = SpeechData(pl.rec, pl.src)
        if d.full(pl.duration):
            return d.track, False
        more = self.trans and llm_online()     # 번역이 이어지면 인식은 앞의 70%로 친다
        pl.start_speech(True)
        sp = pl.speech
        workers.append(sp)
        while not d.full(pl.duration):
            self._check()
            if sp.error or not sp.is_alive():
                raise OSError("음성 인식 실패: %s" % (sp.error or "멈췄습니다"))
            if sp.note:
                self.note, self.frac = sp.note, None
            else:
                self.note = "음성 인식" + (" (CPU)" if SPEECH.device == "cpu" else "")
                self.frac = d.part(pl.duration)
                self._at(self.frac * (0.7 if more and d.lang != "ko" else 1.0))
            self.stop.wait(0.2)
        pl.stop_speech()               # 번역할 때는 GPU를 비워 준다
        return d.track, True

    def _translate(self, pl, tr, workers):
        """-> (상태, 설명). 번역할 것이 없으면 None."""
        pl.start_trans(tr, True)
        tw = pl.trans
        workers.append(tw)
        total = sum(map(tw._todo, tr.cues()))
        if tw.skip or not total:
            return None
        if not llm_online():
            return "warn", "번역 서버가 꺼져 있어 원문만"
        off = None                     # 하는 중에 서버가 꺼진 것을 본 때
        base = self.part or 0.0
        while True:
            self._check()
            left = sum(map(tw._todo, tr.cues()))
            if not left:
                miss = sum(1 for c in tr.cues() if needs_trans(c[2])
                           and tw.data.key(c) not in tw.data.ko)
                return "ok", "번역" + (" (%d줄은 원문)" % miss if miss else "")
            if not tw.is_alive():
                return "warn", "번역하지 못했습니다"
            if tw.online is False:
                off = off or time.monotonic()
                if not llm_online() and time.monotonic() - off > self.OFF_SEC:
                    return "warn", "번역 서버가 꺼져 있어 원문만"
            elif tw.online:
                off = None
            self.note, self.frac = "번역", max(0.0, 1.0 - left / float(total))
            self._at(base + (1.0 - base) * self.frac)
            self.stop.wait(0.3)


# ---------------------------------------------------------------- 자막이 있는지

def sub_mark(rec, src, dirs=None):
    """동영상의 자막 -> (표시할 글, 툴팁 글). 재생할 때 보여 줄 수 있는 것만 센다."""
    label, tips = "", []
    files = find_sidecars(rec, src, dirs)
    if files:
        label = "자막"
        tips.append("파일 " + ", ".join(n for n, _lang in files))
    subs = rec.exif.get("subs") or []
    if subs:
        if any(x != "그림" for x in subs):
            label = "자막"
        tips.append("영상에 든 " + sub_names(subs))
    if os.path.isfile(os.path.join(config.SPEECH_DIR, video_key(rec, src) + ".json")):
        d = SpeechData(rec, src)
        if len(d.track):
            full = d.full(rec.exif.get("duration"))
            if full:
                label = label or "AI 자막"
            tips.append(d.track.label + ("" if full else " (일부만)"))
    if not tips and "vcodec" not in rec.exif:
        return "", "확인할 수 없음"       # 영상 정보를 읽지 못했다
    return label, " / ".join(tips) or "없음"


class SubMarks(threading.Thread):
    """목록에 보이는 동영상부터 자막이 있는지 뒤에서 알아본다.

    get()은 아는 것을 바로 돌려주고, 모르거나 오래됐으면 알아보게 맡긴다.
    달라진 것이 있으면 notify(gen)를 부른다 (이 스레드에서)."""

    def __init__(self, notify, hold):
        super().__init__(daemon=True)
        self.notify, self.hold = notify, hold
        self._cv = threading.Condition()
        self.src, self.gen, self.rev = "", 0, 0
        self.got = {}              # 이름 -> (rev, 표시)
        self.todo = OrderedDict()  # 이름 -> Rec (뒤가 최근에 부탁한 것)

    def reset(self, src, gen):
        """다른 zip/폴더를 열었다."""
        with self._cv:
            self.src, self.gen = src, gen
            self.rev += 1
            self.got.clear()
            self.todo.clear()

    def stale(self):
        """자막이 달라졌을 수 있다: 다시 알아볼 때까지는 아는 것을 보여 준다."""
        with self._cv:
            self.rev += 1

    def get(self, rec):
        with self._cv:
            e = self.got.get(rec.name)
            if e is None or e[0] != self.rev:
                self.todo[rec.name] = rec
                self.todo.move_to_end(rec.name)
                self._cv.notify()
            return e[1] if e else None

    def run(self):
        dirs, at, changed, last = {}, None, False, 0.0
        while True:
            with self._cv:
                while not self.todo and not changed:
                    self._cv.wait()
                rec = self.todo.popitem()[1] if self.todo else None
                src, gen, rev = self.src, self.gen, self.rev
            if rec is None or changed and time.monotonic() - last > 0.3:
                changed, last = False, time.monotonic()
                self.notify(gen)
            if rec is None:
                continue
            if at != rev:
                dirs, at = {}, rev
            while self.hold():         # zip을 바꿔 쓰는 동안은 열지 않는다
                time.sleep(0.1)
            try:
                mark = sub_mark(rec, src, dirs)
            except Exception as exc:
                dbg("sub mark FAIL %s: %s" % (rec.name, exc))
                mark = ("", "확인할 수 없음")
            with self._cv:
                if gen != self.gen:
                    continue
                old = self.got.get(rec.name)
                self.got[rec.name] = (rev, mark)
                changed = changed or old is None or old[1] != mark


# ---------------------------------------------------------------- 대사 검색

def dialog_lines(rec, src, dirs=None):
    """동영상의 저장된 대사 -> [(시작, 원문, 번역)] 시각 순.
    음성 인식 결과와 자막 파일에서 모으고, 번역은 같은 대사에 붙인다."""
    key = video_key(rec, src) + ".json"
    d = _load_json(os.path.join(config.TRANS_DIR, key), {})
    ko = d.get("ko") if isinstance(d, dict) and d.get("ver") == TRANS_VER else None
    ko = ko if isinstance(ko, dict) else {}
    cues = []
    d = _load_json(os.path.join(config.SPEECH_DIR, key), {})
    try:
        if d.get("model") in SPEECH_MB:
            cues = [(float(a), float(b), str(tx)) for a, b, tx in d["cues"]]
    except (AttributeError, KeyError, TypeError, ValueError):
        cues = []
    try:
        for name, lang, data in read_sidecars(rec, src, dirs):
            for tr in parse_sub(name, data, "", lang):
                cues += tr.cues()
    except Exception as exc:           # 자막 하나 때문에 검색 전체가 멈추지 않게
        dbg("dialog sidecar FAIL %s: %s" % (rec.name, exc))
    out = {}
    for c in cues:
        k = TransData.key(c)
        out[k] = (c[0], c[2], str(ko.get(k) or ""))
    if not out:                        # 영상에 든 자막을 번역해 둔 것
        for k, v in ko.items():
            t, _s, tx = str(k).partition("|")
            try:
                out[k] = (float(t), tx, str(v))
            except ValueError:
                pass
    return sorted(out.values())


def find_lines(index, query, cap=1000):
    """index: [(rec, [(시작, 원문, 번역, 찾을 글)])]. 낱말이 모두 든 대사 -> [(rec, 줄)], 더 있는지."""
    words, out = query.lower().split(), []
    if not words:
        return out, False
    for rec, lines in index:
        for ln in lines:
            if all(w in ln[3] for w in words):
                if len(out) >= cap:
                    return out, True
                out.append((rec, ln))
    return out, False
