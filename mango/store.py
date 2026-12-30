# -*- coding: utf-8 -*-
"""SQLite 메타데이터 캐시와 디스크 캐시 정리."""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import threading
import time

from . import config, formats, mvremote
from .config import _cache_cfg, _same_path, APP_DIR, dbg, save_cache_cfg, set_cache_root
from .formats import DIR_CTYPE, load_libs, RAW_EXTS, VIDEO_EXTS
from .records import Rec
from .sources import src_abs, src_isdir
from .util import _unlink, fmt_bytes


# ---------------------------------------------------------------- SQLite 캐시

_SCHEMA = """
CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY,
  name TEXT UNIQUE NOT NULL,
  size INTEGER, mtime REAL, hoff INTEGER, csize INTEGER, ctype INTEGER,
  folder TEXT, fname TEXT, ext TEXT,
  width INTEGER, height INTEGER, date_ts REAL, date_src TEXT, exif TEXT
);
CREATE INDEX IF NOT EXISTS idx_folder ON files(folder);
CREATE INDEX IF NOT EXISTS idx_date ON files(date_ts);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS hashes(name TEXT PRIMARY KEY, size INTEGER, mtime REAL, h BLOB);
"""

META_VER = "2"     # 올리면 RAW 정보를 다시 스캔 (2: LibRaw로 크기 읽기)
ALL_VER = "1"      # 올리면 모든 파일을 다시 스캔 (1: 메타데이터 제목)
VID_VER = "1"      # 올리면 동영상만 다시 스캔 (1: 영상에 든 자막)

_ROW_COLS = ("id,name,size,mtime,hoff,csize,ctype,folder,fname,ext,"
             "width,height,date_ts,date_src,exif")


# ---------------------------------------------------------------- 디스크 캐시 정리

CACHE_PATH_FILE = "zip_path.txt"  # 캐시 폴더 안: 원본 zip 경로 기록


def cache_dir_for(zip_path: str) -> str:
    tag = hashlib.sha1(src_abs(zip_path).encode("utf-8", "replace")).hexdigest()[:12]
    return os.path.join(config.CACHE_ROOT, "cache_" + tag)


def _on_disk(n: int) -> int:
    """파일이 디스크에서 실제로 차지하는 크기 (4KB 단위)."""
    return (n + 4095) & ~4095


def _dir_size(d: str) -> int:
    n, stack = 0, [d]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for de in it:
                    try:
                        if de.is_dir(follow_symlinks=False):
                            stack.append(de.path)
                        else:
                            n += _on_disk(de.stat(follow_symlinks=False).st_size)
                    except OSError:
                        pass
        except OSError:
            pass
    return n


def _rmtree(d: str) -> int:
    """폴더 삭제(사용 중이라 못 지운 파일은 건너뜀). 지운 바이트 반환."""
    before = _dir_size(d)
    shutil.rmtree(d, ignore_errors=True)
    return before - (_dir_size(d) if os.path.isdir(d) else 0)


def _zip_gone(p: str) -> bool:
    """zip이 확실히 사라졌는지. 드라이브(외장/네트워크) 자체가 없으면 판단 보류."""
    if mvremote.is_remote(p) or os.path.exists(p):
        return False
    drive = os.path.splitdrive(p)[0]
    if drive and not os.path.isdir(drive + os.sep):
        return False
    return True


def _cache_dirs(known_paths=(), root=None):
    """(폴더, zip경로 또는 None, 마지막 사용 시각) 목록. 옛 폴더는 알려진 경로로 역매핑."""
    by_dir = {}
    for p in known_paths:
        if isinstance(p, str) and p:
            by_dir[os.path.normcase(cache_dir_for(p))] = src_abs(p)
    out = []
    root = root or config.CACHE_ROOT
    try:
        names = os.listdir(root)
    except OSError:
        return out
    for nm in names:
        d = os.path.join(root, nm)
        if not nm.startswith("cache_") or not os.path.isdir(d):
            continue
        pf = os.path.join(d, CACHE_PATH_FILE)
        zp = None
        try:
            with open(pf, encoding="utf-8") as f:
                zp = f.read().strip() or None
        except OSError:
            zp = by_dir.get(os.path.normcase(d))
            if zp:
                try:   # 옛 캐시 폴더에 경로 기록 채워넣기 (시각은 기존 db 기준 유지)
                    with open(pf, "w", encoding="utf-8") as f:
                        f.write(zp)
                    t = os.path.getmtime(os.path.join(d, "meta.db"))
                    os.utime(pf, (t, t))
                except OSError:
                    pass
        used = 0.0
        for fn in (CACHE_PATH_FILE, "meta.db"):
            try:
                used = os.path.getmtime(os.path.join(d, fn))
                break
            except OSError:
                pass
        out.append((d, zp, used))
    return out


class DiskBudget:
    """디스크 캐시(썸네일, 파일 정보, 음성 인식/번역 결과)의 합을 한도 안에 둔다.
    쓸 때마다 더해 가다가 한도에 가까워지면 뒤에서 정리한다."""
    HIGH, LOW = 0.97, 0.9      # 한도의 이만큼 차면 정리를 시작해, 이만큼까지 줄인다
    RECHECK = 64 << 20         # 다른 창도 쓰므로 이만큼 쓸 때마다 다시 잰다

    def __init__(self):
        self.mb = _cache_cfg()[0]
        self.lock = threading.Lock()
        self.cur = None        # 지금 연 대상의 캐시 폴더 (통째로 지우지 않는다)
        self.known = ()
        self.hold = False      # 위치를 옮기는 중
        self.total = None      # 마지막으로 잰 크기
        self.new = 0           # 그 뒤에 쓴 양
        self._thread = None
        self._again = False

    def add(self, n):
        with self.lock:
            self.new += _on_disk(n)
            if self.total is None:
                return
            # 더 줄일 수 없는 상태라면 쓸 때마다 헛되이 다시 재지 않는다
            at = self.mb * 2 ** 20 * self.HIGH
            if self.total > at:
                at = self.total + (8 << 20)
            if self.total + self.new <= at and self.new < self.RECHECK:
                return
            if self._thread is not None:
                return
        self.clean()

    def clean(self):
        """뒤에서 정리한다. 이미 하는 중이면 끝난 뒤 한 번 더."""
        with self.lock:
            if self.hold:
                return
            if self._thread is not None:
                self._again = True
                return
            t = self._thread = threading.Thread(target=self._run, daemon=True)
            t.start()

    def _run(self):
        while True:
            with self.lock:
                self.new, self._again = 0, False
            total = None
            try:
                nd, nf, freed, total = cache_cleanup(self.cur, self.known)
                dbg("cache_cleanup dirs=%d files=%d freed=%s total=%s" % (
                    nd, nf, fmt_bytes(freed), fmt_bytes(total)))
            except Exception as exc:
                dbg("cache_cleanup FAIL %s" % exc)
            with self.lock:
                if total is not None:
                    self.total = total
                if self.hold or not self._again:
                    self._thread = None
                    return

    def pause(self):
        """정리를 멈추고, 하던 것이 끝나기를 기다린다."""
        with self.lock:
            self.hold, t = True, self._thread
        if t is not None:
            t.join()

    def drop(self, d) -> int:
        """캐시 폴더 하나를 지운다. 지금 쓰는 것과 다른 창이 연 것은 그대로 둔다."""
        if not d.endswith(".del"):
            with self.lock:
                if self.cur and _same_path(d, self.cur):
                    return 0
                try:           # 안에 열린 파일이 있으면 이름을 바꿀 수 없다
                    os.rename(d, d + ".del")
                except OSError:
                    return 0
            d += ".del"
        return _rmtree(d)


DISK = DiskBudget()


def _sweep_old_root():
    """위치를 바꾼 뒤(또는 새 위치를 잠시 못 쓴 동안) 기본 위치에 남은 것을 치운다."""
    if _same_path(config.CACHE_ROOT, APP_DIR):
        return
    for d, _zp, _u in _cache_dirs(root=APP_DIR):
        DISK.drop(d)
    for sub, new in (("speech", config.SPEECH_DIR), ("trans", config.TRANS_DIR)):
        old = os.path.join(APP_DIR, sub)
        try:
            for fn in os.listdir(old):
                os.makedirs(new, exist_ok=True)
                if os.path.exists(os.path.join(new, fn)):
                    _unlink(os.path.join(old, fn))
                else:
                    shutil.move(os.path.join(old, fn), os.path.join(new, fn))
            os.rmdir(old)
        except OSError:
            pass


def _text_trim(cap: int):
    """음성 인식/번역 결과는 다시 만들기 오래 걸려 썸네일보다 아끼되, cap을 넘으면 오래된 것부터
    지운다. 이것만 커져서 썸네일이 설 자리가 없어지는 일을 막는다."""
    files = []
    for d in (config.SPEECH_DIR, config.TRANS_DIR):
        try:
            with os.scandir(d) as it:
                for de in it:
                    st = de.stat()
                    files.append((st.st_mtime, _on_disk(st.st_size), de.path))
        except OSError:
            pass
    size = sum(f[1] for f in files)
    for _m, sz, p in sorted(files):
        if size <= cap:
            break
        _unlink(p)
        size -= sz


def cache_cleanup(current_dir: str | None, known_paths=(), cap_mb: int | None = None):
    """1) 원본 zip이 사라진 캐시 폴더 삭제
       2) 전체 용량이 한도에 가까우면 오래 안 쓴 zip 캐시부터 삭제
       3) 그래도 넘으면(현재 zip만으로 초과) 현재 zip의 오래된 썸네일부터 삭제
       음성 인식/번역 결과는 한도의 1/4까지만 둔다
    반환: (삭제한 폴더 수, 삭제한 썸네일 수, 확보한 바이트, 남은 크기)"""
    _sweep_old_root()
    n_dirs = n_files = freed = 0
    rest = []
    for d, zp, used in _cache_dirs(known_paths):
        if current_dir and _same_path(d, current_dir):
            continue
        if d.endswith(".del") or zp and _zip_gone(zp):
            dbg("cache_cleanup gone zip -> rm %s (%s)" % (d, zp))
            freed += DISK.drop(d)
            n_dirs += not os.path.isdir(d)
        if os.path.isdir(d):
            rest.append((used, d))
    cap = (cap_mb or DISK.mb) * 1024 * 1024
    _text_trim(cap // 4)
    total = sum(map(_dir_size, [d for _u, d in rest] + [config.SPEECH_DIR, config.TRANS_DIR]))
    if current_dir:
        total += _dir_size(current_dir)
    if total <= cap * DISK.HIGH:
        return n_dirs, n_files, freed, total
    target = int(cap * DISK.LOW)               # 매번 정리하지 않도록 여유를 둠
    for _u, d in sorted(rest):                 # 오래 안 쓴 것부터
        if total <= target:
            break
        dbg("cache_cleanup over cap -> rm %s" % d)
        got = DISK.drop(d)
        freed += got
        total -= got
        n_dirs += not os.path.isdir(d)
    if total > target and current_dir:
        files = []
        try:
            with os.scandir(os.path.join(current_dir, "thumbs")) as it:
                for de in it:
                    st = de.stat()
                    files.append((st.st_mtime, _on_disk(st.st_size), de.path))
        except OSError:
            pass
        for _m, sz, p in sorted(files):
            if total <= target:
                break
            try:
                os.remove(p)
                total -= sz
                freed += sz
                n_files += 1
            except OSError:
                pass
    return n_dirs, n_files, freed, total


def cache_clear_all(current_dir: str | None):
    """'캐시 비우기': 다른 zip 캐시 폴더는 통째로, 현재 zip은 썸네일만 삭제
    (현재 zip의 meta.db는 열려 있고, 지우면 전체 재스캔이 필요해 남겨 둠)."""
    n_dirs = freed = 0
    for d, _zp, _u in _cache_dirs():
        if current_dir and _same_path(d, current_dir):
            continue
        freed += DISK.drop(d)
        n_dirs += not os.path.isdir(d)
    if current_dir:
        td = os.path.join(current_dir, "thumbs")
        freed += _rmtree(td)
        os.makedirs(td, exist_ok=True)
    return n_dirs, freed


def cache_usage():
    """무엇이 얼마나 차지하는지 {이름: 바이트}."""
    return {"cache": sum(_dir_size(d) for d, _z, _u in _cache_dirs()),
            "text": _dir_size(config.SPEECH_DIR) + _dir_size(config.TRANS_DIR),
            "tmp": _dir_size(config.VIDEO_TMP), "model": _dir_size(config.SPEECH_MODELS),
            "extract": _dir_size(os.path.join(config.CACHE_ROOT, "extract"))}


def _copy_unit(src, dst, stop, wrote):
    """파일이나 폴더를 수정 시각까지 복사한다 (시각은 오래된 것부터 지울 때 쓴다)."""
    if os.path.isdir(src):
        os.makedirs(dst, exist_ok=True)
        for fn in os.listdir(src):
            _copy_unit(os.path.join(src, fn), os.path.join(dst, fn), stop, wrote)
    else:
        with open(src, "rb") as a, open(dst, "wb") as b:
            while True:
                if stop():
                    raise InterruptedError("옮기기를 취소했습니다")
                buf = a.read(4 << 20)
                if not buf:
                    break
                b.write(buf)
                wrote(len(buf))
    shutil.copystat(src, dst)


def _remove_unit(p):
    if os.path.isdir(p):
        shutil.rmtree(p, ignore_errors=True)
    else:
        _unlink(p)


def _retry_rename(a, b):
    for k in range(10):            # 백신 등이 잠깐 잡고 있는 것은 기다린다
        try:
            os.rename(a, b)
            return
        except OSError:
            if k == 9:
                raise
            time.sleep(0.15)


def _check_unused(d):
    """다른 망고뷰 창이 이 캐시 폴더를 열어 두었으면 예외."""
    try:
        _retry_rename(d, d + ".mv")
    except OSError:
        raise OSError("다른 망고뷰 창이 캐시를 쓰고 있습니다. 그 창을 닫고 다시 해 주세요")
    _retry_rename(d + ".mv", d)


def cache_move(new: str, stop=lambda: False, prog=lambda f: None) -> bool:
    """캐시를 모두 new 폴더로 옮기고 설정을 바꾼다. 실패하면 원래대로 되돌리고 예외.
    반환: 옛 위치에 지우지 못한 것이 남았는지. (연 store와 정리 작업이 없을 때만 부른다)"""
    old = config.CACHE_ROOT
    os.makedirs(new, exist_ok=True)
    probe = os.path.join(new, "write_test.%d.tmp" % os.getpid())
    with open(probe, "wb") as f:
        f.write(b"x")
    os.remove(probe)
    units = []                 # 옮길 단위: zip마다의 캐시 폴더, 나머지는 그 안의 항목
    for nm in os.listdir(old):
        p = os.path.join(old, nm)
        if not os.path.isdir(p):
            continue
        if nm.startswith("cache_"):
            _check_unused(p)
            units.append(nm)
        elif nm in ("speech", "trans", "whisper", "extract"):
            units += [os.path.join(nm, x) for x in os.listdir(p)]
    same = os.stat(old).st_dev == os.stat(new).st_dev
    total, did = 1, 0
    if not same:
        for u in units:
            p = os.path.join(old, u)
            total += _dir_size(p) if os.path.isdir(p) else _on_disk(os.path.getsize(p))
        if shutil.disk_usage(new).free < total + 512 * 2 ** 20:
            raise OSError("옮길 곳의 공간이 부족합니다 (%s 필요)" % fmt_bytes(total))

    def wrote(n):
        nonlocal did
        did += n
        prog(min(1.0, did / total))

    moved = []
    try:
        for u in units:
            if stop():
                raise InterruptedError("옮기기를 취소했습니다")
            a, b = os.path.join(old, u), os.path.join(new, u)
            os.makedirs(os.path.dirname(b), exist_ok=True)
            if os.path.exists(b):          # 예전에 쓰던 위치에 남은 옛것
                _remove_unit(b)
            if same:
                _retry_rename(a, b)
            else:
                part = b + ".part"
                try:
                    _remove_unit(part)
                    _copy_unit(a, part, stop, wrote)
                    _retry_rename(part, b)
                except BaseException:
                    _remove_unit(part)
                    raise
            moved.append((a, b))
        save_cache_cfg(dir="" if _same_path(new, APP_DIR) else new)
    except BaseException:
        for a, b in moved:
            if same:
                try:
                    _retry_rename(b, a)
                except OSError as exc:
                    dbg("cache_move undo FAIL %s" % exc)
            else:
                _remove_unit(b)
        _rm_empty(new)
        raise
    set_cache_root(new)
    if not same:
        for a, _b in moved:
            _remove_unit(a)
    _rm_empty(old)
    return any(os.path.exists(a) for a, _b in moved)


def _rm_empty(root):
    """옮기고 나서 빈 폴더를 치운다 (비어 있지 않으면 그대로 남는다)."""
    for nm in ("speech", "trans", "whisper", "extract", "video_tmp", ""):
        if nm or not _same_path(root, APP_DIR):
            try:
                os.rmdir(os.path.join(root, nm) if nm else root)
            except OSError:
                pass


class MetaStore:
    def __init__(self, zip_path: str, dir_override: str | None = None, deep=True):
        self.zip_path = zip_path
        # 하위 폴더를 빼고 볼 때: 하위 폴더 파일의 정보는 읽지도 지우지도 않는다
        # (다시 포함할 때 새로 스캔하지 않게)
        self.only = "1" if deep else "instr(name,'/')=0"
        if dir_override:
            self.dir = dir_override
        else:
            self.dir = cache_dir_for(zip_path)
        os.makedirs(self.dir, exist_ok=True)
        self.thumb_dir = os.path.join(self.dir, "thumbs")
        os.makedirs(self.thumb_dir, exist_ok=True)
        if not dir_override:
            # 어떤 zip의 캐시인지 기록 (사라진 zip 정리용). 파일 수정시각 = 마지막 사용
            try:
                with open(os.path.join(self.dir, CACHE_PATH_FILE), "w",
                          encoding="utf-8") as f:
                    f.write(src_abs(zip_path))
            except OSError:
                pass
        self.db_path = os.path.join(self.dir, "meta.db")
        self.lock = threading.Lock()
        self.db = sqlite3.connect(self.db_path, check_same_thread=False)
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(_SCHEMA)
        if src_isdir(zip_path):
            sig = "dir"    # 폴더는 파일별 크기/수정일로 변경을 판단 (App._on_indexed)
        elif mvremote.is_remote(zip_path):
            st = mvremote.stat(zip_path)       # 여는 준비(App._remote_go)에서 알아 둔 값
            sig = "%.0f_%.0f" % (st.size, st.mtime)
        else:
            sig = "%.0f_%.0f" % (os.path.getsize(zip_path), os.path.getmtime(zip_path))
        row = self.db.execute("SELECT v FROM meta WHERE k='sig'").fetchone()
        if row is None:
            self.db.execute("INSERT INTO meta(k,v) VALUES('sig',?)", (sig,))
            self.db.commit()
        elif row[0] != sig:
            self.db.execute("DELETE FROM files")
            self.db.execute("UPDATE meta SET v=? WHERE k='sig'", (sig,))
            self.db.commit()
        load_libs()                # 형식을 모르면 아래에서 멀쩡한 기록을 지운다
        ver = self.db.execute("SELECT v FROM meta WHERE k='ver'").fetchone()
        if formats.rawpy and (ver is None or ver[0] != META_VER):
            self.db.execute("DELETE FROM files WHERE ext IN (%s)"
                            % ",".join("?" * len(RAW_EXTS)), sorted(RAW_EXTS))
            self.db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('ver',?)",
                            (META_VER,))
            self.db.commit()
        ver = self.db.execute("SELECT v FROM meta WHERE k='allver'").fetchone()
        if ver is None or ver[0] != ALL_VER:
            self.db.execute("DELETE FROM files")
            self.db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('allver',?)",
                            (ALL_VER,))
            self.db.commit()
        ver = self.db.execute("SELECT v FROM meta WHERE k='vidver'").fetchone()
        if ver is None or ver[0] != VID_VER:
            self.db.execute("DELETE FROM files WHERE ext IN (%s)"
                            % ",".join("?" * len(VIDEO_EXTS)), sorted(VIDEO_EXTS))
            self.db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('vidver',?)",
                            (VID_VER,))
            self.db.commit()

    def wipe(self):
        with self.lock:
            self.db.execute("DELETE FROM files")
            self.db.execute("DELETE FROM hashes")
            self.db.commit()

    def load_hashes(self):
        """비슷한 사진 찾기용 지문. zip이 바뀌어도 이름/크기/수정일이 같으면 다시 쓴다."""
        with self.lock:
            return {r[0]: (r[1], r[2], r[3]) for r in
                    self.db.execute("SELECT name,size,mtime,h FROM hashes")}

    def save_hashes(self, rows):
        with self.lock:
            self.db.executemany("INSERT OR REPLACE INTO hashes VALUES(?,?,?,?)", rows)
            self.db.commit()

    def known_names(self):
        with self.lock:
            return {r[0] for r in self.db.execute("SELECT name FROM files WHERE " + self.only)}

    def known_stats(self):
        with self.lock:
            return {r[0]: (r[1], r[2]) for r in
                    self.db.execute("SELECT name,size,mtime FROM files")}

    def load_all(self):
        with self.lock:
            rows = self.db.execute("SELECT %s FROM files WHERE %s"
                                   % (_ROW_COLS, self.only)).fetchall()
        return [Rec(r) for r in rows]

    def upsert(self, batch):
        with self.lock:
            self.db.executemany(
                "INSERT INTO files(name,size,mtime,hoff,csize,ctype,folder,fname,ext,"
                "width,height,date_ts,date_src,exif) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(name) DO UPDATE SET size=excluded.size,mtime=excluded.mtime,"
                "hoff=excluded.hoff,csize=excluded.csize,ctype=excluded.ctype,"
                "folder=excluded.folder,fname=excluded.fname,ext=excluded.ext,"
                "width=excluded.width,height=excluded.height,date_ts=excluded.date_ts,"
                "date_src=excluded.date_src,exif=excluded.exif", batch)
            self.db.commit()
        DISK.add(sum(200 + 2 * len(r[0]) + len(r[13] or "") for r in batch))

    def delete_orphans(self, keep):
        keep = list(keep)
        with self.lock:
            self.db.execute("CREATE TEMP TABLE _keep(name TEXT PRIMARY KEY)")
            self.db.executemany("INSERT OR IGNORE INTO _keep VALUES(?)", [(k,) for k in keep])
            self.db.execute("DELETE FROM files WHERE name NOT IN (SELECT name FROM _keep)"
                            " AND " + self.only)
            self.db.execute("DROP TABLE _keep")
            self.db.commit()

    def close(self):
        with self.lock:
            try:
                self.db.commit()
                self.db.close()
            except Exception:
                pass


# ---------------------------------------------------------------- 썸네일

def thumb_path(store: MetaStore, rec: Rec, size) -> str:
    # RAW는 예전에 잘못 만든 작은 썸네일을 다시 쓰지 않게 버전을 올림
    key = "%s|%d|%r|%s" % (rec.name, rec.size, size,
                           "v3" if rec.ext in RAW_EXTS else "v2")
    if rec.ctype == DIR_CTYPE:     # 폴더 파일은 크기가 같아도 내용이 바뀔 수 있음
        key += "|%r" % rec.mtime
    h = hashlib.sha1(key.encode("utf-8", "replace")).hexdigest()[:20]
    return os.path.join(store.thumb_dir, h + ".jpg")
