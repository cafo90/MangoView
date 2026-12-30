# -*- coding: utf-8 -*-
"""목록 만들기(zip, 폴더, 원격)와 폴더 감시."""
from __future__ import annotations

import ctypes
import os
import struct
import threading
import time

from . import config, mvremote
from .config import APP_DIR, dbg
from .formats import DIR_CTYPE, IMAGE_EXTS, is_media, load_libs, SUB_EXTS, VIDEO_EXTS
from .records import ZipEntry
from .scan import scan_entries
from .sources import src_isdir, src_open
from .util import dos_epoch, fix_name


def index_zip(path: str):
    """zip 중앙 디렉터리를 한 번 읽고 이미지 항목만 추린다."""
    import zipfile
    entries = []
    with src_open(path) as fp, zipfile.ZipFile(fp) as zf:
        for zi in zf.infolist():
            if zi.is_dir():
                continue
            name = fix_name(zi.filename)
            if "/" in name:
                folder, fname = name.rsplit("/", 1)
            else:
                folder, fname = "", name
            ext = os.path.splitext(fname)[1].lower()
            if not is_media(ext, zi.file_size):
                continue
            entries.append(ZipEntry(name, folder, fname, ext, zi.file_size,
                                    dos_epoch(zi.date_time), zi.header_offset,
                                    zi.compress_size, zi.compress_type))
    return entries
_SKIP_DIRS = {"$recycle.bin", "system volume information"}


def index_dir(root: str, stop=None, zips=None, deep=True, dirs=None):
    """폴더와 모든 하위 폴더의 이미지 파일 목록. name은 root 기준 '/' 상대 경로.
    deep이 False면 하위 폴더는 들여다보지 않고, dirs 목록을 주면 그 이름만 담는다.
    바로가기 폴더(심볼릭 링크/정션)는 순환 방지를 위해 따라가지 않는다.
    zips 목록을 주면 그 안의 zip 파일 상대 경로를 담는다 (목록에는 넣지 않음)."""
    entries = []
    stack = [""]
    own = {os.path.normcase(os.path.abspath(p)) for p in (APP_DIR, config.CACHE_ROOT)}
    while stack:
        if stop and stop():
            break
        rel = stack.pop()
        try:
            with os.scandir(os.path.join(root, rel) if rel else root) as it:
                items = list(it)
        except OSError:
            if not rel:
                raise          # 연 폴더 자체를 못 읽으면 오류로 알림
            continue           # 권한 없는 하위 폴더는 건너뜀
        for de in items:
            name = rel + "/" + de.name if rel else de.name
            try:
                if de.is_dir(follow_symlinks=False):
                    if (not de.is_junction() and de.name.lower() not in _SKIP_DIRS
                            and os.path.normcase(os.path.abspath(de.path)) not in own):
                        if deep:
                            stack.append(name)     # 캐시의 썸네일은 목록에 넣지 않는다
                        elif dirs is not None:
                            dirs.append(name)
                    continue
                ext = os.path.splitext(de.name)[1].lower()
                if ext == ".zip" and zips is not None and de.is_file():
                    zips.append(name)
                    continue
                if (ext not in IMAGE_EXTS and ext not in VIDEO_EXTS
                        or not de.is_file()):
                    continue
                st = de.stat()
                if not is_media(ext, st.st_size):
                    continue
            except OSError:
                continue
            entries.append(ZipEntry(name, rel, de.name, ext, st.st_size,
                                    st.st_mtime, 0, st.st_size, DIR_CTYPE))
    return entries


def index_remote(root: str, stop=None, zips=None, deep=True, dirs=None):
    """index_dir와 같은 일을 원격 폴더에서 한다."""
    entries = []
    for rel, items in mvremote.walk(root, stop, deep):
        for e in items:
            name = rel + "/" + e.name if rel else e.name
            ext = os.path.splitext(e.name)[1].lower()
            if e.isdir:
                if not deep and dirs is not None and e.name.lower() not in _SKIP_DIRS:
                    dirs.append(name)
            elif ext == ".zip" and zips is not None:
                zips.append(name)
            elif is_media(ext, e.size):
                entries.append(ZipEntry(name, rel, e.name, ext, e.size, e.mtime, 0,
                                        e.size, DIR_CTYPE))
    return entries


class _Overlapped(ctypes.Structure):
    _fields_ = [("internal", ctypes.c_void_p), ("high", ctypes.c_void_p),
                ("off", ctypes.c_uint), ("off_high", ctypes.c_uint),
                ("event", ctypes.c_void_p)]


_BAD_HANDLE = ctypes.c_void_p(-1).value


def _watch_api():
    """DirWatch가 쓰는 kernel32 함수들 (다른 곳의 argtypes와 섞이지 않게 따로 연다)."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    P, U, B = ctypes.c_void_p, ctypes.c_uint, ctypes.c_int
    for name, res, args in (
            ("CreateFileW", P, [ctypes.c_wchar_p, U, U, P, U, U, P]),
            ("CreateEventW", P, [P, B, B, P]),
            ("SetEvent", B, [P]), ("ResetEvent", B, [P]), ("CloseHandle", B, [P]),
            ("ReadDirectoryChangesW", B, [P, P, U, B, U, P, P, P]),
            ("GetOverlappedResult", B, [P, P, P, B]), ("CancelIoEx", B, [P, P]),
            ("WaitForMultipleObjects", U, [U, P, B, U])):
        fn = getattr(k, name)
        fn.restype, fn.argtypes = res, args
    return k


class DirWatch(threading.Thread):
    """연 폴더(app._deep이면 하위 포함)의 변경을 Windows에서 통지받아 목록에 반영한다.

    통지는 '바뀌었다'는 신호로만 쓴다. 잠잠해지면 폴더를 다시 훑어 지금 목록과 비교하고,
    달라진 것만 스캔해 ("disk", 변경, 확인 Event, gen)으로 보낸다. 그래서 통지가 넘쳐
    일부를 잃어도 결과는 맞다."""
    BUF = 65536          # 네트워크 폴더는 64KB까지만 된다
    QUIET = 0.4          # 이만큼 잠잠하면 반영 (한꺼번에 복사할 때 모아서)
    MAX_WAIT = 2.0       # 계속 바뀌는 중이어도 이만큼마다는 반영
    BUSY_SEC = 2.0       # 아직 쓰는 중인 파일을 다시 확인하는 간격
    MERGE_SEC = 1.5      # 많이 추가되면 이 간격으로 나눠 보여 준다

    def __init__(self, app, root, gen):
        super().__init__(daemon=True)
        self.app, self.root_dir, self.gen, self.store = app, root, gen, app.store
        self.deep = app._deep
        self.quit = threading.Event()
        self.lock = threading.Lock()
        self.walk = 0.0            # 폴더를 훑는 데 걸린 시간(초)
        self.busy = set()          # 다른 프로그램이 아직 쓰고 있는 파일
        self.k = _watch_api()
        self.stop_ev = self.k.CreateEventW(None, 1, 0, None)
        # 이 프로그램의 캐시(썸네일 jpg)가 연 폴더 안에 있으면 끝없이 반응하게 된다
        top = os.path.normcase(os.path.abspath(root)).rstrip(os.sep) + os.sep
        own = [os.path.normcase(os.path.abspath(p)) + os.sep for p in (APP_DIR, config.CACHE_ROOT)]
        self.own = tuple(p[len(top):].replace(os.sep, "/") for p in own
                         if p.startswith(top) and p != top)
        self.ports = []
        try:
            # 파일(이름|크기|수정일)과 폴더(이름)를 따로 받아, 지워진 이름이 폴더였는지 안다
            for is_dir, flt in ((False, 0x1 | 0x8 | 0x10), (True, 0x2)):
                h = self.k.CreateFileW(root, 0x1, 0x7, None, 3, 0x42000000, None)
                if h in (None, _BAD_HANDLE):
                    raise ctypes.WinError(ctypes.get_last_error())
                ov = _Overlapped()
                ov.event = self.k.CreateEventW(None, 1, 0, None)
                port = {"h": h, "ov": ov, "flt": flt, "dir": is_dir, "on": False,
                        "buf": (ctypes.c_uint * (self.BUF // 4))()}
                self.ports.append(port)
                self._arm(port)
        except Exception:
            self._free()
            raise

    def _arm(self, p):
        self.k.ResetEvent(p["ov"].event)
        p["on"] = bool(self.k.ReadDirectoryChangesW(
            p["h"], p["buf"], self.BUF, int(self.deep), p["flt"], None, ctypes.byref(p["ov"]), None))
        if not p["on"]:
            raise ctypes.WinError(ctypes.get_last_error())

    def _free(self):
        n = ctypes.c_uint()
        for p in self.ports:
            if p["on"]:            # 취소가 끝나야 버퍼를 놓아도 된다
                self.k.CancelIoEx(p["h"], ctypes.byref(p["ov"]))
                self.k.GetOverlappedResult(p["h"], ctypes.byref(p["ov"]),
                                           ctypes.byref(n), 1)
            self.k.CloseHandle(p["h"])
            self.k.CloseHandle(p["ov"].event)
        self.ports = []
        with self.lock:
            self.k.CloseHandle(self.stop_ev)
            self.stop_ev = None

    def stop(self):
        self.quit.set()
        with self.lock:
            if self.stop_ev:
                self.k.SetEvent(self.stop_ev)

    def stopped(self):
        return self.quit.is_set() or self.gen != self.app._src_gen

    def _mine(self, name):
        return (os.path.normcase(name).replace(os.sep, "/") + "/").startswith(self.own)

    def _take(self, p) -> bool:
        """도착한 통지를 읽고 다시 건다. 목록과 관계있는 변경이면 True."""
        n = ctypes.c_uint()
        p["on"] = False
        ok = self.k.GetOverlappedResult(p["h"], ctypes.byref(p["ov"]), ctypes.byref(n), 0)
        err = ctypes.get_last_error()
        data = ctypes.string_at(p["buf"], n.value) if ok else b""
        if not ok and err != 1022:     # ERROR_NOTIFY_ENUM_DIR: 넘쳐서 일부를 잃음
            raise ctypes.WinError(err)     # 폴더나 드라이브가 사라짐
        self._arm(p)
        if not data:
            self.app.events.put(("subs", self.gen))
            return True
        at, hit, subs = 0, False, False
        while True:
            step, _act, size = struct.unpack_from("<III", data, at)
            name = data[at + 12:at + 12 + size].decode("utf-16-le", "replace")
            if (name.split(os.sep, 1)[0].lower() not in _SKIP_DIRS
                    and not self._mine(name)):
                ext = os.path.splitext(name)[1].lower()
                hit = hit or p["dir"] or ext in IMAGE_EXTS | VIDEO_EXTS | {".zip"}
                subs = subs or p["dir"] or ext in SUB_EXTS
            if not step:
                break
            at += step
        if subs:                   # 자막은 목록에 없으므로 폴더를 다시 훑지 않고 표시만
            self.app.events.put(("subs", self.gen))
        return hit

    def writing(self, name) -> bool:
        """다른 프로그램이 쓰려고 열어 둔 파일인지 (복사/내려받기가 덜 끝남)."""
        h = self.k.CreateFileW(os.path.join(self.root_dir, name), 0x80000000, 0x1 | 0x4,
                               None, 3, 0, None)
        if h in (None, _BAD_HANDLE):
            return ctypes.get_last_error() == 32       # ERROR_SHARING_VIOLATION
        self.k.CloseHandle(h)
        return False

    def run(self):
        try:
            self._loop()
        except Exception as exc:
            dbg("DirWatch end %s: %s" % (self.root_dir, exc))
        finally:
            self._free()

    def _loop(self):
        hs = (ctypes.c_void_p * 3)(self.stop_ev, *[p["ov"].event for p in self.ports])
        t0 = last = None           # 반영하지 않은 첫/마지막 변경 시각
        rest = 0.0                 # 큰 폴더를 쉬지 않고 훑지 않게 이 시각까지 쉰다
        while not self.stopped():
            now = time.monotonic()
            if t0 is not None:
                wait = max(min(last + self.QUIET, t0 + self.MAX_WAIT), rest) - now
            else:
                wait = self.BUSY_SEC if self.busy else None
            if wait is None or wait > 0:
                r = self.k.WaitForMultipleObjects(
                    3, hs, 0, 0xFFFFFFFF if wait is None else int(wait * 1000) + 1)
                if r in (1, 2):
                    if self._take(self.ports[r - 1]):
                        last = time.monotonic()
                        t0 = t0 or last
                    continue
                if r != 258:       # WAIT_TIMEOUT이 아니면 그만두라는 신호
                    return
                if t0 is None and not all(map(self.writing, self.busy)):
                    t0 = last = time.monotonic() - self.QUIET
                continue
            while self.app._loading:       # 처음 여는 중: 목록이 다 찬 뒤에 비교
                if self.quit.wait(0.2) or self.stopped():
                    return
            t0, self.walk = None, 0.0
            try:
                self._pass()
            except Exception as exc:       # 잠깐 못 읽음: 다음 변경 때 다시
                dbg("DirWatch pass FAIL %s" % exc)
            rest = time.monotonic() + min(30.0, self.walk * 2)

    def _pass(self):
        """폴더를 다시 훑어 지금 목록과 다른 것만 보낸다."""
        root, app = self.root_dir, self.app
        t = time.monotonic()
        zips, dirs = [], []
        cur = {e.name: e for e in index_dir(root, self.stopped, zips, self.deep, dirs)}
        self.walk = time.monotonic() - t
        if self.stopped() or not os.path.isdir(root):
            return
        zips.sort()
        dirs.sort()
        if zips != app.zips or dirs != app.dirs:
            app.events.put(("zips", zips, dirs, self.gen))
        have = {r.name: (r.size, r.mtime) for r in list(app.records)}
        left = {e.name: (e.size, e.mtime) for e in list(app._scan_left)}
        new = [e for e in cur.values()
               if have.get(e.name) != (e.size, e.mtime)
               and (e.name in have or e.name not in left)   # 중지해 둔 스캔은 그대로 둔다
               and not self._mine(e.name)]
        gone = {n for n in have if n not in cur}
        # 쓰는 중인 파일은 다 쓴 뒤에 (저장하느라 잠깐 0바이트가 된 파일도 지우지 않게)
        self.busy = {n for n in [e.name for e in new] + list(gone) if self.writing(n)}
        new = [e for e in new if e.name not in self.busy]
        gone -= self.busy
        if any(n not in cur or (cur[n].size, cur[n].mtime) != v for n, v in left.items()):
            left = [cur[n] for n in left if n in cur]
        else:
            left = None
        if not (new or gone or left is not None):
            return
        dbg("DirWatch new=%d gone=%d busy=%d" % (len(new), len(gone), len(self.busy)))
        recs, sent = [], time.monotonic()

        def send():
            nonlocal recs, gone, left, sent
            ack = threading.Event()
            app.events.put(("disk", {"recs": recs, "gone": gone, "left": left},
                            ack, self.gen))
            recs, gone, left = [], set(), None
            while not ack.wait(0.2):
                if self.stopped():
                    return
            sent = time.monotonic()

        def batch(rows, done, total):
            recs.extend(rows)
            if done < total and time.monotonic() - sent >= self.MERGE_SEC:
                send()

        if new:
            workers = app.args.workers or max(4, min(8, os.cpu_count() or 8))
            scan_entries(root, new, workers, self.store, batch, stop=self.stopped)
        if not self.stopped() and (recs or gone or left is not None):
            send()


def index_source(path: str, stop=None, zips=None, deep=True, dirs=None):
    load_libs()
    if not src_isdir(path):
        return index_zip(path)
    return (index_remote if mvremote.is_remote(path) else index_dir)(path, stop, zips, deep, dirs)
