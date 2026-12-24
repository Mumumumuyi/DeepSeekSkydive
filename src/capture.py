# -*- coding: utf-8 -*-
"""屏幕截图（mss）→ 缩到 picture 宽度 → JPEG base64。

坐标系：desktop pixel = 真实屏幕物理像素；模型坐标由 coord_space 决定：
  - coord_space=1000（正式链路）= 0..1000 归一化，x/y 各自按图宽/图高。DeepSeek V4.1 Flash 的原生定位
    坐标系就是它：同一批图实测，像素坐标命中 2/8、误差 133px+，归一化命中 8/8、误差 3px。
  - coord_space=0 = picture pixel（发给模型的小图像素）
desktop = origin + coord * (screen / coord_space 或 picture)
  - monitor=1（默认）= 主屏，origin 通常 (0,0)
  - monitor=N = mss.monitors[N]（多显示器），origin 为该屏左上角（可能为负）
  - monitor=0 = 所有显示器拼成的虚拟桌面（mss.monitors[0]）
"""
import base64
import io
from dataclasses import dataclass

import mss
from PIL import Image


def _new_sct():
    # mss 10.x 起 mss.mss 改名为 mss.MSS（旧名仍可用但会告警）
    cls = getattr(mss, "MSS", None)
    if cls is None:
        cls = mss.mss
    return cls()


def list_monitors():
    """枚举显示器：index 与 mss.monitors 的下标一致（1 = 主屏）。"""
    sct = _new_sct()
    try:
        out = []
        for i, m in enumerate(sct.monitors):
            if i == 0:
                continue  # 0 = 全部显示器的包围盒，不放进来
            out.append({
                "index": i,
                "left": int(m["left"]),
                "top": int(m["top"]),
                "width": int(m["width"]),
                "height": int(m["height"]),
                "name": str(m.get("name", "") or ""),
                "is_primary": bool(m.get("is_primary", i == 1)),
            })
        return out
    finally:
        try:
            sct.close()
        except Exception:
            pass


@dataclass
class ScreenShot:
    data: str           # base64 JPEG
    picture_w: int
    picture_h: int
    screen_w: int
    screen_h: int
    jpeg_bytes: int = 0
    origin_x: int = 0   # 截图区域左上角（desktop 物理像素）
    origin_y: int = 0
    coord_space: int = 0   # 1000 = 模型用 0..1000 归一化坐标；0 = 用 picture 像素

    @property
    def coord_w(self):
        return self.coord_space or self.picture_w

    @property
    def coord_h(self):
        return self.coord_space or self.picture_h

    @property
    def scale_x(self):
        return self.screen_w / float(self.coord_w)

    @property
    def scale_y(self):
        return self.screen_h / float(self.coord_h)

    def to_desktop(self, px, py):
        return (self.origin_x + float(px) * self.scale_x,
                self.origin_y + float(py) * self.scale_y)

    def desktop_rect(self):
        return (self.origin_x, self.origin_y, self.screen_w, self.screen_h)


class ScreenCapture:
    def __init__(self, monitor=1, coord_space=0):
        self.coord_space = int(coord_space)
        try:
            self.monitor_index = int(monitor)
        except Exception:
            self.monitor_index = 1
        self._sct = None
        self._mon = None

    def _ensure(self):
        if self._sct is None:
            self._sct = _new_sct()
            mons = self._sct.monitors
            idx = self.monitor_index
            if idx < 0 or idx >= len(mons):
                idx = 1
            self._mon = mons[idx]
        return self._sct, self._mon

    def grab(self, picture_width=1280, jpeg_quality=70):
        sct, mon = self._ensure()
        shot = sct.grab(mon)
        w, h = shot.size
        try:
            img = Image.frombytes("RGB", (w, h), shot.rgb)
        except Exception:
            img = Image.frombytes("RGB", (w, h), shot.bgra, "raw", "BGRX")
        pw = min(int(picture_width), w)
        ph = max(1, int(round(h * pw / float(w))))
        if (pw, ph) != (w, h):
            img = img.resize((pw, ph), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=int(jpeg_quality))
        raw = buf.getvalue()
        return ScreenShot(
            data=base64.b64encode(raw).decode("ascii"),
            picture_w=pw, picture_h=ph,
            screen_w=w, screen_h=h,
            jpeg_bytes=len(raw),
            origin_x=int(mon.get("left", 0)),
            origin_y=int(mon.get("top", 0)),
            coord_space=self.coord_space,
        )

    def close(self):
        try:
            if self._sct is not None:
                self._sct.close()
        except Exception:
            pass
        self._sct = None
        self._mon = None
