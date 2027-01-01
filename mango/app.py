# -*- coding: utf-8 -*-
"""앱의 본체: 준비, 이벤트 폴링, 마무리. 기능별 메서드는 app_*.py에 나눠 두었다."""
from __future__ import annotations

import os
import queue
import sys
import threading
from collections import OrderedDict

import tkinter as tk
from tkinter import messagebox

from . import assoc, mvremote
from .app_cache import CacheMixin
from .app_cues import CuesMixin
from .app_files import FilesMixin
from .app_open import OpenMixin
from .app_preview import PreviewMixin
from .app_slides import SlidesMixin
from .app_subs import SubsMixin
from .app_toolbar import ToolbarMixin
from .app_video import VideoMixin
from .app_zoom import ZoomMixin
from .config import _load_json, dbg, FAV_FILE, POS_FILE, RECENT_FILE, STATE_FILE, VPOS_FILE
from .dragdrop import _drop_open
from .fileops import CF_DIB
from .formats import is_video, load_libs
from .grid import GridView
from .names import NAMES
from .sources import is_source, src_label
from .speechjob import SpeechData
from .store import MetaStore
from .subjobs import SubMarks
from .thumbserv import ThumbService
from .translate import TRANS_MODES
from .video import video_tmp_cleanup
from .window import WinFull


class App(ToolbarMixin, OpenMixin, PreviewMixin, VideoMixin, SubsMixin, CuesMixin, ZoomMixin,
          SlidesMixin, FilesMixin, CacheMixin):
    SS_SECS = (2, 3, 5, 10, 30)  # 슬라이드쇼 간격(초)
    TB_CAP = 600  # 메모리에 둘 썸네일 바이트 개수
    PV_WORKERS = 2               # 원본 디코딩 스레드 수
    PV_AHEAD, PV_BEHIND = 3, 1   # 진행 방향으로 3장, 반대로 1장 미리 읽기
    SUB_SIZES = ((75, "작게"), (100, "보통"), (130, "크게"), (170, "아주 크게"))
    SUB_MIN, SUB_MAX, SUB_STEP = 50, 250, 10   # Alt+Insert/Delete로 바꾸는 크기(%)
    SUB_DX, SUB_DY, SUB_MOVE = 0.45, 0.85, 0.02  # Alt+화살표로 옮기는 범위와 한 번에 옮기는 양

    def __init__(self, root, zip_path: str, args):
        self.root = root
        self.args = args
        self.zip_path = zip_path   # 현재 연 대상: zip 파일 또는 폴더
        self._scanning = False
        self._scan_stop = threading.Event()
        self._focus = None         # 목록에 나타나는 대로 크게 띄울 이미지 이름
        self._scan_left = []       # 아직 스캔하지 않은 항목 (중지 시 이어서 스캔용)
        self._src_gen = 0          # 열 때마다 증가 -> 이전 대상의 작업 결과 폐기
        self.events: "queue.Queue" = queue.Queue()
        NAMES.notify = lambda t: self.events.put(("name_ko", t))
        NAMES.progress = lambda d, n: self.events.put(("names_prog", d, n))
        NAMES.hold = lambda: self._player is not None or (
            self._batch is not None and self._batch.is_alive())
        self._names_job = None
        self.sub_marks = SubMarks(lambda g: self.events.put(("sub_mark", g)),
                                  lambda: bool(self._zip_del))
        self.sub_marks.start()
        SpeechData.on_save = lambda: self.events.put(("subs", self._src_gen))
        self.thumb_size = args.thumb
        if "--thumb" not in sys.argv:
            t = _load_json(STATE_FILE, {}).get("thumb")
            if t:
                try:
                    self.thumb_size = max(140, min(640, int(t)))
                except Exception:
                    pass
        st = _load_json(STATE_FILE, {})
        try:
            self._vol = max(0.0, min(1.0, float(st.get("vol", 0.8))))
        except (TypeError, ValueError):
            self._vol = 0.8
        self._muted = bool(st.get("muted"))
        fit = st.get("fit") if isinstance(st.get("fit"), dict) else {}
        self._fit = {k: fit.get(k) if fit.get(k) in dict(self.FITS) else "fit"
                     for k in ("img", "vid")}      # 크기 맞춤: 사진과 동영상 따로 기억
        self._fit_var = tk.StringVar(root)         # 메뉴 표시용
        sub = st.get("sub") if isinstance(st.get("sub"), dict) else {}
        self._sub_on = tk.BooleanVar(root, bool(sub.get("on", True)))
        size = sub.get("size")
        self._sub_size = tk.IntVar(root, size if isinstance(size, int)
                                   and self.SUB_MIN <= size <= self.SUB_MAX else 100)
        pos = sub.get("pos")
        try:                       # 자막 위치: 기본 자리에서 옮긴 만큼(화면 크기 비율)
            self._sub_pos = [max(-self.SUB_DX, min(self.SUB_DX, float(pos[0]))),
                             max(-self.SUB_DY, min(0.05, float(pos[1])))]
        except (TypeError, ValueError, IndexError):
            self._sub_pos = [0.0, 0.0]
        self._sub_key = tk.StringVar(root)    # 메뉴 표시용
        self._sub_enc = tk.StringVar(root)
        self._sp_auto = tk.BooleanVar(root, bool(sub.get("speech")))
        self._sp_whole = tk.BooleanVar(root, False)
        self._sp_lang = tk.StringVar(root)
        self._sp_model = tk.StringVar(root)
        self._sp_task = None       # 음성 모델을 바꾸는 ModelTask
        mode = sub.get("tr")
        self._tr_mode = tk.StringVar(root, mode if mode in dict(TRANS_MODES) else "ko")
        self._tr_whole = tk.BooleanVar(root, False)
        self._sub_off = {}         # (zip/폴더, 이름) -> 싱크(초, +는 늦게)
        self._player = None        # 재생 중인 VideoPlayer
        self._old_player = None    # 마지막으로 멈춘 것 (파일을 닫았는지 확인용)
        self._v_after = None
        self._anim = None          # 움직이는 이미지의 AnimPlayer
        self._anim_after = None
        self._pos = _load_json(POS_FILE, {})
        if not isinstance(self._pos, dict):
            self._pos = {}
        self._pos_after = None
        self._vpos = _load_json(VPOS_FILE, {})    # 동영상별 보던 곳
        if not isinstance(self._vpos, dict):
            self._vpos = {}
        self._vpos_after = None
        self._vkeys = {}           # name -> video_key (지금 연 대상)
        self._v_from = None        # 열 때 이어보기 대신 시작할 곳 (name, 초)
        self._zip_del = None       # zip에서 지우는 중인 이름들
        self._focus_fs = False     # _focus를 띄울 때 전체화면으로 되돌릴지
        self._resume = None        # 다 열리면 되돌아갈 곳 (_pos의 값)
        self._tr_count = (None, 0, 0)     # _sub_trans가 센 줄 수
        self._boot = True          # 프로그램을 켜고 아직 아무것도 열지 않았는지
        d = st.get("shots")
        self._shot_dir = d if isinstance(d, str) else ""     # 장면을 저장할 폴더
        o = st.get("ss") if isinstance(st.get("ss"), dict) else {}
        sec = o.get("sec")
        self._ss_sec = tk.IntVar(root, sec if sec in self.SS_SECS else 3)
        self._ss_random = tk.BooleanVar(root, bool(o.get("random")))
        self._ss_folder = tk.BooleanVar(root, bool(o.get("folder")))
        self._deep_var = tk.BooleanVar(root, st.get("deep") is not False)
        self._gpu_var = tk.BooleanVar(root, bool(st.get("gpu")))   # 비디오카드로 재생
        self._gpu_say = False      # 방금 바꿨으니 결과를 알려 줄지
        self._deep = True          # 지금 연 폴더를 하위 폴더까지 보는지 (open_zip이 정한다)
        self._ss = None            # 슬라이드쇼 진행 상태
        self._awake = False        # 절전을 막고 있는지
        self._full = WinFull(root) if sys.platform == "win32" else None
        self.dup = {}              # 중복 찾기 결과: name -> (묶음 번호, 순위)
        self._doctor = None        # PC 진단 창
        self._about = None         # 망고뷰 정보 창
        self._dialog = None        # 대사 검색 창
        self.sub_jobs = {}         # 이 목록에서 자막을 만들거나 기다리는 것 (SubBatch.states)
        self._batch = None         # 자막을 만드는 중이거나 막 끝난 SubBatch
        self._batch_seen = 0       # 그 결과를 어디까지 처리했는지
        self._cublas = None        # 받는 중인 CublasFetch
        self.drop = None           # DropTarget
        self.drop_dir = None       # Shift/Ctrl로 놓은 것을 가져올 폴더 (zip을 보는 중이면 None)
        self._modal = False        # 다른 일을 막는 창이 떠 있는지 (_poll이 갱신)
        self._job = None           # 오래 걸리는 작업 {stop, label, bound, thread}
        self._rot = {}             # name -> 보기용 회전/반전 (파일은 바꾸지 않음)
        threading.Thread(target=video_tmp_cleanup, daemon=True).start()
        self._state_after = None
        self.store: MetaStore | None = None
        self._watch = None         # 연 폴더의 변경을 지켜보는 DirWatch
        self._disk = None          # 아직 반영하지 못한 "disk" 이벤트
        self._fresh = {}           # 연 뒤에 바뀐 파일: name -> (크기, 수정일)
        self.records = []
        self.view_recs = []
        self.thumb_bytes: "OrderedDict[str, bytes]" = OrderedDict()
        # 큰 이미지 미리 불러오기(prefetch): 디코딩된 원본을 메모리에 캐시
        self._pv_cache: "OrderedDict[str, tuple]" = OrderedDict()  # name -> (im, nbytes)
        self._pv_cache_bytes = 0
        self._moving = None        # 캐시 위치를 옮기는 중 {stop, frac, open, thread}
        self._extracting = False
        self._cachewin = None      # 캐시 설정 창
        self._assocwin = None      # 파일 연결 창
        self._pv_cv = threading.Condition()
        self._pv_want = []          # 우선순위 순 Rec 목록 (앞쪽이 먼저)
        self._pv_inflight = set()
        self._pv_failed: dict = {}  # name -> 오류 메시지 (재시도하지 않음)
        self._pv_gen = 0           # zip이 바뀌면 증가 -> 이전 결과 폐기
        for _ in range(self.PV_WORKERS):
            threading.Thread(target=self._pv_worker, daemon=True).start()
        self.extracted = False
        self.extract_dir = None
        self.preview = None
        self.folder_index = {}
        self.folder_labels = []
        self.zips = []             # 연 폴더(하위 포함) 안의 zip 파일 상대 경로
        self.dirs = []             # 하위 폴더를 빼고 볼 때: 바로 아래 폴더 이름
        self.zip_index = {}        # 폴더 상자의 zip/돌아가기 항목 -> 열 경로
        self._fold_label = "전체 폴더"   # zip 항목을 고르기 전의 폴더 선택
        self._parent = None        # 타일이나 폴더 상자에서 zip/하위 폴더를 열었으면 그 폴더
        self._from_folder = None   # open_zip에 넘기는 값: 이 폴더에서 연 zip/하위 폴더
        self._ups = {}             # 연 zip/폴더 -> 그때의 _parent (여러 단계를 차례로 돌아가게)
        self._from_child = None    # open_zip에 넘기는 값: 상위 폴더로 나오면 있던 zip/폴더
        self._back_sel = None      # 다 열릴 때까지 골라 둘 그 타일의 경로
        self._via = None           # 타일로 들어가며 최근 목록에 새로 넣은 폴더
        self._open_note = None     # 다 연 뒤 상태줄에 덧붙일 말 (열기 실패 등)
        self.recent = _load_json(RECENT_FILE, [])
        self.favorites = _load_json(FAV_FILE, [])
        self._st_done = False
        self._search_deb = None
        self._loading = bool(zip_path)
        self._warming = bool(zip_path)     # 켠 직후: 마지막에 연 것을 뒤에서 준비하는 중 (boot)
        self._want = None          # 라이브러리를 읽기 전에 들어온 열기 요청
        self._ready_store = None   # boot가 미리 열어 둔 (경로, deep, MetaStore)
        self._exif_pref = False
        self._cue_on = tk.BooleanVar(root, False)      # 대사 목록 (이번 실행 동안만 기억)
        self._setup_style()
        self.grid = GridView(root, self)
        self._mem_apply()
        self._build_toolbar()
        self._build_status()
        self.grid.attach()
        self._set_title(zip_path)
        self.thumb_service = ThumbService(self)
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        # 창 크기/위치 변경 감지 -> 상태 저장(디바운스)
        root.bind("<Configure>", self._state_deb)
        # 오버레이 키/마우스 조작: 포커스 위치와 무관하게 root 바인드로
        def pv(fn):                # 크게 보기에서만 동작
            return lambda e: fn(e) if self.preview else None

        root.bind("<Escape>", pv(lambda e: self._pv_escape()))
        root.bind("<F5>", lambda e: self.ss_toggle())
        # 바꾸면 PV_KEYS(도움말)도 함께 고칠 것
        navbinds = [
            ("<Left>", pv(lambda e: self._pv_arrow(-1, 5))),
            ("<Right>", pv(lambda e: self._pv_arrow(1, 5))),
            ("<Control-Left>", pv(lambda e: self._pv_arrow(-1, 30))),
            ("<Control-Right>", pv(lambda e: self._pv_arrow(1, 30))),
            ("<Alt-Left>", pv(lambda e: self._sub_move(-1, 0))),
            ("<Alt-Right>", pv(lambda e: self._sub_move(1, 0))),
            ("<Alt-Up>", lambda e: self._sub_move(0, -1) if self.preview
             and is_video(self.preview["rec"]) else self.go_back()),
            ("<Alt-Down>", pv(lambda e: self._sub_move(0, 1))),
            ("<Alt-Insert>", pv(lambda e: self._sub_resize(1))),
            ("<Alt-Delete>", pv(lambda e: self._sub_resize(-1))),
            ("<Shift-Left>", pv(lambda e: self._nav_preview(-1))),
            ("<Shift-Right>", pv(lambda e: self._nav_preview(1))),
            ("<Prior>", pv(lambda e: self._nav_preview(-1))),
            ("<Next>", pv(lambda e: self._nav_preview(1))),
            ("<Home>", pv(lambda e: self._pv_jump(0))),
            ("<End>", pv(lambda e: self._pv_jump(len(self.view_recs) - 1))),
            ("<Up>", pv(lambda e: self._pv_updown(1))),
            ("<Down>", pv(lambda e: self._pv_updown(-1))),
            ("<Button-4>", lambda e: self.go_back()),             # 마우스 뒤로
            ("<Button-5>", pv(lambda e: self._nav_preview(1))),   # 마우스 앞으로
            ("<MouseWheel>", self._pv_wheel),
            ("<Key-plus>", pv(lambda e: self._pv_zoom(1.25))),
            ("<Key-equal>", pv(lambda e: self._pv_zoom(1.25))),
            ("<KP_Add>", pv(lambda e: self._pv_zoom(1.25))),
            ("<Key-minus>", pv(lambda e: self._pv_zoom(0.8))),
            ("<KP_Subtract>", pv(lambda e: self._pv_zoom(0.8))),
            ("<space>", pv(lambda e: self._pv_space())),
            ("<BackSpace>", self._on_backspace),
            ("<Return>", pv(lambda e: self._pv_toggle_fs())),
            ("<Alt-Return>", pv(lambda e: (self._pv_toggle_fs(), "break")[1])),
            ("<KP_Enter>", pv(lambda e: self._pv_toggle_fs())),
            ("<F11>", pv(lambda e: self._pv_toggle_fs())),
            ("<Tab>", pv(lambda e: (self._pv_toggle_exif(), "break")[1])),
            ("<Delete>", pv(lambda e: self._pv_delete())),
            ("<F1>", pv(lambda e: self._pv_help())),
            ("<Key-question>", pv(lambda e: self._pv_help())),
            ("<Key-bracketleft>", pv(lambda e: self._sub_shift(-0.5))),
            ("<Key-bracketright>", pv(lambda e: self._sub_shift(0.5))),
        ]
        # 글자 키는 Caps Lock이 켜져 있어도 되도록 대소문자 모두
        for ch, fn in (
                ("i", lambda e: self._pv_toggle_exif()),
                ("m", lambda e: self._v_mute() if self._player else None),
                ("s", lambda e: self._sub_toggle()),
                ("d", lambda e: self._cue_toggle()),
                ("r", lambda e: self._pv_rotate(-1 if e.state & 1 else 1)),
                ("h", lambda e: self._pv_flip()),
                ("f", lambda e: self._pv_toggle_fs()),
                ("z", lambda e: self._fit_key(e, None)),
                ("w", lambda e: self._fit_key(e, "width")),
                ("a", lambda e: self._fit_key(e, "fill")),
                ("j", lambda e: self._pv_arrow(-1, 10)),
                ("k", lambda e: self._v_toggle()),
                ("l", lambda e: self._pv_arrow(1, 10)),
                ("t", lambda e: self.toggle_topmost())):
            navbinds += [("<Key-%s>" % c, pv(fn)) for c in (ch, ch.upper())]
        # 숫자: 동영상은 그 비율 위치로(0=처음, 5=절반), 사진은 1=100%, 0=맞춤
        for n in range(10):
            for seq in ("<Key-%d>" % n, "<KP_%d>" % n):
                navbinds.append((seq, pv(lambda e, n=n: self._pv_digit(n))))
        for c in "cC":
            navbinds.append(("<Control-Shift-%s>" % c,
                             pv(lambda e: (self.copy_paths(), "break")[1])))
        for c in "cC":
            navbinds.append(("<Control-%s>" % c, self._pv_copy))
        for c in "eE":
            navbinds.append(("<Control-%s>" % c, pv(lambda e: self.export_recs())))
        for c in "sS":
            navbinds.append(("<Control-%s>" % c, pv(lambda e: self._shot_save())))
        for seq, fn in navbinds:
            try:
                root.bind(seq, fn)
            except Exception:
                pass  # 플랫폼에서 지원하지 않는 시퀀스 무시
        root.after(80, self._poll)
        self._picker = None
        self._remwin = None        # 원격 연결 창
        self._remote_tok = None    # 뒤에서 연결해 보는 중인 원격 주소의 표
        self._remote_ok = None     # 방금 연결을 확인한 주소 (open_zip이 한 번 쓴다)
        self._scan_err = ""        # 서버 오류로 스캔을 멈췄으면 그 까닭
        if zip_path:
            self.status("여는 중: %s" % src_label(zip_path))
        else:
            self.root.after(150, lambda: self.show_recent_picker(
                "열 zip 파일이나 폴더를 선택하세요."))

    def boot(self):
        """창을 그린 뒤에 부른다. 라이브러리를 읽고, 마지막에 연 것이 있는 디스크를 깨우고
        (잠든 하드디스크는 몇 초), 캐시를 여는 일을 뒤에서 한다. 그동안 창은 멈추지 않는다."""
        path, deep = self.zip_path if self._warming else "", self._deep_var.get()

        def libs():
            try:
                load_libs()
            finally:
                self.events.put(("libs",))
            assoc.repair()

        def source():              # 라이브러리를 읽는 동안 함께 한다
            pre = None
            try:
                if is_source(path) and self._warming and not mvremote.is_remote(path):
                    is_dir = os.path.isdir(path)
                    p = os.path.abspath(path) if is_dir else path
                    d = deep or not is_dir
                    pre = (p, d, MetaStore(p, deep=d))
            except Exception as exc:
                dbg("boot FAIL %s" % exc)      # open_zip이 다시 해 보고 알린다
            load_libs()            # _on_boot는 형식을 다 안 뒤에
            self.events.put(("boot", path, pre))

        threading.Thread(target=libs, daemon=True).start()
        if path:
            threading.Thread(target=source, daemon=True).start()

    def _on_boot(self, path, pre):
        if self._warming:          # 그 사이 다른 것을 열지 않았으면
            self._warming = False
            self._ready_store = pre
            try:
                self.open_zip(path, focus=self.args.focus)
            finally:
                pre, self._ready_store = self._ready_store, None
        if pre:                    # 쓰지 않은 것
            pre[2].close()

    # ------------------------------------------------------------ 이벤트 폴링

    def _poll(self):
        self._awake_sync()
        dirty = subs = False
        self._modal = bool(self.root.tk.call("grab", "current"))
        try:
            while True:
                ev = self.events.get_nowait()
                kind = ev[0]
                if (kind in ("indexed", "open_fail", "scan_batch", "scan_done", "disk",
                             "zips", "subs", "sub_mark")
                        and ev[-1] != self._src_gen):
                    continue       # 그 사이 다른 zip/폴더를 열었음
                if kind == "status":
                    self.status_var.set(ev[1])
                elif kind == "scan_batch":
                    self._on_scan_batch(ev[1], ev[2], ev[3])
                elif kind == "zips":
                    self.zips, self.dirs = ev[1], ev[2]
                    self._zsize = {}
                    self._refresh_folders()
                    self.grid.render()     # 맨 위 폴더/zip 타일
                    if self._back_sel and self.grid.sel < 0 and self.grid.zsel < 0:
                        self.grid.pick_tile(self._back_sel)
                elif kind == "libs":
                    if self._want:
                        p, focus, self._from_folder, self._from_child = self._want
                        self._want = None
                        self.open_zip(p, focus=focus)
                elif kind == "remote":
                    self._on_remote(*ev[1:])
                elif kind == "boot":
                    self._on_boot(ev[1], ev[2])
                elif kind == "indexed":
                    self._on_indexed(ev[1])
                elif kind == "scan_done":
                    self._ready()
                elif kind == "disk":
                    self._disk = ev
                elif kind == "thumb":
                    key, data = ev[1], ev[2]
                    if ev[3] != self._src_gen:
                        continue
                    if self._fresh.get(key[0], ev[4]) != ev[4]:
                        continue       # 파일이 바뀌기 전 내용으로 만든 것
                    self.thumb_service.release(key)
                    if not data:
                        self.thumb_service.fail(key)
                        if data is False:
                            self.root.after(8000, self._thumb_again, key, ev[3])
                    else:
                        self.thumb_bytes[key] = data
                        self._tb_trim()
                        dirty = True
                elif kind == "subs":
                    subs = True
                elif kind == "sub_mark":
                    dirty = True
                    self.grid.tip_refresh()
                elif kind == "name_ko":
                    self._on_name_ko(ev[1])
                elif kind == "names_prog":
                    self._names_prog(ev[1], ev[2])
                elif kind == "preview_img":
                    self._preview_img(ev[1], ev[2])
                elif kind == "preview_fail":
                    if ev[3]:              # 서버 탓이면 다음에 볼 때 다시 해 본다
                        self.root.after(5000, self._pv_failed.pop, ev[1], None)
                    pv = self.preview
                    if pv is not None and pv["rec"].name == ev[1]:
                        pv["err"] = ev[2]
                        self.status_var.set("미리보기 실패: %s" % ev[2])
                        self._render_preview()
                elif kind == "job":
                    if ev[1] is self._job:
                        if not self._scanning:
                            self._prog_on()
                            self.prog.configure(maximum=max(1, ev[3]), value=ev[2])
                        self.status_var.set("%s %s/%s…" % (
                            ev[1]["label"], format(ev[2], ","), format(ev[3], ",")))
                elif kind == "job_done":
                    self._job_done(*ev[1:])
                elif kind == "clip":
                    if ev[2] == self._src_gen:
                        self._set_clip(CF_DIB, ev[1], "이미지를 복사했습니다")
                elif kind == "toast":
                    self.status(ev[1])
                    self._pv_toast(ev[1], 3000)
                elif kind == "prog_off":
                    self._prog_off()
                elif kind == "cache_moved":
                    self._cache_moved(ev[1], ev[2])
                elif kind == "cache_cleared":
                    self._on_cache_cleared(ev[1], ev[2])
                elif kind == "extract_progress":
                    self._prog_on()
                    self.prog.configure(value=ev[1])
                    self.status_var.set("디스크에 푸는 중 %d/%d" % (ev[1], ev[2]))
                elif kind == "extract_done":
                    if ev[1] != self.zip_path:
                        continue
                    self.extracted = True
                    self._prog_off()
                    self.status("압축풀기 완료 - 이제 풀린 파일을 직접 읽습니다")
                elif kind == "open_fail":
                    self._loading = False
                    self._sync_scan_ui()
                    self._prog_off()
                    self.grid.render()
                    self.status("열기 실패: %s" % ev[2])
                    if self._parent and is_source(self._parent):
                        # 폴더에서 연 zip/하위 폴더를 못 열면 그 폴더로 돌아간다
                        self._from_folder = self._up_of(self._parent)
                        self._from_child = ev[1]
                        self.open_zip(self._parent)
                        self._open_note = "열 수 없는 %s: %s (%s)" % (
                            "zip" if ev[1].lower().endswith(".zip") else "폴더",
                            src_label(ev[1]), ev[2])
                    else:
                        self.show_recent_picker(
                            "열 수 없습니다:\n%s\n(%s)" % (ev[1], ev[2]))
                elif kind == "del_fail":
                    self.status(ev[1])
                    pv = self.preview
                    if pv is not None:
                        if is_video(pv["rec"]) and self._player is None:
                            self.open_preview(pv["idx"])
                        self._pv_toast(ev[1], 4000)
                elif kind == "reopen":
                    gone, self._zip_del = self._zip_del or (), None
                    fs = self.preview is not None and self.preview["fs"]
                    self.open_zip(ev[1], focus=next(
                        iter(self._pv_after(gone)), None))
                    self._focus_fs = fs
                elif kind == "drop":
                    if ev[1] == "open":
                        _drop_open(self, ev[2])
                    else:
                        self.take_in(ev[2], ev[3], ev[1] == "copy")
        except queue.Empty:
            pass
        except Exception:
            import traceback
            traceback.print_exc()
        if subs:                   # 자막 파일이나 음성 인식 결과가 달라졌다
            self.sub_marks.stale()
            dirty = True
        # 작업 중이거나 이미지를 끄는 중이면 끝난 뒤에 반영한다
        if self._disk and not (self._loading or self._job or self._zip_del
                               or self.preview and self.preview.get("drag")):
            ev, self._disk = self._disk, None
            try:
                self._disk_merge(ev[1])
            except Exception:
                import traceback
                traceback.print_exc()
            finally:
                ev[2].set()
        if dirty:
            try:
                self.grid.render()
            except Exception:
                import traceback
                traceback.print_exc()
            if self.preview is not None:
                try:
                    self.preview["strip"].after(60, self._draw_strip)
                except Exception:
                    pass
        # 여는 중에는 자주 본다: 첫 사진이 늦지 않게
        self.root.after(15 if self._warming or self._loading and not self.records
                        else 80, self._poll)

    def toggle_topmost(self, on=None):
        """T / 메뉴: 창을 항상 위에 두기 켜기/끄기 (이번 실행 동안만)."""
        self._topmost = (not getattr(self, "_topmost", False)) if on is None else on
        try:
            self._top_var.set(self._topmost)
        except Exception:
            pass
        try:
            self.root.attributes("-topmost", self._topmost)
        except Exception:
            pass
        msg = "항상 위 " + ("켬" if self._topmost else "끔")
        if self.preview:
            self._pv_toast(msg)
        else:
            self.status(msg)

    def _on_close(self):
        b = self._batch
        if b is not None and b.is_alive():
            if not b.stop.is_set() and not messagebox.askyesno(
                    "망고뷰", "자막을 만드는 중입니다. 그만두고 닫을까요?\n"
                    "지금까지 한 것은 남아 있어 다음에 이어서 할 수 있습니다."):
                return
            b.stop.set()
        if self._moving:           # 되돌리고 끝나기를 기다린다
            self._moving["stop"].set()
            self._moving["thread"].join(30)
        self._save_state()
        self._pos_save()
        self._awake_sync(closing=True)
        self._v_stop()
        self._vpos_save()
        if self._old_player is not None:
            self._old_player.join(2)   # 소리 장치/임시 파일 정리
        self._src_gen += 1         # 진행 중인 인덱싱/스캔 중단
        w = self._watch
        self._watch_stop()
        if w is not None:
            w.join(2)
        if self._doctor is not None:
            self._doctor.close()
        if self._cublas:
            self._cublas.stop.set()
            self._cublas.join(3)
        if b is not None:
            b.join(5)
        if self._job:              # 쓰다 만 파일을 지울 시간을 준다
            self._job["stop"].set()
            self._job["thread"].join(3)
        if self.store:
            self.store.close()
        self.root.destroy()

    def _selftest_done(self):
        self._st_done = True
        try:
            n_thumb = len(os.listdir(self.store.thumb_dir))
        except Exception:
            n_thumb = -1
        print("[selftest] records=%d view=%d thumbs=%d"
              % (len(self.records), len(self.view_recs), n_thumb))
        if self.records:
            r = self.records[0]
            print("[selftest] sample: %s %dx%d date=%s exif_tags=%d"
                  % (r.name, r.width, r.height, r.date_src or "-", len(r.exif)))
        self.root.destroy()
