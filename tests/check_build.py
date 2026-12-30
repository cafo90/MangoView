# -*- coding: utf-8 -*-
"""build.py의 교체가 실패해도 쓰던 것이 남는지, --release가 멈춰야 할 때 멈추는지
가짜 폴더에서 확인한다 (몇 초)."""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import build
import notices

T = tempfile.mkdtemp()
bad = 0
_rename, _sleep = os.rename, time.sleep


def put(d, tag):
    os.makedirs(d + "/_internal/sub")
    for f in ("MangoView.exe", "_internal/a.dll", "_internal/sub/" + tag):
        with open(os.path.join(d, f), "w") as h:
            h.write(tag)


def state(d):
    r = {f: open(os.path.join(d, f)).read() for f in ("MangoView.exe", "_internal/a.dll")
         if os.path.exists(os.path.join(d, f))}
    return sorted(set(r.values())), sorted(os.listdir(d))


def case(name, want, prepare=None, verify=lambda exe: None, rename=None, fresh=False, hold=None):
    global bad
    d = tempfile.mkdtemp(dir=T)
    put(d + "/dist", "new")
    root = d + "/root"
    os.makedirs(root)
    if not fresh:
        put(root, "old")
    if prepare:
        prepare(root)
    os.rename = rename or _rename
    build.time.sleep = lambda s: _sleep(s / 20)
    err = None
    try:
        if hold:
            hold(root, lambda: build.install(d + "/dist", root, verify))
        else:
            build.install(d + "/dist", root, verify)
    except Exception as e:
        err = e
    os.rename, build.time.sleep = _rename, _sleep
    got = state(root)
    ok = got == ([want], ["MangoView.exe", "_internal"])
    bad += not ok
    print("통과" if ok else "실패", name, "->", got[0], "" if ok else got[1], "(%s)" % err if err else "")


def boom(exe):
    raise build.Fail("새 exe가 안 켜짐")


def deny(match, times):
    n = [0]

    def f(a, b):
        if match(a, b) and n[0] < times:
            n[0] += 1
            raise PermissionError("시험: 거부")
        _rename(a, b)
    return f


def crashed_first(root):       # _internal만 바꾸고 꺼짐: 옛 exe + 새 _internal
    _rename(root + "/_internal", root + "/_internal.old")
    shutil.copytree(root + "/../dist/_internal", root + "/_internal")
    shutil.copy(root + "/../dist/MangoView.exe", root + "/MangoView.exe.new")


def crashed_between(root):     # _internal이 없는 순간에 꺼짐 (실제로 겪은 상태)
    _rename(root + "/_internal", root + "/_internal.old")
    os.makedirs(root + "/_internal.new")


def crashed_no_exe(root):      # MangoView.exe가 없는 순간에 꺼짐
    crashed_first(root)
    _rename(root + "/MangoView.exe", root + "/MangoView.exe.old")


def crashed_done(root):        # 다 바꾸고 .old를 지우기 전에 꺼짐
    crashed_no_exe(root)
    _rename(root + "/MangoView.exe.new", root + "/MangoView.exe")


def locked(root, go):          # 다른 프로그램이 _internal 안의 파일을 잡고 있다
    with open(root + "/_internal/a.dll"):
        go()


def briefly(root, go):         # 잠깐 잡고 있다가 놓는다
    f = open(root + "/_internal/a.dll")
    threading.Timer(0.15, f.close).start()
    go()


case("보통 교체", "new")
case("처음 설치", "new", fresh=True)
case("새 exe가 안 켜지면 되돌림", "old", verify=boom)
case("이름 바꾸기가 세 번 거부된 뒤 됨", "new",
     rename=deny(lambda a, b: a.endswith("_internal.new"), 3))
case("새 _internal을 끝내 못 넣음", "old", rename=deny(lambda a, b: a.endswith("_internal.new"), 99))
case("새 exe를 끝내 못 넣음", "old", rename=deny(lambda a, b: a.endswith(".exe.new"), 99))
case("파일을 계속 잡고 있음", "old", hold=locked)
case("파일을 잠깐 잡고 있음", "new", hold=briefly)
for n, p in (("하나만 바뀐 채 꺼짐", crashed_first), ("_internal이 없는 채 꺼짐", crashed_between),
             ("exe가 없는 채 꺼짐", crashed_no_exe)):
    case(n + " -> 다시 교체", "new", prepare=p)
    case(n + " -> 다시 했는데 실패", "old", prepare=p, verify=boom)
case("다 바꾸고 꺼짐 -> 다시 교체", "new", prepare=crashed_done)


def release_cases():
    global bad
    r = T + "/repo"
    os.makedirs(r + "/mango")

    def write(name, text):
        with open(os.path.join(r, name), "w", encoding="utf-8") as h:
            h.write(text)

    def g(*a):
        subprocess.run(["git", "-C", r, "-c", "user.name=t", "-c", "user.email=t@t",
                        "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false"] + list(a),
                       check=True, capture_output=True)

    def commit():
        g("add", "-A")
        g("commit", "-m", "t")

    def expect(name, want):    # want: 오류에 들어 있을 말. None이면 통과해야 한다
        global bad
        try:
            err = None if build.release_check(r)[0] == "1.2.3" else "버전이 다름"
        except build.Fail as e:
            err = str(e)
        ok = err is None if want is None else want in (err or "")
        bad += not ok
        print("통과" if ok else "실패", "배포:", name, "(%s)" % err if err else "")

    g("init")
    write("mango/__init__.py", '__version__ = "1.2.3"\n')
    write("CHANGELOG.md", "## 1.2.30\n")
    commit()
    expect("변경 기록이 없음", "CHANGELOG")
    write("CHANGELOG.md", "## 1.2.3\n")
    expect("커밋하지 않음", "커밋하지 않은")
    commit()
    expect("배포해도 됨", None)
    write("new.txt", "")
    expect("git에 없는 새 파일", "커밋하지 않은")
    os.remove(r + "/new.txt")
    g("tag", "v1.2.3")
    expect("이미 있는 태그", "이미 배포한")
    write("mango/__init__.py", '__version__ = "1.2"\n')
    expect("번호 모양이 틀림", "1.2.3 모양")

    put(T + "/pack", "new")
    write("../pack/viewer_debug.log", "")
    for n in build.DOCS:
        write(n, n)
    os.makedirs(T + "/lic/x264")
    write("../lic/x264/COPYING", "")
    z = build.pack(T + "/pack", r, "1.2.3", T + "/out", T + "/lic")
    with zipfile.ZipFile(z + ".tmp") as h:
        got = sorted(h.namelist())
    ok = got == sorted("MangoView-1.2.3/" + n for n in (
        "MangoView.exe", "_internal/a.dll", "_internal/sub/new",
        "licenses/x264/COPYING") + build.DOCS)
    bad += not ok
    print("통과" if ok else "실패", "배포: zip에 넣을 것만", "" if ok else got)

    def stops(name, want, fn):
        global bad
        try:
            fn()
            err = ""
        except notices.Missing as e:
            err = str(e)
        ok = want in err if want else not err
        bad += not ok
        print("통과" if ok else "실패", "부품:", name, "(%s)" % err.split("\n")[0] if err else "")

    parts = [{"name": "x", "version": "1", "dlls": ["a.dll"]}]
    stops("모든 DLL을 앎", "", lambda: notices.match_dlls(T + "/pack/_internal", parts))
    write("../pack/_internal/sub/b.dll", "")
    stops("모르는 DLL", "sub/b.dll", lambda: notices.match_dlls(T + "/pack/_internal", parts))
    load, notices.load = notices.load, lambda: [dict(parts[0], conflict="까닭")]
    stops("배포할 수 없는 부품", "배포할 수 없습니다", notices.check_conflicts)
    notices.load = load

    def home(name, want, sha, alive=lambda url: True):
        global bad
        write("parts.json", '[{"file": "x.gz", "sha256": "%s"}, {"file": ""}]' % sha)
        got = build.parts_home(r, "9.0.0", alive)
        ok = got == want
        bad += not ok
        print("통과" if ok else "실패", "부품 소스:", name, "->", got)

    g("tag", "-d", "v1.2.3")
    for tag, sha in (("v1.9.0", "a"), ("v1.10.0", "a"), ("v1.11.0", "b")):
        write("parts.json", '[{"file": "x.gz", "sha256": "%s"}]' % sha)
        commit() if tag != "v1.10.0" else None
        g("tag", tag)
    home("같으면 처음 올린 버전 것", "1.9.0", "a")
    home("뒤에 바뀐 것과 같음", "1.11.0", "b")
    home("바뀌었으면 새로", "9.0.0", "c")
    home("처음 것이 없어졌으면 다음 것", "1.10.0", "a", lambda url: "1.9.0" not in url)
    home("다 없어졌으면 새로", "9.0.0", "a", lambda url: False)


release_cases()
shutil.rmtree(T, ignore_errors=True)
print("문제 %d개" % bad)
sys.exit(bad > 0)
