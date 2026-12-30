# -*- coding: utf-8 -*-
"""디스크 캐시 정리와 옮기기, 디스크에 풀기."""
from __future__ import annotations

import hashlib
import os
import threading

from tkinter import messagebox

from . import config, mvremote
from .config import dbg
from .formats import is_video
from .sources import src_abs, src_isdir, src_open
from .speech import SPEECH
from .store import cache_clear_all, cache_move, DISK
from .util import fmt_bytes, safe_name
from .zipio import copy_entry, read_full


class CacheMixin:
    """디스크 캐시 정리와 옮기기, 디스크에 풀기."""

    # ------------------------------------------------------------ 디스크 캐시 정리
    def _cache_cleanup_bg(self):
        """zip을 연 뒤 백그라운드에서: 사라진 zip 캐시 삭제 + 용량 한도 유지."""
        DISK.known = list(self.recent) + list(self.favorites)
        DISK.clean()

    def clear_cache(self, parent=None):
        if self._warming:              # 여는 중인 캐시를 지우지 않게
            self.status("다 연 뒤에 비울 수 있습니다")
            return
        cur = self.store.dir if self.store else None
        if not messagebox.askyesno(
                "캐시 비우기",
                "썸네일과 메타데이터 캐시를 지웁니다.\n\n"
                "· 지금 연 zip/폴더: 썸네일만 삭제 (보면서 다시 만들어짐)\n"
                "· 다른 zip/폴더: 캐시 전체 삭제 (다음에 열 때 메타데이터를 다시 스캔)\n\n"
                "'디스크에 풀기'로 푼 파일, 최근 목록, 즐겨찾기는 그대로 둡니다.\n\n"
                "위치: %s" % config.CACHE_ROOT, parent=parent or self.root):
            return
        self.status("캐시 비우는 중…")

        def run():
            try:
                nd, freed = cache_clear_all(cur)
                DISK.clean()       # 크기를 다시 잰다
                self.events.put(("cache_cleared", nd, freed))
            except Exception as exc:
                self.events.put(("status", "캐시 비우기 실패: %s" % exc))

        threading.Thread(target=run, daemon=True).start()

    def _on_cache_cleared(self, n_dirs, freed):
        # 메모리 썸네일도 비우고 다시 그려서 새로 만들게
        self.thumb_bytes.clear()
        self.grid.photos.d.clear()
        with self.thumb_service.lock:
            self.thumb_service.failed.clear()
        self.grid.render()
        if self.preview is not None:
            self._draw_strip()
        self.status("캐시 비우기 완료: %s 확보 (다른 zip 캐시 %d개 삭제)"
                    % (fmt_bytes(freed), n_dirs))

    def cache_busy(self) -> str:
        """캐시 위치를 옮길 수 없는 까닭 (없으면 빈 값)."""
        b, d = self._batch, self._doctor
        if self._moving:
            return "이미 옮기는 중입니다"
        if self._warming or self._loading and self.store is not None:
            return "스캔이 끝난 뒤에 옮길 수 있습니다"
        if self._job or self._zip_del or self._extracting:
            return "하던 작업이 끝난 뒤에 옮길 수 있습니다"
        if (b is not None and b.is_alive() or d is not None and d.task
                or SPEECH._lock.locked()):
            return "자막 만들기나 음성 모델 작업이 끝난 뒤에 옮길 수 있습니다"
        return ""

    def cache_relocate(self, new):
        """캐시를 new 폴더로 옮긴다. 그동안 연 것을 닫아 두고, 끝나면 다시 연다."""
        if self.preview is not None:
            self.close_preview()
        if self._dialog is not None:
            self._dialog.close()
        self._pos_save()
        self._vpos_save()
        self._src_gen += 1         # 썸네일 만들기를 그만두게
        self._watch_stop()
        opened = self.store is not None
        if opened:
            self.store.close()
            self.store = None
        self._loading = True
        stop = threading.Event()
        mv = self._moving = {"stop": stop, "frac": 0.0, "open": opened}
        old_player = self._old_player

        def run():
            err, left = "", False
            try:
                DISK.pause()
                if old_player is not None:
                    old_player.join(5)         # 음성 인식 결과 저장과 임시 파일 정리
                if SPEECH.busy():
                    raise OSError("음성 인식을 마무리하는 중입니다. 잠시 뒤에 다시 해 주세요")
                SPEECH.reset()
                left = cache_move(new, stop.is_set, lambda f: mv.update(frac=f))
            except Exception as exc:
                dbg("cache_move FAIL %r" % exc)
                err = str(exc) or type(exc).__name__
            finally:
                DISK.hold = False
            self.events.put(("cache_moved", err, left))

        mv["thread"] = threading.Thread(target=run, daemon=True)
        mv["thread"].start()

    def _cache_moved(self, err, left):
        opened, self._moving = self._moving["open"], None
        self._loading = False
        if not err:
            config.CACHE_MISSING = ""
        if self.extract_dir:
            self.extract_dir = os.path.join(config.CACHE_ROOT, "extract",
                                            os.path.basename(self.extract_dir))
        msg = ("캐시를 옮기지 못했습니다: " + err if err else "캐시 위치를 바꿨습니다"
               + (" (옛 위치에 지우지 못한 파일이 있습니다)" if left else ""))
        if self._cachewin is not None:
            self._cachewin.moved(msg, bool(err))
        if opened:
            self.open_zip(self.zip_path)
        self.status(msg)

    def extract_all(self):
        if self.zip_path and src_isdir(self.zip_path):
            self.status("원격 폴더는 '내보내기'(Ctrl+E)로 저장해 주세요"
                        if mvremote.is_remote(self.zip_path) else "폴더는 이미 풀려 있는 파일이라 풀 필요가 없습니다")
            return
        if self.extracted:
            self.status("이미 디스크에 풀려 있음: %s" % self.extract_dir)
            return
        if self._loading:
            self.status("스캔이 끝난 뒤에 풀 수 있습니다")
            return
        if not self.records:
            return
        total_bytes = sum(r.size for r in self.records)
        if not messagebox.askyesno(
                "디스크에 풀기",
                "이미지/동영상 %d개(약 %s)를 디스크에 풉니다.\n"
                "다음부터는 zip 대신 풀린 파일에서 직접 읽어 더 빠릅니다.\n\n위치: %s\\extract"
                % (len(self.records), fmt_bytes(total_bytes), config.CACHE_ROOT)):
            return
        tag = hashlib.sha1(src_abs(self.zip_path).encode("utf-8", "replace")).hexdigest()[:12]
        self.extract_dir = os.path.join(config.CACHE_ROOT, "extract", tag)
        os.makedirs(self.extract_dir, exist_ok=True)
        self._extracting = True
        self.prog.configure(maximum=len(self.records), value=0)
        self._prog_on()
        recs = list(self.records)
        src, exdir = self.zip_path, self.extract_dir

        def bg():
            fp = src_open(src)
            try:
                for k, rec in enumerate(recs, 1):
                    base = (os.path.join(exdir, safe_name(rec.folder))
                            if rec.folder else exdir)
                    os.makedirs(base, exist_ok=True)
                    dst = os.path.join(base, safe_name(rec.fname))
                    try:
                        if not (os.path.isfile(dst) and os.path.getsize(dst) == rec.size):
                            tmp = dst + ".tmp"
                            with open(tmp, "wb") as f:
                                if is_video(rec):
                                    copy_entry(fp, rec, f)
                                else:
                                    f.write(read_full(fp, rec.hoff, rec.csize,
                                                      rec.ctype))
                            os.replace(tmp, dst)
                    except Exception:
                        pass
                    if k % 128 == 0:
                        self.events.put(("extract_progress", k, len(recs)))
            finally:
                fp.close()
                self._extracting = False
            self.events.put(("extract_done", src))

        threading.Thread(target=bg, daemon=True).start()
        self.status("디스크에 푸는 중…")
