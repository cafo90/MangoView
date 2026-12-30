# -*- coding: utf-8 -*-
"""이 PC에 맞는 음성 인식 설정 찾기."""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import tempfile
import threading
import time

from . import formats
from .config import _load_json, dbg, HERE
from .formats import load_libs
from .speech import cpu_threads, find_cublas, gpu_info, SPEECH, SPEECH_GPU, SPEECH_SR, tune_key
from .util import _unlink
from .video import AudioConv


def bench_model(m):
    """30초 소리를 듣는 데 걸릴 시간으로 실시간의 몇 배인지 어림한다."""
    import ctranslate2
    import numpy as np
    noise = np.random.default_rng(0).normal(0, 0.05, SPEECH_SR * 30).astype(np.float32)
    feats = m.feature_extractor(noise)[:, :3000]
    tid = m.hf_tokenizer.token_to_id
    prompt = [tid("<|%s|>" % x) for x in (
        "startoftranscript", "ko", "transcribe", "notimestamps")]
    best = None
    for _ in range(2):             # 첫 번은 준비 시간이 섞인다
        t = time.perf_counter()
        enc = m.encode(feats)
        # 끝내지 못하게 해서 늘 같은 양을 계산한다
        m.model.generate(enc, [prompt], beam_size=5, max_length=120,
                         suppress_blank=False, suppress_tokens=[tid("<|endoftext|>")])
        dt = time.perf_counter() - t
        best = min(best or dt, dt)
        if dt > 10:
            break
    out = np.array(enc.to_device(ctranslate2.Device.cpu).to(ctranslate2.DataType.float32))
    if not np.isfinite(out).all():
        raise ValueError("계산 결과가 올바르지 않습니다")
    # 실제로는 언어 확인과 시각 맞추기로 두 배쯤, 말소리 찾기 등에 0.35초쯤 더 든다
    return round(30.0 / (2 * best + 0.35), 1)


def hear_file(path):
    """소리 파일을 지금 모델로 알아들은 결과 (exe 시험용)."""
    import numpy as np
    load_libs()
    rs = AudioConv("s16", "mono", SPEECH_SR)
    with formats.av.open(path) as c:
        x = [np.frombuffer(bytes(r.planes[0])[:r.samples * 2], np.int16)
             for f in c.decode(audio=0) for r in rs.resample(f)]
    return SPEECH.transcribe(np.concatenate(x).astype(np.float32) / 32768.0, "", lambda: False)


def bench_child(spec, out):
    """새 프로세스에서 한 가지를 잰다. spec: "cuda:int8_float16" 또는 "cpu:8,4".
    "hear:파일"은 재지 않고 알아들은 말을 적는다."""
    ctypes.windll.kernel32.SetErrorMode(0x8003)      # 죽어도 오류 창을 띄우지 않는다
    res = {}
    try:
        dev, arg = spec.split(":", 1)
        if dev != "hear":
            from faster_whisper import WhisperModel
        if dev == "hear":
            res["lang"], _sure, res["cues"] = hear_file(arg)
        elif dev == "cuda":
            from ctranslate2 import get_supported_compute_types
            SPEECH._gpu_libs()
            if arg not in get_supported_compute_types("cuda"):
                raise ValueError("지원하지 않는 방식입니다")
            res["x"] = bench_model(WhisperModel(SPEECH.path, device="cuda", compute_type=arg))
        else:
            for n in map(int, arg.split(",")):
                x = bench_model(WhisperModel(SPEECH.path, device="cpu", compute_type="int8",
                                             cpu_threads=n))
                # 조금 빠른 정도면 앞의 것(기본값)을 그대로 쓴다
                if x > res.get("x", 0) * 1.1:
                    res = {"x": x, "threads": n}
    except Exception as exc:
        res["error"] = str(exc) or type(exc).__name__
    with open(out, "w", encoding="utf-8") as f:
        json.dump(res, f)


class Tuner(threading.Thread):
    """GPU와 CPU를 차례로 재서 빠른 쪽을 SPEECH.tune에 남긴다."""

    def __init__(self):
        super().__init__(daemon=True)
        self.stop = threading.Event()
        self.note = "준비 중…"
        self.error = None
        self.ok = False

    def run(self):
        try:
            SPEECH.reset()
            self._tune()
            SPEECH.reset()
            self.ok = True
        except InterruptedError:
            self.error = "취소했습니다"
        except Exception as exc:
            dbg("tune FAIL %r" % exc)
            self.error = str(exc) or type(exc).__name__

    def _tune(self):
        if SPEECH.tiny:
            return                 # 고를 설정이 없다
        gpu = gpu_info()
        res = {"key": tune_key(gpu, SPEECH.model), "bad": [], "low": False, "gpu": None,
               "gpu_x": 0, "cpu_x": 0, "threads": None, "gpu_why": "", "use": "cpu"}
        if gpu and find_cublas():
            for ct, need in SPEECH_GPU.items():
                free = (gpu_info() or gpu)["free"]
                if free < need:
                    res["low"] = True      # 지금만 그럴 수 있으니 GPU를 막지는 않는다
                    res["gpu_why"] = "메모리가 부족해 재지 못했습니다 (%d MB 남음)" % free
                    break
                self.note = "GPU 속도를 재는 중…"
                r = self._child("cuda:" + ct)
                if r.get("x"):
                    res.update(gpu=ct, gpu_x=r["x"], gpu_why="")
                    break
                res["bad"].append(ct)
                res["gpu_why"] = r.get("error") or "재지 못했습니다"
        self.note = "CPU 속도를 재는 중…"
        r = self._child("cpu:" + ",".join(map(str, cpu_threads())))
        res.update(cpu_x=r.get("x", 0), threads=r.get("threads"))
        if not res["cpu_x"] and not res["gpu_x"]:
            raise OSError(r.get("error") or "속도를 재지 못했습니다")
        if res["low"] or res["gpu_x"] >= res["cpu_x"]:
            res["use"] = "cuda"
        SPEECH.save_tune(**res)

    def _child(self, spec):
        fd, out = tempfile.mkstemp(".json", "mango_tune")
        os.close(fd)
        cmd = [sys.executable] + ([] if getattr(sys, "frozen", False)
                                  else [os.path.join(HERE, "mangoview.py")])
        # exe가 자신을 다시 띄울 때 새 실행으로 다루게 한다
        env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
        p = subprocess.Popen(cmd + ["--bench", spec, out], env=env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL,
                             creationflags=0x08004000)   # 창 없이, 낮은 우선순위로
        try:
            end = time.monotonic() + 300
            while p.poll() is None:
                if self.stop.wait(0.1):
                    raise InterruptedError
                if time.monotonic() > end:
                    return {"error": "너무 오래 걸립니다"}
            r = _load_json(out, None)
            return r if isinstance(r, dict) else {
                "error": "계산하다가 멈췄습니다 (코드 %d)" % p.returncode}
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
            _unlink(out)


class ModelTask(threading.Thread):
    """음성 모델을 (바꾸고) 받는다."""
    stop = None                    # 도중에 멈출 수 없다 (끊기면 다음에 이어받는다)

    def __init__(self, model=None):
        super().__init__(daemon=True)
        self.model = model
        self.note = "음성 모델 준비 중…"
        self.error = None
        self.ok = False

    def run(self):
        old = SPEECH.model
        try:
            if self.model:
                SPEECH.reset(self.model)
            SPEECH.fetch(lambda s: setattr(self, "note", s))
            SPEECH.save_tune(model=SPEECH.model)
            self.ok = True
        except Exception as exc:
            dbg("model FAIL %r" % exc)
            self.error = "모델을 받지 못했습니다: %s" % (str(exc) or type(exc).__name__)
            SPEECH.reset(old)
