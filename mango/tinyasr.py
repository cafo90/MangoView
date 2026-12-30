# -*- coding: utf-8 -*-
"""TinyASR: CPU만 쓰는 작은 음성 인식 모델 (github.com/dkaraush/tinyasr, Apache-2.0).

공식 WebAssembly 파일을 wasmtime으로 돌린다: Windows용으로 따로 빌드하지 않아도 된다.
실행기(wasmtime)와 모델은 망고뷰에 넣지 않고 처음 쓸 때 받는다."""
from __future__ import annotations

import gzip
import json
import os
import shutil
import sys
import time

from .config import APP_DIR
from .util import _unlink

TINY = "tinyasr"
_SRC = ("https://raw.githubusercontent.com/dkaraush/tinyasr/"
        "c2e03f26442ab2e4b9e14c3919a85eede2f86d84/")
WASM = "tinyasr-relaxed.wasm"
FILES = {                       # 받을 곳: 크기, SHA-256
    "web/" + WASM: (
        881201, "02f5b68c069a71596817992adfdfeb1657e979b39fdb9463c48ecbef7acf1e1d"),
    "models/silero_vad.onnx.gz": (
        1936861, "4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13"),
    "models/tinylid.bin.gz": (
        3878012, "3c5a84e8ef21c8245f07a9fe1f3ea2c0bf1366b2a2db7ecc26668d491ecf8e79"),
    "models/ko.tzf.gz": (
        37771646, "90628502ceb88b0d06f7d47a0d01f2a2c5be7ff5df940050c8a58837396a24f0"),
    "models/ja.tzf.gz": (
        38764152, "a45ae9ceefd835f445129186d305162ee40a2c7603b2c8bd762e4a51cbb303d7"),
    "models/zh.tzf.gz": (
        37248441, "5c381dab6ed388ac485c957835e3fe0d67edaebf00c98163b0666dabab478eea"),
    "models/en-ru-uk.tzf.gz": (
        33400935, "5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53")}
TINY_MB = sum(v[0] for v in FILES.values()) // 2 ** 20 + 1
LANG_FILES = {"ko": "ko.tzf.gz", "ja": "ja.tzf.gz", "zh": "zh.tzf.gz", "en": "en-ru-uk.tzf.gz"}

RUNTIME_DIR = os.path.join(APP_DIR, "speechlib", "wasmtime-51.0.0")
RUNTIME_URL = ("https://files.pythonhosted.org/packages/8c/77/"
               "4ab35eab43a4c333c19b41c6150335444b95cb45069959e3ea73b3b6ad7b/"
               "wasmtime-51.0.0-py3-none-win_amd64.whl")
RUNTIME_SIZE = 8013557
RUNTIME_SHA = "ee0f1c5da515e1b8caaeb755102421a610704777830771d06290fb1e37a9cc49"
sys.path.append(RUNTIME_DIR)

SR = 16000
STEP = 5 * SR                   # 이만큼씩 넣으며 그만둘지 본다


def runtime_ready() -> bool:
    from importlib.util import find_spec
    return find_spec("wasmtime") is not None


def fetch_models(path, fetch, note, stop):
    """모델을 path 폴더에. 확인이 끝난 파일은 도중에 끊겨도 다음에 다시 받지 않는다."""
    part = path + ".part"
    os.makedirs(part, exist_ok=True)
    if shutil.disk_usage(part).free < (TINY_MB + 256) << 20:
        raise OSError("음성 모델을 받을 디스크 공간이 부족합니다")
    for i, (src, (size, sha)) in enumerate(FILES.items(), 1):
        out = os.path.join(part, src.split("/")[-1])
        if not os.path.isfile(out):
            fetch(_SRC + src, size, sha, out + ".tmp", lambda t, i=i: note(
                "TinyASR 모델 %d/%d %s" % (i, len(FILES), t)), stop)
            os.replace(out + ".tmp", out)
    for n in os.listdir(part):
        if n.endswith(".tmp"):
            _unlink(os.path.join(part, n))
    os.rename(part, path)       # 다 받은 것만 제 이름을 갖는다


def to_words(items, lang):
    """모델이 준 [{text, start, end, join}]을 split_words가 받는 [(시작, 끝, 낱말)]로."""
    out = []
    for w in items:
        tx, a, b = w["text"], float(w["start"]), float(w["end"])
        if lang in ("ja", "zh"):
            # 일본어는 한 문장이 통째로 온다: 글자 수로 시각을 나눈다. 반각 마침표는 군더더기다
            tx = tx.strip().replace("。.", "。")
            if tx and tx not in (".", ","):
                d = (b - a) / len(tx)
                out += [(a + d * i, a + d * (i + 1), c) for i, c in enumerate(tx)]
        elif w.get("join") and out:      # 한국어는 글자마다 온다: 띄어 쓴 데까지 한 낱말로
            out[-1] = (out[-1][0], b, out[-1][2] + tx)
        else:
            out.append((a, b, " " + tx))
    return out


class TinyModel:
    """메모리에 올린 TinyASR. 한 번에 한 스레드만 쓴다. 언어 모델은 쓰는 것 하나만 올려 둔다."""

    def __init__(self, path):
        import wasmtime as w
        self.path = path
        eng = w.Engine()
        self._st = w.Store(eng)
        mod = w.Module.from_file(eng, os.path.join(path, WASM))
        now = w.Func(self._st, w.FuncType([], [w.ValType.f64()]), time.monotonic)
        self._ex = w.Instance(self._st, mod, [now]).exports(self._st)
        self._mem = self._ex["memory"]
        self._vad = self._put(self._file("silero_vad.onnx.gz"))      # 언어 모델마다 쓴다
        self._err = self._put(bytes(512))
        self._asr, self._lang = 0, ""
        p = self._put(self._file("tinylid.bin.gz"))
        self._lid = self._call("tinylid_load", *p)
        self._free(p)
        if not self._lid or self._call("tinylid_set_vad", self._lid, *self._vad):
            raise OSError("TinyASR 언어 모델을 읽지 못했습니다")

    def _file(self, name):
        with gzip.open(os.path.join(self.path, name)) as f:
            return f.read()

    def _call(self, name, *a):
        return self._ex[name](self._st, *a)

    def _put(self, b):
        """WASM 메모리에 복사한 (주소, 길이). 다 쓰면 _free."""
        p = self._call("tinyasr_alloc", len(b))
        if not p:
            raise MemoryError("TinyASR 메모리가 부족합니다")
        self._mem.write(self._st, b, p)
        return p, len(b)

    def _free(self, x):
        self._call("tinyasr_dealloc", *x)

    def _str(self, p):
        out, end = b"", self._mem.data_len(self._st)
        while p < end:
            b = bytes(self._mem.read(self._st, p, min(p + 4096, end)))
            k = b.find(b"\0")
            if k >= 0:
                return (out + b[:k]).decode("utf-8", "replace")
            out, p = out + b, p + len(b)
        raise OSError("TinyASR 결과를 읽지 못했습니다")

    def _use(self, lang):
        if lang == self._lang:
            return
        if self._asr:
            self._call("tinyasr_free", self._asr)
            self._asr, self._lang = 0, ""
        p = self._put(self._file(LANG_FILES[lang]))
        self._asr = self._call("tinyasr_load", *p, *self._vad, *self._err)
        self._free(p)
        if not self._asr:
            raise OSError("TinyASR: " + self._str(self._err[0]))
        self._lang = lang

    def detect(self, audio):
        """-> (언어, 확률). 말소리가 없으면 ("", 0)."""
        import struct
        pcm = self._put(audio.astype("<f4").tobytes())
        want, got = self._put(",".join(LANG_FILES).encode() + b"\0"), self._put(bytes(36))
        try:
            if self._call("tinylid_detect", self._lid, pcm[0], len(audio), want[0],
                          got[0], 32, got[0] + 32) != 1:
                return "", 0.0
            p = struct.unpack("<f", bytes(self._mem.read(self._st, got[0] + 32, got[0] + 36)))[0]
            return self._str(got[0]), p
        finally:
            for x in (pcm, want, got):
                self._free(x)

    def words(self, audio, lang, quit_):
        """-> [(시작, 끝, 낱말)]. 도중에 그만두면 None."""
        self._use(lang)
        code = self._put(lang.encode() + b"\0")
        f = self._call("tinyasr_file_new", self._asr, code[0], 0, *self._err)
        self._free(code)
        if not f:
            raise OSError("TinyASR: " + self._str(self._err[0]))
        out = []
        try:
            for i in range(0, len(audio) + STEP, STEP):
                if quit_():
                    return None
                x = audio[i:i + STEP]
                if len(x):
                    p = self._put(x.astype("<f4").tobytes())
                    self._call("tinyasr_file_push", f, p[0], len(x))
                    self._free(p)
                if i + STEP >= len(audio):
                    self._call("tinyasr_file_finish", f)
                while True:
                    r = self._call("tinyasr_file_next", f)
                    if not r:
                        break
                    out += json.loads(self._str(r))
                    if quit_():
                        return None
                if i + STEP >= len(audio):
                    break
        finally:
            self._call("tinyasr_file_free", f)
        return to_words(out, lang)
