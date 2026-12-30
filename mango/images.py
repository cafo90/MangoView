# -*- coding: utf-8 -*-
"""사진의 날짜/제목/EXIF 읽기와 디코딩."""
from __future__ import annotations

import html
import io
import re
from datetime import datetime

from PIL import Image, ImageOps

from . import formats
from .config import dbg
from .formats import RAW_EXTS
from .theme import PV_BG


# ---------------------------------------------------------------- 날짜/XMP

_DT_FMTS = ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S")


def parse_dt(s):
    if isinstance(s, (bytes, bytearray)):
        try:
            s = bytes(s).decode("utf-8", "replace")
        except Exception:
            return None
    s = str(s).strip().strip("\x00").strip()
    if not s or len(s) < 10:
        return None
    for f in _DT_FMTS:
        try:
            return datetime.strptime(s[:19], f)
        except ValueError:
            pass
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})", s)
    if m:
        try:
            return datetime(*map(int, m.groups()))
        except ValueError:
            return None
    return None


_XMP_PATS = (
    rb'xmp:CreateDate\s*=\s*"([^"]+)"',
    rb"<xmp:CreateDate>([^<]+)<",
    rb'xmp:ModifyDate\s*=\s*"([^"]+)"',
    rb"<xmp:ModifyDate>([^<]+)<",
    rb'dc:date\s*=\s*"([^"]+)"',
    rb"<dc:date>([^<]+)<",
)


def xmp_date(xmp: bytes):
    for p in _XMP_PATS:
        m = re.search(p, xmp)
        if m:
            dt = parse_dt(m.group(1))
            if dt:
                return dt
    return None


# ---------------------------------------------------------------- 메타데이터 제목

_XMP_TITLE = re.compile(rb"<dc:title\b[^>]*>(.*?)</dc:title>", re.S)
_XMP_LI = re.compile(rb"<rdf:li\b[^>]*>(.*?)</rdf:li>", re.S)
_DULL_TITLES = {"olympus digital camera", "sony dsc", "digital camera", "default",
                "untitled", "image", "picture", "photo", "camera", "samsung", "lg",
                "dcim", "jpeg", "exif_jpeg_picture", "screenshot", "hdr", "title"}


def clean_title(s) -> str:
    """제목으로 쓸 글. 카메라가 넣는 뜻 없는 글이나 글자가 없는 것은 빈 값."""
    if isinstance(s, (bytes, bytearray)):
        s = bytes(s).decode("utf-8", "replace")
    s = str(s or "")
    try:                       # 라틴-1로 읽힌 UTF-8을 되돌린다
        s = s.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    s = " ".join(s.replace("\x00", " ").split())
    if s.lower() in _DULL_TITLES or not re.search(r"[^\W\d_]", s):
        return ""
    return s[:300]


def _xp_text(v) -> str:
    """Windows 탐색기가 넣는 XP 태그 (UTF-16LE 바이트)."""
    if isinstance(v, (tuple, list)):
        try:
            v = bytes(v)
        except (TypeError, ValueError):
            return ""
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-16-le", "replace")
    return str(v) if v else ""


def xmp_title(xmp) -> str:
    m = _XMP_TITLE.search(xmp or b"")
    if not m:
        return ""
    li = _XMP_LI.search(m.group(1))
    return html.unescape((li.group(1) if li else m.group(1)).decode("utf-8", "replace"))


def image_title(xmp, ex, info) -> str:
    """사진 제목: XMP dc:title > Windows 제목 > PNG Title > ImageDescription."""
    def tag(t):
        try:
            return ex.get(t) if ex is not None else None
        except Exception:
            return None

    for get in (lambda: xmp_title(xmp), lambda: _xp_text(tag(0x9C9B)),
                lambda: (info or {}).get("Title"), lambda: tag(0x010E)):
        try:
            t = clean_title(get())
        except Exception:
            t = ""
        if t:
            return t
    return ""


# ---------------------------------------------------------------- EXIF

def _conv(v):
    if v is None:
        return None
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-8", "replace").strip("\x00")
    if isinstance(v, (list, tuple)):
        return [_conv(x) for x in v]
    if hasattr(v, "numerator") and hasattr(v, "denominator"):  # IFDRational
        try:
            return round(float(v), 6)
        except Exception:
            return str(v)
    return v


_IFD0_TAGS = {0x010F: "make", 0x0110: "model", 0x0112: "orientation",
              0x0131: "software", 0x0132: "datetime", 0x013B: "artist",
              0x8298: "copyright"}
_EXIF_TAGS = {0x829A: "exposure_time", 0x829D: "fnumber", 0x8822: "exposure_program",
              0x8827: "iso", 0x9003: "datetime_original", 0x9004: "datetime_digitized",
              0x9201: "shutter", 0x9202: "aperture", 0x920A: "focal_length",
              0xA002: "exif_width", 0xA003: "exif_height", 0xA405: "focal_35mm",
              0xA432: "lens_spec", 0xA433: "lens_make", 0xA434: "lens_model"}
_GPS_TAGS = {0x0001: "lat_ref", 0x0002: "lat", 0x0003: "lon_ref", 0x0004: "lon",
             0x0006: "alt", 0x0007: "gpstimestamp", 0x001D: "gpsdatestamp"}


def _gps_deg(g, val_tag: int, ref_tag: int):
    try:
        d, m, s = g[val_tag]
        val = float(d) + float(m) / 60.0 + float(s) / 3600.0
        ref = str(g.get(ref_tag, "N"))
        if ref.upper().startswith("S"):
            val = -val
        return round(val, 6)
    except Exception:
        return None


def extract_meta(ex, res: dict):
    def safe_ifd(ptr):
        try:
            return ex.get_ifd(ptr) if ptr else {}
        except Exception:
            return {}

    exif_ifd = safe_ifd(0x8769)
    gps = safe_ifd(0x8825)
    e = res["exif"]
    for src, tags in ((ex, _IFD0_TAGS), (exif_ifd, _EXIF_TAGS)):
        for tag, key in tags.items():
            try:
                v = src.get(tag)
            except Exception:
                v = None
            if v in (None, ""):
                continue
            cv = _conv(v)
            if cv not in (None, "", []):
                e[key] = cv
    for tag, key in _GPS_TAGS.items():
        try:
            v = gps.get(tag)
        except Exception:
            v = None
        if v in (None, ""):
            continue
        cv = _conv(v)
        if cv not in (None, "", []):
            e[key] = cv
    try:
        lat = _gps_deg(gps, 0x0002, 0x0001)
        lon = _gps_deg(gps, 0x0004, 0x0003)
        if lat is not None and lon is not None:
            e["gps"] = [lat, lon]
    except Exception:
        pass

    # 촬영일 우선순위: DateTimeOriginal > DateTimeDigitized > IFD0 DateTime > XMP
    dt = None
    src = ""
    for holder, tag, name in ((exif_ifd, 0x9003, "EXIF"), (exif_ifd, 0x9004, "EXIF"),
                              (ex, 0x0132, "EXIF")):
        try:
            v = holder.get(tag)
        except Exception:
            v = None
        if v:
            dt = parse_dt(v)
            if dt:
                src = name
                break
    if not dt and res.get("xmp"):
        dt = xmp_date(res["xmp"])
        if dt:
            src = "XMP"
    if dt:
        res["date_ts"] = dt.timestamp()
        res["date_src"] = src


# ---------------------------------------------------------------- 이미지 디코딩

def _raw_preview(raw):
    """RAW에 들어 있는 JPEG 미리보기(회전 적용). 없으면 None."""
    try:
        th = raw.extract_thumb()
        if th.format != formats.rawpy.ThumbFormat.JPEG:
            return None
        im = Image.open(io.BytesIO(th.data))
        ori = im.getexif().get(0x0112)
        im.load()
    except Exception:
        return None
    if ori:
        return ImageOps.exif_transpose(im)
    # 회전 표시가 없는 미리보기: RAW의 회전값을 쓴다 (이미 세워져 있으면 그대로)
    flip = raw.sizes.flip
    if flip in (5, 6) and im.height > im.width:
        return im
    op = {3: Image.Transpose.ROTATE_180, 5: Image.Transpose.ROTATE_90,
          6: Image.Transpose.ROTATE_270}.get(flip)
    return im.transpose(op) if op is not None else im


def _raw_size(raw):
    """RAW의 표시 크기(회전 적용 후)."""
    s = raw.sizes
    return (s.height, s.width) if s.flip in (5, 6) else (s.width, s.height)


def raw_image(data: bytes, want=None):
    """RAW -> 이미지. 내장 JPEG이 충분히 크면 그것을, 아니면 직접 현상한다.
    want: 필요한 긴 변 픽셀 (None이면 원본 크기)."""
    with formats.rawpy.imread(io.BytesIO(data)) as raw:
        full = max(_raw_size(raw))
        need = min(want, full) if want else full * 0.9
        im = _raw_preview(raw)
        if im is not None and max(im.size) >= need:
            return im
        return Image.fromarray(raw.postprocess(
            use_camera_wb=True, half_size=bool(want and want <= full / 2)))


def is_animated(im) -> bool:
    """움직이는 이미지인지 (여러 쪽짜리 TIFF 등은 아님)."""
    return (im.format in ("GIF", "WEBP", "PNG", "AVIF")
            and bool(getattr(im, "is_animated", False)))


def orient_image(im, op):
    """보기용 회전/반전. op = (시계 방향 90도 횟수, 먼저 좌우 반전할지)."""
    q, flip = op
    if flip:
        im = im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    t = {1: Image.Transpose.ROTATE_270, 2: Image.Transpose.ROTATE_180,
         3: Image.Transpose.ROTATE_90}.get(q % 4)
    return im.transpose(t) if t is not None else im


def view_crop(im, geo, flt):
    """geo = (확대된 폭, 높이, 화면 폭, 높이, 화면 왼쪽 위가 놓인 x, y).
    화면에 보이는 부분만 잘라 만든 RGB 이미지 (크게 확대해도 빠르다)."""
    tw, th, cw, ch, x0, y0 = geo
    vw, vh = min(tw, cw), min(th, ch)
    x0, y0 = max(0, x0), max(0, y0)
    if im.size == (tw, th):
        if (vw, vh) != (tw, th):
            im = im.crop((x0, y0, x0 + vw, y0 + vh))
    else:
        kx, ky = im.width / float(tw), im.height / float(th)
        box = (x0 * kx, y0 * ky, min(im.width, (x0 + vw) * kx),
               min(im.height, (y0 + vh) * ky))
        if flt == Image.LANCZOS and tw > im.width:
            flt = Image.BICUBIC
        # 크게 줄일 땐 정수배 축소를 먼저 해 LANCZOS 비용을 크게 줄임
        im = im.resize((vw, vh), flt, box=box,
                       reducing_gap=2.0 if tw < im.width else None)
    if im.mode in ("RGBA", "LA"):
        bg = Image.new("RGB", im.size, PV_BG)
        bg.paste(im, mask=im.getchannel("A"))
        return bg
    return im if im.mode == "RGB" else im.convert("RGB")


def exif_rotates(im) -> bool:
    """EXIF 회전 표시대로 돌려야 하는지. JXL은 디코더가 이미 회전해 주지만
    JPEG을 무손실로 바꾼 JXL은 원래 JPEG 그대로 나온다."""
    return im.format != "JXL" or bool(getattr(im, "jpeg", False))


def decode_image(data: bytes, ext: str, want=None):
    """파일 내용 -> 바로 그릴 수 있는 이미지(회전 적용). 움직이는 이미지는 첫 장면.
    want: 썸네일처럼 작게 쓸 때 필요한 긴 변 픽셀 (JPEG/RAW를 더 빨리 연다)."""
    if ext in RAW_EXTS and formats.rawpy:
        return raw_image(data, want)
    im = Image.open(io.BytesIO(data))
    if want and im.format == "JPEG":
        try:
            im.draft(None, (max(want * 2, 64), max(want * 2, 64)))
        except Exception:
            pass
    anim = not want and is_animated(im)
    im.load()
    if exif_rotates(im):
        try:
            im = ImageOps.exif_transpose(im)
        except Exception:
            pass
    if im.mode == "P":             # 팔레트 그대로 확대/축소하면 계단이 진다
        im = im.convert("RGBA" if "transparency" in im.info else "RGB")
    elif im.mode == "PA":
        im = im.convert("RGBA")
    elif im.mode.startswith("I"):  # 16비트 흑백 -> 8비트
        im = im.convert("I").point(lambda v: v * (1 / 256)).convert("L")
    if anim:
        im.info["anim"] = True
    return im


def probe_raw(head: bytes, full_cb) -> dict:
    """RAW의 크기와 촬영 정보. 크기는 회전 적용 후 값이라 회전 태그는 남기지 않는다."""
    res = probe(head)              # TIFF 계열 RAW는 앞부분에 EXIF가 있다
    try:
        with formats.rawpy.imread(io.BytesIO(full_cb())) as raw:
            res["width"], res["height"] = _raw_size(raw)
            if not res["date_ts"] or "model" not in res["exif"]:   # CR3/RAF 등
                th = raw.extract_thumb()
                if th.format == formats.rawpy.ThumbFormat.JPEG:
                    sub = probe(th.data)
                    res["exif"] = {**sub["exif"], **res["exif"]}
                    if not res["date_ts"]:
                        res["date_ts"] = sub["date_ts"]
                        res["date_src"] = sub["date_src"]
    except Exception as exc:
        dbg("probe_raw FAIL %s" % exc)
        if not res["width"]:
            return res
    res["exif"].pop("orientation", None)
    return res


def probe_image(head: bytes, ext: str, full_cb) -> dict:
    if ext in RAW_EXTS and formats.rawpy:
        return probe_raw(head, full_cb)
    return probe(head, full_cb)


def probe(head: bytes, full_cb=None) -> dict:
    """헤더(앞부분)만으로 형식/크기/EXIF/XMP 추출. 실패 시 full_cb로 전체 읽기 재시도."""
    res = {"width": 0, "height": 0, "fmt": "", "date_ts": None, "date_src": "",
           "exif": {}, "xmp": None}

    def _open(data):
        im = Image.open(io.BytesIO(data))
        res["width"], res["height"] = im.size
        res["fmt"] = im.format or ""
        try:
            ex = im.getexif()
            if not exif_rotates(im):
                ex.pop(0x0112, None)
        except Exception:
            ex = None
        try:
            xmp = im.info.get("xmp")
            if isinstance(xmp, (bytes, bytearray)):
                res["xmp"] = bytes(xmp)
        except Exception:
            pass
        res["info"] = im.info
        return ex

    ex = None
    try:
        ex = _open(head)
    except Exception:
        pass
    if ex is None and full_cb is not None and (res["fmt"] in ("PNG",) or not res["fmt"]):
        try:
            ex2 = _open(full_cb())
            if ex2 is not None:
                ex = ex2
        except Exception:
            pass
    if ex:
        try:
            extract_meta(ex, res)
        except Exception:
            pass
    t = image_title(res.get("xmp"), ex, res.pop("info", None))
    if t:
        res["exif"]["title"] = t
    return res
