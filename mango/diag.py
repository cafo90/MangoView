# -*- coding: utf-8 -*-
"""PC 진단."""
from __future__ import annotations

import json
import os
import shutil

from . import config, formats, translate
from .config import HERE
from .formats import load_libs
from .speech import (
    CUBLAS_DIR, find_cublas, gpu_info, ram_mb, SPEECH, speech_available, SPEECH_LIGHT, SPEECH_MODEL,
    SPEECH_NAMES, SPEECH_OK_X, tune_key)
from .tinyasr import TINY
from .translate import addr_text
from .util import fmt_bytes


# ---- 진단

def llm_online(addr=None) -> bool:
    from http.client import HTTPConnection, HTTPException
    conn = HTTPConnection(*(addr or translate.LLM_ADDR), timeout=2)
    try:
        conn.request("GET", "/health")
        d = json.loads(conn.getresponse().read())
        return bool(d.get("loaded")) and not d.get("loading") and not d.get("asleep")
    except (OSError, HTTPException, ValueError, AttributeError):
        return False
    finally:
        conn.close()


def speed_text(x) -> str:
    return "실시간의 약 %s배" % (("%.1f" if x < 10 else "%.0f") % x)


def diagnose(cache_mb=0):
    """[(상태, 항목, 설명, 할 일)]. 상태는 ok/warn/info, 할 일은 DoctorWindow.ACTS의 키."""
    load_libs()
    rows = []

    def add(st, name, text, act=""):
        rows.append((st, name, text, act))

    gpu, lib, t = gpu_info(), find_cublas(), SPEECH.tune
    if gpu:
        try:
            old = tuple(map(int, gpu["driver"].split(".")[:2])) < (527, 41)    # CUDA 12
        except ValueError:
            old = False
        add("warn" if old else "ok", "그래픽카드",
            "%s · 메모리 %.1fGB 중 %.1fGB 남음 · 드라이버 %s%s" % (
                gpu["name"], gpu["total"] / 1024, gpu["free"] / 1024, gpu["driver"],
                "\n드라이버가 오래되어 GPU를 쓰지 못할 수 있습니다. NVIDIA 홈페이지에서 "
                "새로 설치해 주세요" if old else ""))
    else:
        add("info", "그래픽카드", "NVIDIA 그래픽카드가 없어 음성 인식은 CPU로 합니다")
    if lib:
        add("ok", "cuBLAS", "있음 · %s" % lib)
    elif gpu:
        add("warn", "cuBLAS", "없어서 음성 인식을 느린 CPU로 합니다\n"
            "약 530MB를 받습니다 (설치한 뒤 약 735MB) · %s" % CUBLAS_DIR, "cublas")
    else:
        add("info", "cuBLAS", "NVIDIA 그래픽카드가 없어 필요 없습니다")

    light = SPEECH.model == SPEECH_LIGHT
    names = {m: n if m == TINY else "%s(%s)" % (n, m) for m, n in SPEECH_NAMES.items()}
    acts = {SPEECH_MODEL: "full", SPEECH_LIGHT: "light", TINY: "tiny"}
    others = [m for m in SPEECH_NAMES if m != SPEECH.model]
    if not speech_available():
        add("warn", "음성 인식", "faster-whisper가 없어 쓸 수 없습니다")
    elif not SPEECH.ready():
        what, size = SPEECH.need()
        add("info", "음성 모델", "%s의 %s을 아직 받지 않았습니다 · 약 %s" % (
            names[SPEECH.model], what, fmt_bytes(size)),
            " ".join(["model"] + [acts[m] for m in others]))
    else:
        slow = (t.get("key") == tune_key(gpu, SPEECH.model) and not light and not SPEECH.tiny
                and not t["low"] and (t["gpu_x"] if t["use"] == "cuda" and t["gpu_x"]
                                      else t["cpu_x"]) < SPEECH_OK_X)
        size = {m: SPEECH.need(m)[1] for m in others}
        add("ok", "음성 모델", "%s\n바꿀 수 있는 것: %s" % (names[SPEECH.model], ", ".join(
            names[m] + (" · 처음에 약 %s 받음" % fmt_bytes(size[m]) if size[m] else "")
            for m in others)),
            " ".join(("!" if slow and m == SPEECH_LIGHT else "") + acts[m] for m in others))
        if SPEECH.tiny:
            add("ok", "음성 인식 속도", "CPU만 씁니다. 찾을 설정이 없습니다")
        elif t.get("key") != tune_key(gpu, SPEECH.model):
            add("info", "음성 인식 속도", "아직 이 PC에 맞는 설정을 찾지 않았습니다", "tune")
        else:
            on = t["use"] == "cuda" and t["gpu_x"]
            x = t["gpu_x"] if on else t["cpu_x"]
            tx = "%s 사용 · %s" % ("GPU" if on else "CPU", speed_text(x))
            if on:
                tx += " (%s)" % t["gpu"]
                if t["cpu_x"]:
                    tx += " · CPU는 약 %.1f배" % t["cpu_x"]
            elif t["threads"]:
                tx += " (스레드 %d개)" % t["threads"]
            failed, slow = bool(t["gpu_why"]) and not on, x < SPEECH_OK_X
            if failed:
                tx += "\nGPU: " + t["gpu_why"]
            if slow:
                tx += "\n자막이 재생을 따라가지 못할 수 있습니다" + (
                    "" if light else ". 가벼운 모델은 빠르지만 덜 정확합니다 "
                    "(위의 음성 모델 줄에서 바꿉니다)")
            add("warn" if slow or failed else "ok", "음성 인식 속도", tx, "tune")
        if SPEECH.why and gpu and lib:
            add("warn", "최근 음성 인식", "CPU로 했습니다: %s" % SPEECH.why[:200])
    a = addr_text(translate.LLM_ADDR)
    add(*(("ok", "자막 번역", "amperite 연결됨 · %s" % a) if llm_online() else
          ("info", "자막 번역", "%s의 amperite가 꺼져 있습니다. 켜면 한국어로 번역합니다"
           % a)), "server")

    total, free = ram_mb()
    if total:
        add("warn" if free < 1500 else "ok", "메모리", "%.0fGB 중 %.1fGB 남음%s" % (
            total / 1024, free / 1024,
            " · 메모리 캐시 한도 %dMB" % cache_mb if cache_mb else ""))
    for name, d in (("캐시 디스크", config.CACHE_ROOT), ("망고뷰 폴더", HERE)):
        try:
            n = shutil.disk_usage(d if os.path.isdir(d) else os.path.dirname(d)).free
            add("warn" if n < 3 << 30 else "ok", name, "%s 남음 · %s" % (fmt_bytes(n), d),
                "cache" if d == config.CACHE_ROOT else "")
        except OSError:
            pass
    fm = (("동영상", formats.av), ("카메라 RAW", formats.rawpy), ("HEIC", formats.pillow_heif), ("JPEG XL", formats.pillow_jxl))
    yes, no = [n for n, m in fm if m], [n for n, m in fm if not m]
    add("info" if no else "ok", "추가 형식", " · ".join(
        a + ", ".join(b) for a, b in (("지원: ", yes), ("들어 있지 않음: ", no)) if b))
    return rows


def diag_text(rows) -> str:
    mark = {"ok": "[정상]", "warn": "[주의]", "info": "[참고]"}
    return "망고뷰 %s PC 진단\n" % config.VERSION + "\n".join("%s %s: %s" % (
        mark[a], n, tx.replace("\n", "\n       ")) for a, n, tx, _act in rows)
