# -*- coding: utf-8 -*-
"""지금 코드를 예전 커밋과 똑같이 조작해 결과를 비교한다. 쓰는 법은 README.md."""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

T = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(T)
LIBS = os.path.join(ROOT, "_libs")
GPU = threading.Lock()      # 비디오카드를 쓰는 D는 한 번에 하나만


def source(K, name, rev):
    """시험할 소스를 작업 폴더에 둔다. rev가 없으면 지금 작업 트리."""
    d = os.path.join(K, name)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    if rev:
        z = os.path.join(K, name + ".zip")
        subprocess.run(["git", "-C", ROOT, "archive", "--format=zip", "-o", z, rev], check=True)
        shutil.unpack_archive(z, d)
    else:
        shutil.copy(os.path.join(ROOT, "mangoview.py"), d)
        shutil.copytree(os.path.join(ROOT, "mango"), os.path.join(d, "mango"),
                        ignore=shutil.ignore_patterns("__pycache__"))
    return d


def ui(K, name, part):
    out = os.path.join(K, "out", name + part)
    cmd = [sys.executable, os.path.join(T, "hidden.py"), "120", sys.executable,
           os.path.join(T, "drive.py"), os.path.join(K, name), part, out, K, LIBS]
    if part == "D":
        with GPU:
            subprocess.run(cmd)
    else:
        subprocess.run(cmd)


def cli(K, name):
    """창 없는 명령: --smoke, --doctor, --bench"""
    out = os.path.join(K, "out", name + "E")
    shutil.rmtree(out, ignore_errors=True)
    app = os.path.join(out, "la", "MangoView")
    shutil.copytree(K + "/model", app + "/whisper/small")
    with open(app + "/tune.json", "w") as f:
        f.write('{"model": "small"}')
    env = dict(os.environ, LOCALAPPDATA=os.path.join(out, "la"), PYTHONPATH=LIBS,
               PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    text = []
    for a, f in ((["--smoke", "40", K + "/data/lib"], None),
                 (["--doctor", out + "/doctor.txt"], out + "/doctor.txt"),
                 (["--bench", "cpu:4", out + "/bench.json"], out + "/bench.json")):
        p = subprocess.run([sys.executable, os.path.join(K, name, "mangoview.py")] + a, env=env,
                           capture_output=True, text=True, encoding="utf-8", timeout=100)
        text += (p.stdout + p.stderr).splitlines()
        text += open(f, encoding="utf-8").read().splitlines() if f else []
    with open(out + "/res.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(text))


def norm(o):
    s = json.dumps(o, ensure_ascii=False)
    s = re.sub(r"127\.0\.0\.1:\d+", "ADDR", s)      # 시험 서버의 임의 포트
    return re.sub(r"<(?:mango\.)?\w+\.(\w+) object at 0x\w+>", r"<\1>", s)


def compare(K, parts):
    bad = 0

    def differ(part, what, a, b):
        nonlocal bad
        bad += 1
        print("다름 %s %s\n   전: %s\n   후: %s" % (part, what, a[:300], b[:300]))

    for p in parts:
        base, now = (os.path.join(K, "out", n + p) for n in ("base", "now"))
        if p == "E":
            # 걸린 시간, 남은 용량, 경로는 돌릴 때마다 다르다
            a, b = ([re.sub(r"[\d.]+ ?(초(\(누적\))?|GB)|= \d+개초.*|\"x\": [\d.]+|[A-Z]:\\\S+", "#", x)
                     for x in open(d + "/res.txt", encoding="utf-8").read().splitlines()]
                    for d in (base, now))
            for x, y in zip(a + [""] * len(b), b + [""] * len(a)):
                if x != y:
                    differ(p, "", x, y)
            print(p, "%d줄" % len(b))
            continue
        try:
            a, b = (json.load(open(d + "/res.json", encoding="utf-8")) for d in (base, now))
        except OSError as e:
            bad += 1
            print("끝까지 돌지 못함", p, e)
            continue
        for k in dict.fromkeys(list(a["R"]) + list(b["R"])):
            x, y = norm(a["R"].get(k)), norm(b["R"].get(k))
            if x != y:
                differ(p, k, x, y)
        for k in ("asked", "popped"):
            if norm(a[k]) != norm(b[k]):
                differ(p, "물은 것" if k == "asked" else "메뉴", norm(a[k]), norm(b[k]))
        for e in b["errs"]:
            bad += 1
            print("오류", p, e[-600:])

        def fails(d):
            return {re.sub(r"\d+|[A-Z]:\\\S+", "#", x[10:])[:110]
                    for x in open(d + "/debug.log", encoding="utf-8", errors="replace") if "FAIL" in x}
        for x in sorted(fails(now) - fails(base)):
            bad += 1
            print("새 FAIL 기록", p, x)
        if "@@" in open(now + "/out.txt", encoding="utf-8").read():
            print("참고: %s에서 잠깐 멈춤 (%s/out.txt의 @@)" % (p, now))
        gone = sorted(set(a["seen"]) - set(b["seen"]))
        print(p, "항목 %d, 실행된 함수 %d" % (len(b["R"]), len(b["seen"])),
              "· 전에만 실행: %s" % " ".join(gone) if gone else "")
    return bad


def main():
    sys.stdout.reconfigure(errors="replace")     # 콘솔(cp949)에 없는 글자(©)에서 멈추지 않게
    ap = argparse.ArgumentParser(description="예전 커밋과 지금 코드를 비교")
    ap.add_argument("parts", nargs="?", default="ABCDE", help="돌릴 부분 (기본 ABCDE)")
    ap.add_argument("--base", default="HEAD", help="비교할 커밋 (기본 HEAD)")
    ap.add_argument("--work", default=os.path.join(tempfile.gettempdir(), "mangoview_tests"))
    a = ap.parse_args()
    parts = a.parts.upper()
    if not parts or set(parts) - set("ABCDE"):
        ap.error("부분은 A~E입니다")
    t, K = time.time(), os.path.abspath(a.work)
    os.makedirs(os.path.join(K, "out"), exist_ok=True)
    sys.path.insert(0, T)
    import make_data
    make_data.make(K)
    if "B" in parts:
        make_data.tiny(K)
    source(K, "base", a.base)
    source(K, "now", None)
    for n in ("base", "now"):
        for p in parts:            # 지난번 결과를 이번 것으로 착각하지 않게
            shutil.rmtree(os.path.join(K, "out", n + p), ignore_errors=True)
    bad = subprocess.run([sys.executable, os.path.join(T, "check.py"), K + "/now"]).returncode
    with ThreadPoolExecutor(6) as ex:
        js = [ex.submit(cli, K, n) if p == "E" else ex.submit(ui, K, n, p)
              for p in sorted(parts, key=lambda p: p != "D") for n in ("base", "now")]
    for j in js:
        j.result()
    bad += compare(K, parts)
    print("== %s (%.0f초)" % ("문제 %d개" % bad if bad else "모두 같음", time.time() - t))
    sys.exit(bad > 0)


if __name__ == "__main__":
    main()
