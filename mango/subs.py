# -*- coding: utf-8 -*-
"""자막 파일 찾기와 해석."""
from __future__ import annotations

import bisect
import html
import os
import re
import threading
import zlib

from . import mvremote
from .config import dbg
from .formats import DIR_CTYPE, SUB_EXTS, VIDEO_EXTS
from .sources import src_dirname, src_join, src_open
from .util import fix_name, nat_key
from .zipio import read_full


SUB_MAX_BYTES = 16 * 2 ** 20
SUB_TEXT_CODECS = {"srt", "subrip", "ass", "ssa", "webvtt", "mov_text", "text"}
SUB_LAST_SEC = 5.0              # 끝나는 시각을 모르는 자막을 보여 줄 시간
SUB_ENCODINGS = (("자동", ""), ("UTF-8", "utf-8"), ("한국어 (CP949)", "cp949"),
                 ("일본어 (Shift-JIS)", "cp932"), ("중국어 간체 (GB18030)", "gb18030"),
                 ("중국어 번체 (Big5)", "big5hkscs"))
LANG_NAMES = {"ko": "한국어", "ja": "일본어", "zh": "중국어", "en": "영어"}
_LANG_CODES = {"ko": "ko", "kor": "ko", "kr": "ko", "korean": "ko",
               "ja": "ja", "jpn": "ja", "jp": "ja", "japanese": "ja",
               "zh": "zh", "chi": "zh", "zho": "zh", "cn": "zh", "ch": "zh",
               "chs": "zh", "cht": "zh", "sc": "zh", "tc": "zh", "chinese": "zh",
               "en": "en", "eng": "en", "english": "en"}


def sub_lang(code) -> str:
    """언어 표시(kor, ja-JP, chs …)를 ko/ja/zh/en으로. 모르면 빈 값."""
    return _LANG_CODES.get(re.split(r"[-_]", (code or "").lower())[0], "")


def guess_lang(cues) -> str:
    """언어 표시가 없는 자막의 글자로 짐작한 언어. 모르면 빈 값."""
    tx = "".join(c[2] for c in cues[:80])
    n = {k: len(re.findall(p, tx)) for k, p in (
        ("ko", "[가-힣]"), ("ja", "[ぁ-ゖァ-ヺ]"), ("zh", "[一-鿿]"))}
    if n["ko"] > n["ja"] + n["zh"]:
        return "ko"
    return "ja" if n["ja"] * 5 > n["zh"] and n["ja"] else "zh" if n["zh"] else ""


class SubTrack:
    """자막 하나. 재생 스레드가 채우는 동안 UI가 읽을 수 있다."""

    def __init__(self, key, label, lang="", embedded=False, default=False,
                 forced=False, src=None):
        self.key, self.label, self.lang = key, label, lang
        self.embedded = embedded
        self.whole = not embedded  # 내장 자막: 끝까지 읽었는지 (SubScan)
        self.src = src             # 파일 자막의 이름 (인코딩을 바꿔 다시 읽을 때)
        # 자동 선택 순서: 한국어나 언어 표시 없는 파일 -> 표시 없는 내장 -> 나머지
        self.rank = (3 if forced else 0 if lang == "ko" or not (lang or embedded)
                     else 1 if not lang else 2, embedded, not default)
        self._lock = threading.Lock()
        self._cues = []            # [(시작, 끝, 글)] 시작 순
        self._seen = set()
        self._longest = 0.0

    def add(self, t0, t1, text):
        if not text or t1 <= t0:
            return
        cue = (t0, t1, text)
        with self._lock:
            if (round(t0, 2), text) in self._seen:    # 탐색 뒤 다시 읽은 것
                return
            self._seen.add((round(t0, 2), text))
            if self._cues and cue < self._cues[-1]:
                bisect.insort(self._cues, cue)
            else:
                self._cues.append(cue)
            self._longest = max(self._longest, t1 - t0)

    def __len__(self):
        return len(self._cues)

    def cues(self):
        with self._lock:
            return list(self._cues)

    def active(self, t, show=None) -> str:
        """t에 보여 줄 글 (겹치는 자막은 시작 순으로 줄을 나눔).
        show(자막)을 주면 원문 대신 그것이 돌려준 글을 쓴다."""
        out = []
        with self._lock:
            i = bisect.bisect_right(self._cues, (t, float("inf"), ""))
            while i > 0:
                i -= 1
                t0, t1, text = self._cues[i]
                if t0 < t - self._longest:
                    break
                if t < t1:
                    text = show(self._cues[i]) if show else text
                    if text and text not in out:
                        out.append(text)
        return "\n".join("\n".join(reversed(out)).split("\n")[-6:])


def decode_sub(data: bytes, enc: str = "") -> str:
    """자막 파일 내용 -> 글. enc가 없으면 인코딩을 추정한다.

    옛 한/일/중 인코딩은 서로의 파일도 오류 없이 풀리는 일이 많아, 풀린 글자가
    그 언어답게 생겼는지로 가린다."""
    if enc:
        return data.decode(enc, "replace").lstrip("\ufeff")
    if data[:3] == b"\xef\xbb\xbf":
        return data[3:].decode("utf-8", "replace")
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    head = data[:4000]
    if head.count(0) > len(head) // 5:               # BOM 없는 UTF-16
        le = head[1::2].count(0) >= head[::2].count(0)
        return data.decode("utf-16-le" if le else "utf-16-be", "replace")

    tx = data.decode("utf-8", "replace")
    wide = sum(c > "\x7f" for c in tx)
    if tx.count("\ufffd") <= wide * 0.02:
        return tx

    def can(c, codec):
        try:
            c.encode(codec)
            return True
        except UnicodeEncodeError:
            return False

    def kana(c):
        return "\u3041" <= c <= "\u30fe"

    def jamo(c):
        return "\u3131" <= c <= "\u318e"

    # 한국어를 EUC-JP보다 먼저 본다. ㅋㅋ/ㅠㅠ 같은 낱자는 EUC-JP의 히라가나와 코드가
    # 같아서, 낱자가 많으면 일본어로 본다
    for codec, good, least in (
            ("cp932", kana, 0.1),
            ("cp949", lambda c: "가" <= c <= "힣" and can(c, "euc_kr"), 0.75),
            ("euc_jp", kana, 0.3),
            ("gb18030", lambda c: can(c, "gb2312"), 0.95),
            ("big5hkscs", lambda c: can(c, "big5"), 0.9),
            ("gb18030", lambda c: can(c, "gbk"), 0.9)):
        tx = data.decode(codec, "replace")
        # 문장부호와 기호(“…♪)는 빼고 글자만 센다
        ch = [c for c in tx if c > "\x7f" and c.isalpha()]
        broken = sum(c == "\ufffd" or "\ue000" <= c <= "\uf8ff" for c in tx)
        if not ch or broken > 0.01 * len(ch):    # 맞는 인코딩이면 깨지지 않는다
            continue
        if codec == "cp949":
            n = len(ch)
            ch = [c for c in ch if not jamo(c)]
            if len(ch) <= 0.7 * n:
                continue
        if sum(map(good, ch)) >= least * len(ch):
            return tx
    return data.decode("cp949", "replace")


_SUB_RT = re.compile(r"<rt>.*?</rt>", re.S | re.I)
_SUB_TAG = re.compile(r"</?[a-zA-Z][^<>]*>|<\d[\d:.]*>|<!--.*?-->", re.S)
_SUB_TIME = re.compile(r"(?:(\d+):)?(\d+):(\d+)[,.](\d+)\s*-->\s*"
                       r"(?:(\d+):)?(\d+):(\d+)[,.](\d+)")
_SMI_SYNC = re.compile(r"<SYNC\s+[^>]*?Start\s*=\s*[\"']?(-?\d+)[^>]*>", re.I)
_SMI_P = re.compile(r"<P\b([^>]*)>", re.I)
_SMI_CLASS = re.compile(r"Class\s*=\s*[\"']?([\w-]+)", re.I)


def clean_sub(text: str) -> str:
    """꾸밈 태그를 걷어 낸 글."""
    if re.search(r"\{[^}]*\\p[1-9]", text):          # ASS 벡터 그림
        return ""
    text = re.sub(r"\{\\[^}]*\}", "", text)
    text = re.sub(r"\\[Nn]", "\n", text).replace("\\h", " ")
    text = html.unescape(_SUB_TAG.sub("", _SUB_RT.sub("", text)))
    lines = (re.sub(r"[ \t\u00a0\u200b]+", " ", ln).strip()
             for ln in text.splitlines())
    return "\n".join(ln for ln in lines if ln)


def _parse_srt(tx):
    """SRT/VTT -> [(시작, 끝, 글)]"""
    vtt = tx.lstrip().startswith("WEBVTT")
    out, cur, body = [], None, []

    def flush():
        if cur is None:
            return
        b = body
        if vtt:                    # 빈 줄 뒤는 다음 자막의 이름이나 주석
            b = b[:b.index("")] if "" in b else b
        elif b and b[-1].isdigit() and (
                len(b) > 1 and not b[-2] or int(b[-1]) == len(out) + 2):
            b = b[:-1]             # 다음 자막의 번호
        out.append(cur + (clean_sub("\n".join(b)),))

    for ln in tx.splitlines():
        m = _SUB_TIME.search(ln)
        if m:
            flush()
            g = m.groups()
            cur = tuple(int(g[i] or 0) * 3600 + int(g[i + 1]) * 60 + int(g[i + 2])
                        + float("0." + g[i + 3]) for i in (0, 4))
            body = []
        else:
            body.append(ln.strip())
    flush()
    return out


def _parse_ass(tx):
    cols, on, out = None, False, []

    def sec(v):
        h, m, s = v.strip().split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)

    for ln in tx.splitlines():
        ln = ln.strip()
        if ln.startswith("["):
            on = ln.lower() == "[events]"
        elif on and ln.lower().startswith("format:"):
            cols = [c.strip().lower() for c in ln[7:].split(",")]
        elif on and ln.lower().startswith("dialogue:"):
            names = cols or ["layer", "start", "end", "style", "name", "marginl",
                             "marginr", "marginv", "effect", "text"]
            v = dict(zip(names, ln[9:].split(",", len(names) - 1)))
            try:
                out.append((sec(v["start"]), sec(v["end"]), clean_sub(v["text"])))
            except (KeyError, ValueError):
                pass
    return out


def _parse_smi(tx):
    """SMI -> {클래스: (언어, [(시작, 끝, 글)])}. 다음 SYNC까지 보여 준다."""
    langs = {m.group(1).upper(): m.group(2) for m in re.finditer(
        r"\.([\w-]+)\s*\{[^}]*?lang\s*:\s*([\w-]+)", tx, re.I)}
    parts = _SMI_SYNC.split(tx)
    by = {}
    for ms, body in zip(parts[1::2], parts[2::2]):
        ps = _SMI_P.split(body)
        if len(ps) == 1:
            ps = ["", "", body]
        for attr, text in zip(ps[1::2], ps[2::2]):
            m = _SMI_CLASS.search(attr)
            text = re.sub(r"<br\s*/?>", "\\\\N", re.sub(r"\s*\n\s*", " ", text),
                          flags=re.I)
            at = by.setdefault(m.group(1).upper() if m else "", {})
            t = int(ms) / 1000.0
            at[t] = "\n".join(x for x in (at.get(t), clean_sub(text)) if x)
    out = {}
    for cls, at in by.items():
        ts = sorted(at)
        ends = ts[1:] + [ts[-1] + SUB_LAST_SEC]
        cues = [(a, b, at[a]) for a, b in zip(ts, ends) if at[a]]
        if cues:
            out[cls] = (sub_lang(langs.get(cls)) or sub_lang(cls[:2]), cues)
    return out


def sub_names(langs) -> str:
    """["ko", "그림"] -> "한국어, 그림 자막(지원 안 함)"."""
    return ", ".join(dict.fromkeys(
        {"그림": "그림 자막(지원 안 함)", "?": "언어 표시 없음"}.get(x)
        or LANG_NAMES.get(x, x) for x in langs))


def parse_sub(name, data, enc="", lang=""):
    """자막 파일 하나 -> SubTrack 목록 (SMI는 언어마다 하나)."""
    ext = os.path.splitext(name)[1].lower()
    tx = decode_sub(data, enc).replace("\x00", "")
    if ext in (".smi", ".sami"):
        found = _parse_smi(tx)
    else:
        found = {"": (lang, (_parse_ass if ext in (".ass", ".ssa")
                             else _parse_srt)(tx))}
    out = []
    for cls, (lg, cues) in found.items():
        label = name
        if len(found) > 1:
            label += "  [%s]" % LANG_NAMES.get(lg, cls or "?")
        tr = SubTrack("file:%s#%s" % (name, cls), label,
                      lg if len(found) > 1 else lang, src=name)
        for c in cues:
            tr.add(*c)
        if len(tr):
            out.append(tr)
    return out


def read_sub_packet(pkt, track, start):
    """영상에 든 자막 한 조각을 track에 넣는다."""
    if pkt.pts is None:
        return
    try:
        t = float(pkt.pts * pkt.time_base) - start
        dur = float((pkt.duration or 0) * pkt.time_base) or SUB_LAST_SEC
        for sub in pkt.decode():
            # "순서,레이어,스타일,이름,여백3개,효과,글"
            f = getattr(sub, "ass", b"").decode("utf-8", "replace").split(",", 8)
            if len(f) == 9:
                track.add(t, t + dur, clean_sub(f[8]))
    except Exception as exc:       # 자막 때문에 재생이 멈추지 않게
        dbg("sub decode FAIL %s" % exc)


def match_subs(fname, names):
    """같은 폴더의 파일 이름들에서 이 동영상의 자막을 고른다 -> [(이름, 언어)].
    '영상.srt'와 '영상.ko.srt'처럼 뒤에 덧붙인 이름을 찾되, 다른 동영상의 것은 뺀다."""
    stem = os.path.splitext(fname)[0].lower()
    others, out = [], []
    for n in names:
        b, ext = os.path.splitext(n.lower())
        if ext in VIDEO_EXTS and b.startswith(stem + "."):
            others.append(b)
    for n in names:
        b, ext = os.path.splitext(n.lower())
        if ext not in SUB_EXTS or not (b == stem or b.startswith(stem + ".")):
            continue
        if any(b == o or b.startswith(o + ".") for o in others):
            continue
        lang = next(filter(None, map(sub_lang, b[len(stem):].split("."))), "")
        out.append((b != stem, nat_key(n), n, lang))
    return [x[2:] for x in sorted(out)]


_zip_subs = (None, {})             # 마지막으로 본 zip의 {폴더: {이름: 위치}}
_zip_subs_lock = threading.Lock()


def zip_sub_index(path):
    """zip 속 자막과 동영상 이름. 목록에는 그림/동영상만 있어 따로 읽는다."""
    global _zip_subs
    import zipfile
    with _zip_subs_lock:
        if mvremote.is_remote(path):
            st = mvremote.stat(path)
            key = (path, st.mtime, st.size)
        else:
            st = os.stat(path)
            key = (path, st.st_mtime_ns, st.st_size)
        if _zip_subs[0] != key:
            by = {}
            with src_open(path) as fp, zipfile.ZipFile(fp) as zf:
                for zi in zf.infolist():
                    folder, _s, fn = fix_name(zi.filename).rpartition("/")
                    ext = os.path.splitext(fn)[1].lower()
                    if ext in SUB_EXTS or ext in VIDEO_EXTS:
                        by.setdefault(folder, {})[fn] = (
                            zi.header_offset, zi.compress_size, zi.compress_type,
                            zi.file_size)
            _zip_subs = (key, by)
        return _zip_subs[1]


def find_sidecars(rec, src, dirs=None):
    """동영상 옆의 자막 파일들 -> [(이름, 언어)]. 내용은 읽지 않는다.
    dirs: 여러 동영상을 이어서 볼 때 폴더 목록을 기억해 둘 dict."""
    if rec.ctype != DIR_CTYPE:
        return match_subs(rec.fname, list(zip_sub_index(src).get(rec.folder, {})))
    d = src_dirname(src_join(src, rec.name))
    names = None if dirs is None else dirs.get(d)
    if names is None:
        names = [n for n in ([e.name for e in mvremote.listdir(d) if not e.isdir]
                             if mvremote.is_remote(d) else os.listdir(d))
                 if os.path.splitext(n)[1].lower() in SUB_EXTS | VIDEO_EXTS]
        if not any(os.path.splitext(n)[1].lower() in SUB_EXTS for n in names):
            names = []
        if dirs is not None:
            dirs[d] = names
    return match_subs(rec.fname, names)


def read_sidecars(rec, src, dirs=None):
    """동영상 옆의 자막 파일들 -> [(이름, 언어, 내용)]. dirs는 find_sidecars와 같다."""
    out = []
    if rec.ctype == DIR_CTYPE:
        d = src_dirname(src_join(src, rec.name))
        for n, lang in find_sidecars(rec, src, dirs):
            p = src_join(d, n)
            try:
                if (mvremote.stat(p).size if mvremote.is_remote(p)
                        else os.path.getsize(p)) <= SUB_MAX_BYTES:
                    with src_open(p) as f:
                        out.append((n, lang, f.read()))
            except OSError as exc:
                dbg("sub read FAIL %s: %s" % (n, exc))
        return out
    items = zip_sub_index(src).get(rec.folder, {})
    for n, lang in find_sidecars(rec, src):
        hoff, csize, ctype, size = items[n]
        if size > SUB_MAX_BYTES or ctype not in (0, 8):
            continue
        try:
            with src_open(src) as fp:
                out.append((n, lang, read_full(fp, hoff, csize, ctype)))
        except (OSError, ValueError, zlib.error) as exc:
            dbg("sub read FAIL %s: %s" % (n, exc))
    return out
