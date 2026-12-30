# -*- coding: utf-8 -*-
"""음성 인식 엔진과 cuBLAS."""
from __future__ import annotations

import ctypes
import hashlib
import os
import re
import shutil
import sys
import threading

from . import config, formats
from .config import _load_json, _save_json, APP_DIR, dbg, HERE
from .formats import load_libs
from .store import _dir_size
from .tinyasr import (
    fetch_models, LANG_FILES, RUNTIME_DIR, RUNTIME_SHA, RUNTIME_SIZE, RUNTIME_URL, runtime_ready,
    TINY, TINY_MB, TinyModel, WASM)
from .util import _unlink, fmt_bytes


# ---------------------------------------------------------------- 음성 인식 자막

SPEECH_MODEL = "large-v3-turbo"
SPEECH_LIGHT = "small"          # CPU가 느린 PC에 권하는 모델 (정확도는 낮다)
SPEECH_MB = {SPEECH_MODEL: 1547, SPEECH_LIGHT: 464, TINY: TINY_MB}      # 모델 크기
SPEECH_NAMES = {SPEECH_MODEL: "정확한 모델", SPEECH_LIGHT: "가벼운 모델", TINY: "TinyASR"}
# GPU 계산 방식(해 볼 순서)과 비어 있어야 할 메모리(MB). 구형 GPU는 float16을
# 못 쓰거나 엉뚱한 값을 내서 다음 것으로 넘어간다
SPEECH_GPU = {"int8_float16": 1400, "int8_float32": 1400}
SPEECH_OK_X = 1.5               # 실시간의 이 배수보다 느리면 가벼운 모델을 권한다
TUNE_FILE = os.path.join(APP_DIR, "tune.json")    # 이 PC에서 잰 결과와 고른 모델
SPEECH_KEEP = 5000              # 결과를 남겨 둘 동영상 수 (대사 검색에도 쓴다)
SPEECH_SR = 16000
SPEECH_FIRST, SPEECH_WIN = 10.0, 30.0   # 한 번에 듣는 길이: 시작/탐색 직후, 평소
SPEECH_AHEAD = 180.0            # 재생 위치보다 이만큼 앞까지 미리
SPEECH_LANGS = ("ko", "ja", "zh", "en")
# 말이 없는 곳에서 이 모델이 지어내곤 하는 말 (학습 자료의 끝인사)
_SPEECH_FAKE = re.compile(
    r"시청해\s?주셔서 감사합니다|ご視聴ありがとうございました|字幕由.*提供|"
    r"请不吝点赞.*|請不吝點贊.*|Thanks? (you )?for watching", re.I)


def speech_available() -> bool:
    load_libs()
    from importlib.util import find_spec
    return bool(formats.av and find_spec("faster_whisper") and find_spec("numpy"))


def split_words(words, comma=99):
    """[(시작, 끝, 낱말)]을 읽기 좋은 자막으로 나눈다 -> [(시작, 끝, 글)].
    comma칸이 넘으면 쉼표에서도 나눈다 (한 글자씩 온 말이 낱말 중간에서 잘리지 않게).
    모델은 여러 문장을 수십 초짜리 하나로 묶기도 해서 쉬는 곳과 문장 끝에서 직접 나눈다."""
    out, cur = [], []

    def flush():
        tx = "".join(w[2] for w in cur).strip()
        if tx:
            a, b = cur[0][0], min(cur[-1][1], cur[-1][0] + 1.5)
            out.append([a, max(b, a + 0.3), tx])
        cur.clear()

    for a, b, w in words:
        if cur:
            tx = "".join(x[2] for x in cur).strip()
            wide = sum(2 if c > "\u2e7f" else 1 for c in tx)    # 한글/한자/가나는 두 칸
            if (a - cur[-1][1] > 0.6 or b - cur[0][0] > 7.0 or wide >= 64
                    or wide >= 12 and tx[-1] in ".?!。？！…"
                    or wide >= comma and tx[-1] in "、，"):
                flush()
        # 조용한 곳까지 늘어난 첫 낱말은 말소리 쪽으로 줄인다 (끝 낱말은 flush에서)
        cur.append((a if cur else max(a, b - 1.5), b, w))
    flush()
    for i, c in enumerate(out):        # 너무 빨리 사라지지 않게
        c[1] = max(c[1], min(c[0] + 1.0, out[i + 1][0] if i + 1 < len(out) else c[0] + 1.0))
    return [tuple(c) for c in out]


def gpu_info():
    """첫 NVIDIA GPU의 {name, driver, total, free}(MB). 없거나 알 수 없으면 None."""
    try:
        nv, dev = ctypes.WinDLL("nvml.dll"), ctypes.c_void_p()
        mem = (ctypes.c_ulonglong * 3)()         # 전체, 남음, 사용
        name, drv = ctypes.create_string_buffer(96), ctypes.create_string_buffer(80)
        if nv.nvmlInit_v2():
            return None
        try:
            if (nv.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(dev))
                    or nv.nvmlDeviceGetMemoryInfo(dev, ctypes.byref(mem))):
                return None
            nv.nvmlDeviceGetName(dev, name, 96)
            nv.nvmlSystemGetDriverVersion(drv, 80)
            return {"name": name.value.decode("utf-8", "replace") or "NVIDIA GPU",
                    "driver": drv.value.decode("ascii", "replace"),
                    "total": int(mem[0] >> 20), "free": int(mem[1] >> 20)}
        finally:
            nv.nvmlShutdown()
    except (OSError, AttributeError):
        return None


def ram_mb():
    """(전체, 남은) 메모리 MB. 알 수 없으면 (0, 0)."""
    class Status(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
            (k, ctypes.c_ulonglong) for k in ("total", "free", "pt", "pf", "vt", "vf", "x")]

    st = Status(size=ctypes.sizeof(Status))
    try:
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return st.total >> 20, st.free >> 20
    except (OSError, AttributeError):
        pass
    return 0, 0


def fetch_file(url, size, digest, part, note, stop):
    """url을 part에 받아 크기와 SHA-256을 확인한다. 끊기면 받은 데부터 잇는다."""
    def check():
        if stop.is_set():
            raise InterruptedError

    import http.client
    import ssl
    import urllib.request
    ctx = ssl.create_default_context()
    try:
        import certifi         # 새 PC의 Windows에는 아직 없는 인증서가 있을 수 있다
        ctx.load_verify_locations(certifi.where())
    except (ImportError, OSError):
        pass
    sha, n, bad = hashlib.sha256(), 0, 0
    with open(part, "wb") as f:
        while n < size:
            check()
            req = urllib.request.Request(url, headers={
                "User-Agent": "MangoView", "Range": "bytes=%d-" % n})
            start, err = n, "연결이 끊겼습니다"
            try:
                with urllib.request.urlopen(req, timeout=20, context=ctx) as r:
                    if n and r.status != 206:
                        raise OSError("이어받기를 할 수 없습니다")
                    while n < size:
                        check()
                        b = r.read(1 << 18)
                        if not b:
                            break
                        f.write(b)
                        sha.update(b)
                        n += len(b)
                        note("받는 중 %d%%" % (n * 100 // size))
            except InterruptedError:
                raise
            except (OSError, http.client.HTTPException) as exc:
                if shutil.disk_usage(os.path.dirname(part)).free < (1 << 20):
                    raise
                dbg("fetch retry at %d: %r" % (n, exc))
                err = exc
            if n < size:            # 끊기면 받은 데부터 잇는다
                bad = 1 if n > start else bad + 1
                if bad > 4:
                    raise OSError("내려받지 못했습니다: %s" % err)
                note("다시 연결하는 중…")
                stop.wait(2 * bad)
    if n != size or sha.hexdigest() != digest:
        raise OSError("받은 파일이 원본과 달라 쓰지 않았습니다")


# ---- 음성 인식 부품(ctranslate2): NVIDIA와 Intel의 독점 라이브러리가 들어 있어 GPL인
# 망고뷰와 함께 배포하지 않고, 음성 인식을 처음 쓸 때 PyPI에서 받는다

ENGINE = "ctranslate2-4.9.3-cp313"
ENGINE_DIR = os.path.join(APP_DIR, "speechlib", ENGINE)
ENGINE_URL = ("https://files.pythonhosted.org/packages/05/05/"
              "bb0ea7944121f9d5731958ba7ea882c0ae03c1d54e181dbeaf03b72dc7f1/"
              "ctranslate2-4.9.3-cp313-cp313-win_amd64.whl")
ENGINE_SIZE = 23111481
ENGINE_SHA = "09aa8b2d1f910c7653496a4e1ab4b4f7ffa9b882715b3d41497db241b6389e43"
sys.path.append(ENGINE_DIR)     # 소스로 실행할 때는 pip로 설치한 것이 먼저다


def engine_ready() -> bool:
    from importlib.util import find_spec
    return find_spec("ctranslate2") is not None


def fetch_engine(note, stop):
    _fetch_wheel(ENGINE_DIR, "ctranslate2", ENGINE_URL, ENGINE_SIZE, ENGINE_SHA, note, stop)


def fetch_runtime(note, stop):
    """TinyASR을 돌리는 wasmtime."""
    _fetch_wheel(RUNTIME_DIR, "wasmtime", RUNTIME_URL, RUNTIME_SIZE, RUNTIME_SHA, note, stop)


def _fetch_wheel(dst, pkg, url, size, sha, note, stop):
    """부품을 받아 확인한 뒤 한꺼번에 제 이름을 붙인다."""
    import importlib
    import zipfile
    tmp = "%s.%d.part" % (dst, os.getpid())
    whl = tmp + ".whl"
    os.makedirs(os.path.dirname(tmp), exist_ok=True)
    try:
        if shutil.disk_usage(os.path.dirname(tmp)).free < 200 << 20:
            raise OSError("음성 인식 부품을 받을 디스크 공간이 부족합니다")
        fetch_file(url, size, sha, whl,
                   lambda t: note("음성 인식 부품 " + t), stop)
        note("음성 인식 부품 설치하는 중…")
        with zipfile.ZipFile(whl) as z:
            z.extractall(tmp)
        try:
            os.rename(tmp, dst)
        except OSError:            # 다른 망고뷰가 먼저 받아 두었으면 그것을 쓴다
            if not os.path.isfile(os.path.join(dst, pkg, "__init__.py")):
                raise
    finally:
        _unlink(whl)
        shutil.rmtree(tmp, ignore_errors=True)
    importlib.invalidate_caches()


# ---- cuBLAS (음성 인식을 GPU로 할 때 필요한 NVIDIA 라이브러리)

CUBLAS_DIR = os.path.join(HERE, "cublas")
CUBLAS_DLLS = {                 # 불러올 순서: 크기, SHA-256 (nvidia-cublas-cu12 12.9.2.10)
    "cublasLt64_12.dll": (
        668673536, "71705a7cf0923f4ab034d0d2620bbfc989ff669ac3d79f868b7a7c597ca559c5"),
    "cublas64_12.dll": (
        102518272, "52ce5ba0ec5327d39be6021f0f9362d2ed4d64d7206f9b5afc06398d827b8e82")}
CUBLAS_URL = ("https://files.pythonhosted.org/packages/20/e2/"
              "fc9a0e985249d873150276d5afb02e39a66817fedbf1a385724393e505ed/"
              "nvidia_cublas_cu12-12.9.2.10-py3-none-win_amd64.whl")
CUBLAS_SIZE = 553162896
CUBLAS_SHA = "623f43027d40d44ceadf0043f002bd25cf353e8f13ce90b9a87057019f560661"


def find_cublas():
    """cuBLAS가 있는 폴더 (exe 옆, pip, PATH 순서). 없으면 None."""
    from importlib.util import find_spec
    sp = find_spec("nvidia")
    for d in [CUBLAS_DIR] + [os.path.join(x, "cublas", "bin") for x in (
            sp.submodule_search_locations if sp else ())]:
        if all(os.path.isfile(os.path.join(d, n)) for n in CUBLAS_DLLS):
            return d
    p = shutil.which("cublas64_12.dll")
    return os.path.dirname(p) if p else None


class CublasFetch(threading.Thread):
    """cuBLAS를 받아 exe 옆의 cublas 폴더에 둔다. 확인이 끝난 파일만 제 이름을 갖는다."""

    def __init__(self):
        super().__init__(daemon=True)
        self.stop = threading.Event()
        self.note = "준비 중…"
        self.error = None
        self.ok = False

    def run(self):
        part = os.path.join(CUBLAS_DIR, "cublas.whl.part")
        made = not os.path.isdir(CUBLAS_DIR)
        try:
            try:
                os.makedirs(CUBLAS_DIR, exist_ok=True)
                open(part, "wb").close()
            except OSError:
                raise OSError("이 폴더에 쓸 수 없습니다. 망고뷰 폴더를 쓸 수 있는 곳으로 "
                              "옮겨 주세요: %s" % HERE)
            need = CUBLAS_SIZE + sum(v[0] for v in CUBLAS_DLLS.values()) + (64 << 20)
            if shutil.disk_usage(CUBLAS_DIR).free < need:
                raise OSError("디스크 공간이 부족합니다 (%s 필요)" % fmt_bytes(need))
            self._get(part)
            self._unpack(part)
            self.ok = True
        except InterruptedError:
            self.error = "취소했습니다"
        except Exception as exc:
            dbg("cublas FAIL %r" % exc)
            self.error = str(exc) or type(exc).__name__
        finally:
            for p in [part] + [os.path.join(CUBLAS_DIR, n + ".part") for n in CUBLAS_DLLS]:
                _unlink(p)
            if made and not self.ok:
                try:
                    os.rmdir(CUBLAS_DIR)
                except OSError:
                    pass
        if self.ok:
            SPEECH.reset()         # 다음 계산부터 GPU로 (다시 켜지 않아도 된다)

    def _check(self):
        if self.stop.is_set():
            raise InterruptedError

    def _get(self, part):
        fetch_file(CUBLAS_URL, CUBLAS_SIZE, CUBLAS_SHA, part,
                   lambda t: setattr(self, "note", t), self.stop)

    def _unpack(self, part):
        import zipfile
        self.note = "설치하는 중…"
        with zipfile.ZipFile(part) as z:
            for n, (size, want) in CUBLAS_DLLS.items():
                sha, tmp = hashlib.sha256(), os.path.join(CUBLAS_DIR, n + ".part")
                with z.open("nvidia/cublas/bin/" + n) as r, open(tmp, "wb") as f:
                    while True:
                        self._check()
                        b = r.read(1 << 20)
                        if not b:
                            break
                        f.write(b)
                        sha.update(b)
                if os.path.getsize(tmp) != size or sha.hexdigest() != want:
                    raise OSError("%s이(가) 원본과 다릅니다" % n)
        for n in CUBLAS_DLLS:
            os.replace(os.path.join(CUBLAS_DIR, n + ".part"), os.path.join(CUBLAS_DIR, n))


class SpeechEngine:
    """음성 모델 하나를 앱 전체가 나눠 쓴다. 쓰는 곳이 없으면 잠시 뒤 메모리에서 내린다."""
    IDLE_SEC = 60.0

    def __init__(self):
        self.tune = _load_json(TUNE_FILE, {})     # PC 진단에서 잰 결과
        if not isinstance(self.tune, dict):
            self.tune = {}
        m = self.tune.get("model")
        self.model = m if isinstance(m, str) and m in SPEECH_MB else SPEECH_MODEL
        self.device = None         # 올라가 있는 곳: "cuda" / "cpu"
        self.why = ""              # GPU를 쓰지 못한 까닭
        self.no_gpu = False        # GPU로 해 봤다가 안 된 뒤
        self._model = None
        self._lock = threading.Lock()
        self._ulock = threading.Lock()
        self._users = 0
        self._dll = []

    @property
    def path(self):
        return os.path.join(config.SPEECH_MODELS, self.model)

    @property
    def tiny(self):
        """TinyASR인지 (늘 CPU로 하고 cuBLAS와 속도 재기가 필요 없다)."""
        return self.model == TINY

    @property
    def on_cpu(self):
        """GPU를 쓰는 모델인데 CPU로 하고 있는지."""
        return self.device == "cpu" and not self.tiny

    def ready(self):
        return not self.need()[1]

    def has_model(self, model=None):
        m = model or self.model
        return os.path.isfile(os.path.join(config.SPEECH_MODELS, m,
                                           WASM if m == TINY else "model.bin"))

    def need(self, model=None):
        """처음 쓰기 전에 받아야 하는 것: (이름, 바이트)."""
        m = model or self.model
        n = 0 if self.has_model(m) else SPEECH_MB[m] << 20
        if runtime_ready() if m == TINY else engine_ready():
            return "모델", n
        return "부품과 모델" if n else "부품", n + (RUNTIME_SIZE if m == TINY else ENGINE_SIZE)

    def busy(self):
        return self._users > 0

    def save_tune(self, **kw):
        self.tune = dict(self.tune, **kw)
        _save_json(TUNE_FILE, self.tune)

    def reset(self, model=None):
        """모델을 내려 다음에 새 설정으로 올리게 한다. 계산 중이면 끝나기를 기다린다."""
        with self._lock:
            self._model = self.device = None
            self.no_gpu, self.why = False, ""
            if model:
                self.model = model

    def fetch(self, note):
        with self._lock:
            if not self.ready():
                self._download(note)

    def threads(self):
        n = self.tune.get("threads")
        return n if isinstance(n, int) and 0 < n <= 64 else cpu_threads()[0]

    def enter(self):
        with self._ulock:
            self._users += 1

    def leave(self):
        with self._ulock:
            self._users -= 1
        t = threading.Timer(self.IDLE_SEC, self._idle)
        t.daemon = True
        t.start()

    def _idle(self):
        with self._lock:
            with self._ulock:
                if not self._users:
                    self._model = self.device = None
                    self.no_gpu = False    # 그새 GPU 메모리가 비었을 수 있다

    def _download(self, note):
        if self.tiny:
            stop = threading.Event()
            if not runtime_ready():
                fetch_runtime(note, stop)
            if not self.has_model():
                fetch_models(self.path, fetch_file, note, stop)
            return
        if not engine_ready():
            fetch_engine(note, threading.Event())
        if not self.has_model():
            self._download_model(note)

    def _download_model(self, note):
        from faster_whisper import download_model
        part, mb = self.path + ".part", SPEECH_MB[self.model]
        os.makedirs(part, exist_ok=True)
        if shutil.disk_usage(part).free < (mb + 512) * 2 ** 20:
            raise OSError("음성 모델을 받을 디스크 공간이 부족합니다")
        over = threading.Event()

        def watch():
            while not over.wait(0.5):
                note("음성 모델 받는 중 %d%%" % min(
                    99, _dir_size(part) * 100 // (mb * 2 ** 20)))

        threading.Thread(target=watch, daemon=True).start()
        try:
            download_model(self.model, output_dir=part)
        finally:
            over.set()
        os.rename(part, self.path)     # 다 받은 것만 제 이름을 갖는다

    def _gpu_libs(self):
        """찾은 cuBLAS를 PATH를 바꾸지 않고 쓰게 한다."""
        d = find_cublas()
        if d is None:
            raise OSError("cuBLAS가 없습니다")
        ps = [os.path.join(d, n) for n in CUBLAS_DLLS]
        if all(map(os.path.isfile, ps)):
            self._dll = [ctypes.WinDLL(p, winmode=8) for p in ps]

    def _gpu_model(self):
        """GPU에 올린 모델. 쓸 수 없으면 까닭을 남기고 None."""
        import numpy as np
        from ctranslate2 import get_supported_compute_types
        from faster_whisper import WhisperModel
        gpu = gpu_info()
        tune = self.tune if self.tune.get("key") == tune_key(gpu, self.model) else {}
        if tune.get("use") == "cpu":
            self.why = tune.get("gpu_why") or "이 PC에서는 CPU가 더 빠릅니다"
            return None
        try:
            self._gpu_libs()
            can = get_supported_compute_types("cuda")
        except (RuntimeError, ValueError, OSError) as exc:
            self.why = str(exc)
            return None
        self.why = "이 GPU가 지원하는 계산 방식이 없습니다"
        for ct, need in SPEECH_GPU.items():
            if ct not in can or ct in tune.get("bad", ()):
                continue
            if gpu and gpu["free"] < need:
                # 모자라도 Windows가 시스템 메모리로 넘겨 오류 없이 몹시 느려지기만 한다
                self.why = "GPU 메모리가 부족합니다 (%d MB 남음)" % gpu["free"]
                return None
            try:
                m = WhisperModel(self.path, device="cuda", compute_type=ct)
                # 라이브러리가 없거나 메모리가 모자라면 처음 계산할 때에야 드러난다
                list(m.transcribe(np.zeros(SPEECH_SR, np.float32), language="ko",
                                  beam_size=1)[0])
                self.why = ""
                return m
            except (RuntimeError, ValueError, OSError) as exc:
                dbg("speech GPU FAIL %s %s" % (ct, exc))
                self.why, m = str(exc), None
        return None

    def _load(self):
        if self.tiny:
            self._model, self.device = TinyModel(self.path), "cpu"
            return
        from faster_whisper import WhisperModel
        if not self.no_gpu:
            self._model = self._gpu_model()
            if self._model is not None:
                self.device = "cuda"
                return
            dbg("speech GPU unused: %s" % self.why)
            self.no_gpu = True
        self._model = WhisperModel(self.path, device="cpu", compute_type="int8",
                                   cpu_threads=self.threads())
        self.device = "cpu"

    def prepare(self, note):
        with self._lock:
            if self._model is None:
                if not self.ready():
                    self._download(note)
                note("음성 모델 준비 중…")
                self._load()

    def transcribe(self, audio, lang, quit_):
        """-> (언어, 확실한지, [(시작, 끝, 글)]). 도중에 그만두면 None."""
        with self._lock:
            if self._model is None:
                self._load()
            if self.tiny:
                try:
                    return self._run_tiny(audio, lang, quit_)
                except Exception:      # 멈춘 WASM은 다시 쓸 수 없다: 다음에 새로 올린다
                    self._model = self.device = None
                    raise
            try:
                return self._run(audio, lang, quit_)
            except RuntimeError as exc:
                if self.device != "cuda":
                    raise
                dbg("speech GPU FAIL %s" % exc)     # 쓰는 중에 메모리가 모자라게 됨
                self.no_gpu, self._model, self.why = True, None, str(exc)
                self._load()
                return self._run(audio, lang, quit_)

    def _run_tiny(self, audio, lang, quit_):
        sure = lang in LANG_FILES
        if not sure:
            lang, p = self._model.detect(audio)
            if not lang:
                return "", False, []
            sure = p >= 0.7
        words = self._model.words(audio, lang, quit_)
        return None if words is None else (
            lang, sure, split_words(words, 28 if lang in ("ja", "zh") else 99))

    def _run(self, audio, lang, quit_):
        def go(lg):
            return self._model.transcribe(
                audio, language=lg or None, beam_size=5, vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 500},
                condition_on_previous_text=False, word_timestamps=True)

        segs, info = go(lang)
        sure = bool(lang) or info.language_probability >= 0.7
        if not info.duration_after_vad:
            return lang, False, []
        if not lang and (info.language not in SPEECH_LANGS or not sure):
            probs = dict(info.all_language_probs or ())
            lg, sure = max(SPEECH_LANGS, key=lambda x: probs.get(x, 0)), False
            if lg != info.language:
                segs, info = go(lg)
        out = []
        for g in segs:
            if quit_():
                return None
            tx = g.text.strip()
            if (tx and g.avg_logprob > -1.0 and g.compression_ratio < 2.4
                    and not _SPEECH_FAKE.fullmatch(tx.rstrip(".!。！ "))):
                out += split_words([(float(w.start), float(w.end), w.word)
                                    for w in g.words or ()]
                                   or [(g.start, g.end, tx)])
        return info.language, sure, out


SPEECH = SpeechEngine()


# ---- 이 PC에 맞는 음성 인식 설정 찾기
# 계산 방식마다 자신을 새 프로세스로 띄워 잰다: 드라이버 문제로 죽어도 뷰어는 멀쩡하고
# 끝나면 GPU 메모리가 바로 빈다

def cpu_threads():
    """CPU로 재 볼 스레드 수들. 첫째가 기본값. 재생할 몫으로 절반은 남긴다."""
    half = max(2, (os.cpu_count() or 4) // 2)
    out = [min(8, half)]
    for n in (min(16, half), 4):
        if n <= half and n not in out:
            out.append(n)
    return out


def tune_key(gpu, model):
    """이것이 달라지면 다시 잰다."""
    return [gpu and gpu["name"], gpu and gpu["driver"], bool(find_cublas()),
            model, os.cpu_count()]
