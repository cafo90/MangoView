# -*- coding: utf-8 -*-
"""중복 찾기, 복사, 옮기기, 내보내기, 삭제."""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time

import tkinter as tk
from tkinter import filedialog, messagebox

from . import mvremote
from .config import dbg, HERE
from .dialogs import ClashDialog
from .dragdrop import drag_files, name_clashes
from .fileops import (
    CF_HDROP, clip_dib, clip_files, export_files, has_recycle_bin, place_files, same_content,
    set_clipboard, trash_files)
from .formats import is_video
from .images import decode_image, orient_image
from .info import format_exif
from .similar import find_same, find_similar
from .sources import src_isdir, src_join, src_norm
from .speechjob import video_key
from .thumbs import read_rec_bytes
from .util import _unlink, fix_name, fmt_bytes, nat_key
from .widgets import _font


class FilesMixin:
    """중복 찾기, 복사, 옮기기, 내보내기, 삭제."""

    # ------------------------------------------------------------ 중복 찾기

    def find_dups(self, similar):
        """지금 목록(검색/폴더 필터 적용)에서 중복 묶음을 찾아 그것만 보여 준다."""
        if self._loading or self.store is None:
            self.status("스캔이 끝난 뒤에 찾을 수 있습니다")
            return
        if similar:
            try:
                import numpy
                numpy.bitwise_count
            except (ImportError, AttributeError):
                self.status("비슷한 사진 찾기에는 numpy 2.0 이상이 필요합니다")
                return
        src, store = self.zip_path, self.store
        exdir = self.extract_dir if self.extracted else None
        recs = self._filter_recs(self.records)

        def fn(stop, prog):
            if similar:
                return find_similar(src, recs, store, exdir, stop, prog)
            return find_same(src, recs, stop, prog)

        self._job_start("비슷한 사진 찾기" if similar else "똑같은 파일 찾기", fn,
                        lambda g: self._dup_show(g, similar, len(recs)), bound=True)

    def _dup_show(self, groups, similar, n):
        kind = "비슷한 사진" if similar else "똑같은 파일"
        if not groups:
            self.dup_close()
            self.status("%s이 없습니다 (%s개 확인)" % (kind, format(n, ",")))
            return
        if self.preview is not None:
            self.close_preview()
        groups.sort(key=lambda g: (nat_key(g[0].folder), nat_key(g[0].fname)))
        self.dup = {r.name: (i, k) for i, g in enumerate(groups, 1)
                    for k, r in enumerate(g)}
        self._dup_kind = kind
        self._dup_label()
        self.dup_bar.pack(fill="x")
        self.apply_sort()

    def _dup_label(self):
        ng = len({v[0] for v in self.dup.values()})
        self.dup_lbl.configure(text="%s %s묶음  ·  사본 %s개 (%s)" % (
            self._dup_kind, format(ng, ","), format(len(self.dup) - ng, ","),
            fmt_bytes(sum(r.size for r in self.records
                          if self.dup.get(r.name, (0, 0))[1] > 0))))

    def _dup_drop(self, names):
        """사라지거나 바뀐 파일을 중복 묶음에서 뺀다. 하나만 남은 묶음도 없앤다."""
        if not self.dup:
            return
        self.dup = {k: v for k, v in self.dup.items() if k not in names}
        cnt = {}
        for g, _k in self.dup.values():
            cnt[g] = cnt.get(g, 0) + 1
        self.dup = {k: v for k, v in self.dup.items() if cnt[v[0]] > 1}
        if self.dup:
            self._dup_label()
        else:
            self.dup_bar.pack_forget()

    def dup_select(self):
        g = self.grid
        g.sel_set = {i for i, r in enumerate(g.recs)
                     if self.dup.get(r.name, (0, 0))[1] > 0}
        g.render()
        self.update_sel_label()

    def dup_close(self):
        if self.dup:
            self.dup = {}
            self.dup_bar.pack_forget()
            self.apply_sort()

    # ------------------------------------------------------------ 작업/복사/내보내기

    def _job_start(self, label, fn, done, bound=False):
        """fn(stop, prog)을 뒤에서 실행하고 끝나면 UI에서 done(결과)을 부른다.
        bound: 다른 zip/폴더를 열면 그만둘 작업."""
        if self._job:
            self.status("%s이(가) 끝난 뒤에 다시 해 주세요" % self._job["label"])
            return False
        ev = threading.Event()
        job = self._job = {"stop": ev, "label": label, "bound": bound}
        last = [0.0]

        def prog(k, n):
            now = time.monotonic()
            if now - last[0] > 0.1:
                last[0] = now
                self.events.put(("job", job, k, n))

        def run():
            res = err = None
            try:
                res = fn(ev.is_set, prog)
            except InterruptedError:
                pass
            except Exception as exc:
                import traceback
                dbg("job FAIL %s\n%s" % (label, traceback.format_exc()))
                err = str(exc) or type(exc).__name__
            self.events.put(("job_done", job, res, err, done))

        job["thread"] = threading.Thread(target=run, daemon=True)
        self.status(label + " 준비 중…")
        self._sync_scan_ui()
        job["thread"].start()
        return True

    def _job_done(self, job, res, err, done):
        if job is self._job:
            self._job = None
            self._sync_scan_ui()
            if not self._scanning:
                self._prog_off()
        if job.get("dropped"):         # 그 사이 다른 zip/폴더를 열었음
            return
        if res is not None:
            done(res)
        elif err:
            self.status("%s 실패: %s" % (job["label"], err))
        else:
            self.status("%s 중지됨" % job["label"])

    def target_recs(self):
        """복사/내보내기 대상: 미리보기 중이면 그 한 장, 아니면 선택한 것."""
        if self.preview:
            return [self.preview["rec"]]
        g = self.grid
        idxs = sorted(g.sel_set) or [g.sel]
        return [g.recs[i] for i in idxs if 0 <= i < len(g.recs)]

    def show_menu(self, e, recs):
        """파일의 오른쪽 메뉴. 목록과 크게 보기가 같은 순서: 보기 | 자막 만들기 | 복사 | 삭제.
        앱 설정은 여기 두지 않는다 (⋯ 메뉴)."""
        m = tk.Menu(self.root, tearoff=0, font=_font(9))
        pv, n, rec = self.preview, len(recs), recs[0]
        remote = mvremote.is_remote(self.zip_path)

        def line():
            if m.index("end") is not None and m.type("end") != "separator":
                m.add_separator()

        def sub(label, fill):
            s = tk.Menu(m, tearoff=0, font=_font(9))
            fill(s)
            m.add_cascade(label=label, menu=s)

        if pv is None:
            if n == 1:
                m.add_command(label="크게 보기  (Enter)", command=lambda: self.open_preview(
                    self.view_recs.index(rec)))
            vids = [r for r in recs if is_video(r)]
            seen = [r for r in vids if self.seen_part(r)]
            line()
            if vids:
                m.add_command(label="자막 만들기%s" % (
                    " (%d개)…" % len(vids) if len(vids) > 1 else ""),
                    command=lambda: self.make_subs(vids))
            if seen:
                m.add_command(label="보던 곳 지우기 (처음부터 재생)",
                              command=lambda: self._vpos_forget(seen))
        else:
            if not is_video(rec):
                sub("회전", self._rot_menu_items)
            elif self._player is not None:
                sub("자막", self._sub_menu_items)
                m.add_command(label="장면 저장  (Ctrl+S)", command=self._shot_save)
            if self._ss is None:
                sub("크기 맞춤  (Z)", self._fit_menu_items)
                m.add_command(label="전체화면 끄기  (F)" if pv["fs"] else "전체화면  (F)",
                              command=self._pv_toggle_fs)
        line()
        m.add_command(label=("%d개 파일 복사" % n if n > 1 else "동영상 파일 복사"
                             if is_video(rec) else "이미지 복사") + "  (Ctrl+C)",
                      command=lambda: self.copy_recs(recs))
        m.add_command(label="경로 복사  (Ctrl+Shift+C)", command=lambda: self.copy_paths(recs))
        if n == 1:
            m.add_command(label="정보 복사", command=lambda: self.copy_info(rec))
        m.add_command(label="내보내기%s…  (Ctrl+E)" % (" (%d개)" % n if n > 1 else ""),
                      command=lambda: self.export_recs(recs))
        if n == 1 and not remote:
            m.add_command(label="탐색기에서 보기", command=lambda: self.reveal(rec))
        if not remote and (self._ss is None if pv is not None else {
                r.name for r in recs} == {r.name for r in self.target_recs()}):
            line()
            m.add_command(label="휴지통으로 보내기  (Del)" if os.path.isdir(self.zip_path)
                          else "zip에서 삭제  (Del)",
                          command=self._pv_delete if pv is not None
                          else lambda: self._menu_delete(recs))
        self._popup(m, e)

    def show_blank_menu(self, e):
        """목록의 빈 곳의 오른쪽 메뉴. 아직 연 것이 없으면 여는 메뉴."""
        m = tk.Menu(self.root, tearoff=0, font=_font(9))
        if self.zip_path:
            on = "normal" if self.view_recs else "disabled"
            m.add_command(label="새로고침  (Ctrl+R)", command=self.refresh)
            m.add_command(label="모두 선택  (Ctrl+A)", command=self.grid.select_all, state=on)
            m.add_command(label="슬라이드쇼 시작  (F5)", command=self.ss_start, state=on)
        else:
            self._open_menu_items(m)
        self._popup(m, e)

    def _rot_menu_items(self, m):
        m.add_command(label="오른쪽으로 회전  (R)", command=lambda: self._pv_rotate(1))
        m.add_command(label="왼쪽으로 회전  (Shift+R)", command=lambda: self._pv_rotate(-1))
        m.add_command(label="좌우 반전  (H)", command=self._pv_flip)

    @staticmethod
    def _popup(m, e):
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def _menu_delete(self, recs):
        g, names = self.grid, {r.name for r in recs}
        g.sel_set = {i for i, r in enumerate(g.recs) if r.name in names}
        g.render()
        self.update_sel_label()
        self.delete_selected()

    def _set_clip(self, fmt, data, msg):
        try:
            set_clipboard(self.root.winfo_id(), fmt, data)
            self.status(msg)
        except Exception as exc:
            self.status("복사 실패: %s" % exc)

    def _pv_copy(self, e):
        if self.preview is None:
            return
        self.copy_recs()

    def copy_info(self, rec):
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(format_exif(rec))
        except Exception as exc:
            self.status("복사 실패: %s" % exc)
            return
        self.status("정보를 복사했습니다")
        self._pv_toast("정보를 복사했습니다")

    def copy_paths(self, recs=None):
        """Ctrl+Shift+C: 경로를 글자로 복사 (zip 속 파일은 'zip 경로\\안쪽 경로')."""
        recs = recs or self.target_recs()
        if not recs:
            self.status("경로를 복사할 파일을 먼저 선택하세요")
            return
        text = "\r\n".join(src_norm(src_join(self.zip_path, r.name))
                           for r in recs)
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
        except Exception as exc:
            self.status("복사 실패: %s" % exc)
            return
        msg = ("경로를 복사했습니다" if len(recs) == 1
               else "경로 %d개를 복사했습니다" % len(recs))
        self.status(msg)
        if self.preview:
            self._pv_toast(msg)

    def copy_recs(self, recs=None):
        """이미지 한 장은 그림으로(회전한 모습 그대로), 여러 개/동영상은 파일로 복사."""
        recs = recs or self.target_recs()
        if not recs:
            self.status("복사할 이미지를 먼저 선택하세요")
            return
        if len(recs) > 1 or is_video(recs[0]):
            if mvremote.is_remote(self.zip_path):
                self.status("원격 파일 여러 개나 동영상은 '내보내기'(Ctrl+E)로 저장해 주세요")
                return
            if not os.path.isdir(self.zip_path):
                self.status("zip 속 파일 여러 개나 동영상은 '내보내기'(Ctrl+E)로 저장해 주세요")
                return
            paths = [os.path.normpath(os.path.join(self.zip_path, r.name))
                     for r in recs]
            self._set_clip(CF_HDROP, clip_files(paths),
                           "파일 %d개를 복사했습니다" % len(paths))
            return
        rec, gen, src = recs[0], self._src_gen, self.zip_path
        op = self._rot.get(rec.name)
        exdir = self.extract_dir if self.extracted else None

        def bg():
            try:
                im = decode_image(read_rec_bytes(rec, src, exdir), rec.ext)
                data = clip_dib(orient_image(im, op) if op else im)
                self.events.put(("clip", data, gen))
            except Exception as exc:
                self.events.put(("status", "복사 실패: %s" % exc))

        self.status("복사하는 중…")
        threading.Thread(target=bg, daemon=True).start()

    def drag_out(self, recs):
        """목록에서 끈 파일을 탐색기 등에 놓는다. 옮겨진 파일은 DirWatch가 목록에서 뺀다."""
        if mvremote.is_remote(self.zip_path):
            self.status("원격 파일은 끌어서 옮길 수 없습니다. '내보내기'(Ctrl+E)로 저장해 주세요")
            return
        if not src_isdir(self.zip_path or ""):
            self.status("zip 속 파일은 끌어서 옮길 수 없습니다. '내보내기'(Ctrl+E)로 저장해 주세요")
            return
        if self._job and self._job["bound"]:
            self.status("%s이(가) 끝난 뒤에 다시 해 주세요" % self._job["label"])
            return
        self.grid.hover_stop(1.0)      # 재생 중인 동영상 파일을 놓아야 옮길 수 있다
        self.status("파일 %d개 끄는 중: 놓으면 이동, Ctrl을 누른 채 놓으면 복사" % len(recs))
        self.root.update_idletasks()   # 끄는 동안에는 화면을 다시 그리지 않는다
        paths = [os.path.normpath(os.path.join(self.zip_path, r.name)) for r in recs]
        clash = None if self._job else []      # 다른 작업 중이면 탐색기에 맡긴다
        try:
            dropped, n = drag_files(self.root, paths, clash, self.drop)
        except Exception as exc:
            dbg("drag FAIL %r" % exc)
            self.status("끌어 놓기 실패: %s" % exc)
            return
        if not n:
            self.status("파일이 없습니다: %s" % recs[0].fname)
        elif clash:
            self.status("같은 이름의 파일이 있습니다")
            ClashDialog(self, [p for p in paths if os.path.isfile(p)], *clash[0])
        elif not dropped:
            self.status("끌어 놓기를 취소했습니다")
        else:
            self.status("파일 %d개를 끌어다 놓았습니다%s" % (
                n, " (%d개는 찾지 못함)" % (len(recs) - n) if n < len(recs) else ""))

    def take_in(self, paths, dest, copy):
        """Shift(이동)/Ctrl(복사)을 누른 채 창에 놓은 파일과 폴더를 보고 있는 폴더로 가져온다."""
        def real(p):
            return os.path.normcase(os.path.realpath(p)).rstrip(os.sep) + os.sep

        what = "복사" if copy else "이동"
        if self._job or self._moving or self.root.tk.call("grab", "current"):
            self.status("하던 작업이 끝난 뒤에 다시 놓아 주세요")     # 놓는 사이에 시작됐다
            return
        try:
            top, ups, take = real(dest), {}, []
            here = bad = gone = 0
            for p in dict.fromkeys(os.path.abspath(p) for p in paths):
                up = os.path.dirname(p)
                if up not in ups:
                    ups[up] = real(up)
                if not os.path.lexists(p):
                    gone += 1
                elif up == p or os.path.isdir(p) and top.startswith(real(p)):
                    bad += 1           # 드라이브 전체, 또는 보고 있는 폴더를 담은 폴더
                elif ups[up] == top:
                    here += 1
                else:
                    take.append(p)
            note = "".join(", " + t % n for t, n in (
                ("%d개는 이미 이 폴더에 있음", here),
                ("%d개는 보고 있는 폴더를 담고 있어 제외", bad),
                ("%d개는 찾지 못함", gone)) if n)
            if not take:
                self.status("%s할 것이 없습니다%s" % (what, note))
                return
            clash = name_clashes(take, dest)
        except OSError as exc:
            self.status("%s 실패: %s" % (what, exc))
            return
        if clash:
            self.status("같은 이름의 파일이 있습니다" + note)
            ClashDialog(self, take, dest, copy, clash, note)
        else:
            self.place(take, dest, copy, {}, "rename", None, note)

    def place(self, paths, dest, copy, clash, mode, known, note=None):
        """ClashDialog에서 고른 대로 옮긴다. known: {원본: 내용이 같은지}, None이면 비교하지 않는다.
        note: 밖에서 가져올 때(take_in), 결과에 덧붙일 말."""
        self.grid.hover_stop(2.0)
        hwnd = self.root.winfo_id()

        def fn(stop, prog):
            same = set()
            for p, old in clash.items() if known is not None and mode != "skip" else ():
                ok = known.get(p)
                if ok is None:         # 창에서 비교가 끝나기 전에 골랐다
                    try:
                        ok = same_content(p, old, stop)
                    except OSError:
                        ok = False
                if ok:
                    same.add(p)
            return place_files(paths, dest, copy, clash, mode, same, hwnd, stop)

        def done(res):
            ok, skip, bad = res
            text = "%d개를 %s했습니다%s%s%s" % (
                ok, "복사" if copy else "이동", ", %d개 건너뜀" % skip if skip else "",
                ", %d개는 하지 못함" % bad if bad else "", note or "")
            self.status("%s: %s" % (text, dest))
            if note is not None and self.preview:
                self._pv_toast(text)
            if note is not None and bad:       # 상태 줄은 곧 목록 변경 알림으로 바뀐다
                messagebox.showwarning("파일 가져오기", "%s\n\n%s" % (text, dest))

        self._job_start("파일 복사" if copy else "파일 이동", fn, done)

    def reveal(self, rec):
        """탐색기에서 파일을 선택해 보여 준다 (zip 속 파일은 그 zip을)."""
        p = self.zip_path
        if mvremote.is_remote(p):
            self.status("원격 파일은 탐색기에서 볼 수 없습니다: %s" % src_join(p, rec.name))
            return
        if os.path.isdir(p):
            p = os.path.join(p, rec.name)
        p = os.path.normpath(p)
        if not os.path.exists(p):
            self.status("파일이 없습니다: %s" % p)
            return
        subprocess.Popen('explorer /select,"%s"' % p)

    def export_recs(self, recs=None):
        recs = recs or self.target_recs()
        if not recs:
            self.status("내보낼 이미지를 먼저 선택하세요")
            return
        dst = filedialog.askdirectory(
            parent=self.root, mustexist=True,
            title="%d개 파일을 저장할 폴더 선택" % len(recs))
        if not dst:
            return
        by_folder = False
        if len({r.folder for r in recs}) > 1:
            by_folder = messagebox.askyesnocancel(
                "내보내기", "여러 폴더의 파일이 섞여 있습니다.\n\n"
                "예: 원래 폴더별로 나누어 저장\n아니요: 한 폴더에 모두 저장")
            if by_folder is None:
                return
        need = sum(r.size for r in recs)
        try:
            free = shutil.disk_usage(dst).free
        except OSError:
            free = None
        if free is not None and need > free:
            messagebox.showwarning("내보내기", "공간이 부족합니다.\n필요 %s, 남은 공간 %s"
                                   % (fmt_bytes(need), fmt_bytes(free)))
            return
        src, total = self.zip_path, len(recs)

        def done(res):
            ok, fails = res
            if ok + len(fails) < total:
                self.status("내보내기 중지됨: %d개 저장" % ok)
            elif fails:
                self.status("내보내기: %d개 저장, %d개 실패" % (ok, len(fails)))
                messagebox.showwarning("내보내기", "저장하지 못한 파일 %d개:\n\n%s" % (
                    len(fails), "\n".join("%s\n   %s" % f for f in fails[:8])))
            else:
                self.status("%d개를 저장했습니다: %s" % (ok, os.path.normpath(dst)))

        self._job_start("내보내기", lambda stop, prog: export_files(
            src, recs, dst, by_folder, stop, prog), done)

    # ------------------------------------------------------------ 선택 삭제

    def update_sel_label(self):
        n = len(self.grid.sel_set)
        try:
            self.sel_label.configure(text=("선택 %s장" % format(n, ",")) if n else "")
            if n:
                self.sel_box.pack(side="right", after=self.hint_lbl, padx=(8, 4))
            else:
                self.sel_box.pack_forget()
        except Exception:
            pass

    def _trash_selected(self, recs, warn):
        """폴더로 연 원본 파일을 Windows 휴지통으로 보낸다."""
        root, n = self.zip_path, len(recs)
        if not has_recycle_bin(root):
            messagebox.showinfo(
                "휴지통으로 보내기", "네트워크나 이동식 드라이브에는 휴지통이 없어 "
                "바로 영구 삭제됩니다.\n안전을 위해 여기서는 삭제하지 않습니다.")
            return
        if not messagebox.askyesno(
                "휴지통으로 보내기",
                "%s(%s)을(를) 휴지통으로 보냅니다.\n"
                "잘못 보낸 파일은 휴지통에서 복원할 수 있습니다.%s\n\n계속할까요?"
                % (recs[0].fname if n == 1 else "선택한 원본 파일 %d개" % n,
                   fmt_bytes(sum(r.size for r in recs)), warn), icon="warning"):
            return
        self.grid.hover_stop(2.0)      # 확인 창 동안 다시 올린 재생도
        if self.preview is not None:
            self._v_stop()             # 재생 중인 파일을 놓아 준다
        by = {os.path.abspath(os.path.join(root, r.name)): r.name for r in recs}
        old, hwnd, batch = self._old_player, self.root.winfo_id(), self._batch
        keys = {video_key(r, root) for r in recs}
        if batch is not None:
            batch.drop(keys)

        def fn(stop, prog):
            if old is not None:        # 방금 본 동영상을 아직 잡고 있을 수 있음
                old.join(5)
            end = time.monotonic() + 8
            while batch is not None and batch.doing(keys) and time.monotonic() < end:
                time.sleep(0.05)       # 자막을 만들던 파일을 놓을 때까지
            return {by[p] for p in trash_files(list(by), hwnd, stop, prog)}

        self._job_start("휴지통으로 보내기", fn,
                        lambda gone: self._trash_done(gone, n), bound=True)

    def _trash_done(self, gone, n):
        pv, after = self.preview, self._pv_after(gone)
        if gone:
            self.records = [r for r in self.records if r.name not in gone]
            self.store.delete_orphans(r.name for r in self.records)
            self._dup_drop(gone)
            self._refresh_folders()
            self.apply_sort(keep_view=True)
            self.update_sel_label()
        if pv is not None and (pv["rec"].name in gone or len(gone) < n or
                               is_video(pv["rec"]) and self._player is None):
            # 보던 것이 지워졌으면 이웃으로, 못 지웠으면 멈춘 재생을 다시
            at = {r.name: i for i, r in enumerate(self.view_recs)}
            i = next((at[nm] for nm in after if nm in at), None)
            if i is None:
                self.close_preview()
            else:
                self.open_preview(i)
        if len(gone) < n:
            msg = ("휴지통으로 %d개 보냄, %d개는 보내지 못했습니다 "
                   "(사용 중이거나 권한이 없음)" % (len(gone), n - len(gone)))
        else:
            msg = "%d개를 휴지통으로 보냈습니다" % n
        self.status(msg)
        self._pv_toast(msg, 2000)

    def delete_selected(self):
        g = self.grid
        idxs = sorted(i for i in g.sel_set if 0 <= i < len(g.recs))
        if not idxs:
            self.status("선택된 항목이 없음 - Ctrl+클릭으로 선택")
            return
        if self._loading:
            self.status("스캔이 끝난 뒤에 삭제할 수 있습니다")
            return
        if self._job:
            self.status("%s이(가) 끝난 뒤에 삭제할 수 있습니다" % self._job["label"])
            return
        if self._zip_del:
            self.status("앞의 삭제가 끝난 뒤에 삭제할 수 있습니다")
            return
        if mvremote.is_remote(self.zip_path):
            self.status("원격 폴더는 읽기 전용입니다. 여기서는 삭제할 수 없습니다")
            if self.preview is not None:
                self._pv_toast("원격 파일은 삭제할 수 없습니다", 2000)
            return
        names = {g.recs[i].name for i in idxs}
        whole = len({v[0] for v in self.dup.values()}
                    - {v[0] for n, v in self.dup.items() if n not in names})
        warn = ("\n\n주의: 중복 %d묶음은 남는 파일 없이 전부 선택되어 있습니다."
                % whole) if whole else ""
        g.hover_stop(2.0)              # 재생 중인 동영상 파일을 놓아야 지울 수 있다
        if os.path.isdir(self.zip_path):
            self._trash_selected([g.recs[i] for i in idxs], warn)
            return
        if not os.environ.get("IV_YES"):
            if not messagebox.askyesno(
                    "선택 삭제",
                    "%s을(를) zip과 spool에서 삭제합니다.\n"
                    "이 작업은 되돌릴 수 없습니다.%s\n\n계속할까요?" % (
                        g.recs[idxs[0]].fname if len(idxs) == 1
                        else "선택한 %d장" % len(names), warn),
                    icon="warning", default="no"):
                return
        dbg("del start %d: %s" % (len(names), sorted(names)[:5]))
        self.grid.hover_stop(2.0)      # 확인 창 동안 다시 올린 재생도
        if self.preview is not None:
            self._v_stop()             # 재생 중이면 zip을 잡고 있어 교체가 안 됨
        self._zip_del = names
        recs = list(self.records)
        src = self.zip_path
        batch = self._batch
        if batch is not None and batch.uses(src):
            batch.stop.set()           # zip이 바뀌면 파일 위치도 달라진다
        else:
            batch = None
        tmp = src + ".del.tmp"
        self.prog.configure(maximum=len(recs), value=0)
        self._prog_on()
        self.status("삭제 중… 0/%d" % len(recs))

        def bg():
            try:
                if self._old_player is not None:   # zip을 잡고 있으면 교체가 안 됨
                    self._old_player.join(5)
                if batch is not None:
                    batch.join(15)
                import zipfile as _zf
                hit = 0
                with _zf.ZipFile(src) as zin:
                    with _zf.ZipFile(tmp, "w", _zf.ZIP_STORED,
                                     allowZip64=True) as zout:
                        for k, zi in enumerate(zin.infolist(), 1):
                            # 화면에 보이는(복원한) 이름으로 비교하고, 남는 파일도
                            # 깨진 이름으로 다시 저장되지 않게 복원한 이름을 쓴다
                            zi.filename = fix_name(zi.filename)
                            if zi.filename in names:
                                hit += 1
                            else:
                                with zin.open(zi) as fin, \
                                        zout.open(zi, "w") as fout:
                                    shutil.copyfileobj(fin, fout, 8 * 2 ** 20)
                            if k % 500 == 0:
                                self.events.put(("extract_progress", k,
                                                 len(recs)))
                if not hit:
                    os.remove(tmp)
                    raise ValueError("zip에서 해당 파일을 찾지 못했습니다")
                for _a in range(6):
                    try:
                        os.replace(tmp, src)
                        break
                    except PermissionError:
                        time.sleep(0.5)
                else:
                    os.remove(src)
                    os.rename(tmp, src)
                spool_root = os.path.join(HERE, "_carve", "spool")
                for nm in names:
                    p = os.path.join(spool_root, nm.replace("/", os.sep))
                    try:
                        os.remove(p)
                    except OSError:
                        pass
                self.events.put(("extract_progress", len(recs), len(recs)))
                dbg("del done, reopen")
                self.events.put(("reopen", src))
            except Exception as exc:
                import traceback
                dbg("del FAIL: %s\n%s" % (exc, traceback.format_exc()))
                if os.path.isfile(src):    # 원본이 없으면 tmp가 유일한 사본
                    _unlink(tmp)
                self._zip_del = None
                self.events.put(("del_fail", "삭제 실패: %s" % exc))
                self.events.put(("prog_off",))

        threading.Thread(target=bg, daemon=True).start()
