# -*- coding: utf-8 -*-
"""창에 끌어 놓기와 파일을 밖으로 끌어 놓기."""
from __future__ import annotations

import ctypes
import os
import re
import struct
import threading

from .config import dbg
from .formats import is_media
from .sources import src_label
from .winapi import _dnd_api


def _drop_target(p: str):
    """드롭된 경로로 열 대상: zip/폴더는 그대로, 이미지 파일은 들어 있는 폴더."""
    if p.lower().endswith(".zip") or os.path.isdir(p):
        return p
    if os.path.isfile(p) and is_media(os.path.splitext(p)[1].lower(),
                                      os.path.getsize(p)):
        return os.path.dirname(p)
    return None


def _drop_open(app, paths):
    """놓은 것 가운데 열 수 있는 첫 항목(zip/폴더/이미지 파일)을 연다."""
    for p in paths:
        target = _drop_target(p)
        if target:
            if target == p:
                app.open_zip(p)
            else:
                app.open_image(target, os.path.basename(p))
            return


def _ole_init(root):
    if not getattr(root, "_ole", False):
        hr = ctypes.WinDLL("ole32").OleInitialize(None)
        if hr < 0:
            raise OSError("OleInitialize %#x" % (hr & 0xFFFFFFFF))
        root._ole = True


def drop_plan(app, keys, allowed):
    """지금 놓으면 할 일. keys: MK_* 비트, allowed: 끄는 쪽이 허락한 DROPEFFECT.
    반환: ("open"/"move"/"copy"/None, 커서에 보일 DROPEFFECT, 그림, 글, 글의 %1).
    끄는 동안 계속 불리므로 디스크를 읽지 않고, Tk도 부르지 않는다."""
    shift, ctrl = keys & 4, keys & 8
    if not shift and not ctrl:
        eff = next((e for e in (1, 4, 2) if allowed & e), 0)
        return ("open", eff, 4, "열기", "") if eff else (None, 0, 0, "", "")

    def no(why):
        return None, 0, 0, why, ""
    if shift and ctrl:
        return no("Shift(이동)나 Ctrl(복사) 하나만 누르세요")
    if not app.drop_dir:
        return no("폴더를 열었을 때만 가져올 수 있습니다")
    if app._job or app._moving or app._modal:
        return no("하던 작업이 끝난 뒤에 가져올 수 있습니다")
    eff = 2 if shift else 1
    if not allowed & eff:
        return no("%s할 수 없는 파일입니다" % ("이동" if shift else "복사"))
    return ("move" if shift else "copy", eff, eff,
            "%1 폴더로 " + ("이동" if shift else "복사"), src_label(app.drop_dir))


class DropTarget:
    """창에 끌어 놓는 것을 받는 IDropTarget. 키 없이 놓으면 열기, Shift는 이동, Ctrl은 복사.

    메서드는 Tk가 메시지를 기다리는 도중에 불린다. 그 안에서 Tk를 부르면 GIL이 망가져
    죽으므로(PyEval_RestoreThread), 할 일을 이벤트 큐에 넣기만 하고 _poll이 처리한다."""

    def __init__(self, app):
        vp, u32 = ctypes.c_void_p, ctypes.c_uint
        self.app, self.data, self.said = app, None, None
        self.off = False           # 이 창에서 끌기 시작한 것은 받지 않는다
        self.helper = None         # 끌리는 그림과 글을 우리 창 위에서도 그려 준다
        self.ole, self.k = ctypes.WinDLL("ole32"), ctypes.WinDLL("kernel32")
        self.u = ctypes.WinDLL("user32")
        self.ole.RegisterDragDrop.argtypes = [vp, vp]
        self.ole.ReleaseStgMedium.argtypes = [vp]
        self.k.GlobalAlloc.argtypes = [u32, ctypes.c_size_t]
        self.k.GlobalAlloc.restype = self.k.GlobalLock.restype = vp
        self.k.GlobalLock.argtypes = self.k.GlobalUnlock.argtypes = [vp]
        self.k.GlobalFree.argtypes = [vp]
        self.u.WindowFromPoint.argtypes = [ctypes.c_longlong]
        self.u.WindowFromPoint.restype = self.u.GetAncestor.restype = vp
        self.u.GetAncestor.argtypes = [vp, u32]
        p = vp()
        if self.ole.CoCreateInstance(
                _guid("{4657278A-411B-11D2-839A-00C04FD918D0}"), None, 1,
                _guid("{4657278B-411B-11D2-839A-00C04FD918D0}"), ctypes.byref(p)) == 0:
            self.helper = p

        def safe(fn):
            def call(*a):
                try:
                    return fn(*a) or 0
                except Exception as exc:
                    dbg("drop target FAIL %r" % exc)
                    return -2147467259              # E_FAIL
            return call

        F = ctypes.WINFUNCTYPE
        L, Q = ctypes.c_long, ctypes.c_longlong     # POINTL은 8바이트 값으로 온다
        self.fns = [                                # 창보다 먼저 사라지면 안 된다
            F(L, vp, vp, vp)(safe(self._query)),
            F(u32, vp)(lambda _t: 2), F(u32, vp)(lambda _t: 1),
            F(L, vp, vp, u32, Q, vp)(safe(self._enter)),
            F(L, vp, u32, Q, vp)(safe(self._over)),
            F(L, vp)(safe(self._leave)),
            F(L, vp, vp, u32, Q, vp)(safe(self._drop))]
        self.vt = (vp * 7)(*[ctypes.cast(f, vp).value for f in self.fns])
        self.obj = (vp * 1)(ctypes.addressof(self.vt))
        self.ptr = ctypes.addressof(self.obj)
        self.iids = [bytes(_guid(g)) for g in (
            "{00000000-0000-0000-C000-000000000046}",
            "{00000122-0000-0000-C000-000000000046}")]

    def register(self, hwnd):
        hr = self.ole.RegisterDragDrop(hwnd, self.ptr) & 0xFFFFFFFF
        if hr != 0x80040101:           # DRAGDROP_E_ALREADYREGISTERED
            dbg("drop register hwnd=%s hr=%#x" % (hwnd, hr))

    def _query(self, this, iid, out):
        ok = ctypes.string_at(iid, 16) in self.iids
        ctypes.c_void_p.from_address(out).value = this if ok else None
        return 0 if ok else -2147467262             # E_NOINTERFACE

    def _plan(self, keys, eff):
        """할 일을 정해 *eff와 커서 옆의 글을 맞춘다."""
        if self.off or not self.data:
            plan = (None, 0, 0, "", "")
        else:
            plan = drop_plan(self.app, keys, eff.value)
            self._say(*plan[2:])
        eff.value = plan[1]
        return plan[0]

    def _say(self, image, text, insert):
        """DROPDESCRIPTION: 커서 옆에 보일 글. 달라졌을 때만 적는다."""
        if (image, text, insert) == self.said:
            return
        self.said = image, text, insert
        raw = struct.pack("<i", image) + b"".join(
            t[:259].encode("utf-16-le")[:518].ljust(520, b"\0") for t in (text, insert))
        h = self.k.GlobalAlloc(0x42, len(raw))      # MOVEABLE | ZEROINIT
        if not h:
            return
        ctypes.memmove(self.k.GlobalLock(h), raw, len(raw))
        self.k.GlobalUnlock(h)
        vp = ctypes.c_void_p
        fmt = _FormatEtc(self.u.RegisterClipboardFormatW("DropDescription"), None, 1, -1, 1)
        if _com_call(self.data, 7, vp, vp, ctypes.c_int)(
                self.data, ctypes.byref(fmt), ctypes.byref(_StgMedium(1, h, None)), 1):
            self.k.GlobalFree(h)       # 받지 않는 프로그램에서는 글 없이 기본 커서만

    def _let_go(self):
        if self.data:
            _com_call(self.data, 2)(self.data)
        self.data = self.said = None

    def _enter(self, _t, obj, keys, pt, peff):
        self._let_go()
        vp, ref = ctypes.c_void_p, ctypes.byref
        eff = ctypes.c_uint.from_address(peff)
        fmt = _FormatEtc(15, None, 1, -1, 1)        # CF_HDROP: 디스크에 있는 파일들
        if _com_call(obj, 5, vp)(obj, ref(fmt)) == 0:
            _com_call(obj, 1)(obj)
            self.data = obj
        self._plan(keys, eff)
        if self.helper:
            hwnd = self.u.GetAncestor(self.u.WindowFromPoint(pt), 2)
            _com_call(self.helper, 3, vp, vp, vp, ctypes.c_uint)(
                self.helper, hwnd, obj, ref(ctypes.c_longlong(pt)), eff.value)

    def _over(self, _t, keys, pt, peff):
        eff = ctypes.c_uint.from_address(peff)
        self._plan(keys, eff)
        if self.helper:
            _com_call(self.helper, 5, ctypes.c_void_p, ctypes.c_uint)(
                self.helper, ctypes.byref(ctypes.c_longlong(pt)), eff.value)

    def _leave(self, _t):
        if self.data and self.said:
            self._say(-1, "", "")      # 다음 창 위에서 우리 글이 남지 않게
        self._let_go()
        if self.helper:
            _com_call(self.helper, 4)(self.helper)

    def _drop(self, _t, obj, keys, pt, peff):
        vp, ref = ctypes.c_void_p, ctypes.byref
        eff = ctypes.c_uint.from_address(peff)
        kind, dest = self._plan(keys, eff), self.app.drop_dir
        if self.helper:
            _com_call(self.helper, 6, vp, vp, ctypes.c_uint)(
                self.helper, obj, ref(ctypes.c_longlong(pt)), eff.value)
        # 이동은 우리가 직접 한다. MOVE로 답하면 끄는 쪽이 원본을 지울 수 있다
        eff.value = 1 if kind == "copy" or kind == "open" and eff.value == 1 else 0
        paths = self._paths(obj) if kind else []
        self._let_go()
        dbg("drop %s n=%d" % (kind, len(paths)))
        if paths:
            self.app.events.put(("drop", kind, paths, dest))

    def _paths(self, obj):
        _dnd_api()
        vp, ref = ctypes.c_void_p, ctypes.byref
        query = ctypes.windll.shell32.DragQueryFileW
        fmt, med, out = _FormatEtc(15, None, 1, -1, 1), _StgMedium(), []
        if _com_call(obj, 3, vp, vp)(obj, ref(fmt), ref(med)) or not med.data:
            return out
        try:
            for i in range(query(med.data, 0xFFFFFFFF, None, 0)):
                n = query(med.data, i, None, 0) + 1
                buf = ctypes.create_unicode_buffer(n)
                query(med.data, i, buf, n)
                out.append(buf.value)
        finally:
            self.ole.ReleaseStgMedium(ref(med))
        return out


def _dnd_walk(root, app):
    """이 프로그램의 모든 Tk 창이 끌어 놓기를 받게 한다 (안쪽 위젯은 바깥 창이 대신 받는다)."""
    _dnd_api()
    if app.drop is None:
        _ole_init(root)
        app.drop = DropTarget(app)
    user32 = ctypes.windll.user32
    pid, tops = os.getpid(), []
    eproc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p,
                               ctypes.c_void_p)

    def top_cb(h, _lp):
        p = ctypes.c_uint()
        user32.GetWindowThreadProcessId(ctypes.c_void_p(h), ctypes.byref(p))
        if p.value == pid:
            buf = ctypes.create_unicode_buffer(32)
            user32.GetClassNameW(ctypes.c_void_p(h), buf, 32)
            if buf.value == "TkTopLevel":
                tops.append(h)
        return True

    fn = eproc(top_cb)
    user32.EnumWindows(fn, None)
    for t in tops:
        app.drop.register(t)


def _dnd_keepalive(root, app):
    """새로 생긴 창(미리보기 오버레이 등)까지 주기 설치."""
    try:
        _dnd_walk(root, app)
    except Exception:
        import traceback
        traceback.print_exc()
    root.after(3000, _dnd_keepalive, root, app)


# ---- 목록의 파일을 밖으로 끌어 놓기 (파일을 옮기는 일은 받는 쪽 프로그램이 한다)

def _com_call(obj, slot, *types):
    """COM 객체의 slot번째 메서드."""
    vt = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(vt[slot])


def _guid(text):
    g = (ctypes.c_byte * 16)()
    ctypes.windll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), g)
    return g


class _FormatEtc(ctypes.Structure):
    _fields_ = [("cfFormat", ctypes.c_ushort), ("ptd", ctypes.c_void_p),
                ("dwAspect", ctypes.c_uint), ("lindex", ctypes.c_int),
                ("tymed", ctypes.c_uint)]


class _StgMedium(ctypes.Structure):
    _fields_ = [("tymed", ctypes.c_uint), ("data", ctypes.c_void_p),
                ("unk", ctypes.c_void_p)]


def file_data_object(paths, dirs=False):
    """탐색기가 만드는 것과 같은 파일 묶음(IDataObject). 반환: (객체, 담은 개수).
    dirs: 폴더도 담는다. 객체는 다 쓴 뒤 _com_call(객체, 2)(객체)로 놓는다."""
    vp, ref = ctypes.c_void_p, ctypes.byref
    sh, ole = ctypes.WinDLL("shell32"), ctypes.WinDLL("ole32")
    sh.SHParseDisplayName.argtypes = [ctypes.c_wchar_p, vp, vp, ctypes.c_uint, vp]
    sh.SHCreateShellItemArrayFromIDLists.argtypes = [ctypes.c_uint, vp, vp]
    sh.SHSimpleIDListFromPath.argtypes = [ctypes.c_wchar_p]
    sh.SHSimpleIDListFromPath.restype = vp
    ole.CoTaskMemFree.argtypes = [vp]
    paths = [p for p in paths if os.path.isfile(p) or dirs and os.path.isdir(p)]
    # 정식 방법은 파일마다 6ms쯤 걸려, 많으면 이름만 보는 빠른 방법으로 (5천 개 30초 -> 1초 안)
    quick = len(paths) > 50
    ids, arr, obj = [], vp(), vp()
    try:
        for p in paths:
            pidl = vp(sh.SHSimpleIDListFromPath(p) if quick else None)
            if pidl or sh.SHParseDisplayName(p, None, ref(pidl), 0, None) == 0 and pidl:
                ids.append(pidl.value)
        if not ids:
            return None, 0
        hr = sh.SHCreateShellItemArrayFromIDLists(len(ids), (vp * len(ids))(*ids), ref(arr))
        if hr == 0:                    # IShellItemArray::BindToHandler(BHID_DataObject)
            hr = _com_call(arr, 3, vp, vp, vp, vp)(
                arr, None, _guid("{B8C0BD9F-ED24-455C-83E6-D5390C4FE8C4}"),
                _guid("{0000010E-0000-0000-C000-000000000046}"), ref(obj))
        if hr or not obj:
            raise OSError("파일 묶음을 만들지 못했습니다 (%#x)" % (hr & 0xFFFFFFFF))
    finally:
        if arr:
            _com_call(arr, 2)(arr)
        for i in ids:
            ole.CoTaskMemFree(i)
    _prefer_move(obj)
    return obj, len(ids)


def _prefer_move(obj):
    """다른 드라이브에 놓아도 복사가 아니라 이동이 기본이 되게 (Ctrl을 누르면 복사)."""
    vp = ctypes.c_void_p
    k, u = ctypes.WinDLL("kernel32"), ctypes.WinDLL("user32")
    k.GlobalAlloc.argtypes, k.GlobalAlloc.restype = [ctypes.c_uint, ctypes.c_size_t], vp
    k.GlobalLock.argtypes, k.GlobalLock.restype = [vp], vp
    k.GlobalUnlock.argtypes = k.GlobalFree.argtypes = [vp]
    h = k.GlobalAlloc(2, 4)
    if not h:
        return
    ctypes.c_uint.from_address(k.GlobalLock(h)).value = 2      # DROPEFFECT_MOVE
    k.GlobalUnlock(h)
    fmt = _FormatEtc(u.RegisterClipboardFormatW("Preferred DropEffect"), None, 1, -1, 1)
    hr = _com_call(obj, 7, vp, vp, ctypes.c_int)(      # SetData, 메모리는 객체가 갖는다
        obj, ctypes.byref(fmt), ctypes.byref(_StgMedium(1, h, None)), 1)
    if hr:
        k.GlobalFree(h)
        dbg("drag prefer hr=%#x" % (hr & 0xFFFFFFFF))


def _drop_desc(obj):
    """지금 가리키는 놓을 곳: (1 복사/2 이동/그 밖, 폴더의 표시 이름). 탐색기가 적어 준다."""
    vp, ref = ctypes.c_void_p, ctypes.byref
    k, ole = ctypes.WinDLL("kernel32"), ctypes.WinDLL("ole32")
    k.GlobalLock.argtypes, k.GlobalLock.restype = [vp], vp
    k.GlobalUnlock.argtypes = k.GlobalSize.argtypes = [vp]
    k.GlobalSize.restype = ctypes.c_size_t
    fmt = _FormatEtc(ctypes.windll.user32.RegisterClipboardFormatW("DropDescription"),
                     None, 1, -1, 1)
    med = _StgMedium()
    if _com_call(obj, 3, vp, vp)(obj, ref(fmt), ref(med)) or not med.data:     # GetData
        return 0, ""
    try:
        size, at = k.GlobalSize(med.data), k.GlobalLock(med.data)
        data = ctypes.string_at(at, size) if at else b""
        k.GlobalUnlock(med.data)
    finally:
        ole.ReleaseStgMedium(ref(med))
    if len(data) < 4 + 1040:           # int + WCHAR[260] 둘
        return 0, ""
    return (struct.unpack_from("<i", data)[0],
            data[524:1044].decode("utf-16-le", "replace").split("\0", 1)[0])


class _Variant(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r", ctypes.c_ushort * 3),
                ("val", ctypes.c_longlong), ("val2", ctypes.c_void_p)]


def _view_folder(view):
    """탐색기의 파일 칸(SHELLDLL_DefView 창)이 보여 주는 폴더 경로. 모르면 None."""
    vp, ref = ctypes.c_void_p, ctypes.byref
    ole, sh = ctypes.WinDLL("ole32"), ctypes.WinDLL("shell32")
    ole.CoTaskMemFree.argtypes = [vp]
    sh.SHGetPathFromIDListW.argtypes = [vp, vp]
    held = []

    def got(hr, p):
        if hr or not p:
            return None
        held.append(p)
        return p

    def query(obj, iid):
        p = vp()
        return got(_com_call(obj, 0, vp, vp)(obj, _guid(iid), ref(p)), p)

    try:
        p = vp()
        wins = got(ole.CoCreateInstance(        # ShellWindows
            _guid("{9BA05972-F6A8-11CF-A442-00A0C90A8F39}"), None, 4,
            _guid("{85CB6900-4D95-11CF-960C-0080C7F4EE85}"), ref(p)), p)
        n = ctypes.c_long()
        if not wins or _com_call(wins, 7, vp)(wins, ref(n)):
            return None
        for i in range(n.value):       # 창의 탭마다 하나씩
            p = vp()
            win = got(_com_call(wins, 8, _Variant, vp)(wins, _Variant(3, val=i), ref(p)), p)
            srv = win and query(win, "{6D5140C1-7436-11CE-8034-00AA006009FA}")
            if not srv:
                continue
            p = vp()
            brw = got(_com_call(srv, 3, vp, vp, vp)(      # IShellBrowser
                srv, _guid("{4C96BE40-915C-11CF-99D3-00AA004AE837}"),
                _guid("{000214E2-0000-0000-C000-000000000046}"), ref(p)), p)
            p = vp()
            sv = brw and got(_com_call(brw, 15, vp)(brw, ref(p)), p)
            h = vp()
            if not sv or _com_call(sv, 3, vp)(sv, ref(h)) or h.value != view:
                continue
            fv = query(sv, "{CDE725B0-CCC9-4519-917E-325D72FAB4CE}")
            p = vp()
            pf = fv and got(_com_call(fv, 5, vp, vp)(     # IPersistFolder2
                fv, _guid("{1AC3D9F0-175C-11D1-95BE-00609797EA4F}"), ref(p)), p)
            pidl = vp()
            if not pf or _com_call(pf, 5, vp)(pf, ref(pidl)) or not pidl:
                return None
            buf = ctypes.create_unicode_buffer(1024)
            ok = sh.SHGetPathFromIDListW(pidl, buf)
            ole.CoTaskMemFree(pidl)
            return buf.value if ok and buf.value else None
        return None
    finally:
        for p in reversed(held):
            _com_call(p, 2)(p)


def _shown_name(path) -> str:
    """탐색기에 보이는 폴더 이름 ('다운로드', '새 볼륨 (D:)' 등)."""
    buf = ctypes.create_string_buffer(8 + 8 + 520 + 160)       # SHFILEINFOW
    ctypes.windll.shell32.SHGetFileInfoW(ctypes.c_wchar_p(path), 0, buf, len(buf), 0x200)
    return buf.raw[16:536].decode("utf-16-le", "replace").split("\0", 1)[0]


def _pick_dest(base, shown):
    """base를 보여 주는 칸에서 shown이라는 이름의 폴더에 놓을 때 그 경로. 헷갈리면 None."""
    if not base or not shown or not os.path.isdir(base):
        return None
    sub = os.path.join(base, shown)
    sub = sub if not re.search(r'[\\/:*?"<>|]', shown) and os.path.isdir(sub) else None
    here = shown.lower() in (_shown_name(base).lower(), os.path.basename(base).lower())
    if here and sub:
        return None
    return base if here else sub


def explorer_dest(hwnd, shown):
    """마우스 아래 창이 탐색기(바탕 화면 포함)의 파일 칸이면 놓을 폴더, 아니면 None."""
    vp, u = ctypes.c_void_p, ctypes.WinDLL("user32")
    u.GetParent.argtypes, u.GetParent.restype = [vp], vp
    u.GetClassNameW.argtypes = [vp, vp, ctypes.c_int]

    def cls(h):
        buf = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, buf, 64)
        return buf.value

    while hwnd and cls(hwnd) != "SHELLDLL_DefView":
        hwnd = u.GetParent(hwnd)
    if not hwnd:
        return None
    if cls(u.GetParent(hwnd)) in ("Progman", "WorkerW"):
        buf = ctypes.create_unicode_buffer(260)
        ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf)
        base = buf.value
    else:
        base = _view_folder(hwnd)
    return _pick_dest(base, shown)


def name_clashes(paths, dest):
    """dest에 놓을 때 이름이 겹치는 것: {원본: 이미 있는 파일(또는 함께 끈 같은 이름의 원본)}.
    이미 그 폴더에 있는 파일을 끌었으면 탐색기에 맡기도록 빈 값."""
    if any(os.path.normcase(os.path.dirname(p)) == os.path.normcase(dest)
           or os.path.samefile(os.path.dirname(p), dest) for p in paths):
        return {}
    have, out = {n.lower(): n for n in os.listdir(dest)}, {}
    first = {}
    for p in paths:
        k = os.path.basename(p).lower()
        if k in have:
            out[p] = os.path.join(dest, have[k])
        elif k in first:
            out[p] = first[k]
        first.setdefault(k, p)
    return out


def clash_at_cursor(obj, paths, wait=1.5):
    """버튼을 놓은 순간 부른다. 이름이 겹치면 (폴더, 복사인지, name_clashes), 아니면 None.
    다른 스레드에서 알아보고, 오래 걸리면 탐색기에 맡긴다."""
    kind, shown = _drop_desc(obj)
    if kind not in (1, 2) or not shown:
        return None
    vp, u = ctypes.c_void_p, ctypes.WinDLL("user32")
    u.WindowFromPoint.argtypes, u.WindowFromPoint.restype = [ctypes.c_longlong], vp
    pt = (ctypes.c_int32 * 2)()
    u.GetCursorPos(pt)
    hwnd = u.WindowFromPoint(ctypes.c_longlong.from_buffer(pt).value)
    res = []

    def run():
        ctypes.windll.ole32.CoInitialize(None)
        try:
            dest = explorer_dest(hwnd, shown)
            hit = dest and name_clashes(paths, dest)
            if hit:
                res.append((dest, kind == 1, hit))
        except Exception as exc:
            dbg("drop dest FAIL %r" % exc)
        finally:
            ctypes.windll.ole32.CoUninitialize()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(wait)
    return res[0] if res and not t.is_alive() else None


def _on_button_up(fn):
    """끄는 동안 마우스 버튼을 떼는 메시지를 먼저 본다. fn()이 참이면 놓지 않고 취소시킨다(Esc).
    반환: 그만 보는 함수."""
    vp, u = ctypes.c_void_p, ctypes.WinDLL("user32")
    proto = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, vp, vp)
    u.SetWindowsHookExW.argtypes, u.SetWindowsHookExW.restype = [
        ctypes.c_int, proto, vp, ctypes.c_uint], vp
    u.CallNextHookEx.argtypes = [vp, ctypes.c_int, vp, vp]
    u.CallNextHookEx.restype = ctypes.c_ssize_t
    u.UnhookWindowsHookEx.argtypes = [vp]
    seen = []

    def hook(code, wp, lp):
        try:                           # MSG: hwnd, message(+8), wParam(+16), lParam(+24)
            if code >= 0 and wp == 1 and not seen \
                    and ctypes.c_uint.from_address(lp + 8).value == 0x202:     # WM_LBUTTONUP
                seen.append(1)
                if fn():
                    ctypes.c_uint.from_address(lp + 8).value = 0x100           # WM_KEYDOWN
                    ctypes.c_size_t.from_address(lp + 16).value = 0x1B         # VK_ESCAPE
                    ctypes.c_ssize_t.from_address(lp + 24).value = 1
        except Exception as exc:
            dbg("drag hook FAIL %r" % exc)
        return u.CallNextHookEx(None, code, wp, lp)

    cb = proto(hook)
    h = u.SetWindowsHookExW(3, cb, None, ctypes.windll.kernel32.GetCurrentThreadId())

    def off(_keep=cb):
        if h:
            u.UnhookWindowsHookEx(h)
    return off


def drag_files(root, paths, clash=None, target=None):
    """파일들을 끌기 시작해 놓을 때까지 기다린다. 반환: (놓았는지, 끈 개수).
    clash: 놓는 탐색기 폴더에 같은 이름이 있으면 놓지 않고 이 목록에 clash_at_cursor의 값을 담는다.
    target: 끄는 동안 받지 않게 할 이 창의 DropTarget.
    받는 쪽이 다 옮길 때까지 돌아오지 않을 수 있다(큰 파일을 다른 드라이브로 옮길 때).
    Windows의 파일 묶음은 SetAsyncMode를 무시해서 뒤에서 옮기게 할 수 없다."""
    vp = ctypes.c_void_p
    sh = ctypes.WinDLL("shell32")
    _ole_init(root)
    obj, n = file_data_object(paths)
    if not obj:
        return False, 0
    if target:                         # 이미 이 폴더에 있는 파일이므로 받지 않는다
        target.off = True

    def up():
        hit = clash_at_cursor(obj, paths)
        if hit:
            clash.append(hit)
        return bool(hit)

    off = _on_button_up(up) if clash is not None else lambda: None
    try:
        sh.SHDoDragDrop.argtypes = [vp, vp, vp, ctypes.c_uint, vp]
        eff = ctypes.c_uint()
        hr = sh.SHDoDragDrop(root.winfo_id(), obj, None, 1 | 2 | 4, ctypes.byref(eff))
        dbg("drag n=%d hr=%#x effect=%d" % (n, hr & 0xFFFFFFFF, eff.value))
    finally:
        off()
        if target:
            target.off = False
        _com_call(obj, 2)(obj)
    if hr < 0:
        raise OSError("SHDoDragDrop %#x" % (hr & 0xFFFFFFFF))
    if clash and hr != 0x40101:        # 취소되지 않고 놓였으면 탐색기가 처리한 것이다
        clash.clear()
    # 옮겼다는 답이 와도 여기서 원본을 지우지 않는다: 탐색기가 직접 옮긴다
    return hr == 0x40100, n            # DRAGDROP_S_DROP


def _dnd_selftest(root, app):
    """IV_DNDTEST="키*경로*경로…": 실제 파일 묶음을 창의 DropTarget에 COM으로 놓아 본다.
    키는 MK_* 비트(0 열기, 4 Shift 이동, 8 Ctrl 복사). 결과는 IV_DBG 기록에 남는다."""
    try:
        keys, *paths = os.environ["IV_DNDTEST"].split("*")
        keys, vp, u32 = int(keys), ctypes.c_void_p, ctypes.c_uint
        _dnd_walk(root, app)
        obj, _n = file_data_object(paths, dirs=True)
        t = vp(app.drop.ptr)
        pt = root.winfo_rooty() + 200 << 32 | root.winfo_rootx() + 200
        seen = []
        for slot in (3, 4, 6):
            eff = u32(7)
            args = (keys, pt, ctypes.byref(eff))
            if slot == 4:
                hr = _com_call(t, 4, u32, ctypes.c_longlong, vp)(t, *args)
            else:
                hr = _com_call(t, slot, vp, u32, ctypes.c_longlong, vp)(t, obj, *args)
            seen.append((hr, eff.value))
            if slot == 4:
                dbg("dnd selftest desc %r" % (_drop_desc(obj),))
        _com_call(obj, 2)(obj)
        dbg("dnd selftest enter/over/drop %r" % seen)
    except Exception:
        import traceback
        dbg("dnd selftest FAIL %s" % traceback.format_exc())
