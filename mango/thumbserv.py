# -*- coding: utf-8 -*-
"""썸네일 워커, 목록에서 바로 재생, 사진 메모리 캐시."""
from __future__ import annotations

import io
import os
import queue
import threading
import time
from collections import OrderedDict

from PIL import Image, ImageColor, ImageDraw, ImageTk

from . import mvremote
from .config import dbg
from .store import thumb_path
from .theme import ACC, PV_BG
from .thumbs import make_thumb, save_thumb
from .video import _video_dur, _video_stream, frame_image, open_video
from .widgets import _hex_rgb, round_image
from .zipio import needs_extract


# ---------------------------------------------------------------- 사진 LRU

class PhotoLRU:
    """ThumbService가 만든 JPEG 바이트 -> ImageTk.PhotoImage 변환 캐시.
    r>0 이면 모서리를 둥글게(배경색 bg로 안티에일리어싱 합성) 만든다."""
    def __init__(self, cap: int = 700):
        self.cap = cap
        self.cap_bytes = 256 << 20     # App._mem_apply가 정한다
        self.d: "OrderedDict[str, ImageTk.PhotoImage]" = OrderedDict()
        self.inuse: set = set()

    def mark_inuse(self, keys):
        self.inuse = set(keys)

    def get(self, key, data: bytes, r: int = 0, bg: str | None = None,
            corners=(True, True, True, True)):
        ph = self.d.get(key)
        if ph is not None:
            self.d.move_to_end(key)
            return ph
        try:
            im = Image.open(io.BytesIO(data))
            if r and bg:
                im = round_image(im, r, bg, corners)
            ph = ImageTk.PhotoImage(im)
        except Exception:
            return None
        self.d[key] = ph
        self.trim()
        return ph

    def trim(self):
        size = sum(p.width() * p.height() * 4 for p in self.d.values())
        while len(self.d) > self.cap or size > self.cap_bytes:
            victim = None
            for k in self.d:
                if k not in self.inuse:
                    victim = k
                    break
            if victim is None:
                break
            p = self.d.pop(victim)
            size -= p.width() * p.height() * 4


# ---------------------------------------------------------------- 썸네일 워커

class ThumbService:
    """백그라운드 3개 워커가 썸네일을 만들어 디스크에 캐싱하고 결과를 이벤트 큐로 보낸다.
    압축을 풀어야 하는 동영상은 전용 워커 하나가 맡아 이미지 썸네일을 막지 않는다."""
    def __init__(self, app):
        self.app = app
        self.q: "queue.Queue" = queue.Queue()
        self.lock = threading.Lock()
        self.pending: set = set()
        self.failed: set = set()
        self.slow_q: "queue.Queue" = queue.Queue()
        for q in (self.q, self.q, self.q, self.slow_q):
            threading.Thread(target=self._loop, args=(q,), daemon=True).start()

    def _key(self, rec, wh) -> tuple:
        return (rec.name, wh)

    def request(self, rec, wh):
        k = self._key(rec, wh)
        with self.lock:
            if k in self.pending or k in self.failed:
                return
            self.pending.add(k)
        q = self.slow_q if needs_extract(rec, self.app.extracted) else self.q
        q.put((rec, k, self.app._src_gen))

    def fail(self, key):
        with self.lock:
            self.failed.add(key)

    def again(self, key):
        with self.lock:
            self.failed.discard(key)

    def reset(self):
        """다른 zip/폴더로 전환: 같은 상대 경로의 이전 결과가 섞이지 않게 비운다."""
        with self.lock:
            self.pending.clear()
            self.failed.clear()

    def release(self, key):
        with self.lock:
            self.pending.discard(key)

    def _loop(self, q):
        while True:
            try:
                item = q.get()
                if item is None:
                    return
                rec, k, gen = item
                wh = k[1]
                src, store = self.app.zip_path, self.app.store
                exdir = self.app.extract_dir if self.app.extracted else None
                if gen != self.app._src_gen:   # 전환 전 요청 (gen은 마지막에 확인)
                    continue
                try:
                    p = thumb_path(store, rec, wh)
                    if os.path.isfile(p):
                        with open(p, "rb") as f:
                            data = f.read()
                        try:   # 최근 사용 표시 (용량 초과 시 오래 안 본 것부터 정리)
                            os.utime(p, None)
                        except OSError:
                            pass
                    else:
                        data = make_thumb(rec, src, store, wh, exdir,
                                          lambda: gen != self.app._src_gen)
                        if gen == self.app._src_gen:
                            save_thumb(p, data)
                except mvremote.NetError:
                    data = False           # 파일 탓이 아니다: 잠시 뒤에 다시 해 본다
                except Exception:
                    data = None
                self.app.events.put(("thumb", k, data, gen,
                                     (rec.size, rec.mtime)))
            except Exception:
                import traceback
                traceback.print_exc()


_PLAY_ICONS: dict = {}


def play_icon(d: int, hot=False):
    """카드 가운데의 재생 버튼: 반투명 원 + 흰 삼각형 (부드러운 가장자리, 크기별 캐시).
    hot: 마우스가 버튼 위에 있을 때."""
    ph = _PLAY_ICONS.get((d, hot))
    if ph is None:
        k = 4                      # 크게 그려 줄여서 가장자리를 부드럽게
        D = d * k
        im = Image.new("RGBA", (D, D), (0, 0, 0, 0))
        dr = ImageDraw.Draw(im)
        dr.ellipse((0, 0, D - 1, D - 1), fill=ImageColor.getrgb(ACC) + (235,) if hot else (14, 15, 18, 150),
                   outline=(255, 255, 255, 210), width=max(k, D // 22))
        t = D * 0.30               # 삼각형은 무게중심이 가운데 오게 조금 오른쪽으로
        cx, cy = D * 0.535, D / 2.0
        dr.polygon([(cx - t * 0.75, cy - t), (cx - t * 0.75, cy + t), (cx + t, cy)],
                   fill=(255, 255, 255, 240))
        ph = _PLAY_ICONS[d, hot] = ImageTk.PhotoImage(im.resize((d, d), Image.LANCZOS))
    return ph


class HoverPlay:
    """목록에서 마우스를 올린 동영상을 카드 자리에서 소리 없이 재생한다.
    백그라운드 스레드가 프레임을 카드 크기로 만들어 넘기고, 화면 쪽은 시간에 맞춰 붙인다.
    10% 지점부터 재생하고 끝나면 거기로 돌아가 되풀이한다."""
    QMAX = 6

    def __init__(self, idx, rec, box, src, exdir, r, bg):
        self.idx, self.rec, self.box = idx, rec, box
        self.src, self.exdir, self.r, self.bg = src, exdir, r, bg
        self.stop = threading.Event()
        self.q: "queue.Queue" = queue.Queue(maxsize=self.QMAX)
        self.failed = False
        self.photo = None          # 지금 보여 주는 프레임 (ImageTk.PhotoImage)
        self.item = None           # 캔버스 이미지 항목
        self._next = None          # 받아 두었지만 아직 보여 줄 때가 아닌 프레임
        self._base = None          # (벽시계, pts): 이 pts를 이 시각에 보여 준다
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _put(self, item):
        while not self.stop.is_set():
            try:
                self.q.put(item, timeout=0.1)
                return True
            except queue.Full:
                pass
        return False

    def _frame(self, f):
        bw, bh = self.box
        rot = f.rotation
        w, h = (f.height, f.width) if rot % 180 else (f.width, f.height)
        sc = min(bw / float(w), bh / float(h))
        im = frame_image(f, (max(2, w * sc), max(2, h * sc)), rot)
        if im.size != (bw, bh):    # 칸과 비율이 다르면 가운데에 (썸네일과 같게)
            base = Image.new("RGB", (bw, bh), _hex_rgb(PV_BG))
            base.paste(im, ((bw - im.width) // 2, (bh - im.height) // 2))
            im = base
        return round_image(im, self.r, self.bg, (True, True, False, False))

    def _run(self):
        done = None
        try:
            c, done = open_video(self.rec, self.src, self.exdir, self.stop.is_set)
            vs = _video_stream(c)
            vs.thread_type = "AUTO"
            dur = _video_dur(c, vs)
            t0 = (c.start_time or 0) + (int(dur * 0.1 * 1e6) if dur > 4 else 0)
            tb = float(vs.time_base) if vs.time_base else 0.0
            fps = float(vs.average_rate or 30) or 30.0
            while not self.stop.is_set():
                try:
                    c.seek(t0)
                except Exception:
                    c.seek(c.start_time or 0)
                n, last = 0, -1.0
                for f in c.decode(vs):
                    if self.stop.is_set():
                        return
                    pts = f.pts * tb if (f.pts is not None and tb) else last + 1.0 / fps
                    if pts <= last:        # 순서가 어긋난 프레임은 건너뜀
                        continue
                    # 화면에 30장/초보다 많이는 못 보여 주므로 미리 덜어 낸다
                    if n and pts - last < 1.0 / 31:
                        continue
                    last = pts
                    if not self._put((pts, self._frame(f))):
                        return
                    n += 1
                if not n:
                    break
                if not self._put(None):    # 처음으로 돌아감: 시계를 다시 맞추게
                    return
        except Exception as exc:
            if not self.stop.is_set():
                dbg("hover play FAIL %s: %s" % (self.rec.name, exc))
                self.failed = True
        finally:
            if done:
                try:
                    done()
                except Exception:
                    pass

    def tick(self):
        """보여 줄 때가 된 프레임이 있으면 PIL 이미지로 돌려준다 (없으면 None)."""
        now = time.monotonic()
        out = None
        while True:
            if self._next is None:
                try:
                    self._next = self.q.get_nowait()
                except queue.Empty:
                    return out
                if self._next is None:     # 되풀이 표시
                    self._base = None
                    continue
            pts, im = self._next
            if self._base is None:
                self._base = (now, pts)
            due = self._base[0] + (pts - self._base[1])
            if due > now:
                return out
            if now - due > 0.25:           # 디코딩이 늦으면 시계를 늦춰 따라간다
                self._base = (now, pts)
            out, self._next = im, None

    def close(self, wait=0.0):
        self.stop.set()
        if wait:
            self.thread.join(wait)
