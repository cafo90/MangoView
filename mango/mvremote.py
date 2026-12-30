# -*- coding: utf-8 -*-
r"""
망고뷰의 원격 연결: WebDAV, FTP/FTPS, SFTP의 폴더와 파일을 읽기 전용으로 연다.

- 주소는 "webdavs://사용자@서버:포트/경로" 모양의 글자다. 비밀번호는 주소에 넣지 않고
  remotes.json에 Windows 암호화(DPAPI, 이 PC의 이 사용자만 풀 수 있음)로 따로 둔다
- 통신은 연결(Conn)마다 하나씩 있는 스레드에서 하고, 부른 쪽은 stop()을 보며 기다린다.
  그래서 서버가 답하지 않아도 창 닫기나 다른 폴더 열기가 막히지 않는다
- 서버마다 동시 연결 수에 한도가 있고(Server.cap), 서버가 너무 많다고 하면 스스로 줄인다.
  FTP에서 이어 읽던 줄기는 연결째 놓아두었다가, 연결이 모자라면 다른 일이 가져다 쓴다
- 읽은 것은 메모리에 잠시 둔다(CACHE): 재생, 자막 찾기, 썸네일이 같은 파일을 다시 받지 않게
"""
from __future__ import annotations

import base64
import calendar
import ctypes
import ftplib
import functools
import hashlib
import http.client
import json
import os
import queue
import re
import select
import socket
import ssl
import stat as stat_
import sys
import threading
import time
from collections import OrderedDict, namedtuple
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from email.utils import parsedate_to_datetime
from urllib.parse import quote, unquote, unquote_to_bytes, urlsplit

PORTS = {"webdav": 80, "webdavs": 443, "ftp": 21, "ftps": 21, "sftp": 22}
LABELS = (("webdavs", "WebDAV (HTTPS, 암호화)"), ("webdav", "WebDAV (HTTP)"),
          ("sftp", "SFTP (SSH, 암호화)"), ("ftps", "FTPS (암호화)"), ("ftp", "FTP"))
PLAIN = ("webdav", "ftp")      # 비밀번호와 파일이 암호화되지 않는 방식
CONNS = 4                      # 서버마다 동시에 쓰는 연결 수의 기본값
TIMEOUT = 15.0                 # 서버가 이만큼 답이 없으면 끊긴 것으로 본다
IDLE_SEC = 40.0                # 쓰지 않는 연결은 이만큼 뒤에 닫는다

_ADDR = re.compile(r"^(webdavs?|ftps?|sftp):[/\\]{2}([^/\\]*)(.*)$", re.I | re.S)
Addr = namedtuple("Addr", "scheme user host port path")
Entry = namedtuple("Entry", "name isdir size mtime link")


class NetError(OSError):
    """서버와 통신하지 못함. 파일이 잘못된 것이 아니므로 나중에 다시 해 볼 수 있다."""


class AuthError(NetError):
    """사용자 이름이나 비밀번호가 맞지 않음 (또는 아직 모름)."""


class CertError(NetError):
    """처음 보는 서버라 사용자가 확인해야 함. fp: 인증서나 호스트 키의 지문."""

    def __init__(self, msg, fp, changed=False):
        super().__init__(msg)
        self.fp, self.changed = fp, changed


class _Busy(Exception):
    """서버가 동시 연결이 너무 많다고 함."""


_LOST = (ConnectionError, EOFError, TimeoutError, ssl.SSLError, http.client.HTTPException)


# ---------------------------------------------------------------- 주소

def is_remote(p) -> bool:
    try:
        return isinstance(p, str) and parse(p) is not None
    except ValueError:
        return False


@functools.lru_cache(4096)
def parse(addr) -> Addr:
    m = _ADDR.match(addr or "")
    if not m or re.search(r"[\r\n\0]", addr):
        raise ValueError("원격 주소가 아닙니다")
    scheme = m[1].lower()
    user, at, hp = m[2].rpartition("@")
    user = unquote(user.partition(":")[0]) if at else ""
    pm = re.match(r"^(\[[^\]]+\]|[^:]*)(?::(\d+))?$", hp)
    if not pm or not pm[1]:
        raise ValueError("서버 주소가 잘못되었습니다")
    port = int(pm[2] or PORTS[scheme])
    if not 0 < port < 65536:
        raise ValueError("포트 번호가 잘못되었습니다")
    parts = []
    for s in re.split(r"[/\\]+", m[3]):
        if s == "..":
            del parts[-1:]
        elif s not in ("", "."):
            parts.append(s)
    return Addr(scheme, user, pm[1].strip("[]").lower(), port, "/" + "/".join(parts))


def key_of(a) -> str:
    """서버를 가리키는 이름: 주소에서 경로를 뺀 것."""
    host = "[%s]" % a.host if ":" in a.host else a.host
    return "%s://%s%s%s" % (a.scheme, quote(a.user, safe="") + "@" if a.user else "", host,
                            "" if a.port == PORTS[a.scheme] else ":%d" % a.port)


@functools.lru_cache(4096)
def norm(addr) -> str:
    a = parse(addr)
    return key_of(a) + a.path


def join(addr, *rel) -> str:
    return norm("/".join((addr,) + rel))


def dirname(addr) -> str:
    """한 단계 위. 맨 위에서는 그대로."""
    a = parse(addr)
    return key_of(a) + (a.path.rpartition("/")[0] or "/")


def label(addr) -> str:
    a = parse(addr)
    return a.path.rpartition("/")[2] or a.host


# ---------------------------------------------------------------- 저장한 연결

_file = None
_flock = threading.Lock()
_servers: dict = {}


class _Blob(ctypes.Structure):
    _fields_ = [("n", ctypes.c_uint), ("p", ctypes.c_void_p)]


def _dpapi(data: bytes, enc: bool) -> bytes:
    c = ctypes.WinDLL("crypt32", use_last_error=True)
    fn = c.CryptProtectData if enc else c.CryptUnprotectData
    fn.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                   ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(_Blob)]
    fn.restype = ctypes.c_int
    buf = ctypes.create_string_buffer(data, len(data) or 1)
    src, out = _Blob(len(data), ctypes.addressof(buf)), _Blob()
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(out)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(out.p, out.n)
    finally:
        k = ctypes.WinDLL("kernel32")
        k.LocalFree.argtypes = [ctypes.c_void_p]
        k.LocalFree(out.p)


def init(app_dir):
    """연결 정보를 둘 폴더를 정한다."""
    global _file
    _file = os.path.join(app_dir, "remotes.json")


def saved() -> dict:
    """{서버: 설정}. 비밀번호는 암호화된 그대로다."""
    try:
        with open(_file, encoding="utf-8") as f:
            d = json.load(f)
        return {k: v for k, v in d.items() if isinstance(v, dict) and is_remote(k)}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def _update(fn):
    with _flock:
        d = saved()
        fn(d)
        if not _file:
            return
        os.makedirs(os.path.dirname(_file), exist_ok=True)
        tmp = "%s.%d-%d.tmp" % (_file, os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, _file)


def _note(key, **kw):
    """저장해 둔 서버에 알아낸 것을 덧붙인다. 저장하지 않은 서버면 두고 간다."""
    def fn(d):
        if key in d:
            d[key].update(kw)
    try:
        _update(fn)
    except OSError:
        pass


def remember(srv, start):
    """잘 되는 연결을 저장한다. 비밀번호는 srv.keep일 때만."""
    c = {"start": start, "enc": srv.enc, "conns": srv.limit, "keyfile": srv.keyfile,
         "pin": srv.pin, "enc_found": srv.enc_found, "used": int(time.time())}
    if srv.keep and srv.pw is not None:
        c["pw"] = base64.b64encode(_dpapi(srv.pw.encode("utf-8"), True)).decode()
    _update(lambda d: d.__setitem__(srv.key, c))


def forget(key):
    _update(lambda d: d.pop(key, None))
    srv = _servers.pop(key, None)
    if srv:
        srv.close()


def server(addr) -> "Server":
    """주소의 서버. 처음이면 저장해 둔 설정으로 만든다."""
    a = parse(addr)
    k = key_of(a)
    s = _servers.get(k)
    if s is None:
        c = saved().get(k, {})
        pw = None
        if c.get("pw"):
            try:
                pw = _dpapi(base64.b64decode(c["pw"]), False).decode("utf-8")
            except (OSError, ValueError):
                pw = None          # 다른 PC나 사용자의 것: 다시 묻는다
        s = Server(a, pw, c.get("enc"), c.get("conns"), c.get("keyfile"), c.get("pin"),
                   keep=bool(pw is not None))
        s = _servers.setdefault(k, s)
    return s


def use(srv):
    """이 서버에 쓸 연결을 바꾼다 (연결 창에서 확인이 끝난 것)."""
    old = _servers.get(srv.key)
    _servers[srv.key] = srv
    if old is not None and old is not srv:
        old.close()


# ---------------------------------------------------------------- 암호화 확인

def _fp(der) -> str:
    return "SHA256:" + base64.b64encode(hashlib.sha256(der).digest()).decode().rstrip("=")


def _context(check=True):
    ctx = ssl.create_default_context()
    if check:
        try:
            import certifi         # 새 PC의 Windows에는 아직 없는 인증서가 있을 수 있다
            ctx.load_verify_locations(certifi.where())
        except (ImportError, OSError):
            pass
    else:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _pin_check(sock, pin):
    """사용자가 믿기로 한 인증서인지. 비밀번호를 보내기 전에 부른다."""
    fp = _fp(sock.getpeercert(True) or b"")
    if fp != pin:
        raise CertError("서버의 인증서가 전에 확인한 것과 다릅니다", fp, True)


# ---------------------------------------------------------------- WebDAV

_DAV_BODY = (b'<?xml version="1.0" encoding="utf-8"?><D:propfind xmlns:D="DAV:"><D:prop>'
             b"<D:resourcetype/><D:getcontentlength/><D:getlastmodified/>"
             b"</D:prop></D:propfind>")


def _digest(ch, user, pw, method, uri, nc):
    """Digest 인증 머리글. ch: 서버가 보낸 값들."""
    alg = (ch.get("algorithm") or "MD5").upper()
    fn = {"MD5": hashlib.md5, "SHA-256": hashlib.sha256}.get(alg.replace("-SESS", ""))
    if fn is None:
        raise NetError("지원하지 않는 인증 방식입니다 (Digest %s)" % alg)

    def h(s):
        return fn(s.encode("utf-8")).hexdigest()

    cn = os.urandom(8).hex()
    a1 = h("%s:%s:%s" % (user, ch.get("realm", ""), pw))
    if alg.endswith("-SESS"):
        a1 = h("%s:%s:%s" % (a1, ch.get("nonce", ""), cn))
    a2 = h("%s:%s" % (method, uri))
    n = "%08x" % nc
    qop = "auth" in [q.strip() for q in (ch.get("qop") or "").split(",")]
    r = h(":".join([a1, ch.get("nonce", "")] + ([n, cn, "auth"] if qop else []) + [a2]))
    out = 'Digest username="%s", realm="%s", nonce="%s", uri="%s", response="%s"' % (
        user.replace("\\", "\\\\").replace('"', '\\"'), ch.get("realm", ""),
        ch.get("nonce", ""), uri, r)
    if ch.get("algorithm"):
        out += ", algorithm=" + ch["algorithm"]
    if ch.get("opaque") is not None:
        out += ', opaque="%s"' % ch["opaque"]
    if qop:
        out += ', qop=auth, nc=%s, cnonce="%s"' % (n, cn)
    return out


class _Dav:
    WHOLE = 32 << 20           # 이어 읽기를 못 하는 서버에서 통째로 받을 크기의 한도

    def __init__(self, srv):
        self.srv = srv
        self.c = None

    def connect(self):
        s = self.srv
        if s.scheme == "webdav":
            self.c = http.client.HTTPConnection(s.host, s.port, timeout=TIMEOUT)
            self.c.connect()
            return
        try:
            self.c = http.client.HTTPSConnection(s.host, s.port, timeout=TIMEOUT,
                                                 context=_context(not s.pin))
            self.c.connect()
        except ssl.SSLCertVerificationError as exc:
            c = http.client.HTTPSConnection(s.host, s.port, timeout=TIMEOUT,
                                            context=_context(False))
            try:
                c.connect()
                fp = _fp(c.sock.getpeercert(True) or b"")
            finally:
                c.close()
            raise CertError("서버의 인증서를 확인할 수 없습니다 (%s)" % exc.verify_message,
                            fp) from None
        if s.pin:
            _pin_check(self.c.sock, s.pin)

    def close(self):
        if self.c is not None:
            self.c.close()

    def _ask(self, method, path, head=None, body=None, hop=0):
        """요청을 보내고 응답을 돌려준다. 오류 응답은 예외로."""
        s, uri = self.srv, quote(path, safe="/~!$&'()*+,;=:@")
        for k in range(2):
            h = {"User-Agent": "MangoView"}
            h.update(head or {})
            if s.digest:
                with s.lock:
                    s.nc += 1
                    nc = s.nc
                h["Authorization"] = _digest(s.digest, s.user, s.pw or "", method, uri, nc)
            elif s.user or s.pw:
                h["Authorization"] = "Basic " + base64.b64encode(
                    ("%s:%s" % (s.user, s.pw or "")).encode("utf-8")).decode()
            if self.c.sock is None:    # 서버가 끊었거나 우리가 버렸다: 인증서도 다시 확인
                self.connect()
            self.c.request(method, uri, body, h)
            r = self.c.getresponse()
            if r.status != 401:
                break
            self._drain(r)
            ch = [v for n, v in r.getheaders() if n.lower() == "www-authenticate"
                  and v.lower().startswith("digest")]
            if k or not ch or s.pw is None:
                raise AuthError("사용자 이름이나 비밀번호가 맞지 않습니다")
            s.digest = {m[0].lower(): m[1] if m[1] or not m[2] else m[2] for m in re.findall(
                r'(\w+)\s*=\s*(?:"([^"]*)"|([^\s,]+))', ch[0][6:])}
            s.nc = 0
        if r.status in (301, 302, 307, 308) and hop < 3:
            self._drain(r)
            u = urlsplit(r.getheader("Location") or "")
            if u.netloc and (u.hostname or "").lower() != s.host:
                raise NetError("서버가 다른 주소로 옮겨졌습니다: %s" % u.netloc)
            if u.scheme and u.scheme != ("https" if s.scheme == "webdavs" else "http"):
                raise NetError("서버가 %s로 접속하라고 합니다. 방식을 바꿔 보세요"
                               % u.scheme.upper())
            return self._ask(method, unquote(u.path) or "/", head, body, hop + 1)
        if r.status >= 400:
            self._drain(r)
            if r.status in (404, 410):
                raise FileNotFoundError("서버에 없습니다: %s" % path)
            if r.status == 403:
                raise PermissionError("볼 수 있는 권한이 없습니다: %s" % path)
            if r.status in (405, 501) and method == "PROPFIND":
                raise NetError("이 주소는 WebDAV가 아닙니다 (HTTP %d)" % r.status)
            raise NetError("서버 오류: HTTP %d %s" % (r.status, r.reason))
        return r

    def _drain(self, r):
        """다음 요청을 보낼 수 있게 응답을 마저 읽는다. 길면 연결을 버린다."""
        r.read(1 << 16)
        if not r.isclosed():
            self.c.close()         # 다음 요청 때 다시 잇는다

    def _props(self, path, depth):
        import xml.etree.ElementTree as ET
        r = self._ask("PROPFIND", path, {"Depth": depth, "Content-Type":
                                         'application/xml; charset="utf-8"'}, _DAV_BODY)
        if r.status != 207:
            self._drain(r)
            raise NetError("이 주소는 WebDAV가 아닙니다 (HTTP %d)" % r.status)
        out = []
        try:
            root = ET.fromstring(r.read())
        except ET.ParseError:
            raise NetError("서버가 보낸 목록을 읽을 수 없습니다") from None
        for e in root.iter("{DAV:}response"):
            raw = urlsplit((e.findtext("{DAV:}href") or "").strip()).path.rstrip("/")
            got = {}
            for p in e.iter("{DAV:}prop"):
                for x in p:
                    if x.tag == "{DAV:}resourcetype":
                        got["dir"] = got.get("dir") or x.find("{DAV:}collection") is not None
                    elif x.text and x.text.strip():
                        got.setdefault(x.tag, x.text.strip())
            try:
                t = parsedate_to_datetime(got["{DAV:}getlastmodified"]).timestamp()
            except (KeyError, ValueError, TypeError):
                t = 0.0
            size = got.get("{DAV:}getcontentlength", "0")
            out.append((raw, Entry(unquote(raw.rpartition("/")[2]), bool(got.get("dir")),
                                   int(size) if size.isdigit() else 0, t, False)))
        return out

    def ls(self, path):
        rows = self._props(path if path == "/" else path + "/", "1")
        me = path.rstrip("/")
        own = [r for r, _e in rows if unquote(r) == me]
        if not own and rows:       # 앞단 서버가 경로를 바꿔 보여 줌: 가장 짧은 것이 폴더 자신
            own = [min((r for r, _e in rows), key=len)]
        return [e for r, e in rows if r not in own]

    def stat(self, path):
        rows = self._props(path, "0")
        if not rows:
            raise FileNotFoundError("서버에 없습니다: %s" % path)
        return rows[0][1]

    def home(self):
        return "/"

    def read(self, path, off, n, size, owner):
        r = self._ask("GET", path, {"Range": "bytes=%d-%d" % (off, off + n - 1)})
        if r.status == 206:
            m = re.match(r"bytes (\d+)-", r.getheader("Content-Range") or "")
            if m and int(m[1]) != off:
                raise http.client.HTTPException("엉뚱한 자리를 받았습니다")
            data = r.read(n)
            if not r.isclosed():
                self._drain(r)
            return off, data
        if size > self.WHOLE and (off or n < size):
            self.c.close()
            raise NetError("이 서버는 파일을 이어 읽을 수 없습니다 (Range 미지원)")
        return 0, r.read()

    def unpark(self):
        pass


# ---------------------------------------------------------------- FTP, FTPS

_MONTHS = {m: i for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_UNIX = re.compile(r"^([-dlbcps])[-rwxsStTlL]{9}[+.@]?\s+\d+\s+\S+\s+(?:\S.*?\s+)??(\d+)\s+"
                   r"([A-Za-z]{3})\s+(\d{1,2})\s+(\d{4}|\d{1,2}:\d{2})\s(.+)$")
_DOS = re.compile(r"^(\d\d)-(\d\d)-(\d{4}|\d\d)\s+(\d{1,2}):(\d\d)\s*([AP]M)?\s+"
                  r"(<DIR>|\d+)\s+(.+)$", re.I)


def parse_list(line, now=None):
    """LIST 한 줄 -> Entry, 모르는 모양이면 None. 시각은 UTC로 친다(늘 같은 값이면 된다)."""
    m = _UNIX.match(line)
    if m:
        kind, size, mon, day, yt, name = m.groups()
        now = time.gmtime(now)
        mon, t = _MONTHS.get(mon.lower()), 0.0
        if mon:
            hh, _c, mm = yt.partition(":")
            y = now.tm_year if _c else int(yt)
            hm = (int(hh), int(mm)) if _c else (0, 0)
            try:
                t = float(calendar.timegm((y, mon, int(day)) + hm + (0,)))
                if _c and t > calendar.timegm(now) + 86400 * 2:    # 해가 없으면 지난 1년
                    t = float(calendar.timegm((y - 1, mon, int(day)) + hm + (0,)))
            except ValueError:
                t = 0.0
        link = kind == "l"
        if link:
            name = name.split(" -> ")[0]
        elif kind not in "-d":
            return None
        return Entry(name, kind == "d" or link and "." not in name, int(size), t, link)
    m = _DOS.match(line)
    if m:
        mo, d, y, hh, mm, ap, size, name = m.groups()
        y, hh = int(y), int(hh)
        y += 0 if y > 99 else 2000 if y < 70 else 1900
        if ap:
            hh = hh % 12 + (12 if ap.upper() == "PM" else 0)
        try:
            t = float(calendar.timegm((y, int(mo), int(d), hh, int(mm), 0)))
        except ValueError:
            t = 0.0
        isdir = size.upper() == "<DIR>"
        return Entry(name, isdir, 0 if isdir else int(size), t, False)
    return None


def _mdtm(s) -> float:
    try:
        return float(calendar.timegm(time.strptime(s[:14], "%Y%m%d%H%M%S")))
    except ValueError:
        return 0.0


class _FtpTls(ftplib.FTP_TLS):
    pin = None

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:           # 많은 서버가 제어 연결의 TLS 세션을 이어 쓰라고 한다
            conn = self.context.wrap_socket(conn, server_hostname=self.host,
                                            session=self.sock.session)
            if self.pin and not conn.session_reused:
                _pin_check(conn, self.pin)
        return conn, size


class _Ftp:
    def __init__(self, srv):
        self.srv = srv
        self.f = self.data = None
        self.owner, self.path, self.at = None, None, -1    # 열어 둔 줄기
        self.text = False          # 목록을 받느라 글자 모드(TYPE A)가 되어 있다

    # 글자는 latin-1로 주고받고(바이트 그대로), 이름의 인코딩은 여기서 다룬다
    def _enc(self):
        return self.srv.enc or self.srv.enc_found or "utf-8"

    def _out(self, s):
        try:
            return s.encode(self._enc()).decode("latin-1")
        except UnicodeEncodeError:
            raise FileNotFoundError("서버의 글자 인코딩으로 쓸 수 없는 이름입니다: %s" % s) from None

    def _name(self, s):
        b = s.encode("latin-1")
        if b.isascii():
            return s
        if not self.srv.enc and not self.srv.enc_found:
            try:
                b.decode("utf-8")
                self.srv.enc_found = "utf-8"
            except UnicodeDecodeError:
                self.srv.enc_found = "cp949"
            self.srv.note(enc_found=self.srv.enc_found)
        return b.decode(self._enc(), "replace")

    def _open(self, ctx=None):
        s = self.srv
        f = (_FtpTls(context=ctx, timeout=TIMEOUT, encoding="latin-1") if ctx else
             ftplib.FTP(timeout=TIMEOUT, encoding="latin-1"))
        self.f = f
        f.connect(s.host, s.port)
        if ctx:
            f.auth()
        return f

    def connect(self):
        s = self.srv
        if s.pw is None and s.user:
            raise AuthError("비밀번호가 필요합니다")
        try:
            if s.scheme == "ftps":
                try:
                    f = self._open(_context(not s.pin))
                except ssl.SSLCertVerificationError as exc:
                    self.f.close()
                    f = self._open(_context(False))
                    fp = _fp(f.sock.getpeercert(True) or b"")
                    f.close()
                    raise CertError("서버의 인증서를 확인할 수 없습니다 (%s)"
                                    % exc.verify_message, fp) from None
                if s.pin:
                    _pin_check(f.sock, s.pin)
                    f.pin = s.pin
            else:
                f = self._open()
        except ftplib.error_temp as exc:
            raise _Busy(str(exc)) from None
        except ftplib.error_perm as exc:
            raise NetError("서버가 연결을 받지 않습니다 (%s)" % self._say(exc)) from None
        try:
            f.login(self._out(s.user) or "anonymous", self._out(s.pw or ""))
        except ftplib.error_perm as exc:
            if re.search(r"too many|maximum|limit", str(exc), re.I):
                raise _Busy(str(exc)) from None
            raise AuthError("로그인하지 못했습니다 (%s)" % self._say(exc)) from None
        except ftplib.error_temp as exc:
            raise _Busy(str(exc)) from None
        if s.scheme == "ftps":
            try:
                f.prot_p()
            except ftplib.error_perm:
                raise NetError("서버가 파일 전송 암호화를 지원하지 않습니다") from None
        if s.feat is None:
            try:
                s.feat = f.sendcmd("FEAT").upper()
            except ftplib.error_perm:
                s.feat = ""
        if "UTF8" in s.feat and (s.enc or "utf-8") == "utf-8":
            if not s.enc_found:
                s.enc_found = "utf-8"
            try:
                f.sendcmd("OPTS UTF8 ON")
            except ftplib.Error:
                pass
        f.voidcmd("TYPE I")

    def _say(self, exc):
        return str(exc).encode("latin-1", "replace").decode(self._enc(), "replace")

    def close(self):
        for x in (self.data, self.f):
            if x is not None:
                try:
                    x.close()
                except OSError:
                    pass

    def unpark(self):
        """열어 둔 줄기를 끊고, 서버의 마지막 답을 읽어 다음 명령을 보낼 수 있게 한다."""
        d, self.data, self.owner = self.data, None, None
        if d is None:
            return
        d.close()
        if self.srv.mute:
            raise ConnectionResetError("연결을 새로 만듭니다")
        self.f.sock.settimeout(1.5)
        try:
            self.f.voidresp()
        except (ftplib.error_temp, ftplib.error_perm):
            pass                   # 426: 우리가 끊었으므로 당연하다
        except TimeoutError:       # 끊어도 답이 없는 서버(일부 FTPS): 다음부터 기다리지 않는다
            self.srv.mute = True
            raise ConnectionResetError("서버가 전송 중단에 답하지 않습니다") from None
        self.f.sock.settimeout(TIMEOUT)

    def _end(self):
        """끝까지 받았다: 서버의 "다 보냈다"는 답을 받는다."""
        d, self.data, self.owner = self.data, None, None
        for _ in range(16):        # TLS의 닫는 인사까지 읽어야 서버가 답한다
            if not d.recv(4096):
                break
        d.close()
        try:
            self.f.voidresp()
        except (ftplib.error_temp, ftplib.error_perm):
            pass

    def _lines(self, cmd, out):
        self.text = True           # retrlines가 TYPE A를 보내고 되돌리지 않는다
        self.f.retrlines(cmd, out.append)

    def _clean(self, binary=False):
        self.unpark()
        # 늦게 온 답이나 "421 유휴" 알림이 있으면 답이 하나씩 밀린다: 연결을 새로 만든다
        if select.select([self.f.sock], [], [], 0)[0]:
            raise ConnectionResetError("서버가 연결을 끊었습니다")
        if binary and self.text:   # 글자 모드로 받으면 파일이 깨진다
            self.f.voidcmd("TYPE I")
            self.text = False

    def _perm(self, exc, path):
        t = self._say(exc)
        if t[:3] in ("530", "532"):
            return AuthError("로그인이 필요합니다 (%s)" % t)
        if t[:3] == "550" and re.search(r"denied|permission|권한", t, re.I):
            return PermissionError("볼 수 있는 권한이 없습니다: %s" % path)
        if t[:3] in ("550", "553", "501"):
            return FileNotFoundError("서버에 없거나 볼 수 없습니다: %s" % path)
        return NetError("서버 오류: %s" % t)

    def _path(self, path, fn):
        """이름의 인코딩을 아직 모르면 utf-8, cp949 순서로 해 본다."""
        s = self.srv
        try:
            return fn(self._out(path))
        except ftplib.error_perm as exc:
            if not path.isascii() and not s.enc and not s.enc_found \
                    and str(exc)[:3] in ("550", "553", "501"):
                try:
                    out = fn(path.encode("cp949").decode("latin-1"))
                    s.enc_found = "cp949"
                    s.note(enc_found="cp949")
                    return out
                except (ftplib.error_perm, UnicodeEncodeError):
                    pass
            raise self._perm(exc, path) from None

    def ls(self, path):
        self._clean()
        out, lines = [], []
        if "MLST" in self.srv.feat or "MLSD" in self.srv.feat:
            def mlsd(p):
                del lines[:]
                self._lines("MLSD " + p, lines)
            self._path(path, mlsd)
            for ln in lines:
                facts, _s, name = ln.partition(" ")
                d = dict(x.lower().split("=", 1) for x in facts.split(";") if "=" in x)
                kind = d.get("type", "file")
                if kind in ("cdir", "pdir") or name in (".", ".."):
                    continue
                name, link = self._name(name), "slink" in kind or "symlink" in kind
                out.append(Entry(name, kind == "dir" or link and "." not in name,
                                 int(d["size"]) if d.get("size", "").isdigit() else 0,
                                 _mdtm(d.get("modify", "")), link))
            return out
        self._path(path, self.f.cwd)
        self._lines("LIST", lines)
        for ln in lines:
            e = parse_list(ln.rstrip("\r\n"))
            if e and e.name not in (".", ".."):
                out.append(e._replace(name=self._name(e.name)))
        return out

    def stat(self, path):
        self._clean(True)
        try:
            n = self._path(path, lambda p: self.f.sendcmd("SIZE " + p))
            t = self._path(path, lambda p: self.f.sendcmd("MDTM " + p))
            return Entry(path.rpartition("/")[2], False, int(n[4:].split()[0]),
                         _mdtm(t[4:].strip()), False)
        except (NetError, ValueError):       # SIZE/MDTM이 없는 서버: 폴더 목록에서 찾는다
            up, _s, name = path.rpartition("/")
            for e in self.ls(up or "/"):
                if e.name == name:
                    return e
            raise FileNotFoundError("서버에 없습니다: %s" % path) from None

    def home(self):
        self._clean()
        try:
            return self._name(self.f.pwd()) or "/"
        except ftplib.Error:
            return "/"

    def read(self, path, off, n, size, owner):
        if self.data is None or self.owner is not owner or owner is None \
                or self.path != path or self.at != off:
            self._clean(True)
            try:
                self.data = self._path(path, lambda p: self.f.transfercmd(
                    "RETR " + p, off or None))
            except ftplib.error_temp as exc:
                raise ConnectionResetError(self._say(exc)) from None
            self.owner, self.path, self.at = owner, path, off
        out = bytearray()
        while len(out) < n:
            b = self.data.recv(min(1 << 18, n - len(out)))
            if not b:
                break
            out += b
        self.at += len(out)
        if self.at >= size or len(out) < n:
            self._end()
        elif owner is None:
            self.unpark()
        return off, bytes(out)


# ---------------------------------------------------------------- SFTP

def sftp_available() -> bool:
    try:
        import paramiko  # noqa: F401
        return True
    except ImportError:
        return False


class _Sftp:
    def __init__(self, srv):
        self.srv = srv
        self.ssh = self.s = self.f = None
        self.path = None

    def connect(self):
        try:
            import paramiko
        except ImportError:
            raise NetError("SFTP에 필요한 paramiko가 없습니다") from None
        srv = self.srv
        if srv.pw is None and not srv.keyfile:
            raise AuthError("비밀번호가 필요합니다")

        class Policy(paramiko.MissingHostKeyPolicy):
            def missing_host_key(self, _client, _host, key):   # 로그인하기 전에 불린다
                fp = _fp(key.asbytes())
                if not srv.pin:
                    raise CertError("처음 연결하는 SSH 서버입니다", fp)
                if fp != srv.pin:
                    raise CertError("서버의 호스트 키가 전에 확인한 것과 다릅니다", fp, True)

        self.ssh = paramiko.SSHClient()
        self.ssh.set_missing_host_key_policy(Policy())
        key = srv.keyfile or None
        try:
            self.ssh.connect(srv.host, srv.port, srv.user, None if key else srv.pw,
                             key_filename=key, passphrase=(srv.pw or None) if key else None,
                             timeout=TIMEOUT, banner_timeout=TIMEOUT, auth_timeout=TIMEOUT,
                             allow_agent=False, look_for_keys=False)
            self.s = self.ssh.open_sftp()
        except CertError:
            raise
        except paramiko.PasswordRequiredException:
            raise AuthError("키 파일의 암호를 비밀번호 칸에 넣어 주세요") from None
        except paramiko.AuthenticationException as exc:
            raise AuthError("로그인하지 못했습니다 (%s)" % exc) from None
        except paramiko.SSHException as exc:
            raise ConnectionError(str(exc)) from None
        except OSError as exc:         # paramiko는 까닭을 errno 없이 준다
            if "Unable to connect" in str(exc):
                raise ConnectionRefusedError(str(exc)) from None
            raise
        except ValueError as exc:
            raise AuthError("키 파일을 읽을 수 없습니다 (%s)" % exc) from None
        self.s.get_channel().settimeout(TIMEOUT)

    def close(self):
        if self.ssh is not None:
            self.ssh.close()

    def unpark(self):
        f, self.f, self.path = self.f, None, None
        if f is not None:
            f.close()

    def _do(self, fn, path):
        import paramiko
        try:
            return fn()
        except FileNotFoundError:
            raise FileNotFoundError("서버에 없습니다: %s" % path) from None
        except PermissionError:
            raise PermissionError("볼 수 있는 권한이 없습니다: %s" % path) from None
        except paramiko.SSHException as exc:
            raise ConnectionError(str(exc)) from None
        except OSError as exc:
            if isinstance(exc, _LOST) or "closed" in str(exc).lower():
                raise ConnectionError(str(exc)) from None
            raise

    @staticmethod
    def _entry(name, a, link=False):
        return Entry(name, stat_.S_ISDIR(a.st_mode or 0), a.st_size or 0,
                     float(a.st_mtime or 0), link)

    def ls(self, path):
        out = []
        for a in self._do(lambda: self.s.listdir_attr(path), path):
            if stat_.S_ISLNK(a.st_mode or 0):
                try:
                    out.append(self._entry(a.filename, self.s.stat(
                        path.rstrip("/") + "/" + a.filename), True))
                except FileNotFoundError:
                    pass           # 끊어진 링크
                except PermissionError:
                    pass
            else:
                out.append(self._entry(a.filename, a))
        return out

    def stat(self, path):
        return self._entry(path.rpartition("/")[2],
                           self._do(lambda: self.s.stat(path), path))

    def home(self):
        try:
            return self._do(lambda: self.s.normalize("."), ".") or "/"
        except (FileNotFoundError, PermissionError):
            return "/"

    def read(self, path, off, n, size, owner):
        def go():
            if self.f is None or self.path != path:
                self.unpark()
                self.f = self.s.open(path, "rb")
                self.path = path
            return b"".join(self.f.readv([(off, n)]))      # 32KB씩 한꺼번에 청한다

        data = self._do(go, path)
        if owner is None:
            self.unpark()
        return off, data


_PROTO = {"webdav": _Dav, "webdavs": _Dav, "ftp": _Ftp, "ftps": _Ftp, "sftp": _Sftp}


# ---------------------------------------------------------------- 연결 묶음

class _Job:
    def __init__(self, fn):
        self.fn, self.ev = fn, threading.Event()
        self.out = self.exc = None
        self.old = False           # 전부터 있던 연결로 했다
        self.left = False          # 부른 쪽이 기다리지 않고 갔다


class _Conn(threading.Thread):
    """서버와의 연결 하나와, 그 연결로만 일하는 스레드."""

    def __init__(self, srv):
        super().__init__(daemon=True, name="remote")
        self.srv, self.q = srv, queue.SimpleQueue()
        self.proto = None
        self.used = False          # 전에 쓴 적이 있다: 쉬는 사이에 끊겼을 수 있다
        self.park = None           # 이 연결에 이어 읽던 줄기를 둔 RemoteFile
        self.start()

    def run(self):
        while True:
            try:
                job = self.q.get(timeout=IDLE_SEC)
            except queue.Empty:
                if self.srv._retire(self):
                    break
                continue
            if job is None:
                break
            try:
                if self.proto is None:
                    p = _PROTO[self.srv.scheme](self.srv)
                    try:
                        p.connect()
                    except BaseException:
                        p.close()
                        raise
                    self.proto = p     # 다 이어진 것만
                job.out = job.fn(self.proto)
            except BaseException as exc:
                job.exc = exc
            job.old, self.used = self.used, True
            with self.srv.cv:
                left = job.left
                job.ev.set()
            if left:               # 뒤처리도 여기서
                self.srv._release(self, _dead(job.exc))
        try:
            if self.proto is not None:
                self.proto.close()
        except Exception:
            pass


_FATAL = _LOST + (AuthError, CertError, _Busy, socket.gaierror)


def _dead(exc) -> bool:
    """이 오류가 난 연결은 버려야 하는지."""
    return isinstance(exc, _FATAL) or type(exc) is OSError


def _why(exc) -> str:
    if isinstance(exc, socket.gaierror):
        return "서버를 찾을 수 없습니다. 주소를 확인해 주세요"
    if isinstance(exc, TimeoutError):
        return "서버가 응답하지 않습니다"
    if isinstance(exc, ConnectionRefusedError):
        return "서버가 연결을 받지 않습니다. 포트와 방식을 확인해 주세요"
    if isinstance(exc, ssl.SSLError):
        return "암호화 연결에 실패했습니다 (%s)" % (exc.reason or exc)
    return "서버와 연결이 끊겼습니다 (%s)" % (str(exc) or type(exc).__name__)


class Server:
    def __init__(self, a, pw=None, enc=None, conns=None, keyfile=None, pin=None, keep=False):
        self.scheme, self.user, self.host, self.port = a.scheme, a.user, a.host, a.port
        self.key = key_of(a)
        self.pw, self.keep = pw, keep
        self.enc = enc or None         # 사용자가 고른 이름 인코딩 (None: 자동)
        self.enc_found = saved().get(self.key, {}).get("enc_found")
        self.keyfile, self.pin = keyfile or None, pin or None
        self.limit = conns if isinstance(conns, int) and 1 <= conns <= 16 else CONNS
        self.cap = self.limit          # 서버가 너무 많다고 하면 줄어든다
        self.digest, self.nc, self.feat = None, 0, None
        self.mute = False              # FTP: 받다가 끊어도 답이 없는 서버
        self.lock = threading.Lock()
        self.cv = threading.Condition()
        self.conns, self.idle = [], []
        self.closed = False

    def note(self, **kw):
        _note(self.key, **kw)

    def close(self):
        with self.cv:
            self.closed = True
            idle, self.idle = self.idle, []
            for c in idle:
                self.conns.remove(c)
                c.q.put(None)
            self.cv.notify_all()

    def _retire(self, c) -> bool:
        with self.cv:
            if c not in self.idle:
                return False
            self.idle.remove(c)
            self.conns.remove(c)
            return True

    def _acquire(self, stop, prio, owner):
        with self.cv:
            while True:
                if stop and stop():
                    raise InterruptedError("중단됨")
                if self.closed:
                    raise NetError("연결을 닫았습니다")
                # 하나는 보고 있는 것(재생, 크게 보기)을 위해 남겨 둔다
                room = self.cap if prio or self.cap < 2 else self.cap - 1
                if len(self.conns) - len(self.idle) < room:
                    c = next((x for x in self.idle if owner and x.park is owner), None) \
                        or next((x for x in reversed(self.idle) if x.park is None), None)
                    if c is None and len(self.conns) < self.cap:
                        c = _Conn(self)
                        self.conns.append(c)
                        return c
                    c = c or self.idle[0]          # 가장 오래 놓아둔 줄기를 뺏는다
                    self.idle.remove(c)
                    return c
                self.cv.wait(0.1)

    def _flush(self):
        with self.cv:
            for c in [x for x in self.idle if x.park is None]:
                self.idle.remove(c)
                self.conns.remove(c)
                c.q.put(None)

    def _release(self, c, dead=False, park=None):
        with self.cv:
            if dead or self.closed:
                if c in self.conns:
                    self.conns.remove(c)
                c.q.put(None)
            else:
                c.park = park
                self.idle.append(c)
            self.cv.notify_all()

    def call(self, fn, stop=None, prio=False, owner=None):
        """fn(프로토콜)을 연결 하나에서 부른다. 끊긴 연결이면 새로 이어 한 번 더 한다."""
        tries, until = 0, time.monotonic() + 2 * TIMEOUT
        while True:
            c = self._acquire(stop, prio, owner)
            job = _Job(fn)
            c.q.put(job)
            while not job.ev.wait(0.1):
                if stop and stop():
                    with self.cv:
                        if not job.ev.is_set():
                            job.left = True
                    if not job.left:
                        self._release(c, _dead(job.exc))
                    raise InterruptedError("중단됨")
            exc = job.exc
            if exc is None:
                keep = owner if getattr(c.proto, "owner", None) is owner else None
                self._release(c, park=keep)
                if owner is not None and owner.closed:
                    self.drop(owner)       # 읽는 사이에 닫혔다
                return job.out
            self._release(c, _dead(exc))
            if isinstance(exc, _Busy):
                with self.cv:
                    n = len(self.conns)
                    if n:
                        self.cap = max(1, min(self.cap, n))
                if n and time.monotonic() < until:
                    continue           # 있는 연결이 빌 때까지 기다린다
                if time.monotonic() < until and not (stop and stop()):
                    time.sleep(0.5)    # 방금 닫은 연결을 서버가 아직 세고 있을 수 있다
                    continue
                raise NetError("서버의 동시 접속 수가 찼습니다 (%s)" % exc)
            if isinstance(exc, (AuthError, CertError)):
                raise exc
            if isinstance(exc, _FATAL):
                if job.old and not isinstance(exc, TimeoutError):
                    self._flush()      # 쉬던 다른 연결도 끊겼을 것이다: 새로 잇는다
                    if time.monotonic() < until:
                        continue
                tries += 1
                if tries < 2 and not isinstance(exc, (socket.gaierror, TimeoutError,
                                                      ConnectionRefusedError)):
                    continue
                raise NetError(_why(exc)) from exc
            if type(exc) is OSError:   # 네트워크가 꺼짐 등
                raise NetError(str(exc)) from exc
            raise exc

    def drop(self, owner):
        """닫은 파일의 줄기를 정리한다. 기다리지 않는다."""
        with self.cv:
            c = next((x for x in self.idle if x.park is owner), None)
            if c is None:
                return
            self.idle.remove(c)
            job = _Job(lambda p: p.unpark())
            job.left = True
            c.q.put(job)

    def ls(self, path, stop=None, prio=False):
        """폴더 하나의 목록. 이름에 / 나 \\ 가 든 것은 열 수 없으므로 뺀다."""
        base = self.key + path.rstrip("/") + "/"
        out = [e for e in self.call(lambda p: p.ls(path), stop, prio)
               if e.name and e.name not in (".", "..") and not re.search(r"[/\\\r\n\0]", e.name)]
        for e in out:
            STAT[base + e.name] = e
        return out


# ---------------------------------------------------------------- 파일 읽기

STAT: dict = {}                # 주소 -> Entry (목록에서 본 것)
B = 65536                      # 메모리에 두는 한 칸


class _Cache:
    """파일들의 읽은 칸을 최근 것부터 CAP바이트까지 둔다."""
    CAP = 160 << 20

    def __init__(self):
        self.d, self.n, self.lock = OrderedDict(), 0, threading.Lock()

    def get(self, k):
        with self.lock:
            v = self.d.get(k)
            if v is not None:
                self.d.move_to_end(k)
            return v

    def put(self, key, off, data, size):
        with self.lock:
            for i in range(0, len(data), B):
                v = data[i:i + B]
                if len(v) < B and off + i + len(v) < size:
                    break              # 칸을 다 채우지 못한 조각
                k = (key, (off + i) // B)
                old = self.d.pop(k, None)
                self.n += len(v) - (len(old) if old else 0)
                self.d[k] = v
            while self.n > self.CAP:
                self.n -= len(self.d.popitem(False)[1])

    def clear(self):
        with self.lock:
            self.d.clear()
            self.n = 0


CACHE = _Cache()


class RemoteFile:
    """원격 파일을 여느 파일처럼 읽는다. 차례로 읽으면 뒤에서 미리 받아 둔다."""
    STEP = 1 << 20             # 이어 읽을 때 한 번에 받는 최대 크기
    AHEAD = 24 << 20           # 재생 중 미리 받아 둘 양
    BIG = 8 << 20              # 이보다 큰 파일만 미리 받는다

    def __init__(self, srv, path, size, mtime, stop=None, prio=False):
        self.srv, self.path, self.size = srv, path, size
        self.key = (srv.key, path, size, mtime)
        self.stop, self.prio = stop, prio
        self.pos, self.closed = 0, False
        self.ends = OrderedDict()  # 받은 구간의 끝 칸 -> 그 크기 (이어 읽는지 보려고)
        self.cv = threading.Condition()
        self.run = 0               # 이어서 받은 양
        self.ahead = -1            # 미리 받는 스레드가 다음에 받을 자리 (-1: 쉰다)
        self.busy = -1             # 지금 받고 있는 자리
        self.thread = None

    def _stopped(self):
        return self.closed or bool(self.stop and self.stop())

    def _fetch(self, off, n):
        n = min(n, self.size - off)
        at, data = self.srv.call(lambda p: p.read(self.path, off, n, self.size, self),
                                 self._stopped, self.prio, self)
        CACHE.put(self.key, at, data, self.size)
        got = data[off - at:off - at + n]
        if len(got) < n:
            raise NetError("파일이 끝까지 오지 않았습니다. 서버에서 바뀌었으면 새로고침해 주세요")
        return got

    def _miss(self, b, n):
        """칸 b부터 n바이트가 필요하다. 받은 것을 돌려준다 (칸 b의 처음부터)."""
        off = b * B
        with self.cv:              # 미리 받는 중인 자리면 기다린다
            while self.ahead >= 0:
                lo = self.busy if self.busy >= 0 else self.ahead
                if not lo <= off < lo + 2 * self.STEP:
                    break
                if self._stopped():
                    raise InterruptedError("중단됨")
                self.cv.wait(0.1)
                v = CACHE.get((self.key, b))
                if v is not None:
                    return v
            self.ahead = -1        # 다른 곳으로 옮겼거나 놓쳤다
        win = self.ends.pop(b, 0)
        self.run = self.run + win if win else 0
        want = max(min(win * 2, self.STEP), 2 * B, -(-n // B) * B)
        want = min(want, 8 << 20)
        got = self._fetch(off, want)
        self.ends[b + -(-len(got) // B)] = want
        while len(self.ends) > 4:
            self.ends.popitem(False)
        if self.prio and self.size > self.BIG and self.run >= 1 << 19:
            with self.cv:
                self.ahead = off + want
                if self.thread is None:
                    self.thread = threading.Thread(target=self._pre, daemon=True)
                    self.thread.start()
                self.cv.notify_all()
        return got

    def _pre(self):
        """재생이 끊기지 않게 읽는 자리의 앞을 채워 둔다."""
        while True:
            with self.cv:
                self.busy = -1
                self.cv.notify_all()
                while not self._stopped() and (
                        self.ahead < 0 or self.ahead >= self.size
                        or self.ahead - self.pos > self.AHEAD):
                    self.cv.wait(0.25)
                if self._stopped():
                    return
                at = self.busy = self.ahead
            try:
                if CACHE.get((self.key, at // B)) is None:
                    self._fetch(at, self.STEP)
                    step = self.STEP
                else:
                    step = B
            except Exception:
                with self.cv:      # 읽는 쪽이 직접 받아 보고 알린다
                    if self.ahead == at:
                        self.ahead = -1
                        self.ends[at // B] = self.STEP
                continue
            with self.cv:
                if self.ahead == at:
                    self.ahead = at + step

    def read(self, n=-1):
        if self.closed:
            raise ValueError("닫힌 파일입니다")
        left = max(0, self.size - self.pos)
        n = left if n is None or n < 0 else min(n, left)
        out = []
        while n > 0:
            b, o = divmod(self.pos, B)
            v = CACHE.get((self.key, b))
            if v is None:
                v = self._miss(b, o + n)
            v = v[o:o + n] if o or len(v) > n else v
            if not v:
                raise NetError("파일을 읽지 못했습니다")
            out.append(v)
            self.pos += len(v)
            n -= len(v)
        return out[0] if len(out) == 1 else b"".join(out)

    def seek(self, off, whence=0):
        self.pos = max(0, off + (0, self.pos, self.size)[whence])
        return self.pos

    def tell(self):
        return self.pos

    def seekable(self):
        return True

    def readable(self):
        return True

    def close(self):
        if not self.closed:
            self.closed = True
            with self.cv:
                self.cv.notify_all()
            self.srv.drop(self)

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        self.close()


# ---------------------------------------------------------------- 망고뷰가 쓰는 것

def stat(addr, stop=None, fresh=False) -> Entry:
    addr = norm(addr)
    e = None if fresh else STAT.get(addr)
    if e is None:
        a = parse(addr)
        e = Entry("", True, 0, 0.0, False) if a.path == "/" else server(addr).call(
            lambda p: p.stat(a.path), stop)
        STAT[addr] = e
    return e


def isdir(addr) -> bool:
    """폴더인지. 서버에 묻지 않으므로 창이 멈추지 않는다: 본 적이 없으면 이름으로 짐작한다."""
    addr = norm(addr)
    e = STAT.get(addr)
    return e.isdir if e is not None else not addr.lower().endswith(".zip")


def open_file(addr, stop=None, prio=False) -> RemoteFile:
    addr = norm(addr)
    e = stat(addr, stop)
    if e.isdir:
        raise IsADirectoryError("폴더입니다: %s" % addr)
    return RemoteFile(server(addr), parse(addr).path, e.size, e.mtime, stop, prio)


def listdir(addr, stop=None):
    a = parse(addr)
    return server(addr).ls(a.path, stop)


def probe(addr, stop=None):
    """열 수 있는지 확인하고 지금 상태를 알아 둔다. 안 되면 예외."""
    addr = norm(addr)
    if isdir(addr):
        listdir(addr, stop)
        STAT.setdefault(addr, Entry(label(addr), True, 0, 0.0, False))
    else:
        stat(addr, stop, fresh=True)


def walk(addr, stop=None, deep=True):
    """(상대 폴더, [Entry]) 목록. 여러 폴더를 한꺼번에 훑는다. 볼 권한이 없는 폴더는 건너뛴다.
    링크된 폴더는 순환할 수 있어 따라가지 않는다."""
    srv, top = server(addr), parse(addr).path.rstrip("/")
    out = []

    def ls(rel):
        return srv.ls(top + "/" + rel if rel else top or "/", stop)

    ex = ThreadPoolExecutor(max(1, srv.cap))
    try:
        todo = {ex.submit(ls, ""): ""}
        while todo:
            done, _rest = wait(todo, timeout=0.2, return_when=FIRST_COMPLETED)
            if stop and stop():
                break
            for f in done:
                rel = todo.pop(f)
                try:
                    items = f.result()
                except (FileNotFoundError, PermissionError):
                    if not rel:
                        raise
                    continue
                out.append((rel, items))
                if deep and rel.count("/") < 60:
                    for e in items:
                        if e.isdir and not e.link:
                            r = rel + "/" + e.name if rel else e.name
                            todo[ex.submit(ls, r)] = r
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    return out


if not getattr(sys, "frozen", False):      # 소스로 실행할 때 SFTP 라이브러리의 자리
    _libs = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "_libs")
    if os.path.isdir(_libs) and _libs not in sys.path:
        sys.path.append(_libs)
