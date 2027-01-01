# -*- coding: utf-8 -*-
"""exe를 빌드해 시험하고, 통과하면 이 폴더의 MangoView.exe와 _internal을 바꾼다.

  python build.py              # 빌드 -> 시험 -> 교체 -> 바꾼 exe 확인
  python build.py --no-install # 빌드와 시험만
  python build.py --release    # 배포할 zip, SHA-256, (부품이 바뀌었으면) 부품 소스를 dist 폴더에

빌드는 임시 폴더에서 하므로 시험에 떨어지면 쓰던 exe는 그대로다. 교체하다 막히면 되돌린다.
버전은 mango/__init__.py에서 읽는다. 배포 순서는 tests/README.md.
cublas, _libs와 사용자 설정은 건드리지 않는다. 시험 자료를 만들 때 ffmpeg가 필요하다(tests/README.md).
"""
import argparse
import filecmp
import glob
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor

import notices
from mango.config import SOURCE_URL

ROOT = os.path.dirname(os.path.abspath(__file__))
TESTS = os.path.join(ROOT, "tests")
WORK = os.path.join(tempfile.gettempdir(), "mangoview_build")
DATA = os.path.join(tempfile.gettempdir(), "mangoview_tests")      # tests/run.py와 함께 쓴다
PARTS = ("_internal", "MangoView.exe")
DOCS = ("LICENSE", "사용법.txt", "CHANGELOG.md")                              # 배포 zip에 함께 넣는다


class Fail(Exception):
    pass


def retry(fn, *a):
    """막 만든 파일은 백신 등이 잠깐 잡고 있을 수 있다: 10초까지 기다린다."""
    for k in range(20):
        try:
            return fn(*a)
        except OSError:
            if k == 19:
                raise
            time.sleep(0.5)


def remove(p):
    if os.path.isdir(p):
        retry(shutil.rmtree, p)
    elif os.path.exists(p):
        retry(os.remove, p)


def in_use(exe):
    """실행 중인 exe는 쓰기로 열리지 않는다."""
    try:
        with open(exe, "r+b"):
            return False
    except FileNotFoundError:
        return False
    except PermissionError:
        return True


def recover(root):
    """지난번에 교체하다 꺼졌으면 쓰던 것을 되살리고 남은 것을 치운다."""
    old = [p for p in PARTS if os.path.exists(os.path.join(root, p + ".old"))]
    # .new가 남았으면 다 바꾸기 전에 멈춘 것: 하나만 바뀌어 짝이 안 맞을 수 있다
    if old and any(os.path.exists(os.path.join(root, p + ".new"))
                   or not os.path.exists(os.path.join(root, p)) for p in PARTS):
        for p in old:
            remove(os.path.join(root, p))
            retry(os.rename, os.path.join(root, p + ".old"), os.path.join(root, p))
        print("지난번에 멈춘 교체를 되돌렸습니다")
    for p in PARTS:
        remove(os.path.join(root, p + ".new"))
        remove(os.path.join(root, p + ".old"))


def git(root, *a):
    p = subprocess.run(["git", "-C", root] + list(a), capture_output=True, text=True,
                       encoding="utf-8")
    if p.returncode:
        raise Fail("git %s: %s" % (a[0], p.stderr.strip()))
    return p.stdout.strip()


def base_version(root):
    with open(os.path.join(root, "mango", "__init__.py"), encoding="utf-8") as f:
        m = re.search(r'^__version__ = "(\d+\.\d+\.\d+)"', f.read(), re.M)
    if not m:
        raise Fail("mango/__init__.py의 __version__이 1.2.3 모양이 아닙니다")
    return m[1]


def dev_version(root):
    return "%s+%s%s" % (base_version(root), git(root, "rev-parse", "--short", "HEAD"),
                        ".dirty" if git(root, "status", "--porcelain") else "")


def release_check(root):
    """배포해도 되는 상태인지 보고 (버전, 커밋)을 돌려준다."""
    v = base_version(root)
    if git(root, "status", "--porcelain"):
        raise Fail("커밋하지 않은 변경이 있습니다. 커밋한 뒤 다시 해 주세요")
    if git(root, "tag", "--list", "v" + v):
        raise Fail("v%s는 이미 배포한 버전입니다. mango/__init__.py의 번호를 올리세요" % v)
    with open(os.path.join(root, "CHANGELOG.md"), encoding="utf-8") as f:
        if "## " + v not in f.read().splitlines():
            raise Fail('CHANGELOG.md에 "## %s" 항목이 없습니다' % v)
    return v, git(root, "rev-parse", "HEAD")


def parts_url(version):
    return "%s/releases/download/v%s/MangoView-%s-parts-src.zip" % (SOURCE_URL, version, version)


def online(url):
    return not subprocess.run(["curl", "-sSfIL", "--retry", "2", "-m", "60", "-o", os.devnull, url],
                              capture_output=True).returncode


def parts_home(root, version, alive=online):
    """부품 소스 묶음이 있는 버전. 소스가 똑같은 배포판의 묶음이 받아지면 다시 올리지 않고 그것을 쓴다."""
    def sources(text):
        return {(x["file"], x["sha256"]) for x in json.loads(text) if x["file"]}

    with open(os.path.join(root, "parts.json"), encoding="utf-8") as f:
        now = sources(f.read())
    for tag in git(root, "tag", "--list", "v*", "--sort=v:refname").split():
        # 처음 나온 버전부터: 뒤의 것은 묶음 없이 주소만 적었을 수 있다
        if sources(git(root, "show", tag + ":parts.json")) == now and alive(parts_url(tag[1:])):
            return tag[1:]
    return version


def pack(dist, root, version, out, licenses):
    """dist의 exe와 _internal만 골라 묶는다 (시험하며 생긴 기록 파일은 빼고). zip 경로를 돌려준다."""
    top = "MangoView-" + version
    z = os.path.join(out, top + "-win64.zip")
    os.makedirs(out, exist_ok=True)
    files = [os.path.join(dist, "MangoView.exe")]
    for d, _, names in os.walk(os.path.join(dist, "_internal")):
        files += [os.path.join(d, n) for n in names]
    with zipfile.ZipFile(z + ".tmp", "w", zipfile.ZIP_DEFLATED) as h:
        for f in sorted(files):
            h.write(f, top + "/" + os.path.relpath(f, dist).replace("\\", "/"))
        for n in DOCS:
            h.write(os.path.join(root, n), top + "/" + n)
        for d, _, names in os.walk(licenses):
            for n in names:
                p = os.path.join(d, n)
                h.write(p, top + "/licenses/" + os.path.relpath(p, licenses).replace("\\", "/"))
    return z


def release(dist, version, commit, home):
    """묶은 zip을 풀어 켜 본 뒤에야 제 이름을 붙인다. home: 부품 소스 묶음이 있는 버전."""
    out = os.path.join(ROOT, "dist")
    lic = os.path.join(WORK, "licenses")
    notices.collect(os.path.join(WORK, "build", "MangoView"), os.path.join(dist, "_internal"), lic,
                    parts_url(home))
    z = pack(dist, ROOT, version, out, lic)
    files = [z]
    if home == version:
        files.append(os.path.join(out, "MangoView-%s-parts-src.zip" % version))  # GitHub는 한글 이름을 바꾼다
    try:
        for p in files[1:]:
            notices.pack_sources(p + ".tmp")
        test_dir = os.path.join(WORK, "unzipped")
        with zipfile.ZipFile(z + ".tmp") as h:
            h.extractall(test_dir)             # 풀면서 CRC도 확인한다
        text = doctor(os.path.join(test_dir, "MangoView-" + version, "MangoView.exe"), "t_zipped")
        if text.splitlines()[0] != "망고뷰 %s PC 진단" % version:
            raise Fail("exe의 버전이 다릅니다: " + text.splitlines()[0])
        if release_check(ROOT) != (version, commit):
            raise Fail("빌드하는 동안 커밋이 바뀌었습니다")
        sums = ""
        for p in files:
            with open(p + ".tmp", "rb") as f:
                sums += "%s *%s\n" % (hashlib.file_digest(f, "sha256").hexdigest(),
                                      os.path.basename(p))
        for p in files:
            retry(os.replace, p + ".tmp", p)
    finally:
        for p in files:
            remove(p + ".tmp")
    with open(os.path.join(out, "MangoView-%s-SHA256.txt" % version), "w", encoding="utf-8",
              newline="\n") as f:
        f.write(sums)
    return files, sums


def build(version):
    if not os.path.isdir(os.path.join(ROOT, "_libs", "paramiko")):
        raise Fail("_libs 폴더가 없습니다. MangoView.spec 맨 위의 pip 명령으로 만드세요")
    if subprocess.run([sys.executable, os.path.join(TESTS, "check.py")]).returncode:
        raise Fail("코드 검사에서 문제가 나왔습니다")
    remove(WORK)
    os.makedirs(WORK)
    log = os.path.join(WORK, "build.log")
    with open(log, "w", encoding="utf-8") as f:
        code = subprocess.run([sys.executable, "-m", "PyInstaller", "-y", "--log-level", "WARN",
                               "--distpath", WORK + "/dist", "--workpath", WORK + "/build",
                               "MangoView.spec"], cwd=ROOT, stdout=f, stderr=f,
                              env=dict(os.environ, MANGO_VERSION=version)).returncode
    dist = os.path.join(WORK, "dist", "MangoView")
    if code or not os.path.isfile(os.path.join(dist, "MangoView.exe")):
        raise Fail("빌드하지 못했습니다. 기록: " + log)
    return dist


def env(la, **kw):
    """설정과 캐시는 임시 폴더에, 소리는 끄고."""
    app = os.path.join(la, "MangoView")
    os.makedirs(app)
    with open(os.path.join(app, "viewer_state.json"), "w") as f:
        json.dump({"muted": True}, f)
    return dict(os.environ, LOCALAPPDATA=la, IV_ASSOC="Software\\MangoViewTest\\build", **kw)


def doctor(exe, name):
    out = os.path.join(WORK, name)
    remove(out)
    e = env(out)
    p = subprocess.run([exe, "--doctor", out + "/doctor.txt"], env=e, timeout=90)
    try:
        with open(out + "/doctor.txt", encoding="utf-8") as f:
            text = f.read()
    except OSError:
        raise Fail("진단 결과가 없습니다 (종료 코드 %s)" % p.returncode) from None
    # 설정이 빈 새 PC에서는 음성 인식 부품도 받으라고 해야 한다 (exe에 섞여 들어가지 않았는지)
    for want in ("지원: 동영상, 카메라 RAW, HEIC, JPEG XL", "부품과 모델을 아직 받지"):
        if want not in text:
            raise Fail("빠진 것이 있습니다: %s\n%s" % (want, text))
    return text


def bench(exe, name):
    """음성 인식 라이브러리와 모델 파일이 exe 안에서 도는지."""
    out = os.path.join(WORK, name)
    remove(out)
    e = env(out)
    app = os.path.join(out, "MangoView")
    shutil.copytree(DATA + "/model", app + "/whisper/small")
    shutil.copytree(DATA + "/engine/MangoView/speechlib", app + "/speechlib")
    with open(app + "/tune.json", "w") as f:
        f.write('{"model": "small"}')
    subprocess.run([exe, "--bench", "cpu:4", out + "/bench.json"], env=e, timeout=90)
    with open(out + "/bench.json", encoding="utf-8") as f:
        r = json.load(f)
    if not r.get("x"):
        raise Fail("음성 인식이 안 됩니다: %s" % r)


def hear(exe, name):
    """앱이 받은 TinyASR이 exe 안에서 한국어를 알아듣는지."""
    out = os.path.join(WORK, name)
    remove(out)
    e = env(out)
    app = os.path.join(out, "MangoView")
    for n in ("speechlib", "whisper"):
        shutil.copytree(DATA + "/tiny/MangoView/" + n, app + "/" + n)
    with open(app + "/tune.json", "w") as f:
        f.write('{"model": "tinyasr"}')
    subprocess.run([exe, "--bench", "hear:" + DATA + "/data/ko.wav", out + "/hear.json"], env=e,
                   timeout=90)
    with open(out + "/hear.json", encoding="utf-8") as f:
        r = json.load(f)
    if r.get("lang") != "ko" or not r.get("cues"):
        raise Fail("TinyASR이 안 됩니다: %s" % r)


def window(exe, name, target, want, first, see=""):
    """보이지 않는 화면에서 연다. 첫 파일을 크게 보기로 열고, 스캔과 썸네일이 되는지 본다.
    see: 탐색기에서 더블클릭한 것처럼 파일로 켰을 때 크게 떠야 하는 파일"""
    out = os.path.join(WORK, name)
    remove(out)
    e = env(out, IV_OPEN=str(first or ""))
    p = subprocess.run([sys.executable, os.path.join(TESTS, "hidden.py"), "10", exe,
                        os.path.normpath(target)], env=e, capture_output=True, text=True)
    if "TIMEOUT" not in p.stdout:      # 10초 뒤 hidden.py가 닫는 것이 정상
        raise Fail("켜자마자 꺼졌습니다: %s" % name)
    got = thumbs = 0
    for d in glob.glob(out + "/MangoView/cache_*"):
        db = sqlite3.connect(d + "/meta.db")
        got = max(got, db.execute("select count(*) from files where width > 0").fetchone()[0])
        db.close()
        thumbs = max(thumbs, len(os.listdir(d + "/thumbs")))
    if got != want or not thumbs:
        raise Fail("%s: 파일 %d/%d개, 썸네일 %d개" % (name, got, want, thumbs))
    if see:
        with open(out + "/MangoView/positions.json", encoding="utf-8") as f:
            if see not in [v.get("name") for v in json.load(f).values()]:
                raise Fail("파일로 켰을 때 그 파일이 뜨지 않습니다: %s" % see)


def test(dist):
    sys.path.insert(0, TESTS)
    import make_data
    os.makedirs(DATA, exist_ok=True)
    make_data.make(DATA)
    make_data.tiny(DATA)
    # 음성 인식 부품은 exe에 없고 앱이 받는다: 앱의 코드로 받아 둔다 (이미 받았으면 그대로)
    code = ("import os, threading; from mango import speech as s; "
            "os.path.isdir(s.ENGINE_DIR) or s.fetch_engine(print, threading.Event())")
    if subprocess.run([sys.executable, "-c", code], cwd=ROOT, stdout=subprocess.DEVNULL,
                      env=dict(os.environ, LOCALAPPDATA=DATA + "/engine")).returncode:
        raise Fail("음성 인식 부품을 받지 못했습니다")
    exe = os.path.join(dist, "MangoView.exe")
    with ThreadPoolExecutor(6) as ex:
        js = [ex.submit(doctor, exe, "t_doctor"), ex.submit(bench, exe, "t_bench"),
              ex.submit(hear, exe, "t_hear"),
              ex.submit(window, exe, "t_folder", DATA + "/data/lib", 36, 1),
              ex.submit(window, exe, "t_zip", DATA + "/data/눌린.zip", 9, 1),
              ex.submit(window, exe, "t_file", DATA + "/data/lib/사진 05.jpg", 36, 0, "사진 05.jpg")]
    for j in js:
        j.result()


def same(a, b):
    c = filecmp.dircmp(a, b, ignore=[])
    return not (c.left_only or c.right_only or c.funny_files) \
        and not any(filecmp.cmpfiles(a, b, c.common_files, shallow=False)[1:]) \
        and all(same(os.path.join(a, d), os.path.join(b, d)) for d in c.common_dirs)


def install(dist, root, verify):
    """새것을 옆에 다 복사해 확인한 뒤 이름만 바꾼다. 어디서든 실패하면 쓰던 것으로 되돌린다."""
    def at(p):
        return os.path.join(root, p)

    if in_use(at("MangoView.exe")):
        raise Fail("망고뷰가 켜져 있습니다. 닫고 다시 해 주세요")
    recover(root)
    done = []                  # 되돌릴 때 거꾸로 밟을 (지금 이름, 원래 이름)
    try:
        shutil.copytree(os.path.join(dist, "_internal"), at("_internal.new"))
        shutil.copy2(os.path.join(dist, "MangoView.exe"), at("MangoView.exe.new"))
        if not same(os.path.join(dist, "_internal"), at("_internal.new")) or not filecmp.cmp(
                os.path.join(dist, "MangoView.exe"), at("MangoView.exe.new"), shallow=False):
            raise Fail("복사한 파일이 빌드와 다릅니다")
        for p in PARTS:
            for a, b in ((p, p + ".old"), (p + ".new", p)):
                if a == p and not os.path.exists(at(a)):
                    continue               # 처음 설치
                retry(os.rename, at(a), at(b))
                done.append((at(b), at(a)))
        verify(at("MangoView.exe"))
    except BaseException:
        for a, b in reversed(done):
            retry(os.rename, a, b)
        for p in PARTS:
            remove(at(p + ".new"))
        if done:
            print("교체를 되돌렸습니다. 쓰던 exe는 그대로입니다")
        raise
    for p in PARTS:
        try:
            remove(at(p + ".old"))
        except OSError as e:
            print("옛 파일을 지우지 못했습니다 (다음에 치웁니다): %s" % e)


def verify_installed(exe):
    text = doctor(exe, "t_final")
    print("\n".join("  " + x for x in text.splitlines() if "cuBLAS" in x))


def main():
    ap = argparse.ArgumentParser(description="exe 빌드, 시험, 교체")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--no-install", action="store_true", help="빌드와 시험만 하고 바꾸지 않는다")
    g.add_argument("--release", action="store_true",
                   help="배포할 zip과 SHA-256을 dist 폴더에 만든다 (태그와 업로드는 직접)")
    a = ap.parse_args()
    t = time.time()

    def say(m):
        print("[%2.0f초] %s" % (time.time() - t, m), flush=True)

    try:
        if a.release:
            version, commit = release_check(ROOT)
            notices.check_conflicts()
            say("부품 소스를 확인하는 중…")
            home = parts_home(ROOT, version)
            if home == version:
                notices.fetch()
                say("부품 소스를 새로 묶습니다 (같은 묶음이 GitHub에 없음)")
            else:
                say("부품 소스는 v%s에 올린 것을 씁니다" % home)
        else:
            version = dev_version(ROOT)
        if not (a.no_install or a.release) and in_use(os.path.join(ROOT, "MangoView.exe")):
            raise Fail("망고뷰가 켜져 있습니다. 닫고 다시 해 주세요")
        say("%s 빌드하는 중…" % version)
        dist = build(version)
        say("exe를 시험하는 중…")
        test(dist)
        if a.no_install:
            say("시험 통과. 빌드한 곳: " + dist)
            return
        if a.release:
            say("zip을 만들고 풀어서 시험하는 중…")
            files, sums = release(dist, version, commit, home)
            for p in files:
                say("만듦: %s (%.0fMB)" % (p, os.path.getsize(p) / 1e6))
            print(sums + "릴리스 설명에 적을 부품 소스 주소: " + parts_url(home))
            print("직접 풀어서 확인한 뒤 tests/README.md의 \"배포\" 4번대로 올립니다 (버전 %s, 커밋 %s)"
                  % (version, commit[:12]))
            return
        say("교체하는 중…")
        install(dist, ROOT, verify_installed)
        say("끝: MangoView.exe를 바꿨습니다")
    except (Fail, notices.Missing, OSError, subprocess.SubprocessError, ValueError) as e:
        sys.exit("실패: %s" % e)


if __name__ == "__main__":
    main()
