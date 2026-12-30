# -*- coding: utf-8 -*-
"""배포할 때 부품들의 라이선스와 소스를 챙긴다. build.py --release가 쓴다.

parts.json: DLL로 들어가는 부품들의 버전, 라이선스, 소스 주소. 패키지 버전을 올리면 함께 고친다.
licenses/: 패키지 안에 라이선스 파일이 없는 부품들의 원문.
빠지거나 어긋난 것이 있으면 Missing을 던진다.
"""
import ast
import fnmatch
import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.abspath(__file__))
TEXTS = os.path.join(ROOT, "licenses")
CACHE = os.path.join(ROOT, "_parts")       # 받은 소스 (git에는 넣지 않는다)
IS_TEXT = re.compile(r"(licen[cs]e|copying|notice|authors)[^/]*$", re.I)


class Missing(Exception):
    pass


def load():
    with open(os.path.join(ROOT, "parts.json"), encoding="utf-8") as f:
        return json.load(f)


def check_conflicts():
    """배포하면 안 되는 부품이 들어 있으면 멈춘다 (parts.json의 conflict)."""
    bad = ["%s %s: %s" % (x["name"], x["version"], x["conflict"])
           for x in load() if x.get("conflict")]
    if bad:
        raise Missing("이 부품들 때문에 아직 배포할 수 없습니다\n  - " + "\n  - ".join(bad))


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def packages(build_dir):
    """PyInstaller 기록에 있는 파일들이 어느 패키지 것인지 찾아 {이름: 패키지}로."""
    owner = {}
    for d in importlib.metadata.distributions(path=[os.path.join(ROOT, "_libs")] + sys.path):
        for f in d.files or []:
            owner.setdefault(os.path.normcase(os.path.abspath(d.locate_file(f))), d)
    used, unknown = {}, set()
    base = tuple(os.path.normcase(os.path.abspath(p)) + os.sep for p in (
        ROOT, build_dir, os.environ["SystemRoot"], sys.base_prefix))
    site = os.sep + "site-packages" + os.sep
    for toc in ("PYZ-00.toc", "COLLECT-00.toc"):
        with open(os.path.join(build_dir, toc), encoding="utf-8") as f:
            todo = [ast.literal_eval(f.read())]
        while todo:
            x = todo.pop()
            if isinstance(x, (list, tuple)):
                todo += x
            elif isinstance(x, str) and os.path.isabs(x) and os.path.isfile(x):
                p = os.path.normcase(os.path.abspath(x))
                if p in owner:
                    used[norm(owner[p].metadata["Name"])] = owner[p]
                elif p.endswith(".dll"):
                    pass                   # match_dlls가 본다
                elif not p.startswith(base) or site in p or os.sep + "_libs" + os.sep in p:
                    unknown.add(x)
    if unknown:
        raise Missing("어느 패키지 것인지 모르는 파일: " + ", ".join(sorted(unknown)[:5]))
    used["pyinstaller"] = importlib.metadata.distribution("pyinstaller")   # exe의 시작 부분
    return used


def check_versions(used):
    """requirements*.txt와 실제로 들어간 버전이 같은지."""
    want = {}
    for n in ("requirements.txt", "requirements-libs.txt"):
        with open(os.path.join(ROOT, n), encoding="utf-8") as f:
            for m in re.finditer(r"^([\w.-]+)==(\S+)", f.read(), re.M):
                want[norm(m[1])] = m[2]
    diff = ["%s %s (목록: %s)" % (n, d.version, want.get(n, "없음"))
            for n, d in sorted(used.items()) if want.get(n) != d.version]
    if diff:
        raise Missing("requirements.txt와 다른 패키지: %s\n패키지를 바꿨으면 parts.json의 소스도 "
                      "맞는지 확인하세요" % ", ".join(diff))


def match_dlls(internal, parts):
    """모든 DLL에 주인이 있는지 본다."""
    left = []
    for d, _, names in os.walk(internal):
        for n in names:
            p = os.path.relpath(os.path.join(d, n), internal).replace("\\", "/")
            if n.lower().endswith(".dll") and not any(
                    fnmatch.fnmatch(p.lower(), g.lower()) for x in parts for g in x["dlls"]):
                left.append(p)
    if left:
        raise Missing("parts.json에 없는 DLL: " + ", ".join(sorted(left)))


def collect(build_dir, internal, dest, sources_url):
    """dest에 부품별 라이선스 원문과 목록.txt를 만든다. sources_url: 부품 소스 묶음의 주소."""
    parts, used = load(), packages(build_dir)
    check_versions(used)
    match_dlls(internal, parts)
    os.makedirs(dest)
    rows = []
    for n, d in sorted(used.items()):
        files = [f for f in d.files if IS_TEXT.search(str(f).replace("\\", "/"))
                 and not str(f).endswith((".py", ".pyc", ".pyi"))]
        out = os.path.join(dest, "%s-%s" % (d.metadata["Name"], d.version))
        os.makedirs(out)
        for i, f in enumerate(files):
            name = os.path.basename(str(f))
            if os.path.exists(os.path.join(out, name)):
                name = "%d-%s" % (i, name)
            shutil.copy(d.locate_file(f), os.path.join(out, name))
        extra = os.path.join(TEXTS, n)
        if os.path.isdir(extra):
            shutil.copytree(extra, out, dirs_exist_ok=True)
        if not os.listdir(out):
            raise Missing("라이선스 원문이 없는 패키지: %s (licenses/%s에 넣으세요)" % (n, n))
        meta = d.metadata
        lic = meta.get("License-Expression") or (meta.get("License") or "").split("\n")[0][:60]
        if not lic:
            lic = ", ".join(c.split(" :: ")[-1] for c in meta.get_all("Classifier") or []
                            if c.startswith("License")) or "원문 참고"
        rows.append((d.metadata["Name"], d.version, lic,
                     "https://pypi.org/project/%s/%s/" % (n, d.version)))
    for x in parts:
        if x["used_by"]:
            src = os.path.join(TEXTS, x["text"])
            if not os.path.isdir(src) or not os.listdir(src):
                raise Missing("라이선스 원문이 없는 부품: " + x["name"])
            shutil.copytree(src, os.path.join(dest, x["text"]), dirs_exist_ok=True)
            rows.append(("%s (%s)" % (x["name"], x["used_by"]), x["version"], x["license"],
                         x["url"]))
    with open(os.path.join(dest, "목록.txt"), "w", encoding="utf-8") as f:
        f.write("망고뷰에 들어 있는 부품들\n이름 / 버전 / 라이선스 / 소스 주소. "
                "원문은 이 폴더의 부품별 폴더에 있습니다.\n\n"
                "GPL 등 부품들의 소스 묶음:\n%s\n\n" % sources_url)
        f.writelines("%s %s\n    %s\n    %s\n" % r for r in rows)
    return len(rows)


def fetch():
    """소스를 받아 SHA-256을 확인한다. 이미 받은 것은 확인만 한다."""
    os.makedirs(CACHE, exist_ok=True)

    def get(x):
        p = os.path.join(CACHE, x["file"])
        if not os.path.exists(p):
            r = subprocess.run(["curl", "-sSfL", "--retry", "2", "-m", "900", "-o", p + ".tmp",
                                x["url"]], capture_output=True, text=True, errors="replace")
            if r.returncode:
                raise Missing("소스를 받지 못했습니다: %s\n%s" % (x["url"], r.stderr.strip()))
            os.replace(p + ".tmp", p)
        with open(p, "rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != x["sha256"]:
                raise Missing("소스의 SHA-256이 다릅니다: " + p)
        return p

    with ThreadPoolExecutor(6) as ex:
        return list(ex.map(get, [x for x in load() if x["file"]]))


def pack_sources(z):
    """부품들의 소스를 받은 그대로 한 zip에 묶는다."""
    files = fetch()
    with zipfile.ZipFile(z, "w", zipfile.ZIP_STORED) as h:      # 이미 압축된 것들
        for p in files:
            h.write(p, "parts-src/" + os.path.basename(p))
        h.write(os.path.join(ROOT, "parts.json"), "parts-src/parts.json")
