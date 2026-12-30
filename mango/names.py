# -*- coding: utf-8 -*-
"""파일 이름과 제목 번역."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import OrderedDict

from . import translate
from .config import _load_json, _save_json, APP_DIR, dbg
from .translate import _CJK, _HANGUL, good_trans, LLM_RECHECK, needs_trans, TRANS_VER


# ---------------------------------------------------------------- 자막 한꺼번에 만들기

NAMES_CFG = os.path.join(APP_DIR, "names_ko.json")   # {"ver", "ko": {원문: 번역}}
NAMES_KEEP = 50000              # 기억해 둘 번역 수
NAMES_BATCH = 8                 # 한 번에 묻는 수
NAMES_PROMPT = """너는 사진·동영상의 파일 이름과 제목을 한국어로 옮기는 번역가다.
- 영어·일본어·중국어를 자연스러운 한국어로 옮긴다. 밑줄, 점, 하이픈은 낱말 사이의 빈칸으로 본다.
- 숫자, 날짜, 기종 이름, 일련번호는 그대로 둔다. 사람 이름과 고유명사는 한글로 적는다.
- 한글과 숫자로만 쓴다. 한자와 가나를 남기지 않는다. 설명은 붙이지 않는다.
- 받은 번호마다 번역 하나를 준다."""
_NAME_SKIP = {"img", "dsc", "dscn", "dscf", "pxl", "vid", "mvi", "mov", "mp4", "jpg",
              "jpeg", "png", "dji", "gopr", "kakaotalk", "photo", "image", "video",
              "screenshot", "capture", "scan", "edit", "edited", "copy", "final",
              "hdr", "pano", "burst", "cover", "portrait", "snapseed", "picsart",
              "insta", "fb", "line", "wechat", "mmexport", "weixin", "qq",
              "samsung", "sony", "canon", "nikon", "iphone", "android", "camera"}


def name_needs_trans(stem) -> bool:
    """파일 이름(확장자 뺀 것)을 옮길지. 카메라가 붙이는 이름, 번호, 해시는 아니다."""
    if _CJK.search(stem) or _HANGUL.search(stem):
        return needs_trans(stem)
    return any(len(w) >= 3 and w.lower() not in _NAME_SKIP
               and not (len(w) >= 6 and re.fullmatch(r"[a-fA-F]+", w))
               for w in re.findall(r"[A-Za-z]+", stem))


class NameTrans(threading.Thread):
    """파일 이름과 메타데이터 제목을 한국어로. amperite가 켜져 있을 때만 묻는다.

    want()로 부탁하고(바로 볼 것, 먼저 한다), ahead()로 목록 전체를 미리 맡긴다
    (서버가 한가하고 hold()가 거짓일 때만). 번역이 오면 notify(원문)를,
    미리 하는 일이 진행되면 progress(한 수, 전체 수)를 부른다 (이 스레드에서)."""

    def __init__(self):
        super().__init__(daemon=True)
        d = _load_json(NAMES_CFG, {})
        ko = d.get("ko") if isinstance(d, dict) and d.get("ver") == TRANS_VER else None
        self.ko = OrderedDict((str(k), str(v)) for k, v in ko.items()) \
            if isinstance(ko, dict) else OrderedDict()
        self.todo = OrderedDict()  # 원문 -> 파일 이름인지 (뒤가 최근에 부탁한 것)
        self.bg = OrderedDict()    # 미리 할 것 (앞에서부터)
        self.bg_total = self.bg_done = 0
        self.tries = {}            # 쓸 수 없는 답을 받은 횟수 (2번이면 그만둔다)
        self.notify = self.progress = None
        self.hold = None           # 참이면 미리 하는 일은 쉰다 (동영상 재생 등)
        self._cv = threading.Condition()
        self._running = False
        self._dirty = False        # 저장하지 않은 번역이 있다
        self._name = ""

    def _usable(self, text, name):
        return bool(text) and text not in self.ko and self.tries.get(text, 0) < 2 \
            and (name_needs_trans(text) if name else needs_trans(text))

    def _wake(self):
        """_cv 안에서 부른다."""
        if not self._running:
            self._running = True
            self.start()
        self._cv.notify()

    def want(self, text, name=False):
        """번역이 있으면 돌려주고, 없으면 부탁해 둔다 (옮길 글이 아니면 None)."""
        if not text:
            return None
        ko = self.ko.get(text)
        if ko is not None or not self._usable(text, name):
            return ko
        with self._cv:
            self.todo.pop(text, None)
            self.todo[text] = name
            while len(self.todo) > 50:
                self.todo.popitem(last=False)
            self._wake()
        return None

    def ahead(self, items, fresh=False, force=False):
        """items: [(원문, 파일 이름인지)]를 미리 번역하도록 맡긴다.
        fresh: 전에 맡긴 것은 버린다(다른 폴더를 열었을 때). force: 있는 번역도 다시."""
        with self._cv:
            if fresh:
                self.bg.clear()
                self.bg_total = self.bg_done = 0
            n = 0
            for t, name in items:
                if force and t:
                    self.ko.pop(t, None)
                    self.tries.pop(t, None)
                if t not in self.bg and self._usable(t, name):
                    self.bg[t] = name
                    n += 1
            if n:
                self.bg_total += n
                self._wake()
        self._report()

    def _report(self):
        if self.progress:
            self.progress(self.bg_done, self.bg_total)

    def _http(self, method, path, body=None, timeout=3.0):
        from http.client import HTTPConnection      # 프록시 설정을 타지 않는다
        conn = HTTPConnection(*translate.LLM_ADDR, timeout=timeout)
        try:
            conn.request(method, path, None if body is None else json.dumps(body),
                         {"Content-Type": "application/json"})
            r = conn.getresponse()
            return r.status, r.read()
        finally:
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

    def _ask(self, batch):
        """batch: [(원문, 파일 이름인지)] -> {원문: 번역}."""
        def prep(t, name):
            t = " ".join(t.split())
            return " ".join(re.sub(r"[_]+", " ", t).split()) if name else t

        ids = [str(i) for i in range(1, len(batch) + 1)]
        msg = "\n".join("%s. %s" % (i, prep(t, nm)) for i, (t, nm) in zip(ids, batch))
        st, raw = self._http("POST", "/v1/chat/completions", {
            "model": self._name, "temperature": 0.2,
            "max_tokens": 1000 + 300 * len(batch),
            "reasoning_effort": "low",
            "messages": [{"role": "system", "content": NAMES_PROMPT},
                         {"role": "user", "content": msg}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "names", "strict": True, "schema": {
                    "type": "object", "required": ids, "additionalProperties": False,
                    "properties": {i: {"type": "string"} for i in ids}}}}}, 120.0)
        if st != 200:
            raise (ValueError if st == 400 else OSError)("HTTP %d" % st)
        try:
            c = json.loads(raw)["choices"][0]
            if c.get("finish_reason") != "stop":
                raise ValueError("답이 잘렸습니다")
            d = json.loads(c["message"]["content"])
            out = [" ".join(str(d.get(i) or "").split()) for i in ids]
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ValueError("알 수 없는 답: %r" % exc)
        return {t: o for (t, _), o in zip(batch, out) if o != t and good_trans(t, o)}

    def _save(self):
        with self._cv:
            while len(self.ko) > NAMES_KEEP:
                self.ko.popitem(last=False)
            d = {"ver": TRANS_VER, "ko": dict(self.ko)}
            self._dirty = False
        _save_json(NAMES_CFG, d)

    def _next(self):
        """다음에 물을 묶음. 할 것이 없으면 기다린다 (그 사이 바뀐 번역은 저장)."""
        with self._cv:
            while True:
                if self.todo:
                    return list(self.todo.items())[-NAMES_BATCH:][::-1]
                if self.bg and not (self.hold and self.hold()):
                    return list(self.bg.items())[:NAMES_BATCH]
                if self._dirty:
                    return []
                self._cv.wait(2.0 if self.bg else None)

    def _drop(self, t):
        """_cv 안에서: 끝난 것(번역했거나 그만둔 것)을 두 줄에서 뺀다."""
        self.todo.pop(t, None)
        if self.bg.pop(t, None) is not None:
            self.bg_done += 1

    def run(self):
        from http.client import HTTPException
        online, checked, saved = None, 0.0, time.monotonic()
        while True:
            try:
                batch = self._next()
                if not batch or time.monotonic() - saved > 15:
                    if self._dirty:
                        self._save()
                    saved = time.monotonic()
                    if not batch:
                        continue
                now = time.monotonic()
                if not online or now - checked > 30:
                    if not (online is False and now - checked < LLM_RECHECK):
                        online, checked = self._health(), time.monotonic()
                    if not online:
                        with self._cv:     # 꺼져 있음: 바로 볼 것은 버린다 (다시 올리면 또 묻는다)
                            self.todo.clear()
                            if self.bg:    # 미리 할 것은 남겨 두고 가끔 다시 본다
                                self._cv.wait(30.0)
                        continue
                try:
                    got = self._ask(batch)
                except ValueError as exc:
                    dbg("names bad reply %s" % exc)
                    got = {}
                except (OSError, HTTPException) as exc:
                    dbg("names server %s" % exc)
                    online = None
                    time.sleep(1.0)
                    continue
                with self._cv:
                    for t, _ in batch:
                        if t in got:
                            self.ko[t] = got[t]
                            self._drop(t)
                        else:
                            self.tries[t] = self.tries.get(t, 0) + 1
                            if self.tries[t] >= 2:
                                self._drop(t)
                    self._dirty = self._dirty or bool(got)
                for t in got:
                    if self.notify:
                        self.notify(t)
                self._report()
            except Exception:
                import traceback
                dbg("names FAIL %s" % traceback.format_exc())
                time.sleep(5.0)

NAMES = NameTrans()


def title_of(rec) -> str:
    """메타데이터 제목 (파일 이름과 같으면 빈 값)."""
    t = rec.exif.get("title") or ""
    return "" if t.strip() == os.path.splitext(rec.fname)[0].strip() else t


def name_items(recs):
    """번역할 [(원문, 파일 이름인지)]: 파일 이름(확장자 뺀 것)과 메타데이터 제목."""
    out = []
    for r in recs:
        out.append((os.path.splitext(r.fname)[0], True))
        t = title_of(r)
        if t:
            out.append((t, False))
    return out


def search_text(rec) -> str:
    """검색에 쓰는 글 (소문자, 빈칸 없이): 경로, 메타데이터 제목, 그 번역들."""
    stem, t = os.path.splitext(rec.fname)[0], title_of(rec)
    parts = [rec.name, t, NAMES.ko.get(stem, ""), NAMES.ko.get(t, "") if t else ""]
    return "".join("".join(parts).lower().split())
