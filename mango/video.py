# -*- coding: utf-8 -*-
"""동영상 열기, 썸네일, 소리 출력."""
from __future__ import annotations

import ctypes
import io
import os
import shutil
import tempfile
import threading
import time
from datetime import datetime

from PIL import Image

from . import config, formats, mvremote
from .config import dbg
from .formats import DIR_CTYPE, VIDEO_HEAD
from .images import clean_title
from .sources import src_join, src_open
from .store import DISK, thumb_path
from .subs import sub_lang, SUB_TEXT_CODECS
from .theme import PV_BG
from .util import _unlink, fmt_bytes, safe_name
from .zipio import copy_entry, needs_extract, read_head, ZipWindow


# ---- 비디오카드로 동영상 풀기 (재생할 때만. 크기/색 바꾸기와 그리기는 그대로 CPU)
HW_DEVS = ("cuda", "d3d11va")    # NVIDIA 전용이 더 빠르고, 없으면 Windows 공통 방식
_HW = {"lock": threading.Lock()}


def hw_device():
    """쓸 수 있는 비디오카드 방식의 이름, 없으면 None (한 번만 확인한다)."""
    with _HW["lock"]:
        if "dev" not in _HW:
            _HW["dev"] = None
            for dev in HW_DEVS:
                try:
                    from av.codec.hwaccel import HWAccel
                    HWAccel(dev).create(formats.av.Codec("h264", "r"))
                    _HW["dev"] = dev
                    break
                except Exception as exc:
                    dbg("hw %s FAIL %s" % (dev, exc))
            dbg("hw device: %s" % _HW["dev"])
        return _HW["dev"]


def av_open(f, gpu=False):
    """av.open. gpu면 비디오카드로 풀게 하고, 그렇게 열 수 없으면 CPU로 연다."""
    dev = hw_device() if gpu else None
    if dev:
        try:
            from av.codec.hwaccel import HWAccel
            return formats.av.open(f, hwaccel=HWAccel(dev))
        except Exception as exc:
            dbg("hw open FAIL %s" % exc)
            if hasattr(f, "seek"):
                f.seek(0)
    return formats.av.open(f)


def open_video(rec, src, extract_dir=None, stop=None, prog=None, gpu=False, prio=False):
    """동영상을 연다 -> (av 컨테이너, 정리 함수). gpu: 비디오카드로 푼다.
    압축된 zip 항목만 임시 파일로 풀고, 정리 함수가 그 파일을 지운다."""
    if rec.ctype == DIR_CTYPE:
        if not mvremote.is_remote(src):
            c = av_open(os.path.join(src, rec.name), gpu)
            return c, c.close
        win = src_open(src_join(src, rec.name), stop, prio)
    if extract_dir:
        base = os.path.join(extract_dir, safe_name(rec.folder)) if rec.folder else extract_dir
        p = os.path.join(base, safe_name(rec.fname))
        if os.path.isfile(p) and os.path.getsize(p) == rec.size:
            c = av_open(p, gpu)
            return c, c.close
    if rec.ctype == 0:
        win = ZipWindow(src, rec.hoff, rec.size, stop, prio)
    if rec.ctype in (DIR_CTYPE, 0):
        try:
            c = av_open(win, gpu)
        except BaseException:
            win.close()
            raise

        def done():
            c.close()
            win.close()
        return c, done
    os.makedirs(config.VIDEO_TMP, exist_ok=True)
    if shutil.disk_usage(config.VIDEO_TMP).free < rec.size + 512 * 2 ** 20:
        raise OSError("압축을 풀 디스크 공간이 부족합니다 (%s 필요)" % fmt_bytes(rec.size))
    fd, tmp = tempfile.mkstemp(suffix=rec.ext, dir=config.VIDEO_TMP)
    try:
        with os.fdopen(fd, "wb") as out, src_open(src, stop, prio) as fp:
            copy_entry(fp, rec, out, stop, prog)
        c = av_open(tmp, gpu)
    except BaseException:
        _unlink(tmp)
        raise

    def done_tmp():
        c.close()
        _unlink(tmp)
    return c, done_tmp


def video_tmp_cleanup():
    """비정상 종료로 남은 임시 동영상 삭제 (다른 창이 쓰는 파일은 잠겨 있어 남는다)."""
    try:
        for fn in os.listdir(config.VIDEO_TMP):
            p = os.path.join(config.VIDEO_TMP, fn)
            if time.time() - os.path.getmtime(p) > 3600:
                _unlink(p)
    except OSError:
        pass


# TS처럼 색인이 없는 파일은 부탁한 곳보다 뒤의 키프레임으로 갈 때가 있다.
# 그러면 이만큼씩(초) 앞에서부터 다시 찾는다
SEEK_BACK = (3.0, 12.0, 40.0)


def _video_stream(c):
    vs = c.streams.best("video")
    if vs is None:
        raise ValueError("영상 트랙이 없습니다")
    return vs


def _video_dur(c, vs) -> float:
    if c.duration and c.duration > 0:
        return c.duration / 1e6
    if vs.duration and vs.time_base:
        return float(vs.duration * vs.time_base)
    return 0.0


def _disp_size(vs, w, h, rot):
    """비정사각 픽셀과 회전을 반영한 실제 표시 크기."""
    try:
        sar = float(vs.sample_aspect_ratio or 1)
    except Exception:
        sar = 1.0
    if sar > 0 and abs(sar - 1) > 0.001:
        w = max(1, int(round(w * sar)))
    return (h, w) if rot % 180 else (w, h)


def frame_image(f, size, rot=0):
    """디코딩된 프레임 -> 표시 크기(회전 적용 후)의 RGB 이미지."""
    w, h = max(2, int(size[0])), max(2, int(size[1]))
    if rot % 180:
        w, h = h, w
    kw = {}
    if f.colorspace == 2 and f.height >= 720:    # 색공간 미표기 HD는 BT.709
        kw["src_colorspace"] = "ITU709"
    # 장면마다 코어 수만큼 스레드를 새로 만들지 않게 (4K 크기로 그릴 때만 넉넉히)
    g = f.reformat(width=w, height=h, format="rgb24", interpolation="BILINEAR",
                   threads=4 if w * h < 4500000 else 8, **kw)
    p = g.planes[0]            # to_image는 PyAV 버전에 따라 한 번 더 복사해 두 배 느리다
    im = Image.frombuffer("RGB", (g.width, g.height), p, "raw", "RGB", p.line_size, 1)
    op = {90: Image.Transpose.ROTATE_90, 180: Image.Transpose.ROTATE_180,
          270: Image.Transpose.ROTATE_270}.get(rot % 360)
    return im.transpose(op) if op is not None else im


def _video_date(*metas):
    """촬영 시각(UTC creation_time) -> timestamp. 1904/1970 같은 빈 값은 무시."""
    for md in metas:
        s = md.get("com.apple.quicktime.creationdate") or md.get("creation_time")
        if not s:
            continue
        try:
            dt = datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
            if dt.year >= 1980:
                return dt.timestamp()
        except (ValueError, OSError, OverflowError):
            pass
    return None


def probe_container(c) -> dict:
    res = {"width": 0, "height": 0, "date_ts": None, "date_src": "", "exif": {}}
    vs = _video_stream(c)
    cc = vs.codec_context
    e = res["exif"]
    dur = _video_dur(c, vs)
    if dur:
        e["duration"] = round(dur, 3)
    e["vcodec"] = cc.name
    if vs.average_rate:
        e["fps"] = round(float(vs.average_rate), 3)
    aus = c.streams.best("audio")
    if aus is not None:
        e["acodec"] = aus.codec_context.name
    subs = []                    # 영상에 든 자막: 언어, 그림 자막이면 "그림"
    for st in c.streams.subtitles:
        try:
            subs.append(sub_lang(st.language) or st.language or "?"
                        if st.codec_context.name in SUB_TEXT_CODECS else "그림")
        except Exception as exc:
            dbg("sub probe FAIL %s" % exc)
    if subs:
        e["subs"] = subs
    md = c.metadata or {}
    t = clean_title(md.get("title") or md.get("TITLE") or "")
    if t:
        e["title"] = t
    res["date_ts"] = _video_date(c.metadata, vs.metadata)
    if res["date_ts"]:
        res["date_src"] = "영상"
    w, h, rot = cc.width, cc.height, 0
    try:                         # 회전 정보는 프레임에만 있다
        f = next(c.decode(vs))
        w, h, rot = f.width, f.height, f.rotation
    except Exception:
        pass
    if w and h:
        res["width"], res["height"] = _disp_size(vs, w, h, rot)
    return res


def probe_video(src, e) -> dict:
    """동영상 크기/길이/코덱. 압축된 zip 항목은 앞부분만 풀어 읽는다(실패하면 빈 값)."""
    try:
        if e.ctype in (DIR_CTYPE, 0):
            c, done = open_video(e, src)
        else:
            with src_open(src) as fp:
                c = formats.av.open(io.BytesIO(read_head(fp, e.hoff, e.csize, e.ctype,
                                                 VIDEO_HEAD)))
            done = c.close
        try:
            return probe_container(c)
        finally:
            done()
    except mvremote.NetError:
        raise                      # 파일 탓이 아니다: 모르는 채로 저장하지 않는다
    except Exception as exc:
        dbg("probe_video FAIL %s: %s" % (e.name, exc))
        return {"width": 0, "height": 0, "date_ts": None, "date_src": "", "exif": {}}


def video_thumb_image(rec, src, extract_dir, box, stop=None):
    """10% 지점의 키프레임(첫 장면은 검은 화면인 경우가 많음)을 box에 맞춰 만든다."""
    c, done = open_video(rec, src, extract_dir, stop)
    try:
        vs = _video_stream(c)
        dur = _video_dur(c, vs)
        f = None
        if dur > 1:
            try:
                c.seek(int(dur * 0.1 * 1e6) + (c.start_time or 0))
                f = next(c.decode(vs), None)
            except Exception:
                f = None
            if f is None:
                c.seek(c.start_time or 0)
        if f is None:
            f = next(c.decode(vs))
        w, h = _disp_size(vs, f.width, f.height, f.rotation)
        bw, bh = max(8, box[0]), max(8, box[1])
        sc = min(bw / float(w), bh / float(h))
        return frame_image(f, (w * sc, h * sc), f.rotation)
    finally:
        done()


def make_video_thumb(rec, src, store, box, extract_dir, stop=None) -> bytes:
    if needs_extract(rec, bool(extract_dir)):
        # 영상을 통째로 풀어야 하므로 한 번만 풀고, 크기별 썸네일은 이 원본에서 만든다
        base = thumb_path(store, rec, "base")
        if not os.path.isfile(base):
            im = video_thumb_image(rec, src, None, (640, 640), stop)
            im.save(base + ".tmp", "JPEG", quality=90)
            os.replace(base + ".tmp", base)
            DISK.add(os.path.getsize(base))
        with Image.open(base) as im:
            im.load()
        im.thumbnail((max(8, box[0]), max(8, box[1])), Image.LANCZOS)
    else:
        im = video_thumb_image(rec, src, extract_dir, box, stop)
    if not rec.width and box[0] > 64:    # 크기를 모른 채 잡은 정사각 칸을 채움
        bg = Image.new("RGB", (box[0], box[1]), PV_BG)
        bg.paste(im, ((box[0] - im.width) // 2, (box[1] - im.height) // 2))
        im = bg
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=82)
    return buf.getvalue()


class _WaveFmt(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("tag", ctypes.c_ushort), ("ch", ctypes.c_ushort),
                ("rate", ctypes.c_uint), ("bps", ctypes.c_uint),
                ("align", ctypes.c_ushort), ("bits", ctypes.c_ushort),
                ("cb", ctypes.c_ushort)]


class _WaveHdr(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("len", ctypes.c_uint),
                ("rec", ctypes.c_uint), ("user", ctypes.c_void_p),
                ("flags", ctypes.c_uint), ("loops", ctypes.c_uint),
                ("next", ctypes.c_void_p), ("res", ctypes.c_void_p)]


class _MMTime(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint), ("val", ctypes.c_uint),
                ("pad", ctypes.c_uint)]


class AudioConv:
    """소리를 정한 형식으로 바꾼다. av.AudioResampler는 하나마다 코어 수만큼 스레드를 만들고
    버린 뒤에도 한동안 남아(탐색할 때마다 쌓임), 스레드를 만들지 않게 직접 꾸민다."""

    def __init__(self, fmt, layout, rate):
        self.args = {"sample_rates": str(rate), "sample_fmts": fmt, "channel_layouts": layout}
        self._g = self._kind = None

    def resample(self, f):
        """소리 프레임 하나 -> 바꾼 프레임들."""
        kind = (f.format.name, f.layout.name, f.sample_rate, f.time_base)
        if kind != self._kind:         # 처음이거나 도중에 형식이 바뀌었다
            g = formats.av.filter.Graph()
            g.threads = 1
            g.link_nodes(g.add_abuffer(sample_rate=f.sample_rate, format=f.format.name,
                                       layout=f.layout.name, time_base=f.time_base),
                         g.add("aformat", **self.args), g.add("abuffersink"))
            g.configure()
            self._g, self._kind = g, kind
        self._g.push(f)
        out = []
        while True:
            try:
                out.append(self._g.pull())
            except (formats.av.error.BlockingIOError, formats.av.error.EOFError):
                return out


def _awake_time():
    """PC가 절전에 들어가 있던 시간은 세지 않는 시계(초): 깨어난 뒤 영상이 건너뛰지 않게."""
    t = ctypes.c_ulonglong()
    try:
        ctypes.windll.kernelbase.QueryUnbiasedInterruptTimePrecise(ctypes.byref(t))
    except (AttributeError, OSError):
        return time.perf_counter()
    return t.value / 1e7


class WaveOut:
    """Windows 기본 소리 출력(winmm). 48kHz 16비트 스테레오."""
    RATE, FRAME = 48000, 4      # FRAME: 샘플 하나(좌우)의 바이트 수

    def __init__(self):
        self.mm = ctypes.WinDLL("winmm")
        P, U = ctypes.c_void_p, ctypes.c_uint
        self.mm.waveOutOpen.argtypes = [P, U, P, P, P, U]
        for n in ("waveOutPrepareHeader", "waveOutUnprepareHeader",
                  "waveOutWrite", "waveOutGetPosition"):
            getattr(self.mm, n).argtypes = [P, P, U]
        for n in ("waveOutPause", "waveOutRestart", "waveOutReset", "waveOutClose"):
            getattr(self.mm, n).argtypes = [P]
        self.mm.waveOutSetVolume.argtypes = [P, U]
        fmt = _WaveFmt(1, 2, self.RATE, self.RATE * 4, 4, 16, 0)
        self.h = ctypes.c_void_p()
        r = self.mm.waveOutOpen(ctypes.byref(self.h), 0xFFFFFFFF,
                                ctypes.byref(fmt), None, None, 0)
        if r:
            raise OSError("소리 장치를 열 수 없습니다 (%d)" % r)
        self.bufs = []          # (헤더, 버퍼) - 재생이 끝날 때까지 유지해야 한다
        self.lost = []          # 비우라고 해도 장치가 돌려주지 않은 것 (메모리만 붙잡아 둔다)
        self.sent = 0           # 위치 0부터 보낸 바이트 수
        self.off = 0.0          # 장치가 말하는 위치에 더할 값
        self.wrong = 0          # 장치가 말한 위치가 틀렸던 횟수

    def write(self, data: bytes):
        buf = ctypes.create_string_buffer(data, len(data))
        hdr = _WaveHdr(data=ctypes.addressof(buf), len=len(data))
        n = ctypes.sizeof(hdr)
        if self.mm.waveOutPrepareHeader(self.h, ctypes.byref(hdr), n):
            raise OSError("소리 출력 실패")
        if self.mm.waveOutWrite(self.h, ctypes.byref(hdr), n):
            self.mm.waveOutUnprepareHeader(self.h, ctypes.byref(hdr), n)
            raise OSError("소리 출력 실패")
        self.bufs.append((hdr, buf))
        self.sent += len(data)

    def pending(self) -> float:
        """아직 재생되지 않은 길이(초, 버퍼 단위)."""
        while self.bufs and self.bufs[0][0].flags & 1:     # WHDR_DONE
            hdr, _b = self.bufs.pop(0)
            self.mm.waveOutUnprepareHeader(self.h, ctypes.byref(hdr),
                                           ctypes.sizeof(hdr))
        return sum(h.len for h, _b in self.bufs) / float(self.RATE * self.FRAME)

    def done(self) -> float:
        """장치가 다 재생했다고 돌려준 길이(초, 버퍼 단위)."""
        return self.sent / float(self.RATE * self.FRAME) - self.pending()

    def position(self) -> float:
        """재생 위치(초). 오래 멈춰 있거나 장치가 바뀌면 장치의 값이 튈 수 있어,
        보낸 소리의 범위를 벗어나면 믿지 않고 돌려받은 버퍼까지로 다시 맞춘다."""
        t = _MMTime(type=2)     # TIME_SAMPLES (장치에 따라 TIME_BYTES로 답함)
        bad = self.mm.waveOutGetPosition(self.h, ctypes.byref(t), ctypes.sizeof(t))
        done = self.done()
        if bad or self.wrong > 2:      # 거듭 틀리는 장치: 돌려받은 버퍼만 센다
            return done
        raw = t.val / float(self.RATE * (self.FRAME if t.type == 4 else 1))
        p = raw + self.off
        if not done - 0.5 <= p <= self.sent / float(self.RATE * self.FRAME) + 0.1:
            dbg("wave position %.2f -> %.2f" % (p, done))
            p, self.off = done, done - raw
            self.wrong += 1
        return p

    def pause(self):
        self.mm.waveOutPause(self.h)

    def resume(self):
        self.mm.waveOutRestart(self.h)

    def reset(self):
        """큐를 비우고 위치를 0으로. 일시정지 상태도 풀린다."""
        self.mm.waveOutReset(self.h)
        self.pending()
        self.lost += self.bufs
        self.bufs, self.sent, self.off, self.wrong = [], 0, 0.0, 0
        self.mm.waveOutRestart(self.h)

    def volume(self, v: float):
        n = int(max(0.0, min(1.0, v)) * 0xFFFF)
        self.mm.waveOutSetVolume(self.h, n | n << 16)

    def close(self):
        self.reset()
        self.mm.waveOutClose(self.h)
