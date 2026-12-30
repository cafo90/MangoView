# -*- coding: utf-8 -*-
"""크게 보기의 대사 목록."""
from __future__ import annotations

import bisect
import time

import tkinter as tk

from .formats import is_video
from .theme import ACC, FG_DIM, FG_DIM2, HDR_LINE, PV_PANEL
from .translate import needs_trans
from .util import fmt_dur
from .widgets import _font, _tkfont, fit_text


class CuesMixin:
    """크게 보기의 대사 목록."""

    # ---- 대사 목록: 자막 전체를 오른쪽에 보기
    CUE_BACK = 2.0      # 마우스가 목록을 벗어난 뒤 다시 따라가기까지(초)
    CUE_AIM = 3.0       # 목록 위에서 마우스를 움직인 뒤 이만큼은 줄을 옮기지 않는다(초)

    @staticmethod
    def _cue_new():
        """동영상마다 새로 시작하는 목록 상태. box: 그려져 있는 자리(없으면 None)."""
        return {"tr": None, "n": -1, "cues": [], "top": 0, "last": 0, "cur": -1, "pin": None,
                "hold": False, "back": 0.0, "aim": 0.0, "sig": None, "box": None, "bar": None, "rows": [], "hot": -1,
                "ptr": None, "t": 0.0, "nt": 0.0, "h": {}, "hkey": None, "st": None}

    def _cue_shown(self):
        """목록에 대사를 보여 줄 때인지."""
        pv = self.preview
        return bool(pv and self._cue_on.get() and self._ss is None and pv["vdisp"] is not None
                    and not pv.get("err") and self._sub_track() is not None)

    def _cue_room(self):
        """목록 자리를 비워 둘 때인지. 자막이 있는 줄 아는 동영상이면 열리기 전부터
        비워 두어, 넘길 때 그림이 움직이지 않게 한다."""
        if self._cue_shown():
            return True
        pv, pl = self.preview, self._player
        if not (pv and self._cue_on.get() and self._ss is None and is_video(pv["rec"])
                and not pv.get("err")):
            return False
        if pl is not None and pv["vdisp"] is not None and pl.side_done and pl.looked:
            return False               # 다 찾아봤는데 없다
        mark = self.sub_marks.get(pv["rec"])
        return bool(mark and mark[0])

    def _cue_fonts(self, ch):
        """(대사, 시각) 글꼴. 4K 전체화면처럼 아주 큰 화면에서만 조금 키운다."""
        k = max(1.0, ch / 110.0 / _tkfont(_font(10)).measure("가"))
        return _font(int(10 * k)), _font(int(9 * k))

    def _cue_width(self, cw, ch):
        return int(max(200, min(_tkfont(self._cue_fonts(ch)[1]).measure("가") * 30, cw * 0.4)))

    def _cue_toggle(self):
        pv = self.preview
        if pv is None or not is_video(pv["rec"]) or self._ss is not None:
            return
        if not self._cue_on.get() and self._sub_none():
            return
        self._cue_on.set(not self._cue_on.get())
        self._cue_apply()

    def _cue_apply(self):
        pv = self.preview
        if pv is None:
            return
        pv["cue"]["hold"] = False
        self._sub_row(True)
        self._cue_refresh()

    def _cue_refresh(self):
        """목록이 나타나거나 사라짐: 그림도 남은 자리에 다시 맞춘다."""
        self._render_preview(strip=False)

    def _cue_text(self, cue):
        """(보여 줄 글, 번역을 기다리는 원문인지). 화면 자막과 같은 설정을 따른다."""
        text, mode, pl = cue[2], self._tr_mode.get(), self._player
        tr, tw, d = self._sub_track(), pl.trans, pl.trans_data
        if (mode == "off" or tr.lang == "ko" or not needs_trans(text)
                or tw is not None and tw.track is tr and tw.skip):
            return text[:400], False
        ko = d.ko.get(d.key(cue)) if d is not None else None
        if not ko:
            return text[:400], bool(tw is not None and tw.track is tr and tw.online)
        return (ko if mode == "ko" else text + "\n" + ko)[:400], False

    def _cue_sync(self):
        """자막과 재생 위치를 읽어 목록과 지금 줄을 맞춘다."""
        q, pl, tr = self.preview["cue"], self._player, self._sub_track()
        now = time.monotonic()         # 한창 읽는 중에는 0.5초에 한 번만 옮겨 온다
        if tr is not q["tr"] or len(tr) != q["n"] and now - q["nt"] > 0.5:
            q["nt"] = now
            old = q["cues"][q["top"]] if tr is q["tr"] and q["top"] < len(q["cues"]) else None
            q["n"] = len(tr)
            q["cues"] = tr.cues()
            q["tr"] = tr
            # 앞에 끼어든 줄이 있어도 보던 자리는 그대로
            q["top"] = bisect.bisect_left(q["cues"], old) if old else 0
        t = pl.position() - self._sub_offset()
        pin = q["pin"]
        if pin is not None and not pin[0] - 1.0 <= t < pin[0]:
            pin = q["pin"] = None
        # 고른 줄은 조금 앞에서 재생을 시작하므로 그동안에도 지금 줄로 친다
        q["cur"] = (bisect.bisect_left(q["cues"], pin) if pin else
                    bisect.bisect_right(q["cues"], (t, float("inf"), "")) - 1)

    def _cue_tick(self):
        """재생 중 계속 불린다: 달라진 것이 있을 때만 다시 그린다."""
        pv = self.preview
        q, now = pv["cue"], time.monotonic()
        if now - q["t"] < 0.1:
            return
        q["t"] = now
        st = (self._cue_room(), self._cue_shown())
        if st != q["st"]:
            self._cue_refresh()
        elif st[1]:
            if not q["tr"].whole:
                self._player.scan_subs()
            self._cue_sync()
            if self._cue_sig() != q["sig"]:
                self._cue_draw()

    def _cue_sig(self):
        q, pl = self.preview["cue"], self._player
        d = pl.trans_data
        return (id(q["tr"]), q["n"], q["cur"], q["top"], self._sub_offset(), self._tr_mode.get(),
                len(d.ko) if d is not None else 0, self._cue_head(),
                self._cue_free())

    def _cue_free(self):
        """목록을 저절로 옮겨도 되는지. 마우스가 올라가 있으면 누르려는 줄이
        그 순간 다른 줄로 바뀌지 않게 조심한다."""
        q, now, pan = self.preview["cue"], time.monotonic(), self.preview["pan"]
        if pan and pan.get("cue") is not None:
            return False               # 누르고 있는 중
        if q["ptr"] and self._cue_at(*q["ptr"]) is not None:
            return not q["hold"] and now - q["aim"] > self.CUE_AIM
        return not q["hold"] or now > q["back"]

    def _cue_head(self):
        tr, sc = self._sub_track(), self._player.scan
        tx = "%s줄  ·  %s" % (format(self.preview["cue"]["n"], ","),
                             self._sub_made(self._player, tr))
        if tr.whole:
            return tx
        return tx + ("  ·  읽은 데까지" if sc is None or sc.error else
                     "  ·  읽는 중 %d%%" % min(99, sc.part * 100))

    def _cue_draw(self):
        """보이는 줄만 그린다. 줄마다 높이가 달라 위에서부터 쌓는다."""
        pv = self.preview
        cv, q = pv["canvas"], pv["cue"]
        cv.delete("cue")
        free = self._cue_free()                  # 지금 그려져 있는 자리로 본다
        q.update(box=None, bar=None, rows=[], hot=-1)
        cw, ch = self._pv_full()
        q["st"] = room, ready = self._cue_room(), self._cue_shown()
        if not room or cw < 300:
            self._cue_cursor()
            return
        font, small = self._cue_fonts(ch)
        pad, w, right = 14, self._cue_width(cw, ch), cw
        x, y0, y1 = right - w, 0, ch
        if pv["fs"] and pv["rtop"]:              # 겹쳐 나온 바에 가리지 않게
            y0 += pv["top"].winfo_reqheight()
        if pv["fs"] and pv["rbot"]:
            y1 -= sum(pv[k].winfo_reqheight() for k in ("bot", "scale", "strip", "line", "vbar"))
        y1 = max(y0 + 80, y1)
        tx = x + pad + _tkfont(small).measure("0:00:00") + 10
        width = right - pad - 8 - tx
        tag = ("cue",)
        cv.create_rectangle(x, y0, right, y1, fill=PV_PANEL, outline="", tags=tag)
        cv.create_line(x, y0, x, y1, fill=HDR_LINE, tags=tag)
        q["box"] = (x, y0, right, y1)
        if not ready:
            cv.create_text(x + pad, y0 + 9, text="자막 여는 중…", fill=FG_DIM2, font=small,
                           anchor="nw", tags=tag)
            self._cue_cursor()
            return
        self._cue_sync()
        cv.create_text(x + pad, y0 + 9, text=fit_text(small, self._cue_head(), w - 2 * pad),
                       fill=FG_DIM, font=small, anchor="nw", tags=tag)
        top, bottom, gap = y0 + _tkfont(small).metrics("linespace") + 18, y1 - 8, 10
        if q["hkey"] != (width, font):
            q["hkey"], q["h"] = (width, font), {}

        def height(i):
            text = self._cue_text(q["cues"][i])[0]
            h = q["h"].get(text)
            if h is None:
                t = cv.create_text(0, 0, text=text, width=width, font=font, anchor="nw")
                b = cv.bbox(t)
                cv.delete(t)
                h = q["h"][text] = b[3] - b[1] + gap
            return h

        def back(i, room):
            """i번째 줄까지 room 안에 들어가게 할 때의 맨 위 줄."""
            room -= height(i)
            while i > 0 and room >= height(i - 1):
                i -= 1
                room -= height(i)
            return i

        n, cur, room = len(q["cues"]), q["cur"], bottom - top
        q["last"] = back(n - 1, room) if n else 0
        if n and free:
            q["hold"] = False
            c = max(0, cur)                      # 보이는 동안은 그대로 두고, 벗어나면 옮긴다
            if not back(c, room) <= q["top"] <= c:
                q["top"] = back(c, room // 4)
        q["top"] = max(0, min(q["last"], q["top"]))

        cv.create_rectangle(0, 0, 0, 0, fill="#2a2e35", outline="", state="hidden",
                            tags=("cue", "cuehot"))
        if not n:
            cv.create_text(x + pad, top, text="아직 읽은 대사가 없습니다", fill=FG_DIM2,
                           font=small, anchor="nw", tags=tag)
        y, i, off = top, q["top"], self._sub_offset()
        while i < n and (i == q["top"] or y + height(i) <= bottom):
            h, (text, wait) = height(i), self._cue_text(q["cues"][i])
            if i == cur:
                cv.create_rectangle(x + 5, y, right - 14, y + h, fill="#3a2c26", outline="",
                                    tags=tag)
                cv.create_rectangle(x + 5, y, x + 8, y + h, fill=ACC, outline="", tags=tag)
            cv.create_text(x + pad, y + gap // 2 + 1, text=fmt_dur(max(0, q["cues"][i][0] + off)),
                           fill=ACC if i == cur else FG_DIM2, font=small, anchor="nw", tags=tag)
            cv.create_text(tx, y + gap // 2, text=text, width=width, font=font, anchor="nw",
                           fill=FG_DIM2 if wait else "#ffffff" if i == cur else FG_DIM, tags=tag)
            q["rows"].append((y, y + h, i))
            y += h
            i += 1
        if q["last"] > 0:                        # 스크롤바
            bh = max(28, int(room * len(q["rows"]) / float(n)))
            by = top + int((room - bh) * q["top"] / float(q["last"]))
            q["bar"] = (top, room - bh, by, bh)
            cv.create_rectangle(right - 9, by, right - 5, by + bh, fill="#6f747c", outline="",
                                tags=tag)
        for t in ("sub", "toast"):
            cv.tag_raise(t)
        q["sig"] = self._cue_sig()
        self._cue_hot()

    def _cue_at(self, x, y):
        """그 자리가 목록 안이면 줄 번호, "bar"(스크롤바), -1(빈 곳). 밖이면 None."""
        q = self.preview["cue"]
        b = q["box"]
        if b is None or not (b[0] <= x < b[2] and b[1] <= y < b[3]):
            return None
        if q["bar"] and x >= b[2] - 14:
            return "bar"
        return next((i for y0, y1, i in q["rows"] if y0 <= y < y1), -1)

    def _cue_motion(self, e):
        pv = self.preview
        if pv is None:
            return
        q, now = pv["cue"], time.monotonic()
        was = q["ptr"] and self._cue_at(*q["ptr"]) is not None
        q["ptr"] = (e.x, e.y) if e.type == tk.EventType.Motion else None
        if q["ptr"] and self._cue_at(e.x, e.y) is not None:
            q["aim"] = now
        elif was:
            q["back"] = now + self.CUE_BACK
        self._cue_hot()

    def _cue_hot(self):
        """마우스 아래의 줄을 밝힌다."""
        pv = self.preview
        q, cv = pv["cue"], pv["canvas"]
        at = self._cue_at(*q["ptr"]) if q["ptr"] else None
        hot = at if isinstance(at, int) else -1
        if hot == q["hot"]:
            return
        q["hot"] = hot
        row = next((r for r in q["rows"] if r[2] == hot), None)
        if row and hot != q["cur"]:
            cv.coords("cuehot", q["box"][0] + 5, row[0], q["box"][2] - 14, row[1])
            cv.itemconfigure("cuehot", state="normal")
        else:
            cv.itemconfigure("cuehot", state="hidden")
        self._cue_cursor()

    def _cue_cursor(self):
        if not self.preview["pan"]:
            self._pv_cursor()

    def _cue_scroll(self, top):
        """직접 훑어보기: 마우스가 목록을 벗어날 때까지 따라가지 않는다."""
        q = self.preview["cue"]
        q["hold"], q["back"] = True, time.monotonic() + self.CUE_BACK
        q["top"] = max(0, min(q["last"], top))
        self._cue_draw()

    def _cue_follow(self):
        """키로 영상을 옮김: 훑어보던 중이거나 마우스가 올라가 있어도 지금 대사로 따라간다."""
        self.preview["cue"].update(hold=False, back=0.0, aim=0.0, pin=None)

    def _cue_bar(self, y, grab):
        q = self.preview["cue"]
        if q["bar"]:
            top, span, _by, _bh = q["bar"]
            self._cue_scroll(int(round(q["last"] * (y - grab - top) / float(max(1, span)))))

    def _cue_press(self, e):
        """목록을 눌렀으면 True. 대사는 뗄 때 같은 줄이면 간다."""
        pv = self.preview
        q, at = pv["cue"], self._cue_at(e.x, e.y)
        if at is None:
            return False
        p = pv["pan"] = {"geo": None, "moved": False, "vid": False, "cue": at, "grab": None}
        if at == "bar":
            _top, _span, by, bh = q["bar"]
            p["grab"] = e.y - by if by <= e.y < by + bh else bh // 2
            self._cue_bar(e.y, p["grab"])
        elif at >= 0:
            p["cue"] = q["cues"][at]
        return True

    def _cue_go(self, cue):
        q = self.preview["cue"]
        q["hold"], q["pin"] = False, cue
        self.jump_to(self.preview["rec"].name, cue[0] + self._sub_offset())
        self._cue_draw()
