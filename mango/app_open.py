# -*- coding: utf-8 -*-
"""zip/폴더 열기, 스캔, 보던 곳 기억, 정렬과 필터."""
from __future__ import annotations

import os
import subprocess
import threading
import time
from datetime import datetime

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import mvremote
from .config import (
    _save_json, APP_NAME, dbg, FAV_FILE, POS_CAP, POS_FILE, RECENT_CAP, RECENT_FILE, VPOS_CAP,
    VPOS_FILE)
from .diag import llm_online
from .filters import _sort_key_fn, camera_of, match_filter
from .formats import _LIBS, is_video
from .index import DirWatch, index_source
from .names import name_items, NAMES, search_text, title_of
from .remotedlg import RemoteDialog
from .scan import scan_entries
from .sources import (
    is_source, local_dir, src_abs, src_dirname, src_isdir, src_join, src_key, src_label, src_norm)
from .speechjob import video_key
from .store import cache_dir_for, DISK, MetaStore
from .theme import (
    ACC, ACC_DARK, ACC_HOVER, DANGER_L, L_BG, L_BORDER, L_CARD, L_DIM, L_DIM2, L_FG, L_HOVER)
from .translate import needs_trans
from .util import _aspect_wh, fmt_bytes, fmt_dur, nat_key, resume_point
from .widgets import _font, FlatButton


class OpenMixin:
    """zip/폴더 열기, 스캔, 보던 곳 기억, 정렬과 필터."""

    # ------------------------------------------------------------ zip 열기/스캔

    @staticmethod
    def _pos_key(path):
        return src_key(path)

    def _pos_get(self, path):
        """그 zip/폴더에서 보던 곳. 예전 기록은 이미지 이름만 있다."""
        p = self._pos.get(self._pos_key(path))
        return dict(p) if isinstance(p, dict) else {"name": p} if isinstance(p, str) else {}

    def _pos_put(self, **kw):
        k = self._pos_key(self.zip_path)
        old = self._pos_get(self.zip_path)
        self._pos.pop(k, None)         # 최근 것이 뒤로
        self._pos[k] = dict(old, **kw)
        while len(self._pos) > POS_CAP:
            self._pos.pop(next(iter(self._pos)))
        return self._pos[k] != old

    def _pos_note(self, rec):
        """마지막으로 본 이미지를 기억한다."""
        if self.zip_path:
            self._pos_put(name=rec.name)
            self.pos_touch()

    def pos_touch(self):
        """보던 곳이 달라졌다: 잠시 뒤에 저장한다."""
        if self._pos_after is None:
            self._pos_after = self.root.after(2000, self._pos_save)

    def _pos_view(self):
        """목록의 스크롤 위치, 고른 폴더, 돌아갈 폴더를 기억한다. 달라졌으면 True."""
        if self._loading or not self.zip_path or not (
                self.view_recs or self.zips or self.dirs):
            return False               # 아직 되돌리기 전이거나 볼 것이 없다: 예전 기록을 둔다
        return self._pos_put(at=list(self.grid.view_pos()), up=self._parent or "",
                             fold=self.folder_index.get(self._fold_label))

    def _pos_save(self):
        due = self._pos_after is not None
        if due:
            self.root.after_cancel(self._pos_after)
            self._pos_after = None
        try:
            due = self._pos_view() or due
        except Exception as exc:       # 이것 때문에 닫거나 열지 못하는 일이 없게
            dbg("pos view FAIL %s" % exc)
        if due:
            _save_json(POS_FILE, self._pos)

    def _pos_folder(self):
        """프로그램을 켤 때: 지난번에 고른 폴더로 걸러 본다."""
        f = (self._resume or {}).get("fold")
        if f is None or self.folder_var.get() != "전체 폴더":
            return
        for lb, v in self.folder_index.items():
            if v == f:
                self.folder_var.set(lb)
                self._fold_label = lb
                return

    def _pos_restore(self):
        """지난번에 보던 이미지를 선택하고 스크롤을 되돌린다. 이미 보기 시작했으면 그대로 둔다."""
        p, self._resume = self._resume, None
        g = self.grid
        if (not p or self.preview is not None or g.sel >= 0
                or g.canvas.canvasy(0) > g.TOP):
            return
        self.root.update_idletasks()   # 창 크기가 정해져야 줄 수가 맞는다
        name = p.get("name")
        i = next((i for i, r in enumerate(self.view_recs) if r.name == name), None)
        if i is not None:
            g.sel = i
        try:
            top, dy, y = p["at"]
            g.go_pos(str(top), int(dy), int(y))
        except (KeyError, TypeError, ValueError):      # 예전 기록: 그 이미지가 보이게
            if i:
                g._ensure_layout()
                g.render()
                g.reveal_sel()
        if i:
            self.status("지난번에 보던 위치입니다: %s  (Enter로 크게 보기)"
                        % self.view_recs[i].fname)

    # ---- 동영상별 보던 곳
    def _vkey(self, rec):
        k = self._vkeys.get(rec.name)
        if k is None:
            k = self._vkeys[rec.name] = video_key(rec, self.zip_path)
        return k

    def _vpos_get(self, rec):
        """(보던 곳, 길이). 없으면 None."""
        try:
            t, dur = self._vpos[self._vkey(rec)]
            return (float(t), float(dur)) if dur > 0 else None
        except (KeyError, TypeError, ValueError):
            return None

    def seen_part(self, rec) -> float:
        """보다 만 동영상이면 본 비율(0~1), 아니면 0."""
        p = self._vpos_get(rec) if self._vpos else None
        return min(1.0, p[0] / p[1]) if p else 0.0

    def _vpos_note(self, pl):
        """재생 중인 동영상의 자리를 기억한다. 다 봤거나 처음으로 돌아갔으면 지운다."""
        if not pl.keep_pos or pl.disp is None or not pl.duration:
            return                     # 첫 장면도 나오기 전: 예전 기록을 둔다
        t = resume_point(pl.position(), pl.duration)
        old = self._vpos.pop(pl.key, None)      # 최근 것이 뒤로
        if t is not None:
            self._vpos[pl.key] = [t, round(pl.duration, 1)]
            while len(self._vpos) > VPOS_CAP:
                self._vpos.pop(next(iter(self._vpos)))
        if (t is not None or old) and self._vpos_after is None:
            self._vpos_after = self.root.after(2000, self._vpos_save)

    def _vpos_save(self):
        if self._vpos_after is not None:
            self.root.after_cancel(self._vpos_after)
            self._vpos_after = None
            _save_json(VPOS_FILE, self._vpos)

    def _vpos_forget(self, recs):
        for r in recs:
            self._vpos.pop(self._vkey(r), None)
        if self._vpos_after is None:
            self._vpos_after = self.root.after(2000, self._vpos_save)
        self.grid.render()

    def touch_recent(self, path: str):
        dbg("recent touch %s" % path)
        same = src_key(path)
        hist = [p for p in self.recent
                if src_key(p) != same]
        hist.insert(0, path)
        self.recent = hist[:RECENT_CAP]
        _save_json(RECENT_FILE, self.recent)

    def toggle_favorite(self, path: str | None = None):
        p = path or self.zip_path
        if not is_source(p):
            return
        favs = list(self.favorites)
        if p in favs:
            favs.remove(p)
            msg = "즐겨찾기 제거"
        else:
            favs.insert(0, p)
            msg = "즐겨찾기 추가"
        self.favorites = favs
        _save_json(FAV_FILE, favs)
        self._sync_fav()
        self.status("%s: %s" % (msg, src_label(p)))

    def open_image(self, folder: str, name: str):
        """폴더를 열고 그 안의 이미지 하나를 바로 크게 띄운다."""
        if (self.zip_path and src_key(folder) == src_key(self.zip_path)
                and any(r.name == name for r in self.records)):
            self.close_preview()       # 이미 열린 폴더: 다시 읽지 않고 바로 이동
            self._focus = name
            self._try_focus()
            return
        self.open_zip(folder, focus=name)

    def _try_focus(self):
        """기다리던 이미지가 목록에 들어왔으면 미리보기로 연다."""
        name = self._focus
        if not name:
            return
        if self.preview is not None:   # 그 사이 사용자가 다른 이미지를 열었음
            self._focus = None
            return
        if not any(r.name == name for r in self.records):
            return
        self._focus = None
        if not any(r.name == name for r in self.view_recs):
            self._show_all()           # 검색/폴더/필터에 가려져 있으면 해제
        for i, r in enumerate(self.view_recs):
            if r.name == name:
                self.open_preview(i)
                if self._focus_fs:
                    self._focus_fs = False
                    self._pv_toggle_fs()
                return

    def _thumb_again(self, key, gen):
        if gen == self._src_gen:
            self.thumb_service.again(key)
            self.grid.render()

    def _remote_go(self, path, focus, parent, child):
        """원격 폴더/zip을 열기 전에 뒤에서 연결해 본다. 그동안 보던 목록은 그대로 둔다."""
        tok = self._remote_tok = object()
        self.status("서버에 연결하는 중: %s" % path)

        def run():
            err = None
            try:
                mvremote.probe(path, lambda: tok is not self._remote_tok)
            except InterruptedError:
                return                 # 그 사이 다른 것을 열었다
            except Exception as exc:
                dbg("remote FAIL %s: %r" % (path, exc))
                err = exc
            self.events.put(("remote", tok, path, focus, parent, child, err))

        threading.Thread(target=run, daemon=True).start()

    def _on_remote(self, tok, path, focus, parent, child, err):
        if tok is not self._remote_tok:
            return
        self._remote_tok = None
        if err is None:
            self._remote_ok = path
            self._from_folder, self._from_child = parent, child
            self.open_zip(path, focus=focus)
            return
        self.status("열기 실패: %s" % err)
        if self.store is None:         # 켠 직후라 보던 것이 없다
            self.root.title(APP_NAME)
            self._loading = False
            self._set_title("")
            self.grid.render()
        if isinstance(err, (mvremote.AuthError, mvremote.CertError)):
            self.show_remote(path, str(err))
        elif self.store is None or not mvremote.is_remote(self.zip_path):
            self.show_recent_picker("열 수 없습니다:\n%s\n(%s)" % (path, err))

    def show_remote(self, addr=None, note=""):
        """원격 연결 창. addr: 연결되면 바로 열 주소."""
        if self._remwin is not None:
            self._remwin.close()
        self._remwin = RemoteDialog(self, addr, note)

    def refresh(self):
        """지금 연 것을 다시 훑는다. 캐시에 있고 그대로인 파일은 다시 읽지 않는다."""
        if self.preview is not None or not self.zip_path:
            return
        if self._loading or self._job or self._zip_del:
            self.status("지금 하는 일이 끝난 뒤에 새로고침할 수 있습니다")
            return
        self.open_zip(self.zip_path)

    def open_zip(self, path: str, focus: str | None = None):
        """zip 파일 또는 폴더를 연다."""
        dbg("open_zip %s" % path)
        if self._warming and not focus and self._pos_key(path) == self._pos_key(self.zip_path):
            self._want = None
            return                     # 이미 여는 중 (boot)
        if not _LIBS["ok"]:            # 형식을 아직 모른다: 곧 "libs" 이벤트에서 연다
            self._want = (path, focus, self._from_folder, self._from_child)
            self._from_folder = self._from_child = None
            self.status("여는 중: %s" % src_label(path))
            return
        if self._warming:              # 켜자마자 다른 것을 골랐다
            self._warming = self._boot = False
        parent, self._from_folder = self._from_folder, None
        child, self._from_child = self._from_child, None
        if not parent and self.zip_path and self._pos_key(path) == self._pos_key(self.zip_path):
            parent = self._parent      # 같은 것을 다시 열기: 돌아갈 폴더도 그대로
        if self._moving:
            self.status("캐시를 옮기는 중입니다. 끝난 뒤에 다시 열어 주세요")
            return
        if not is_source(path):
            self.status("파일/폴더 없음: %s" % path)
            if self.store is None:
                self.root.title(APP_NAME)
                self._loading = False
                self._set_title("")
                self.grid.render()
            self.root.after(100, lambda: self.show_recent_picker(
                "파일이나 폴더를 찾을 수 없습니다:\n%s" % path))
            return
        if mvremote.is_remote(path):
            path = mvremote.norm(path)
            if self._remote_ok != path:    # 뒤에서 연결해 본 뒤에 다시 온다
                self._remote_go(path, focus, parent, child)
                return
        self._remote_ok = self._remote_tok = None
        self._pos_save()               # 지금까지 보던 곳
        if self._job and self._job["bound"]:
            self._job["dropped"] = True
            self._job["stop"].set()
        if self.preview is not None:
            self.close_preview()       # 이전 대상의 이미지가 화면에 남지 않게
        if self._dialog is not None:
            self._dialog.close()       # 이전 대상의 대사이므로
        self._focus, self._focus_fs = focus, False
        self._resume = None if focus else self._pos_get(path)
        boot, self._boot = self._boot, False
        if boot:                       # 폴더에서 연 zip이었으면 돌아갈 폴더도
            up = self._pos_get(path).get("up")
            if not parent and isinstance(up, str) and src_isdir(up):
                parent = up
        elif self._resume:             # 고른 폴더는 프로그램을 켤 때만 되돌린다
            self._resume.pop("fold", None)
        self._back_sel = child
        if child and self._resume:     # 사진 대신 나온 폴더를 고른다 (스크롤은 되돌린다)
            self._resume.pop("name", None)
        self.grid.zsel = -1
        is_dir = src_isdir(path)
        if is_dir:
            path = src_abs(path)   # askdirectory는 '/' 경로를 준다
        self._deep = self._deep_var.get() or not is_dir
        self.deep_cb.configure(state="normal" if is_dir else "disabled")   # zip은 늘 전부
        self._src_gen += 1
        self.grid.hover_stop(1.0)
        self._watch_stop()
        self._prog_off()
        self.thumb_service.reset()
        self.thumb_bytes.clear()
        self.grid.photos.d.clear()
        if path != self.zip_path:
            self.extracted = False
            self.extract_dir = None
            self._flt_reset()
        self.zip_path = path
        self.drop_dir = path if is_dir and not mvremote.is_remote(path) else None
        self._parent = parent
        self._ups[self._pos_key(path)] = parent
        self.zips = []
        self.dirs = []
        try:
            self.root.title("%s - %s" % (APP_NAME, src_label(path)))
        except Exception:
            pass
        try:
            self.touch_recent(path)
        except Exception as exc:
            dbg("touch_recent FAIL %s" % exc)
        self.records = []
        self.view_recs = []
        self._pv_cache_clear()
        self._rot.clear()
        self._vkeys.clear()
        self.sub_marks.reset(path, self._src_gen)
        self._v_from = None
        self.dup = {}
        self.dup_bar.pack_forget()
        self._loading = True       # 인덱싱/스캔이 모두 끝날 때까지 True
        self._scanning = False
        self._scan_left = []
        self._sync_scan_ui()
        self._refresh_folders(reset=True)
        self._set_title(path)
        self.grid.set_records([])
        if self.store:
            try:
                self.store.close()
            except Exception:
                pass
            self.store = None
        try:
            with DISK.lock:        # 뒤에서 도는 정리가 지금 열 캐시를 지우지 않게
                DISK.cur = cache_dir_for(path)
            pre = self._ready_store
            if pre and pre[:2] == (path, self._deep):
                self.store, self._ready_store = pre[2], None
            else:
                self.store = MetaStore(path, deep=self._deep)
        except Exception as exc:
            dbg("MetaStore FAIL %s" % exc)
            self.drop_dir = None
            self._loading = False
            self._sync_scan_ui()
            self.grid.render()
            self.status("열기 실패: %s" % exc)
            self.root.after(100, lambda exc=exc: self.show_recent_picker(
                "열 수 없습니다:\n%s\n(%s)" % (path, exc)))
            return
        self._cache_cleanup_bg()   # 크기를 재 두어야 처음 스캔하는 동안에도 한도를 지킨다
        if is_dir and not mvremote.is_remote(path):    # 훑는 동안 바뀌는 것도 놓치지 않게 먼저 켠다
            try:
                self._watch = DirWatch(self, path, self._src_gen)
                self._watch.start()
            except Exception as exc:
                dbg("DirWatch FAIL %s" % exc)
        self.status(("폴더에서 이미지/동영상 찾는 중…" if is_dir else "zip 인덱싱 중…")
                    + (" (원격 폴더는 하위 폴더가 많으면 오래 걸릴 수 있습니다)"
                       if is_dir and self._deep and mvremote.is_remote(path) else ""))
        threading.Thread(target=self._open_bg, args=(path, self._src_gen, self._deep),
                         daemon=True).start()

    def _watch_stop(self):
        if self._watch is not None:
            self._watch.stop()
        self._watch = self._disk = None
        self._fresh = {}

    def _disk_merge(self, ch):
        """폴더에서 달라진 것을 목록에 반영한다. 보던 자리와 선택은 그대로 둔다."""
        recs, gone, left = ch["recs"], set(ch["gone"]), ch["left"]
        if left is not None:
            self._scan_left = left
            self._sync_scan_ui()
        new = {r.name: r for r in recs}
        old = {r.name for r in self.records}
        changed = old & new.keys()
        gone &= old
        if not new and not gone:
            return
        pv, after = self.preview, self._pv_after(gone)
        self.records = [r for r in self.records
                        if r.name not in gone and r.name not in changed] + recs
        if gone:
            self.store.delete_orphans(r.name for r in self.records)
        self._fresh.update((n, (r.size, r.mtime)) for n, r in new.items())
        self._forget(gone | new.keys())
        self.sub_marks.stale()     # 새 동영상 때문에 자막의 주인이 바뀔 수도 있다
        self._dup_drop(gone | changed)
        NAMES.ahead(name_items(recs))
        self._refresh_folders()
        self.apply_sort(keep_view=True)
        self.update_sel_label()
        if pv is not None and self.preview is pv:
            name = pv["rec"].name
            if name in gone:
                # 이름만 바뀐 것이면 따라가고, 지워졌으면 이웃으로
                same = [r.name for r in recs if r.name not in changed and
                        (r.size, r.mtime) == (pv["rec"].size, pv["rec"].mtime)]
                at = {r.name: i for i, r in enumerate(self.view_recs)}
                i = next((at[n] for n in (same if len(same) == 1 else []) + after
                          if n in at), None)
                if i is None:
                    self.close_preview()
                else:
                    self.open_preview(i)
            elif name in changed:
                i = next((i for i, r in enumerate(self.view_recs) if r.name == name), None)
                if i is None or self._player is not None:
                    pv["rec"] = new[name]      # 재생은 끊지 않는다
                else:
                    self.open_preview(i)
        self.status("폴더 변경 반영: " + ", ".join(
            "%s %s개" % (k, format(n, ",")) for k, n in (
                ("추가", len(new) - len(changed)), ("삭제", len(gone)),
                ("변경", len(changed))) if n))

    def _forget(self, names):
        """내용이 바뀌었거나 사라진 파일의, 이름으로 기억해 둔 것을 버린다."""
        ts = self.thumb_service
        for d in (self.thumb_bytes, self.grid.photos.d):
            for k in [k for k in d if k[0] in names]:
                del d[k]
        with ts.lock:
            for s in (ts.pending, ts.failed):
                s.difference_update([k for k in s if k[0] in names])
        for n in names:
            self._vkeys.pop(n, None)
            self._rot.pop(n, None)
        with self._pv_cv:
            self._pv_gen += 1      # 읽는 중이던 옛 내용이 캐시에 들어가지 않게
            for n in names:
                ent = self._pv_cache.pop(n, None)
                if ent:
                    self._pv_cache_bytes -= ent[1]
                self._pv_failed.pop(n, None)

    def _open_bg(self, path, gen, deep):
        zips, dirs = [], []
        try:
            entries = index_source(path, stop=lambda: gen != self._src_gen, zips=zips,
                                   deep=deep, dirs=dirs)
        except Exception as exc:
            self.events.put(("open_fail", path, str(exc), gen))
            return
        self.events.put(("zips", sorted(zips), sorted(dirs), gen))
        self.events.put(("indexed", entries, gen))

    def _on_indexed(self, entries):
        known = self.store.known_names()
        cur = {e.name for e in entries}
        if src_isdir(self.zip_path):   # 새 파일 + 크기/수정일이 바뀐 파일
            stats = self.store.known_stats()
            missing = [e for e in entries
                       if stats.get(e.name) != (e.size, e.mtime)]
        else:
            missing = [e for e in entries if e.name not in known]
        orphans = known - cur
        if orphans:
            self.store.delete_orphans(cur)
        self.records = self.store.load_all()
        if missing:
            if self.records:       # 이미 캐시에 있는 것부터 먼저 보여준다
                todo = {e.name for e in missing}
                self.records = [r for r in self.records if r.name not in todo]
                self._refresh_folders()
                self.apply_sort()
                self._try_focus()
            self._start_scan(missing)
        else:
            self._ready()

    def _start_scan(self, entries):
        workers = self.args.workers or max(4, min(8, os.cpu_count() or 8))
        self.prog.configure(maximum=len(entries), value=0)
        self._prog_on()
        self.status("메타데이터 스캔 0/%d… (스캔된 이미지부터 표시합니다)" % len(entries))
        t0 = time.time()
        src, store, gen = self.zip_path, self.store, self._src_gen
        first = self._focus
        self._scan_err = ""
        stop = self._scan_stop = threading.Event()
        self._scan_left = entries
        self._scanning = True
        self._sync_scan_ui()

        def batch(recs, d, total):
            self.events.put(("scan_batch", recs, d, total, gen))

        def run():
            try:
                scan_entries(src, entries, workers, store, batch,
                             stop=lambda: stop.is_set() or gen != self._src_gen,
                             first=first)
            except mvremote.NetError as exc:
                dbg("scan net FAIL %s" % exc)
                if gen == self._src_gen:
                    self._scan_err = str(exc)
            except InterruptedError:
                pass
            finally:
                self.events.put(("scan_done", time.time() - t0, gen))

        threading.Thread(target=run, daemon=True).start()

    def _on_scan_batch(self, recs, done, total):
        """방금 스캔된 이미지를 현재 화면 뒤에 이어 붙인다."""
        self._prog_on()
        self.prog.configure(value=done)
        first = not self.records
        self.records.extend(recs)
        if first:
            self._refresh_folders()
        new = self._filter_recs(recs)
        if new and not self.view_recs:
            self.apply_sort()
        elif new:
            old_n = len(self.view_recs)
            self.grid.append_records(new)      # view_recs와 같은 리스트
            pv = self.preview
            if pv is not None and not pv.get("drag"):
                left = old_n - 1 - pv["idx"]
                self._pv_sync_scale(pv["idx"])
                if left == 0:
                    self._render_preview()     # 다음 화살표 표시
                elif left < 40:
                    self._draw_strip()
                if left < self.PV_AHEAD:
                    self._load_preview(pv["rec"])
        self._update_counts()
        # 클릭한 이미지의 정보 표시는 덮어쓰지 않는다 (진행률은 막대로 보임)
        if self.status_var.get().startswith("메타데이터 스캔"):
            self.status_var.set("메타데이터 스캔 %d/%d… (스캔된 이미지부터 표시합니다)"
                                % (done, total))
        self._try_focus()

    def _refresh_folders(self, reset=False):
        """폴더 필터 목록 갱신. 고른 폴더는 유지한다."""
        if not reset:
            try:   # 목록이 펼쳐진 동안 바꾸면 엉뚱한 항목이 골라진다
                pop = self.root.tk.call("ttk::combobox::PopdownWindow", self.folder_cb)
                if int(self.root.tk.call("winfo", "ismapped", pop)):
                    return
            except Exception:
                pass
        cur = None if reset else self.folder_index.get(self.folder_var.get())
        folders = {}
        for r in self.records:
            folders[r.folder] = folders.get(r.folder, 0) + 1
        self.folder_labels = ["전체 폴더"]
        self.folder_index = {"전체 폴더": None}
        sel = "전체 폴더"
        for f in sorted(folders, key=nat_key):
            label = "%s (%d)" % (f or "(루트)", folders[f])
            self.folder_labels.append(label)
            self.folder_index[label] = f
            if f == cur:
                sel = label
        # 폴더 아래에 (빼고 보는) 하위 폴더와 zip 파일들: 고르면 그것을 연다
        self.zip_index = {}
        extra = []
        if self._parent and src_isdir(self._parent):
            lb = "◀ 폴더로 돌아가기: %s" % src_label(self._parent)
            extra.append(lb)
            self.zip_index[lb] = self._parent
        if src_isdir(self.zip_path or ""):
            for d in sorted(self.dirs, key=nat_key):
                lb = "[폴더] %s" % d
                extra.append(lb)
                self.zip_index[lb] = src_join(self.zip_path, d)
            for z in sorted(self.zips, key=nat_key):
                lb = "[zip] %s" % z
                extra.append(lb)
                self.zip_index[lb] = self._sub_path(z)
        self.folder_cb.configure(values=self.folder_labels + extra)
        self.folder_var.set(sel)
        self._fold_label = sel

    def _folder_pick(self):
        """폴더 상자에서 고름: 폴더면 걸러 보기, [폴더]/[zip] 항목이면 그것을 연다."""
        lb = self.folder_var.get()
        path = self.zip_index.get(lb)
        if path is None:
            self._fold_label = lb
            self.apply_sort()
            return
        self.folder_var.set(self._fold_label)      # 상자에는 보던 폴더를 그대로
        self.open_sub(path)

    def _up_of(self, path):
        """그 폴더에서 다시 돌아갈 폴더 (없으면 None)."""
        k = self._pos_key(path)
        up = self._ups[k] if k in self._ups else self._pos_get(path).get("up")
        return up if isinstance(up, str) and src_isdir(up) else None

    def _up_target(self):
        """'상위 폴더로'가 열 폴더 (없으면 None): 들어온 폴더, 아니면 한 단계 위.
        하위 폴더를 포함해 볼 때는 들어온 폴더로만 간다(위를 열면 통째로 훑게 된다)."""
        if self._parent and src_isdir(self._parent):
            return self._parent
        if not self.zip_path or self._deep_var.get():
            return None
        here = src_abs(self.zip_path)
        up = src_dirname(here)
        return up if up != here and src_isdir(up) else None

    def _sub_path(self, name):
        """연 폴더 안의 zip(하위 폴더에 있으면 a/b.zip)의 경로."""
        if mvremote.is_remote(self.zip_path):
            return src_join(self.zip_path, name)
        return os.path.join(self.zip_path, name.replace("/", os.sep))

    def go_up(self):
        """상위 폴더로 나가고, 있던 폴더(zip)를 골라 둔다."""
        if self.preview is not None or self._warming:
            return
        up = self._up_target()
        if up:
            self.open_sub(up, True)
        elif self.zip_path:
            self.status("하위 폴더를 포함해 보는 중에는 상위 폴더로 가지 않습니다"
                        if self._deep_var.get() else "더 위의 폴더가 없습니다")

    def go_back(self):
        """이전으로: 크게 보기에서는 (전체화면이어도 바로) 목록으로, 목록에서는 상위 폴더로."""
        if self.preview is None:
            self.go_up()
        elif self.preview["help"] is not None:
            self._pv_help()
        else:
            self.close_preview()

    def _on_backspace(self, e):
        if self.preview is not None:
            self.go_back()
        elif not isinstance(e.widget, tk.Entry) or isinstance(e.widget, ttk.Combobox):
            self.go_up()               # 입력칸에서는 글자를 지운다

    def open_sub(self, path, up=False):
        """폴더 안의 zip/하위 폴더를 열거나(돌아갈 폴더를 기억), 돌아가기(up)면 그 폴더를 연다."""
        def go():
            if self.zip_path and self._pos_key(path) == self._pos_key(self.zip_path):
                return                 # 빨리 두 번 누름: 이미 열었다
            if self._moving:
                self.open_zip(path)    # 안내만 한다
                return
            self.grid.canvas.focus_set()   # 이어서 화살표/Enter를 쓸 수 있게
            if up or path == self._parent:
                self._from_folder = self._up_of(path)
                self._from_child = self.zip_path
            elif src_isdir(self.zip_path or ""):
                self._from_folder = self.zip_path
            # 지나온 하위 폴더로 최근 목록이 가득 차지 않게, 들어가며 넣은 것은 뺀다
            via, self._via = self._via, None
            if via and via == self.zip_path and via in self.recent:
                self.recent.remove(via)
            if src_isdir(path) and path not in self.recent:
                self._via = path
            self.open_zip(path)
        self.root.after_idle(go)

    def zip_tiles(self):
        """목록 맨 위에 보일 타일: (종류, 경로, 이름, 설명)의 튜플.
        '폴더로 돌아가기' 다음에 하위 폴더(빼고 볼 때만), 고른 폴더(전체 폴더면 모두) 안의 zip 파일."""
        if self._warming:              # 디스크가 잠들어 있으면 창이 멈춘다
            return ()
        here = self.zip_path or ""
        fol = self.folder_var.get() if hasattr(self, "folder_var") else "전체 폴더"
        q = self._query() if hasattr(self, "search_entry") else ""
        key = (here, tuple(self.zips), tuple(self.dirs), self._parent, fol, q, bool(self.dup))
        if key == getattr(self, "_zt_key", None):
            return self._zt
        tiles = []
        if not self.dup:
            if self._parent and src_isdir(self._parent) and not q:
                tiles.append(("back", self._parent, "폴더로 돌아가기",
                              src_label(self._parent)))
            if src_isdir(here):
                f = None if fol == "전체 폴더" else (self.folder_index.get(fol) or "")
                sizes = getattr(self, "_zsize", {})
                self._zsize = sizes
                for d in sorted(self.dirs, key=nat_key):
                    if not q or q in d.lower():
                        tiles.append(("dir", src_join(here, d), d, "폴더"))
                for z in sorted(self.zips, key=nat_key):
                    d, _s, fn = z.rpartition("/")
                    if f is not None and d != f or q and q not in z.lower():
                        continue
                    p = self._sub_path(z)
                    if p not in sizes:
                        try:
                            # 원격은 목록에서 이미 본 크기라 서버에 묻지 않는다
                            sizes[p] = (mvremote.STAT[p].size if mvremote.is_remote(p)
                                        else os.path.getsize(p))
                        except (OSError, KeyError):
                            sizes[p] = None
                    meta = ["zip"]
                    if d and f is None:
                        meta.append(d)
                    if sizes[p] is not None:
                        meta.append(fmt_bytes(sizes[p]))
                    tiles.append(("zip", p, fn, "  ·  ".join(meta)))
        self._zt_key, self._zt = key, tuple(tiles)
        return self._zt

    def show_zip_menu(self, e, tile):
        kind, path, _name, _meta = tile
        m = tk.Menu(self.root, tearoff=0, font=_font(9))
        m.add_command(label="폴더로 돌아가기  (Backspace)" if kind == "back"
                      else "열기  (Enter)", command=lambda: self.open_sub(path))
        if kind != "back" and not mvremote.is_remote(path):
            m.add_command(label="탐색기에서 보기", command=lambda: subprocess.Popen(
                'explorer /select,"%s"' % os.path.normpath(path)))
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def _ready(self):
        self._loading = False
        self._scanning = False
        if self._scan_left:        # 중지했거나 도중에 실패하면 남은 항목이 있다
            have = {r.name for r in self.records}
            self._scan_left = [e for e in self._scan_left if e.name not in have]
        self._prog_off()
        self._sync_scan_ui()
        NAMES.ahead(name_items(self.records), fresh=True)
        self._refresh_folders()
        iv_fold = os.environ.pop("IV_FOLDER", None)
        if iv_fold:
            for lb in self.folder_labels:
                if lb.startswith(iv_fold):
                    self.folder_var.set(lb)
                    break
        self._pos_folder()
        self.apply_sort(keep_view=True)
        if self._scan_left:
            self.status("%s: %s장 표시, %s장 남음"
                        % ("서버 오류로 스캔을 멈췄습니다 (%s)" % self._scan_err
                           if self._scan_err else "스캔 중지됨",
                           format(len(self.records), ","),
                           format(len(self._scan_left), ",")))
        self._try_focus()
        self._focus = None
        self._pos_restore()
        back, self._back_sel = self._back_sel, None
        g = self.grid
        if back and self.preview is None and 0 <= g.zsel < len(g.ztiles) \
                and self._pos_key(g.ztiles[g.zsel][1]) == self._pos_key(back):
            g.reveal_tile()
        self.update_sel_label()
        self._cache_cleanup_bg()
        iv_sel = os.environ.pop("IV_SEL", None)
        if iv_sel:
            try:
                idxs = [int(x) for x in iv_sel.split(",") if x.strip()]
                self.grid.sel_set.update(idxs)
                self.grid.anchor = idxs[0] if idxs else -1
                self.grid.sel = idxs[0] if idxs else -1
                self.grid.render()
                self.update_sel_label()
            except Exception:
                pass
        if os.environ.pop("IV_DEL", None):
            self.root.after(600, self.delete_selected)
        oi = os.environ.pop("IV_OPEN", None)
        if oi:
            try:
                self.root.after(800, lambda: self.open_preview(
                    max(0, int(oi) - 1)))
            except Exception:
                pass
        if os.environ.pop("IV_EXIF", None):
            self.root.after(1600, self._pv_toggle_exif)
        if os.environ.pop("IV_FAV", None):
            self.root.after(400, self.toggle_favorite)
        if os.environ.pop("IV_MENU", None):
            def _pm():
                try:
                    w = self.recent_btn
                    self.recent_menu.post(
                        w.winfo_rootx(),
                        w.winfo_rooty() + w.winfo_height())
                except Exception:
                    pass
            self.root.after(400, _pm)
        iv_nav = os.environ.pop("IV_NAVN", None)
        if iv_nav:
            try:
                n = int(iv_nav)
                self.root.after(2200, lambda: self._nav_preview(n))
            except Exception:
                pass
        if self.args.selftest and not self._st_done:
            self.root.after(2500, self._selftest_done)

    def _filter_recs(self, recs):
        q = self._query()
        fol_label = self.folder_var.get()
        if fol_label != "전체 폴더":
            f = self.folder_index.get(fol_label) or ""
            recs = [r for r in recs if r.folder == f]
        if q:
            q2 = "".join(q.split())
            recs = [r for r in recs if q in r.name.lower() or q2 in search_text(r)]
        if self.flt:
            recs = [r for r in recs if match_filter(r, self.flt, self.seen_part)]
        return recs

    def apply_sort(self, keep_view=False):
        """필터+정렬 적용. keep_view: 스캔 완료 시처럼 보던 위치/선택을 유지."""
        recs = self._filter_recs(self.records)
        if self.dup:               # 묶음끼리 붙여서
            recs = sorted((r for r in recs if r.name in self.dup),
                          key=lambda r: self.dup[r.name])
        elif self._loading:          # 스캔 중에는 스캔된 순서 그대로
            recs = list(recs)
        else:
            recs = sorted(recs, key=_sort_key_fn(self.sort_var.get()))
            if self.rev_var.get():
                recs.reverse()
        if keep_view and self.view_recs and self.grid.recs is self.view_recs:
            if len(recs) != len(self.view_recs) or any(
                    a is not b for a, b in zip(recs, self.view_recs)):
                self.view_recs = recs
                self.grid.replace_keep_view(recs)
                self._pv_relocate()
        else:
            self.view_recs = recs
            keep = (self.grid.recs[self.grid.sel].name
                    if 0 <= self.grid.sel < len(self.grid.recs) else None)
            self.grid.set_records(recs, keep)
        nf = self._update_counts()
        if not self._loading:
            note, self._open_note = self._open_note, None
            self.status("%s장 표시  (전체 %s장, 폴더 %s개)"
                        % (format(len(recs), ","), format(len(self.records), ","),
                           format(nf, ",")) + ("   ·   " + note if note else ""))

    def _pv_relocate(self):
        """목록 순서가 바뀐 뒤, 열려 있는 미리보기의 위치 번호를 다시 맞춘다."""
        pv = self.preview
        if pv is None:
            return
        for i, r in enumerate(self.view_recs):
            if r.name == pv["rec"].name:
                pv["idx"] = self.grid.sel = i
                self._pv_sync_scale(i)
                self._render_preview()
                self._load_preview(r)
                return

    def _update_counts(self):
        nv, nr = len(self.view_recs), len(self.records)
        nf = len({r.folder for r in self.records})
        try:
            if nv == nr:
                self.count_label.configure(text="%s장" % format(nr, ","))
            else:
                self.count_label.configure(text="%s / %s장" % (
                    format(nv, ","), format(nr, ",")))
            self.fcount_label.configure(text="·   폴더 %s개" % format(nf, ","))
        except Exception:
            pass
        return nf

    def show_info(self, rec):
        self._pos_note(rec)
        date = ""
        if rec.date_ts:
            date = "  촬영 %s (%s)" % (datetime.fromtimestamp(rec.date_ts).strftime("%Y-%m-%d"),
                                       rec.date_src)
        rw, rh = _aspect_wh(rec)
        dur = rec.exif.get("duration") if is_video(rec) else None
        self.status("%s/%s  %s%s%s%s"
                    % (rec.folder or "(루트)", rec.fname,
                       "%dx%d  " % (rw, rh) if rw else "",
                       fmt_dur(dur) + "  " if dur else "",
                       fmt_bytes(rec.size), date))

    def _on_name_ko(self, text):
        """파일 이름/제목 번역이 왔다: 보고 있는 정보와 툴팁을 다시 쓴다."""
        pv = self.preview
        if pv is not None:
            rec = pv["rec"]
            if text in (os.path.splitext(rec.fname)[0], title_of(rec)):
                try:
                    self._info_draw()
                except Exception:
                    pass
        self.grid.tip_refresh()
        if self._names_job is None and (self._ko_names.get()
                                        or self._query()):
            self._names_job = self.root.after(700, self._names_redraw)

    def _names_redraw(self):
        """번역이 몇 개 오면 한꺼번에: 검색 결과와 카드 이름을 다시."""
        self._names_job = None
        if self._loading:
            return
        if self._query():
            self.apply_sort(keep_view=True)
        if self._ko_names.get():
            self.grid.render()

    def _names_prog(self, done, total):
        left = total - done
        try:
            if total and left > 0:
                self.names_lbl.configure(text="·   이름 번역 %s/%s" % (
                    format(done, ","), format(total, ",")))
                if not self.names_lbl.winfo_manager():
                    self.names_lbl.pack(side="left", padx=(6, 0), after=self.fcount_label)
            else:
                self.names_lbl.pack_forget()
        except Exception:
            pass

    def card_name(self, rec):
        """카드에 적을 이름. '한국어 이름' 옵션이면 제목/파일 이름의 번역을."""
        if not self._ko_names.get():
            return rec.fname
        t = title_of(rec)
        if t:
            ko = NAMES.ko.get(t)
            if ko:
                return ko
            if not needs_trans(t):
                return t
        return NAMES.ko.get(os.path.splitext(rec.fname)[0]) or rec.fname

    def retranslate_names(self):
        """지금 목록의 파일 이름과 제목을 다시 번역한다 (다시 스캔하지 않는다)."""
        items = name_items(self.records)
        if not items:
            self.status("번역할 이름이 없습니다")
            return
        NAMES.ahead(items, force=True)
        self.status("이름·제목 %s개를 다시 번역합니다%s" % (
            format(len(items), ","), "" if llm_online() else
            " (amperite가 꺼져 있어 켜지면 시작합니다)"))

    def rec_tip(self, rec):
        """목록 카드 툴팁: 파일 위치와 정보."""
        src = self.zip_path or ""
        if src_isdir(src):
            where = src_norm(src_join(src, rec.name))
        else:
            where = "%s  ›  %s" % (src_norm(src), rec.name)
        lines = [rec.fname]
        ko = NAMES.want(os.path.splitext(rec.fname)[0], name=True)
        if ko:
            lines.append("  → " + ko)
        t = title_of(rec)
        if t:
            lines.append("제목: " + t)
            ko = NAMES.want(t)
            if ko:
                lines.append("  → " + ko)
        lines.append("위치: " + where)
        rw, rh = _aspect_wh(rec)
        parts = []
        if rw:
            parts.append("%d×%d" % (rw, rh))
        dur = rec.exif.get("duration") if is_video(rec) else None
        if dur:
            parts.append(fmt_dur(dur))
        parts.append(fmt_bytes(rec.size))
        lines.append("  ·  ".join(parts))
        if rec.date_ts:
            lines.append("촬영: %s%s" % (
                datetime.fromtimestamp(rec.date_ts).strftime("%Y-%m-%d %H:%M"),
                " (%s)" % rec.date_src if rec.date_src else ""))
        if rec.mtime:
            try:
                lines.append("수정: " + datetime.fromtimestamp(rec.mtime).strftime(
                    "%Y-%m-%d %H:%M"))
            except (OverflowError, OSError, ValueError):
                pass
        cam = camera_of(rec)
        if cam:
            lines.append("카메라: " + cam)
        seen = self.seen_part(rec) if is_video(rec) else 0
        if is_video(rec):
            mark = self.sub_marks.get(rec)
            lines.append("자막: " + (mark[1] if mark else "확인하는 중…"))
            job = self.sub_jobs.get(rec.name)
            if job:
                lines.append("자막 만들기: " + (job[0] if job[1] else "차례를 기다리는 중"))
        if seen:
            lines.append("본 곳: %d%%" % int(seen * 100))
        return "\n".join(lines)

    def zip_tip(self, tile):
        """맨 위 폴더/zip/돌아가기 타일 툴팁."""
        kind, path, name, _meta = tile
        path = src_norm(path)
        if kind == "back":
            return ("폴더로 돌아가기\n위치: %s\n"
                    "Backspace, Alt+↑, 마우스 뒤로 버튼으로도 됩니다" % path)
        lines = [name, "위치: " + path]
        try:
            if mvremote.is_remote(path):
                e = mvremote.STAT.get(path)
                st = e and os.stat_result((0,) * 6 + (e.size, 0, e.mtime, 0))
                if not e or not e.mtime:
                    return "\n".join(lines + ["두 번 누르거나 Enter로 엽니다"])
            else:
                st = os.stat(path)
            if kind == "zip":
                lines.append("크기: " + fmt_bytes(st.st_size))
            lines.append("수정: " + datetime.fromtimestamp(st.st_mtime).strftime(
                "%Y-%m-%d %H:%M"))
        except OSError:
            lines.append("(%s 찾을 수 없음)" % ("파일을" if kind == "zip" else "폴더를"))
        lines.append("두 번 누르거나 Enter로 엽니다")
        return "\n".join(lines)

    # ------------------------------------------------------------ 기타

    def pick_zip(self):
        p = filedialog.askopenfilename(
            initialdir=local_dir(src_dirname(self.zip_path)) if self.zip_path else None,
            filetypes=[("ZIP", "*.zip"), ("모든 파일", "*.*")])
        if p:
            self.open_zip(p)

    def pick_folder(self, parent=None):
        """폴더를 골라 연다 (하위 폴더까지 볼지는 '하위 폴더 포함'대로). 열었으면 True."""
        init = local_dir(self.zip_path)
        p = filedialog.askdirectory(
            parent=parent or self.root, initialdir=init or None, mustexist=True,
            title="이미지 폴더 선택" + (" (하위 폴더 포함)" if self._deep_var.get()
                                      else " (하위 폴더 제외)"))
        if not p:
            return False
        self.open_zip(p)
        return True

    def show_recent_picker(self, reason: str = ""):
        """최근/즐겨찾기 목록에서 zip을 골라 여는 창."""
        if self._picker is not None:
            try:
                self._picker.lift()
                self._picker.focus_force()
                return
            except Exception:
                self._picker = None
        paths, seen = [], set()
        for p in list(self.favorites) + list(self.recent):
            k = src_key(p)
            if k not in seen:
                seen.add(k)
                paths.append(p)

        win = tk.Toplevel(self.root)
        self._picker = win
        win.title("zip / 폴더 선택")
        win.configure(bg=L_BG)
        win.transient(self.root)
        win.minsize(520, 340)

        head = tk.Frame(win, bg=L_BG)
        head.pack(fill="x", padx=22, pady=(20, 4))
        tk.Label(head, text="zip / 폴더 열기", bg=L_BG, fg=L_FG,
                 font=_font(14, "bold"), anchor="w").pack(fill="x")
        if reason:
            box = tk.Frame(head, bg="#fbe9e2")
            box.pack(fill="x", pady=(10, 2))
            tk.Frame(box, bg=ACC, width=3).pack(side="left", fill="y")
            tk.Label(box, text=reason, bg="#fbe9e2", fg=ACC_DARK, font=_font(9),
                     justify="left", anchor="w", wraplength=600).pack(
                side="left", fill="x", padx=10, pady=7)
        tk.Label(head, text="이전에 열었던 zip/폴더  ·  더블클릭 또는 Enter로 열기",
                 bg=L_BG, fg=L_DIM, font=_font(9), anchor="w").pack(
            fill="x", pady=(10, 0))

        frm = tk.Frame(win, bg=L_CARD, highlightthickness=1,
                       highlightbackground=L_BORDER)
        frm.pack(fill="both", expand=True, padx=22, pady=8)
        lb = tk.Listbox(frm, bg=L_CARD, fg=L_FG, font=_font(10),
                        selectbackground=ACC, selectforeground="#ffffff",
                        activestyle="none", relief="flat", bd=0,
                        highlightthickness=0)
        sb = ttk.Scrollbar(frm, orient="vertical", command=lb.yview,
                           style="ThinCard.Vertical.TScrollbar")
        lb.configure(yscrollcommand=sb.set)
        lb.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        sb.pack(side="right", fill="y", padx=3, pady=6)

        def fill():
            lb.delete(0, "end")
            gone = sum(1 for p in paths if not is_source(p))
            if gone:
                gone_btn.configure(text="사라진 항목 모두 제거 (%d)" % gone)
                gone_btn.pack(side="left", padx=(0, 6))
            else:
                gone_btn.pack_forget()
            for p in paths:
                star = "★" if p in self.favorites else "  "
                ok = is_source(p)
                lb.insert("end", " %s  %s%s      %s" % (
                    star, src_label(p) + ("" if not src_isdir(p) else
                                         "/" if mvremote.is_remote(p) else "\\"),
                    "" if ok else "   (없음)",
                    src_dirname(p)))
                if not ok:
                    lb.itemconfig("end", fg=L_DIM2)
                elif p in self.favorites:
                    lb.itemconfig("end", fg=ACC_DARK)
            if not paths:
                lb.insert("end", "  최근 기록이 없습니다 — '다른 zip 찾기…'를 누르세요")
                lb.itemconfig("end", fg=L_DIM2)
                return
            first = next((i for i, p in enumerate(paths)
                          if is_source(p)), 0)
            lb.selection_set(first)
            lb.activate(first)
            lb.see(first)

        def close():
            self._picker = None
            try:
                win.grab_release()
            except Exception:
                pass
            win.destroy()

        def choose(_e=None):
            sel = lb.curselection()
            if not sel or not paths:
                return
            p = paths[sel[0]]
            if not is_source(p):
                messagebox.showwarning(
                    "zip / 폴더 선택", "파일이나 폴더가 없습니다:\n%s" % p, parent=win)
                return
            close()
            self.open_zip(p)

        def browse():
            init = local_dir(src_dirname(self.zip_path)) if self.zip_path else None
            p = filedialog.askopenfilename(
                parent=win, initialdir=init or None,
                filetypes=[("ZIP", "*.zip"), ("모든 파일", "*.*")])
            if p:
                close()
                self.open_zip(p)

        def browse_dir():
            if self.pick_folder(parent=win):
                close()

        def remove():
            sel = lb.curselection()
            if not sel or not paths:
                return
            p = paths.pop(sel[0])
            self.recent = [x for x in self.recent if x != p]
            _save_json(RECENT_FILE, self.recent)
            if p in self.favorites:
                self.favorites = [x for x in self.favorites if x != p]
                _save_json(FAV_FILE, self.favorites)
            fill()

        def remove_gone():
            gone = [p for p in paths if not is_source(p)]
            if not gone:
                return
            fav = sum(1 for p in gone if p in self.favorites)
            if not messagebox.askyesno(
                    "사라진 항목 제거",
                    "없는 zip/폴더 %d개를 목록에서 뺍니다%s.\n"
                    "파일은 지우지 않습니다. 빼진 외장 드라이브에 있던 것이면 "
                    "드라이브를 꽂은 뒤 다시 열어야 목록에 돌아옵니다.\n\n%s%s" % (
                        len(gone), " (즐겨찾기 %d개 포함)" % fav if fav else "",
                        "\n".join(gone[:10]),
                        "\n… 외 %d개" % (len(gone) - 10) if len(gone) > 10 else ""),
                    parent=win):
                return
            drop = set(gone)
            paths[:] = [p for p in paths if p not in drop]
            self.recent = [x for x in self.recent if x not in drop]
            _save_json(RECENT_FILE, self.recent)
            if fav:
                self.favorites = [x for x in self.favorites if x not in drop]
                _save_json(FAV_FILE, self.favorites)
            fill()

        bar = tk.Frame(win, bg=L_BG)
        bar.pack(fill="x", padx=22, pady=(6, 18))
        FlatButton(bar, "열기", choose, bg=ACC, fg="#ffffff", hover=ACC_HOVER,
                   font=_font(9, "bold"), padx=20, pady=6).pack(side="right")
        FlatButton(bar, "닫기", close, bg=L_CARD, fg=L_FG, hover=L_HOVER,
                   border=L_BORDER, padx=14, pady=5).pack(side="right", padx=8)
        FlatButton(bar, "다른 zip 찾기…", browse, bg=L_CARD, fg=L_FG,
                   hover=L_HOVER, border=L_BORDER, padx=14, pady=5
                   ).pack(side="left")
        FlatButton(bar, "폴더 찾기…", browse_dir, bg=L_CARD, fg=L_FG,
                   hover=L_HOVER, border=L_BORDER, padx=14, pady=5
                   ).pack(side="left", padx=(6, 0))
        FlatButton(bar, "원격 연결…", lambda: (close(), self.show_remote()), bg=L_CARD,
                   fg=L_FG, hover=L_HOVER, border=L_BORDER, padx=14, pady=5
                   ).pack(side="left", padx=(6, 0))
        FlatButton(bar, "목록에서 제거", remove, bg=L_BG, fg=L_DIM,
                   hover=L_HOVER, hover_fg=DANGER_L, padx=12, pady=5
                   ).pack(side="left", padx=6)
        gone_btn = FlatButton(bar, "", remove_gone, bg=L_BG, fg=L_DIM,
                              hover=L_HOVER, hover_fg=DANGER_L, padx=12, pady=5)

        lb.bind("<Double-Button-1>", choose)
        lb.bind("<Return>", choose)
        win.bind("<Escape>", lambda e: close())
        win.protocol("WM_DELETE_WINDOW", close)
        fill()

        win.update_idletasks()
        w, h = 700, 440
        try:
            x = self.root.winfo_rootx() + (self.root.winfo_width() - w) // 2
            y = self.root.winfo_rooty() + (self.root.winfo_height() - h) // 3
            win.geometry("%dx%d+%d+%d" % (w, h, max(0, x), max(0, y)))
        except Exception:
            win.geometry("%dx%d" % (w, h))
        try:
            win.grab_set()
        except Exception:
            pass
        lb.focus_set()

    def rescan_ask(self):
        """⋯ 메뉴: 캐시를 지우므로 먼저 묻는다."""
        if self.zip_path and messagebox.askyesno(
                "처음부터 다시 스캔",
                "지금 연 zip/폴더의 썸네일과 메타데이터 캐시를 지우고 처음부터 다시 읽습니다.\n"
                "파일이 많으면 오래 걸립니다. 바뀐 파일만 다시 읽으려면 '새로고침'을 쓰세요.\n\n"
                "계속할까요?", parent=self.root):
            self.rescan()

    def rescan(self):
        if self.store:
            self.store.wipe()
        self.open_zip(self.zip_path)
