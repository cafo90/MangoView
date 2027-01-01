# -*- coding: utf-8 -*-
r"""
망고뷰 (MangoView) - 이미지/동영상 뷰어
==================================
Copyright (C) 2026 sky

이 프로그램은 자유 소프트웨어입니다. GNU General Public License 버전 3에 따라 재배포하고
고칠 수 있습니다. 쓸모 있기를 바라며 배포하지만 어떤 보증도 없습니다. LICENSE 파일을 보세요.

큰 zip 파일을 풀지 않고 안에 있는 이미지들을 바로 본다.
폴더를 열면 하위 폴더까지 모든 이미지를 같은 방식으로 본다
("하위 폴더 포함"을 끄면 그 폴더에 바로 있는 것만, 하위 폴더는 맨 위에 타일로).
연 폴더에서 파일이 추가/삭제/변경되면 목록에 바로 반영한다(DirWatch).
동영상(mp4/mkv/mov/webm/avi 등)도 함께 보여 주고 미리보기에서 바로 재생한다.

원리
----
- zip 중앙 디렉터리 기반으로 각 항목의 로컬 헤더 위치에서 직접 읽기 (풀지 않고)
- 메타데이터(EXIF/XMP/크기/해상도) 멀티스레 병렬 스캔 + SQLite 캐시
  (첫 실행 후 즉시 시작, zip이 바뀌면 자동 무효화)
- 스캔이 끝난 이미지부터 바로 표시하고 나머지는 뒤에 이어 붙임
  (스캔 중에는 정렬하지 않고, 중지/이어서 스캔 가능)
- 썸네일은 libjpeg-turbo draft 디코딩으로 빠르게 생성 + 디스크 캐시
- 캐시 설정(⋯ 메뉴): 디스크/메모리 캐시의 한도(기본 1GB씩)와 위치. 설정은 cache.json에 둔다.
  한도는 쓰는 동안에도 지킨다(DiskBudget). 음성 모델과 디스크에 푼 파일은 한도에 넣지 않는다
- 파일 연결(⋯ 메뉴 > 설정): 고른 확장자를 이 사용자의 레지스트리에 등록한다(assoc). 기본 앱은 Windows가
  사용자만 고르게 하므로 Windows 설정을 열어 준다. 파일 경로로 켜면 그 폴더를 열고 파일을 크게 띄운다
- 가상 스크롤 그리드: 화면에 보이는 셀만 그려서 5만 장도 부드럽게 스크롤
- 정렬: 폴더/파일명/촬영일(EXIF)/수정일/파일크기/해상도/형식 + 반전
- 검색, 폴더 필터, '필터 ▾'(종류/해상도/길이/카메라/날짜), 더블클릭 미리보기(같은 창에 한 겹 오버레이, Esc/닫기로 그리드 복귀)
- 최근 연 zip 20개 + 즐겨찾기 메뉴(툴바 "최근 ▾")
- 다중 선택(Ctrl/Shift+클릭) 후 선택 삭제, 썸네일 크기 200~640픽셀 선택
- 창에 끌어 놓기(DropTarget): 키 없이 놓으면 열기(zip/폴더, 이미지 파일은 그 폴더를 열고 크게 보기),
  Shift를 누른 채 놓으면 보고 있는 폴더로 이동, Ctrl은 복사(폴더를 열었을 때만)
- 동영상: PyAV(FFmpeg 내장)로 썸네일/재생, 소리는 Windows waveOut으로 출력
  (zip 속 무압축 항목은 풀지 않고 재생, 압축된 항목만 재생 동안 임시 파일 사용)
  푸는 일은 기본이 CPU이고, ⋯ 메뉴나 재생 중 우클릭의 "비디오카드로 동영상 재생"을 켜면
  비디오카드(cuda, 없으면 d3d11va)가 한다. 비디오카드가 못 푸는 영상은 CPU로 재생한다
  재생 막대에 마우스를 올리면 그 시각의 장면을 보여 주고, Ctrl+S로 지금 장면을 저장한다
- 자막: 같은 이름의 SRT/SMI/ASS/VTT 파일(폴더, zip 속)과 영상에 든 글자 자막
  (S 켜기/끄기, [ ] 싱크, 크게 보기 위 바의 "자막 ▾"에서 선택/크기/인코딩)
- 음성 인식 자막: faster-whisper로 재생 위치보다 앞을 미리 알아듣는다(이 PC 안에서만).
  GPU를 쓰려면 cuBLAS가 필요하다: 이 파일(exe) 옆의 cublas 폴더에 cublas64_12.dll과
  cublasLt64_12.dll을 두거나 pip의 nvidia-cublas-cu12. 없거나 메모리가 모자라면 CPU.
  음성 인식 부품(ctranslate2)은 처음 쓸 때 PyPI에서 받아 %LOCALAPPDATA%\MangoView의
  speechlib에 둔다. 모델은 처음 한 번 받아 캐시 위치(기본 %LOCALAPPDATA%\MangoView)의 whisper에,
  결과는 speech에 둔다
- 망고뷰 정보(⋯ 메뉴): 버전, 라이선스, 소스 주소
- PC 진단(⋯ 메뉴): GPU/cuBLAS/모델 등을 확인하고, 없는 것을 받고, 음성 인식 속도를 재서
  이 PC에 맞는 설정을 tune.json에 둔다. cuBLAS는 NVIDIA 공식 패키지(PyPI)에서 받는다
- 자막 번역: amperite(기본 127.0.0.1:8080)가 켜져 있으면 외국어 자막을 한국어로.
  꺼져 있으면 원문을 보여 준다(켜지는 않음). 번역은 trans에 둔다.
  서버 주소는 PC 진단이나 "자막 ▾ > 한국어로 번역"에서 바꾸고 trans.json에 둔다
- 음성 모델(Whisper 정확한/가벼운, TinyASR)은 자막 메뉴의 "음성 인식 모델"이나 PC 진단의
  "음성 모델" 줄에서 언제든 바꾼다. TinyASR은 CPU만 쓰는 작은 모델로, 공식 WebAssembly 파일을
  wasmtime으로 돌린다. 둘 다 처음 쓸 때 받는다(약 155MB). 이미 알아들은 결과는 그대로 두고,
  "이 동영상 다시 인식"을 누르면 지금 모델로 새로 한다
- 자막 한꺼번에 만들기(⋯ 메뉴, 우클릭): 고른 동영상을 차례로 인식/번역해 저장해 둔다
- 목록에서 동영상 가운데의 재생 버튼을 누르면 바로 재생, 버튼 밖을 누르면 선택
- 자막이 있는 동영상은 목록의 썸네일 왼쪽 아래에 표시: "자막"(자막 파일이나 영상에 든 글자 자막),
  "AI 자막"(끝까지 해 둔 음성 인식). 표시가 없으면 자막이 없는 것이고, 툴팁에 자세히 나온다.
  자막을 만드는 동안은 그 자리에 "음성 인식 45%", "번역 30%", "자막 대기"를 보이고,
  목록 위의 줄에 전체 진행률과 남은 시간을, 크게 보기에서는 아래 바에 짧게 보인다
- 대사 검색(Ctrl+Shift+F): 저장해 둔 음성 인식/번역 결과와 자막 파일에서 찾아 그 장면으로 간다
- 대사 목록(크게 보기에서 D 또는 "목록" 버튼): 지금 동영상의 자막 전체를 오른쪽에 보기.
  영상은 남은 자리에 맞춘다(_pv_area). 지금 대사를 따라가고, 누르면 그 대사로 간다. 휠로 훑으면 마우스가 목록을 벗어날 때까지
  따라가지 않는다(누르려는 줄이 움직이지 않게).
  영상에 든 자막은 목록을 켰을 때 뒤에서 끝까지 읽고(SubScan), 음성 인식은 알아들은 데까지 나온다
- 형식: JPG/PNG/GIF/WebP/BMP/TIFF/AVIF, 카메라 RAW(rawpy), HEIC(pillow-heif),
  JXL(pillow-jxl-plugin). 괄호 안 패키지가 없으면 그 형식만 빠진다
- 크게 보기: Ctrl+휠 확대, 끌어서 이동, 1/0 또는 더블클릭 100%/맞춤, R/H 회전/반전
  (보기용, 파일은 그대로), 움직이는 GIF/WebP 재생, F5 슬라이드쇼, F/Enter 전체화면,
  크기 맞춤(위 바의 "화면 맞춤 ▾", 우클릭, Z/W/A): 화면/폭/높이/꽉 채우기/원래 크기.
  다음 파일에도 그대로 쓰고 사진과 동영상을 따로 기억한다. 폭 맞춤한 긴 사진은 휠로 스크롤,
  J/K/L 10초 이동/재생, 숫자 키로 동영상 위치, T 항상 위
  (전체 단축키는 크게 보기에서 ? 또는 F1, 정의는 App.PV_KEYS)
  한글 입력 상태에서도 글자 단축키가 듣도록 입력칸이 아닌 곳에서는 입력기를 뗀다(ime_guard)
- 목록: Ctrl+A 모두 선택, Home/End, Ctrl+휠·Ctrl+ +/− 썸네일 크기,
  T 항상 위(⋯ 메뉴와 우클릭 메뉴에도 있음, 한 번 더 누르면 꺼짐)
- 폴더 안의 zip 파일은 목록 맨 위에 큰 아이콘으로: 두 번 누르거나 Enter로 열고,
  연 zip에서는 맨 위 "폴더로 돌아가기" 아이콘으로 돌아온다.
  "하위 폴더 포함"을 끄면 바로 아래 폴더도 같은 방식으로 보이고 들어갔다 나올 수 있다.
  상위 폴더로: 위의 "↑ 상위 폴더" 버튼, Backspace, Alt+↑, 마우스 뒤로 버튼(App.go_up).
  크게 보기에서는 같은 조작으로 목록에 돌아온다(동영상의 Alt+↑는 자막 위치).
  돌아가면 들어갔던 폴더(zip)가 골라져 있고, 타일도 화살표 키로 옮겨 다닌다
- 목록의 사진/동영상/zip에 마우스를 올려 두면 툴팁으로 파일 위치와 정보
- 크게 보기에서 Tab(또는 I)이나 "정보" 버튼: 파일 정보를 그림 위에 반투명하게 겹쳐 보기
- 목록에서 하나 또는 선택한 여러 개를 탐색기 등으로 끌어 놓으면 파일 이동(Ctrl은 복사).
  폴더로 열었을 때만 된다. zip 속 파일은 내보내기로. 놓는 탐색기 폴더에 같은 이름이 있으면
  같은 파일인지 비교해 보여 주고 다른 이름으로 저장/덮어쓰기/건너뛰기를 고른다(ClashDialog)
- 원격 연결(⋯ 메뉴): WebDAV, FTP/FTPS, SFTP의 폴더와 zip을 받지 않고 바로 본다(mango/mvremote.py).
  읽기 전용이라 삭제, 이동은 안 되고 내보내기로 저장한다. 바뀐 것은 새로고침(Ctrl+R)으로 반영한다.
  연결 정보는 remotes.json에, 비밀번호는 Windows 암호화로 둔다
- 우클릭 메뉴: 복사(Ctrl+C), 탐색기에서 보기, 선택한 것만 내보내기(Ctrl+E)
- 삭제(Del): zip은 안에서 제거, 폴더는 휴지통으로
- 똑같은 파일/비슷한 사진 찾기(⋯ 메뉴, 비슷한 사진은 numpy 필요)
- zip/폴더마다 마지막으로 보던 위치를 기억, 동영상은 보던 곳부터 이어 본다(0 처음부터)
- 다크 타이틀바/아이콘, 매스너리 카드 그리드
- "디스크에 풀기" 버튼으로 전체 압축풀기(2차 이후 NTFS 직접 읽기)도 가능

파일
----
이 파일은 시작점(명령줄, 창 만들기)이고 나머지는 mango 폴더에 있다. 아래로 갈수록 위의 것을 쓴다.
- 바탕: config(설정, 캐시 위치), formats(파일 형식), sources(경로), mvremote(원격 연결), records(항목), theme, util, winapi,
  assoc(파일 연결)
- 읽기: zipio, images(사진), subs(자막 파일), store(캐시), video, thumbs, scan, index(목록, 폴더 감시),
  similar(중복), fileops(복사, 휴지통)
- 자막 만들기: speech(음성 모델), tinyasr, tune, speechjob, translate, names(이름 번역), subjobs, diag(진단), player
- 화면: widgets, thumbserv, grid(목록), filters, ime, dragdrop, window, dialogs, remotedlg, info
- 앱: app(App 본체)과 기능별로 나눈 app_*.py. App은 이것들을 모두 물려받은 클래스 하나라서
  어느 파일에서든 self로 서로 부른다
- 실행 중에 바뀌는 값(config.CACHE_ROOT, formats.av, translate.LLM_ADDR, winapi._DND_PROC_CB)은
  from으로 가져오지 말고 모듈로 읽는다. from으로 가져오면 처음 값에 머문다

실행
----
  python mangoview.py [zip 또는 폴더]  # 기본: 이 폴더의 image.zip
  python mangoview.py --smoke 3000   # 스캔 속도/분포 테스트
  python mangoview.py --selftest     # 전체 UI 1회 실행 테스트
  python mangoview.py --doctor 결과.txt [--fix]   # 창 없이 PC 진단 (--fix: 받기와 최적 설정까지)
"""
from __future__ import annotations

import argparse
import ctypes
import os
import random
import sys
import time

import tkinter as tk

from mango.app import App
from mango.assoc import split_target
from mango.config import _load_json, APP_DIR, APP_NAME, DEFAULT_ZIP, RECENT_FILE, STATE_FILE
from mango.diag import diag_text, diagnose
from mango.dragdrop import _dnd_keepalive, _dnd_selftest, _dnd_walk
from mango.ime import ImeInline
from mango.index import index_source
from mango.scan import scan_entries
from mango.sources import src_abs, src_label
from mango.speech import CublasFetch, find_cublas, gpu_info, speech_available
from mango.store import MetaStore
from mango.theme import L_BG
from mango.thumbs import make_thumb
from mango.tune import bench_child, ModelTask, Tuner
from mango.widgets import dpx
from mango.winapi import ime_guard
from mango.window import _win_chrome


# ---------------------------------------------------------------- smoke test

def smoke(path: str, n: int, workers: int):
    print("== smoke test: %s ==" % path)
    t0 = time.time()
    entries = index_source(path)
    t1 = time.time()
    print("[index] 이미지/동영상 %d개, %.2f초" % (len(entries), t1 - t0))
    rng = random.Random(42)
    subset = rng.sample(entries, min(n, len(entries)))
    tmpdir = os.path.join(APP_DIR, "smoke_w%d" % workers)
    os.makedirs(tmpdir, exist_ok=True)
    store = MetaStore(path, dir_override=tmpdir)
    store.wipe()
    t0 = time.time()
    scan_entries(path, subset, workers, store)
    t1 = time.time()
    rows = store.load_all()
    with_date = sum(1 for r in rows if r.date_ts)
    with_exif = sum(1 for r in rows if r.exif)
    dims = sum(1 for r in rows if r.width)
    rate = len(subset) / max(0.001, t1 - t0)
    print("[scan] %d개 / %.2f초 = %.0f개초 -> 전체 %d개 예상 %.0f초"
          % (len(subset), t1 - t0, rate, len(entries), len(entries) / rate))
    print("[stats] 해상도 %d/%d, 촬영일 %d/%d, EXIF %d/%d"
          % (dims, len(rows), with_date, len(rows), with_exif, len(rows)))
    for r in rows[:4]:
        print("   샘플:", r.name, "%dx%d" % (r.width, r.height), r.date_src or "-",
              sorted(r.exif)[:5])
    t0 = time.time()
    for r in rows[:5]:
        data = make_thumb(r, path, store, 200)
        print("[thumb] %s -> %d bytes, %.2f초(누적)" % (r.fname[:36], len(data), time.time() - t0))
    store.close()


# ---------------------------------------------------------------- main

def _dpi_shim():
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def main():
    ap = argparse.ArgumentParser(description="망고뷰 - 폴더와 zip 속 이미지/동영상 보기")
    ap.add_argument("zip", nargs="?", default=None,
                    help="열 zip, 폴더, 사진이나 동영상 (생략 시 마지막에 열었던 것)")
    ap.add_argument("--workers", type=int, default=0, help="스캔 스레드 수(기본: 자동)")
    ap.add_argument("--thumb", type=int, default=300, help="썸네일 픽셀(기본 300)")
    ap.add_argument("--smoke", type=int, default=0, metavar="N", help="N개만 스캔하고 종료")
    ap.add_argument("--selftest", action="store_true", help="전체 UI 1회 실행 후 종료")
    ap.add_argument("--doctor", metavar="FILE", help="PC 진단 결과를 파일에 쓰고 종료")
    ap.add_argument("--fix", action="store_true",
                    help="--doctor와 함께: 없는 것을 받고 최적 설정도 찾는다")
    ap.add_argument("--bench", nargs=2, help=argparse.SUPPRESS)      # Tuner가 쓴다
    args = ap.parse_args()
    if args.bench:
        bench_child(*args.bench)
        return
    if args.doctor:
        tasks = []
        if args.fix:
            if gpu_info() and not find_cublas():
                tasks.append(CublasFetch())
            if speech_available():
                tasks += [ModelTask(), Tuner()]
        for t in tasks:
            t.run()
        with open(args.doctor, "w", encoding="utf-8") as f:
            f.write(diag_text(diagnose()) + "\n" + "".join(
                "실패: %s\n" % t.error for t in tasks if t.error))
        return
    args.focus = None              # 켜자마자 크게 띄울 파일 (탐색기에서 더블클릭한 것)
    if args.zip:
        path, args.focus = split_target(src_abs(args.zip))
    else:
        # 인자 없이 실행: 가장 마지막에 열었던 zip 자동 열기
        rec = _load_json(RECENT_FILE, [])
        path = rec[0] if rec and isinstance(rec[0], str) else ""
        if not path and os.path.isfile(DEFAULT_ZIP):
            path = DEFAULT_ZIP
    if args.smoke:
        smoke(path, args.smoke, args.workers or 8)
        return
    _dpi_shim()
    root = tk.Tk()
    root.configure(bg=L_BG)
    ime_guard(root)
    root.title("%s - %s" % (APP_NAME, src_label(path))
               if path else APP_NAME)
    root.geometry("%dx%d" % (min(dpx(root, 1440), root.winfo_screenwidth() - 80),
                             min(dpx(root, 920), root.winfo_screenheight() - 160)))
    root.minsize(900, 560)
    st = _load_json(STATE_FILE, {})
    if st.get("geom"):
        try:
            root.geometry(st["geom"])
        except Exception:
            pass
    root.after(250, lambda: _win_chrome(root, root.title(), icon=True))
    app = App(root, path, args)
    app.ime = ImeInline(root, app)
    # 창 매핑 후 모든 창에 드롭 수신 설치 + 새로 생기는 창까지 주기 설치
    root.after(300, lambda: _dnd_walk(root, app))
    root.after(2500, _dnd_keepalive, root, app)
    if "IV_DNDTEST" in os.environ:
        root.after(1800, lambda: _dnd_selftest(root, app))
    try:
        root.update()              # 창부터 그리고, 오래 걸리는 준비는 그 뒤에
        app.boot()
    except tk.TclError:            # 그 사이 창을 닫음
        return
    root.mainloop()


if __name__ == "__main__":
    main()
