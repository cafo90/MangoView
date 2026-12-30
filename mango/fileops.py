# -*- coding: utf-8 -*-
"""클립보드, 휴지통, 파일 옮기기, 내보내기."""
from __future__ import annotations

import ctypes
import io
import os
import re
import struct
import time

from PIL import Image

from .config import dbg
from .sources import src_isdir, src_join, src_open
from .util import _unlink, safe_name
from .zipio import copy_entry


# ---------------------------------------------------------------- 클립보드/내보내기

CF_DIB, CF_HDROP = 8, 15


def clip_dib(im) -> bytes:
    """클립보드용 비트맵 (BMP에서 파일 헤더 14바이트를 뺀 것). 투명한 곳은 흰색."""
    if im.mode in ("RGBA", "LA"):
        bg = Image.new("RGB", im.size, "#ffffff")
        bg.paste(im, mask=im.getchannel("A"))
        im = bg
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "BMP")
    return buf.getvalue()[14:]


def clip_files(paths) -> bytes:
    """탐색기에 붙여 넣을 수 있는 파일 목록 (DROPFILES + UTF-16 경로들)."""
    return (struct.pack("<IiiII", 20, 0, 0, 0, 1)
            + ("\0".join(paths) + "\0\0").encode("utf-16-le"))


def set_clipboard(hwnd: int, fmt: int, data: bytes):
    vp = ctypes.c_void_p
    k, u = ctypes.WinDLL("kernel32"), ctypes.WinDLL("user32")
    k.GlobalAlloc.argtypes, k.GlobalAlloc.restype = [ctypes.c_uint, ctypes.c_size_t], vp
    k.GlobalLock.argtypes, k.GlobalLock.restype = [vp], vp
    k.GlobalUnlock.argtypes = k.GlobalFree.argtypes = [vp]
    u.OpenClipboard.argtypes = [vp]
    u.SetClipboardData.argtypes, u.SetClipboardData.restype = [ctypes.c_uint, vp], vp
    for _ in range(10):            # 다른 프로그램이 잠깐 잡고 있을 수 있음
        if u.OpenClipboard(hwnd):
            break
        time.sleep(0.02)
    else:
        raise OSError("다른 프로그램이 클립보드를 쓰고 있습니다")
    try:
        u.EmptyClipboard()
        h = k.GlobalAlloc(2, len(data))        # GMEM_MOVEABLE
        p = k.GlobalLock(h) if h else None
        if not p:
            raise MemoryError("클립보드 메모리 부족")
        ctypes.memmove(p, data, len(data))
        k.GlobalUnlock(h)
        if not u.SetClipboardData(fmt, h):     # 성공하면 메모리는 시스템 소유
            k.GlobalFree(h)
            raise OSError("클립보드에 넣지 못했습니다")
    finally:
        u.CloseClipboard()


class _FileOp(ctypes.Structure):       # SHFILEOPSTRUCTW
    _fields_ = [("hwnd", ctypes.c_void_p), ("wFunc", ctypes.c_uint),
                ("pFrom", ctypes.c_void_p), ("pTo", ctypes.c_void_p),
                ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", ctypes.c_int),
                ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", ctypes.c_void_p)]


def has_recycle_bin(path: str) -> bool:
    """내장/외장 디스크인지. 네트워크나 USB 메모리는 휴지통 없이 바로 지워진다."""
    root = os.path.splitdrive(os.path.abspath(path))[0] + os.sep
    return ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root)) == 3


def trash_files(paths, hwnd=0, stop=None, prog=None):
    """파일들을 휴지통으로 보낸다. 반환: 실제로 사라진 경로 목록."""
    paths = [os.path.abspath(p) for p in paths]
    gone = []
    ctypes.windll.ole32.CoInitialize(None)
    try:
        op_fn = ctypes.WinDLL("shell32").SHFileOperationW
        op_fn.argtypes = [ctypes.POINTER(_FileOp)]
        for i in range(0, len(paths), 100):
            if stop and stop():
                break
            part = [p for p in paths[i:i + 100] if os.path.isfile(p)]
            if part:
                buf = ctypes.create_unicode_buffer("\0".join(part) + "\0")
                # ALLOWUNDO(휴지통) | NOCONFIRMATION | SILENT | NOERRORUI
                # | WANTNUKEWARNING(너무 커서 영구 삭제될 때는 Windows가 물어봄)
                op = _FileOp(hwnd=hwnd, wFunc=3, fFlags=0x40 | 0x10 | 0x4 | 0x400 | 0x4000,
                             pFrom=ctypes.cast(buf, ctypes.c_void_p))
                rc = op_fn(ctypes.byref(op))
                if rc:
                    dbg("trash rc=%#x" % rc)
                gone += [p for p in part if not os.path.exists(p)]
            if prog:
                prog(min(len(paths), i + 100), len(paths))
    finally:
        ctypes.windll.ole32.CoUninitialize()
    return gone


def same_content(a, b, stop=None) -> bool:
    """두 파일의 내용이 끝까지 같은지."""
    if os.path.getsize(a) != os.path.getsize(b):
        return False
    with open(a, "rb") as fa, open(b, "rb") as fb:
        while True:
            if stop and stop():
                raise InterruptedError
            x, y = fa.read(4 << 20), fb.read(4 << 20)
            if x != y:
                return False
            if not x:
                return True


def place_files(paths, dest, copy, clash, mode, same, hwnd=0, stop=None):
    """이름이 겹치는 파일이 있는 끌어 놓기. mode: "rename"(2)를 붙임 / "over" 덮어쓰기 / "skip".
    clash: name_clashes의 값, same: 내용이 같아 건너뛸 원본들. 반환: (한 개수, 건너뛴 개수, 못 한 개수)"""
    taken = {n.lower() for n in os.listdir(dest)}
    # 겹치지 않는 것의 이름을 먼저 잡아 두어, 새로 붙인 이름과 부딪치지 않게
    taken |= {os.path.basename(p).lower() for p in paths}
    plain, over, skipped = [], [], 0
    drag, used = set(paths), set()
    for p in paths:
        base = os.path.basename(p)
        old = clash.get(p)
        if old is None:
            plain.append((p, os.path.join(dest, base)))
            continue
        if p in same or mode == "skip":
            skipped += 1
            continue
        # 함께 끈 것끼리 겹치면 덮어쓰지 않는다: 방금 옮긴 파일이 없어진다
        # 폴더는 합치거나 갈아 끼우지 않고 다른 이름으로 둔다
        if mode == "over" and old not in drag and old not in used \
                and os.path.isfile(old) and os.path.isfile(p):
            used.add(old)
            over.append((p, old))
            continue
        stem, ext = (base, "") if os.path.isdir(p) else os.path.splitext(base)
        n = 2
        while ("%s (%d)%s" % (stem, n, ext)).lower() in taken:
            n += 1
        name = "%s (%d)%s" % (stem, n, ext)
        taken.add(name.lower())
        plain.append((p, os.path.join(dest, name)))
    done = 0
    ctypes.windll.ole32.CoInitialize(None)
    try:
        op_fn = ctypes.WinDLL("shell32").SHFileOperationW
        op_fn.argtypes = [ctypes.POINTER(_FileOp)]
        # MULTIDESTFILES | ALLOWUNDO, 덮어쓰기는 이미 물었으므로 NOCONFIRMATION,
        # 나머지는 그 사이 같은 이름이 생겨도 덮어쓰지 않게 RENAMEONCOLLISION. 0x200: NOCONFIRMMKDIR
        for part, flag in ((plain, 0x8), (over, 0x10)):
            if not part or stop and stop():
                continue
            size = {p: os.path.getsize(p) for p, _t in part if os.path.isfile(p)}
            dirs = {p for p, _t in part if os.path.isdir(p)}
            a, b = (ctypes.create_unicode_buffer("\0".join(x) + "\0") for x in zip(*part))
            op = _FileOp(hwnd=hwnd, wFunc=2 if copy else 1, fFlags=0x1 | 0x40 | 0x200 | flag,
                         pFrom=ctypes.cast(a, ctypes.c_void_p),
                         pTo=ctypes.cast(b, ctypes.c_void_p))
            rc = op_fn(ctypes.byref(op))
            if rc or op.fAnyOperationsAborted:
                dbg("place rc=%#x abort=%d" % (rc, op.fAnyOperationsAborted))
            whole = not (rc or op.fAnyOperationsAborted)
            for p, t in part:
                if p in dirs:          # 복사가 중간에 멈췄으면 다 되었는지 알 수 없다
                    done += os.path.isdir(t) and (whole if copy else not os.path.exists(p))
                    continue
                done += p in size and os.path.isfile(t) and os.path.getsize(t) == size[p] \
                    and (copy or not os.path.exists(p))
    finally:
        ctypes.windll.ole32.CoUninitialize()
    return done, skipped, len(plain) + len(over) - done


_DOS_NAMES = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\.|$)", re.I)


def safe_part(name: str) -> str:
    """zip 속 이름을 Windows 파일/폴더 이름 하나로. (.. 이나 / 로 벗어나지 못하게)"""
    s = safe_name(re.sub(r"[/\\]", "_", name)).rstrip(" .") or "_"
    return "_" + s if _DOS_NAMES.match(s) else s


def export_files(src, recs, dst, by_folder, stop=None, prog=None):
    """원본 파일 그대로 dst에 복사한다. 이미 있는 이름은 덮어쓰지 않고 (2)를 붙인다.
    by_folder: 원래 폴더 구조를 유지. 반환: (성공 수, [(이름, 오류)])"""
    fp = None if src_isdir(src) else src_open(src, stop)
    ok, fails = 0, []
    try:
        for k, rec in enumerate(recs, 1):
            if stop and stop():
                break
            part = None
            try:
                d = dst
                if by_folder:
                    d = os.path.join(dst, *[safe_part(p) for p in
                                            re.split(r"[/\\]", rec.folder) if p])
                os.makedirs(d, exist_ok=True)
                base, ext = os.path.splitext(safe_part(rec.fname))
                out, n = os.path.join(d, base + ext), 2
                while os.path.exists(out):
                    out = os.path.join(d, "%s (%d)%s" % (base, n, ext))
                    n += 1
                part = out + ".part"
                with open(part, "wb") as f:
                    if fp is None:
                        with src_open(src_join(src, rec.name), stop) as fi:
                            for b in iter(lambda: fi.read(4 << 20), b""):
                                if stop and stop():
                                    raise InterruptedError
                                f.write(b)
                    else:
                        copy_entry(fp, rec, f, stop)
                        if f.tell() != rec.size:
                            raise ValueError("zip 데이터가 손상되었습니다")
                if rec.mtime > 0:
                    os.utime(part, (rec.mtime, rec.mtime))
                os.rename(part, out)
                ok += 1
            except InterruptedError:
                _unlink(part)
                break
            except Exception as exc:
                if part:
                    _unlink(part)
                fails.append((rec.name, str(exc)))
            if prog:
                prog(k, len(recs))
    finally:
        if fp is not None:
            fp.close()
    return ok, fails
