# -*- coding: utf-8 -*-
"""자막 번역.

LLM_ADDR은 실행 중에 바뀌므로 translate.LLM_ADDR처럼 모듈로 읽는다.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time

from . import config
from .config import _load_json, _save_json, APP_DIR, dbg
from .speechjob import save_capped, SideReader, video_key
from .subs import read_sub_packet
from .video import _video_stream


# ---------------------------------------------------------------- 자막 번역

LLM_DEFAULT = ("127.0.0.1", 8080)   # 이 PC의 amperite(basalt) 서버. 켜져 있을 때만 쓴다
LLM_CFG = os.path.join(APP_DIR, "trans.json")   # {"addr": "주소:포트"}


def parse_addr(text):
    """'주소:포트', 'http://주소:포트/', '주소', '포트' -> (주소, 포트). 빈 값은 기본.
    잘못되면 ValueError."""
    s = text.strip()
    if "://" in s:
        s = s.split("://", 1)[1]
    s = s.split("/", 1)[0].strip()
    if not s:
        return LLM_DEFAULT
    if s.isdigit():
        host, port = LLM_DEFAULT[0], s
    elif ":" in s:
        host, _, port = s.rpartition(":")
    else:
        host, port = s, str(LLM_DEFAULT[1])
    host = host.strip("[]")
    if not host or any(c.isspace() for c in host) or not port.isdigit() \
            or not 0 < int(port) < 65536:
        raise ValueError("주소는 192.168.0.10:8080처럼 적어 주세요")
    return host, int(port)


def addr_text(a) -> str:
    return "%s:%d" % a


def _load_llm_addr():
    d = _load_json(LLM_CFG, {})
    try:
        return parse_addr(d.get("addr", "")) if isinstance(d, dict) else LLM_DEFAULT
    except (ValueError, AttributeError):
        return LLM_DEFAULT


def save_llm_addr(a):
    global LLM_ADDR
    _save_json(LLM_CFG, {"addr": addr_text(a)})
    if _load_json(LLM_CFG, None) != {"addr": addr_text(a)}:
        raise OSError("번역 서버 주소를 저장하지 못했습니다 (%s)" % LLM_CFG)
    LLM_ADDR = a


LLM_ADDR = _load_llm_addr()
LLM_RECHECK = 5.0               # 꺼져 있으면 이만큼 뒤에 다시 확인
TRANS_VER = 1                   # 지시문을 바꾸면 올린다 (저장한 번역을 다시 만든다)
TRANS_AHEAD = 300.0             # 재생 위치보다 이만큼 앞까지
TRANS_FIRST, TRANS_BATCH = 3, 12    # 한 번에 번역할 줄 수: 급할 때, 평소
TRANS_PATIENCE = 12.0           # 답이 이보다 늦으면 기다리는 동안 원문을 보여 준다
TRANS_MODES = (("ko", "한국어만"), ("both", "원문 + 한국어"), ("off", "번역 안 함"))
TRANS_PROMPT = """너는 일본어·중국어 영상의 대사를 한국어 자막으로 옮기는 전문 번역가다.
- 대사는 이어지는 대화다. 앞뒤를 보고 누가 무슨 뜻으로 하는 말인지 파악해 옮긴다.
- 긍정과 부정, 하는 사람과 받는 사람을 원문과 똑같이 지킨다.
- 관용구는 뜻이 통하는 한국어 표현으로 바꾼다. 짧고 자연스러운 구어체로 쓴다.
- 한글로만 쓴다. 한자, 가나, 중국어 낱말을 남기지 않는다. 이름은 한글로 적는다.
- 음성 인식 결과라 잘못 들은 말이 있을 수 있다. 문맥에 맞게 옮기고 설명은 붙이지 않는다.
- 줄을 합치거나 나누지 않는다. 받은 번호마다 번역 하나를 준다.
- [앞 대사]는 참고만 하고 번역하지 않는다."""
_HANGUL = re.compile(r"[가-힣]")
_CJK = re.compile(r"[\u3041-\u3096\u30a1-\u30fa\u3400-\u4dbf\u4e00-\u9fff]")
_LATIN = re.compile(r"[A-Za-z]{2,}")


def needs_trans(text) -> bool:
    """한국어로 옮길 글인지 (한글이 더 많거나 글자가 없으면 아님)."""
    cjk = len(_CJK.findall(text))
    if _HANGUL.search(text):
        return cjk > len(_HANGUL.findall(text))
    return cjk > 0 or bool(_LATIN.search(text))


def good_trans(src, out) -> bool:
    """번역이 쓸 만한 모양인지: 한글이 있고, 다른 글자가 섞이거나 지나치게 길지 않다."""
    known = {w.lower() for w in _LATIN.findall(src)}
    return bool(_HANGUL.search(out) and not _CJK.search(out)
                and all(w.lower() in known for w in _LATIN.findall(out))
                and len(out) <= 40 + 4 * len(src))


class TransData:
    """동영상 하나의 번역. 디스크에 남겨 다음에 다시 쓴다."""

    def __init__(self, rec, src):
        self.path = os.path.join(config.TRANS_DIR, video_key(rec, src) + ".json")
        d = _load_json(self.path, {})
        ko = d.get("ko") if isinstance(d, dict) and d.get("ver") == TRANS_VER else None
        self.ko = {str(k): str(v) for k, v in ko.items()} if isinstance(ko, dict) else {}
        self.tries = {}            # 쓸 수 없는 답을 받은 횟수 (2번이면 원문으로 둔다)
        self.dirty = False
        self._lock = threading.Lock()

    @staticmethod
    def key(cue):
        return "%.2f|%s" % (cue[0], cue[2])

    def put(self, got):
        with self._lock:
            self.ko.update(got)
            self.dirty = True

    def save(self):
        with self._lock:
            if not self.dirty:
                return
            self.dirty = False
            d = {"ver": TRANS_VER, "ko": dict(self.ko)}
        save_capped(self.path, d)


class TransWorker(SideReader):
    """SubTrack 하나를 재생 위치에 가까운 것부터 번역한다. 요청은 한 번에 하나만.

    서버를 다른 프로그램(opencode)과 나눠 쓰므로 답이 늦는 것은 실패로 보지 않는다."""

    def __init__(self, player, track, data, whole=False):
        super().__init__(player)
        self.track, self.data = track, data
        self.whole = whole
        self.online = None         # 서버가 켜져 있는지 (None: 아직 모름)
        self.since = None          # 답을 기다리기 시작한 때
        self.urgent = False        # 곧 나올 대사를 번역하는 중
        self._conn = None
        self._judge()

    def _judge(self):
        """이미 한국어인 자막이면 건드리지 않는다."""
        cues = self.track.cues()
        self.skip = self.track.lang == "ko" or (
            sum(not needs_trans(c[2]) for c in cues) * 2 > len(cues))
        return cues

    def release(self):
        self._quit.set()
        sock = getattr(self._conn, "sock", None)
        if sock is not None:       # 답을 기다리지 않고 끊는다
            try:
                sock.shutdown(2)
            except OSError:
                pass
        super().release()

    # ---- UI에서 부르는 것들
    def show(self, cue, mode) -> str:
        """화면에 보여 줄 글. 번역을 기다리는 동안 '한국어만'이면 비워 둔다."""
        text = cue[2]
        if self.skip or not needs_trans(text):
            return text
        k = self.data.key(cue)
        ko = self.data.ko.get(k)
        if ko:
            return ko if mode == "ko" else text + "\n" + ko
        return "" if mode == "ko" and self._pending(k) else text

    def _pending(self, k):
        return bool(self.online and self.data.tries.get(k, 0) < 2 and not (
            self.since and time.monotonic() - self.since > TRANS_PATIENCE))

    def waiting(self, t) -> bool:
        """t의 자막이 번역을 기다리는 중인지."""
        return bool(not self.skip and self.online and any(
            c[0] <= t < c[1] and self._todo(c) for c in self.track.cues()))

    # ---- 서버
    def _http(self, method, path, body=None, timeout=3.0):
        from http.client import HTTPConnection      # 프록시 설정을 타지 않는다
        conn = self._conn = HTTPConnection(*LLM_ADDR, timeout=timeout)
        try:
            if self._quit.is_set():
                raise OSError("중단됨")
            conn.request(method, path, None if body is None else json.dumps(body),
                         {"Content-Type": "application/json"})
            r = conn.getresponse()
            return r.status, r.read()
        finally:
            self._conn = None
            conn.close()

    def _health(self):
        from http.client import HTTPException
        try:
            st, raw = self._http("GET", "/health")
            d = json.loads(raw)
            self._name = str(d["model"])
            return bool(st == 200 and d.get("loaded") and not d.get("loading")
                        and not d.get("asleep"))
        except (OSError, HTTPException, ValueError, KeyError, TypeError):
            return False

    def _ask(self, cues, before):
        """-> {키: 번역}. 쓸 수 없는 답이면 ValueError, 서버 문제면 OSError."""
        def one(tx):
            return " ".join(tx.split("\n"))

        n, ids = len(cues), [str(i) for i in range(1, len(cues) + 1)]
        msg = "[번역할 대사]\n" + "\n".join(
            "%s. %s" % (i, one(c[2])) for i, c in zip(ids, cues))
        if before:
            msg = "[앞 대사]\n%s\n\n%s" % ("\n".join(
                "%s => %s" % (one(a), one(b)) for a, b in before), msg)
        again = any(self.data.tries.get(self.data.key(c)) for c in cues)
        st, raw = self._http("POST", "/v1/chat/completions", {
            "model": self._name, "temperature": 0.6 if again else 0.2,
            "max_tokens": 1500 + 400 * n,            # 생각하는 글도 여기에 든다
            "reasoning_effort": "medium",            # 끄면 빠르지만 한자가 남고 뜻이 바뀐다
            "messages": [{"role": "system", "content": TRANS_PROMPT},
                         {"role": "user", "content": msg}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "subs", "strict": True, "schema": {
                    "type": "object", "required": ids, "additionalProperties": False,
                    "properties": {i: {"type": "string"} for i in ids}}}}}, 180.0)
        if st != 200:
            raise (ValueError if st == 400 else OSError)("HTTP %d" % st)
        try:
            c = json.loads(raw)["choices"][0]
            if c.get("finish_reason") != "stop":
                raise ValueError("답이 잘렸습니다")
            d = json.loads(c["message"]["content"])
            out = [str(d.get(i) or "").strip() for i in ids]
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ValueError("알 수 없는 답: %r" % exc)
        return {self.data.key(c): o for c, o in zip(cues, out)
                if good_trans(c[2], o)}

    # ---- 번역
    def _todo(self, cue):
        k = self.data.key(cue)
        return (k not in self.data.ko and self.data.tries.get(k, 0) < 2
                and needs_trans(cue[2]))

    def _pick(self):
        """다음에 번역할 자막들과 그 앞의 (원문, 번역) 몇 줄."""
        cues = self._judge()
        if self.skip:
            return [], []
        pos = self.pl.position()
        todo = [c for c in cues if c[1] > pos - 0.5 and self._todo(c)
                and (self.whole or c[0] < pos + TRANS_AHEAD)]
        if not todo and self.whole:
            todo = [c for c in cues if self._todo(c)]
        if not todo:
            return [], []
        first, tries = todo[0], self.data.tries
        lead = first[0] - pos
        if tries.get(self.data.key(first)):          # 다시 하는 것은 한 줄씩
            got = [first]
        else:
            got = [c for c in todo if not tries.get(self.data.key(c))][
                :TRANS_FIRST if lead < 10 else TRANS_BATCH]
            sp = self.pl.speech
            if (self.track.key == "speech" and sp is not None and not sp.idle
                    and len(got) < TRANS_BATCH // 2 and lead > 45):
                return [], []      # 아직 듣는 중: 문맥을 알 수 있게 조금 모은다
        i, ko = cues.index(first), self.data.ko
        before = [(c[2], ko[self.data.key(c)]) for c in cues[max(0, i - 6):i]
                  if self.data.key(c) in ko]
        return got, before

    def run(self):
        from http.client import HTTPException
        if self.track.embedded:    # 내장 자막은 재생해야 채워지므로 따로 앞을 읽는다
            threading.Thread(target=self._scan, daemon=True).start()
        checked = saved = 0.0
        try:
            while not self._quit.is_set():
                now = time.monotonic()
                if not self.online or now - checked > 30:
                    self.online, checked = self._health(), time.monotonic()
                    if not self.online:
                        self._quit.wait(LLM_RECHECK)
                        continue
                cues, before = self._pick()
                if not cues or now - saved > 30:
                    self.data.save()
                    saved = now
                if not cues or self.pl.hold is not None and self.pl.hold():
                    self._quit.wait(0.2)
                    continue
                self.since = time.monotonic()
                self.urgent = cues[0][0] < self.pl.position() + 10
                try:
                    got = self._ask(cues, before)
                except ValueError as exc:
                    dbg("trans bad reply %s" % exc)
                    got = {}
                except (OSError, HTTPException) as exc:
                    if not self._quit.is_set():
                        dbg("trans server %s" % exc)
                        self.online = None         # 켜져 있는지부터 다시 본다
                        self._quit.wait(1.0)
                    continue
                finally:
                    self.since, self.urgent = None, False
                self.data.put(got)
                for c in cues:
                    k = self.data.key(c)
                    if k not in got:
                        self.data.tries[k] = self.data.tries.get(k, 0) + 1
        except Exception:
            import traceback
            dbg("trans FAIL %s" % traceback.format_exc())
            self.online = False
        finally:
            self.release()
            self.data.save()

    def _scan(self):
        """내장 자막을 재생 위치보다 앞서 읽어 SubTrack에 넣는다."""
        a = b = None               # 읽은 구간
        try:
            while not self._quit.is_set() and not self.track.whole:
                pos = self.pl.position()
                if b is not None and a - 1 <= pos <= b + 20 and b > pos + 2 * TRANS_AHEAD:
                    self._quit.wait(0.5)
                    continue
                with self._alock:
                    if self._quit.is_set():
                        return
                    c = self._open()
                    start = (c.start_time or 0) / 1e6
                    if b is None or not a - 1 <= pos <= b + 20:
                        a = b = max(0.0, pos - 15)   # 이미 나와 있는 자막도 찾게
                        c.seek(int((a + start) * 1e6))
                        st = c.streams[int(self.track.key[3:])]
                        # 영상도 함께 훑어야 자막이 드문 곳에서 오래 붙잡히지 않는다
                        it = c.demux([_video_stream(c), st])
                    pkt = next(it, None)
                    if pkt is None or pkt.pts is None:
                        b = float("inf")
                        continue
                    if pkt.stream.index == st.index:
                        read_sub_packet(pkt, self.track, start)
                    b = max(b, float(pkt.pts * pkt.time_base) - start)
        except Exception as exc:
            if not self._quit.is_set():
                dbg("sub scan FAIL %s" % exc)


def srt_text(cues) -> str:
    def ts(v):
        ms = int(round(v * 1000))
        return "%02d:%02d:%02d,%03d" % (ms // 3600000, ms // 60000 % 60,
                                        ms // 1000 % 60, ms % 1000)
    return "\n".join("%d\n%s --> %s\n%s\n" % (i, ts(a), ts(b), tx)
                     for i, (a, b, tx) in enumerate(cues, 1))
