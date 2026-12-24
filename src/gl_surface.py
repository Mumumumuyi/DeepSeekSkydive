# -*- coding: utf-8 -*-
"""HUD 的 GPU 表面：无边框置顶窗口 + OpenGL 着色器 + 垂直同步（跟随显示器原生刷新率）。

透明：DwmEnableBlurBehindWindow(空区域) 让 DWM 按帧缓冲的预乘 alpha 合成，边缘和阴影都是真半透明。
鼠标：GL 窗口没有逐像素命中测试，由调用方按光标位置切换 WS_EX_TRANSPARENT（set_click_through）。
本文件只管「窗口 + 着色器 + 贴图」，形态与动画在 glass_hud.py；除构造外都在渲染线程里调用。
着色器与 glass_hud.HudRenderer（CPU 后备）画法一致，改一处要同步另一处。
"""
import ctypes
from ctypes import wintypes

import numpy as np

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
gl = ctypes.WinDLL("opengl32")
dwm = ctypes.WinDLL("dwmapi")
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


def boost_refresh(on):
    """Win11 动态刷新率会把合成器降到 60Hz；显示 HUD 期间申请保持屏幕最高档（不改系统设置，进程退出自动失效）。"""
    try:
        fn = ctypes.WinDLL("dcomp").DCompositionBoostCompositorClock
    except (OSError, AttributeError):
        return False                            # Win11 之前没有这个接口，也没有动态刷新率
    fn.argtypes, fn.restype = [wintypes.BOOL], ctypes.c_long
    return fn(bool(on)) >= 0


LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
WS_POPUP = 0x80000000
WS_EX = 0x00080000 | 0x00000020 | 0x00000008 | 0x00000080 | 0x08000000  # LAYERED|TRANSPARENT|TOPMOST|TOOLWINDOW|NOACTIVATE
WS_EX_TRANSPARENT = 0x20
SWP = 0x0010 | 0x0200                       # NOACTIVATE | NOOWNERZORDER


class PFD(ctypes.Structure):
    _fields_ = [("nSize", wintypes.WORD), ("nVersion", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("iPixelType", ctypes.c_ubyte), ("cColorBits", ctypes.c_ubyte), ("_a", ctypes.c_ubyte * 6),
                ("cAlphaBits", ctypes.c_ubyte), ("_b", ctypes.c_ubyte * 9), ("iLayerType", ctypes.c_ubyte),
                ("_c", ctypes.c_ubyte), ("_d", wintypes.DWORD * 3)]


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HANDLE),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]


class BLURBEHIND(ctypes.Structure):
    _fields_ = [("dwFlags", wintypes.DWORD), ("fEnable", wintypes.BOOL), ("hRgnBlur", wintypes.HANDLE),
                ("fTransitionOnMaximized", wintypes.BOOL)]


def _sig(fn, res, *args):
    fn.restype, fn.argtypes = res, args


H, I, U, P, F = wintypes.HANDLE, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p, ctypes.c_float
_sig(user32.DefWindowProcW, LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_sig(user32.CreateWindowExW, wintypes.HWND, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
     I, I, I, I, wintypes.HWND, H, wintypes.HINSTANCE, P)
_sig(user32.RegisterClassW, wintypes.WORD, ctypes.POINTER(WNDCLASS))
_sig(user32.UnregisterClassW, wintypes.BOOL, wintypes.LPCWSTR, wintypes.HINSTANCE)
_sig(user32.LoadCursorW, H, wintypes.HINSTANCE, P)
_sig(user32.GetDC, H, wintypes.HWND)
_sig(user32.ReleaseDC, I, wintypes.HWND, H)
_sig(user32.DestroyWindow, wintypes.BOOL, wintypes.HWND)
_sig(user32.ShowWindow, wintypes.BOOL, wintypes.HWND, I)
_sig(user32.SetWindowPos, wintypes.BOOL, wintypes.HWND, wintypes.HWND, I, I, I, I, U)
_sig(user32.GetWindowLongW, wintypes.LONG, wintypes.HWND, I)
_sig(user32.SetWindowLongW, wintypes.LONG, wintypes.HWND, I, wintypes.LONG)
_sig(user32.SetLayeredWindowAttributes, wintypes.BOOL, wintypes.HWND, wintypes.DWORD, wintypes.BYTE, wintypes.DWORD)
_sig(user32.PeekMessageW, wintypes.BOOL, ctypes.POINTER(wintypes.MSG), wintypes.HWND, U, U, U)
_sig(user32.DispatchMessageW, LRESULT, ctypes.POINTER(wintypes.MSG))
_sig(gdi32.ChoosePixelFormat, I, H, ctypes.POINTER(PFD))
_sig(gdi32.SetPixelFormat, wintypes.BOOL, H, I, ctypes.POINTER(PFD))
_sig(gdi32.SwapBuffers, wintypes.BOOL, H)
_sig(gdi32.CreateRectRgn, H, I, I, I, I)
_sig(gdi32.DeleteObject, wintypes.BOOL, H)
_sig(dwm.DwmEnableBlurBehindWindow, ctypes.c_long, wintypes.HWND, ctypes.POINTER(BLURBEHIND))
_sig(kernel32.GetModuleHandleW, wintypes.HINSTANCE, wintypes.LPCWSTR)
_sig(gl.wglCreateContext, H, H)
_sig(gl.wglMakeCurrent, wintypes.BOOL, H, H)
_sig(gl.wglDeleteContext, wintypes.BOOL, H)
_sig(gl.wglGetProcAddress, P, ctypes.c_char_p)
_sig(gl.glClearColor, None, F, F, F, F)
_sig(gl.glTexImage2D, None, U, I, I, I, I, I, U, U, P)
_sig(gl.glTexParameteri, None, U, U, I)
_sig(gl.glPixelStorei, None, U, I)

VERT = b"""#version 130
void main(){ vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2); gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0); }
"""

FRAG = b"""#version 130
#define N_BTN 2
uniform vec2 uSize; uniform float S, uTime, uTone; uniform vec3 uGlyph;
uniform sampler2D tBack, tInput, tPill, tIcon, tArrow, tRad, tBtn0, tBtn1;
uniform vec4 uBackRect;                       // window rect in backdrop uv (x,y,w,h)
uniform vec4 uComp, uCompA, uCompB;           // xywh | alpha ring stop micHover | stopHover caretX caretA isPlaceholder
uniform vec4 uInput, uSel, uIcon;             // text dst xywh(px) | sel x0 x1 _ textScroll | icon dst
uniform float uRoom;
uniform vec4 uPill, uPillA, uPillB, uPillC;   // xywh | alpha morph melt rot | r textAlpha shimmer stop | stopHover bubble _ _
uniform vec4 uPillText;
uniform vec4 uBtn[N_BTN], uBtnA[N_BTN], uBtnT[N_BTN];  // xywh | alpha primary hover _ | label dst
uniform vec4 uBl, uBlA;                       // cx cy d rot | alpha energy _ _
uniform vec2 uLobe[5];
out vec4 fragColor;
vec4 acc = vec4(0.0);
void over(vec3 c, float a){ a = clamp(a, 0.0, 1.0); acc = vec4(c * a + acc.rgb * (1.0 - a), a + acc.a * (1.0 - a)); }
float sat(float x){ return clamp(x, 0.0, 1.0); }
float box(vec2 p, vec4 b, float r){ vec2 q = abs(p - b.xy - b.zw * 0.5) - (b.zw * 0.5 - r);
  return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r; }
float rad(float th){ return texture(tRad, vec2(th / 6.28318531 + 0.5, 0.5)).r * 0.5 + 0.7; }
float mask(sampler2D t, vec2 p, vec4 d){ vec2 u = (p - d.xy) / d.zw;
  return (u.x < 0.0 || u.y < 0.0 || u.x > 1.0 || u.y > 1.0 || d.z < 1.0) ? 0.0 : texture(t, u).r; }
float compSd(vec2 p){ float sd = box(p, uComp, uComp.w * 0.5);
  if (uPillA.z > 0.001 && uPillA.x > 0.001){ vec2 q = vec2((p.x - uPill.x - uPill.z * 0.5) / (34.0 * S), (p.y - uComp.y - uComp.w) / (12.0 * S));
    sd += exp(-dot(q, q)) * 5.0 * S * uPillA.z; }
  return sd; }
float pillSd(vec2 p){ float b = box(p, uPill, min(uPillB.x, uPill.w * 0.5));
  if (uPillA.y > 0.995) return b;
  vec2 d = p - uPill.xy - uPill.zw * 0.5;
  float f = (length(d) - uPill.w * 0.5 * rad(mod(atan(d.y, d.x) - uPillA.w + 3.14159265, 6.28318531) - 3.14159265)) * 0.94;
  return mix(f, b, smoothstep(0.0, 1.0, uPillA.y)); }
void glass(vec2 p, float sd, float low, vec4 r, float op, float ring){
  float outer = sat(sd + 0.5);
  float l = max(low, 0.0) / (10.0 * S);
  over(vec3(0.02, 0.03, 0.08), exp(-l * l) * (0.30 - 0.12 * uTone) * op * outer);
  if (ring > 0.004) over(vec3(0.11, 0.45, 0.76), outer * sat(3.6 * S - sd + 0.5) * 0.88 * ring * op);
  over(vec3(0.05, 0.05, 0.16), sat(1.0 - abs(sd - 0.4)) * 0.55 * (1.0 - uTone) * op * (1.0 - ring));
  float v = sat((p.y - r.y) / max(1.0, r.w));
  vec3 body = texture(tBack, uBackRect.xy + p / uSize * uBackRect.zw).rgb + (v - 0.35) * 0.05;
  over(clamp(body, 0.0, 1.0), sat(0.5 - sd) * op);
  if (sd < 0.5){
    float rim = sat(1.0 - abs(sd + 0.77 * S) / (0.85 * S));
    float glow = sd < 0.0 ? exp(sd / (4.5 * S)) : 0.0;
    float w = 0.16 + 0.26 * (1.0 - smoothstep(0.0, 0.45, v)) + 0.42 * smoothstep(0.6, 1.0, v);
    over(mix(vec3(0.80, 0.78, 1.0), vec3(1.0), uTone), (rim * w + glow * 0.13 * (0.4 + v)) * op); }
  if (ring > 0.004) over(vec3(0.40, 0.72, 1.0), sat(1.0 - abs(sd + 0.5) / (0.8 * S)) * 0.85 * ring * op);
}
void stopBtn(vec2 p, vec2 c, float r, vec3 knob, float a, float hover){
  if (a < 0.01) return; r *= (0.6 + 0.4 * a) * (1.0 + 0.05 * hover);
  over(knob, sat(0.5 - (length(p - c) - r)) * a); float q = r * 0.40;
  over(mix(uGlyph, vec3(0.97, 0.97, 1.0), uTone), sat(0.5 - box(p, vec4(c - q, 2.0 * q, 2.0 * q), q * 0.42)) * a); }
void flower(vec2 p){
  float R = uBl.z * 0.5, op = uBlA.x, e = uBlA.y; vec2 d = (p - uBl.xy) / R; if (length(d) > 1.6 || op < 0.004) return;
  float r = rad(mod(atan(d.y, d.x) - uBl.w + 3.14159265, 6.28318531) - 3.14159265);
  float rho = length(d), sd = (rho - r) * R * 0.94, l = max((length(d - vec2(0.0, 0.10)) - r) / 0.20, 0.0);
  over(vec3(0.02, 0.03, 0.10), exp(-l * l) * 0.30 * op * sat(sd + 0.5));
  over(vec3(0.04, 0.06, 0.20), sat(1.0 - abs(sd - 0.5)) * 0.55 * op);
  float sw = 0.22 * sin(uTime * 0.9), v = sat(0.5 + 0.62 * (d.y * cos(sw) - d.x * (0.35 + sin(sw))));
  vec3 col = mix(mix(vec3(0.42, 0.58, 0.78), vec3(0.22, 0.33, 0.64), v), mix(vec3(0.20, 0.80, 0.95), vec3(0.05, 0.33, 0.97), v), e);
  float lobe = 0.0; for (int i = 0; i < 5; i++){ vec2 q = d - uLobe[i]; lobe = max(lobe, exp(-dot(q, q) / 0.085)); }
  float frost = smoothstep(-0.30 * R, 0.0, sd) * 0.62 + (1.0 - lobe) * smoothstep(0.25, 0.75, rho) * 0.22;
  col = mix(col, mix(vec3(0.70, 0.77, 0.93), vec3(0.74, 0.93, 1.0), e), clamp(frost, 0.0, 0.82));
  over(col, sat(0.5 - sd) * op);
  over(vec3(0.93, 0.97, 1.0), sat(1.0 - abs(sd + S) / (0.95 * S)) * (0.42 + 0.30 * sat(-d.y)) * op);
  over(mix(vec3(0.09, 0.13, 0.25), vec3(0.04, 0.19, 0.36), e), mask(tArrow, p, vec4(uBl.xy - R, 2.0 * R, 2.0 * R)) * 0.95 * op); }
void main(){
  vec2 p = vec2(gl_FragCoord.x, uSize.y - gl_FragCoord.y), dn = vec2(0.0, 5.0 * S);
  vec3 ink = mix(vec3(1.0), vec3(0.09, 0.10, 0.17), uTone), knob = mix(vec3(1.0), vec3(0.13, 0.14, 0.24), uTone);
  bool C = uCompA.x > 0.004, Q = uPillA.x > 0.004;
  if (C) glass(p, compSd(p), compSd(p - dn), uComp, uCompA.x, uCompA.y);
  float ps = 1e3;
  if (Q){ ps = pillSd(p); glass(p, ps, pillSd(p - dn), uPill, uPillA.x, 0.0); }
  if (C){ float a = uCompA.x; float cy = uComp.y + uComp.w * 0.5; vec2 mc = uIcon.xy + uIcon.zw * 0.5;
    over(ink, sat(0.5 - (length(p - mc) - 17.0 * S)) * 0.13 * uCompA.w * a);
    over(ink, mask(tIcon, p, uIcon) * 0.96 * a);
    stopBtn(p, vec2(uComp.x + uComp.z - 27.0 * S, cy), 17.0 * S, knob, uCompA.z * a, uCompB.x);
    float tx = uComp.x + 22.0 * S;
    if (uSel.y > uSel.x) over(vec3(0.25, 0.55, 0.95), sat(0.5 - box(p, vec4(tx + uSel.x, cy - 12.0 * S, uSel.y - uSel.x, 24.0 * S), 3.0 * S)) * 0.55 * a);
    float room = sat((p.x - tx + 1.0) / 1.5) * sat((tx + uRoom - p.x) / (6.0 * S));
    over(ink, mask(tInput, p, uInput) * room * mix(0.97, 0.76, uCompB.w) * a);
    over(vec3(0.45, 0.78, 1.0), sat(0.5 - box(p, vec4(uCompB.y - 0.95 * S, cy - 12.5 * S, 1.9 * S, 25.0 * S), 0.9 * S)) * uCompB.z * a); }
  if (Q){ float a = uPillA.x * uPillB.y; float m = mask(tPill, p, uPillText) * sat(0.5 - (ps + 6.0 * S));
    if (uPillB.z > 0.5){ float u = (p.x - uPillText.x) / uPillText.z, pos = mod(uTime * 0.62, 1.5) - 0.25, k = (u - pos) / 0.16; m *= 1.0 - 0.52 * exp(-k * k); }
    over(ink, m * 0.94 * a);
    stopBtn(p, vec2(uPill.x + uPill.z - 19.0 * S, uPill.y + uPill.w * 0.5), 11.5 * S, knob, uPillB.w * uPillA.x, uPillC.x);
    for (int i = 0; i < N_BTN; i++){ if (uBtnA[i].x < 0.5) continue; vec4 b = uBtn[i]; float cv = sat(0.5 - box(p, b, b.w * 0.5)) * a, h = uBtnA[i].z; bool pr = uBtnA[i].y > 0.5;
      if (pr) over(knob, cv * (0.93 + 0.07 * h)); else over(ink, cv * (0.14 + 0.10 * h));
      float t = i == 0 ? mask(tBtn0, p, uBtnT[0]) : mask(tBtn1, p, uBtnT[1]);
      over(pr ? mix(uGlyph * 0.8, vec3(1.0), uTone) : ink, t * a); } }
  flower(p);
  fragColor = acc;
}
"""

UNITS = ("tBack", "tInput", "tPill", "tIcon", "tArrow", "tRad", "tBtn0", "tBtn1")


class GLSurface:
    def __init__(self, x, y, w, h, on_message):
        self.w, self.h = int(w), int(h)
        self._through = True
        self.visible = False
        self._keys = {}
        self._loc = {}
        self.regions = []                       # 需要着色的矩形（窗口坐标，互不重叠）

        def proc(hwnd, msg, wp, lp):
            try:
                if on_message(msg, wp, lp):
                    return 0
            except Exception:
                pass
            return user32.DefWindowProcW(hwnd, msg, wp, lp)

        self._proc = WNDPROC(proc)              # 持有引用，防止被回收
        self._hinst = kernel32.GetModuleHandleW(None)
        self._cls = "SkydiveHud%x" % id(self)
        wc = WNDCLASS(style=0x20, lpfnWndProc=self._proc, hInstance=self._hinst, lpszClassName=self._cls,
                      hCursor=user32.LoadCursorW(None, 32512))
        user32.RegisterClassW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(WS_EX, self._cls, "DeepSeek Skydive", WS_POPUP, int(x), int(y),
                                           self.w, self.h, None, None, self._hinst, None)
        if not self.hwnd:
            raise OSError("CreateWindowEx failed")
        user32.SetLayeredWindowAttributes(self.hwnd, 0, 255, 2)
        rgn = gdi32.CreateRectRgn(0, 0, -1, -1)
        dwm.DwmEnableBlurBehindWindow(self.hwnd, ctypes.byref(BLURBEHIND(3, True, rgn, False)))
        gdi32.DeleteObject(rgn)
        self.dc = user32.GetDC(self.hwnd)
        pfd = PFD(nSize=ctypes.sizeof(PFD), nVersion=1, dwFlags=0x4 | 0x20 | 0x1 | 0x8000, cColorBits=32, cAlphaBits=8)
        fmt = gdi32.ChoosePixelFormat(self.dc, ctypes.byref(pfd))
        if not fmt or not gdi32.SetPixelFormat(self.dc, fmt, ctypes.byref(pfd)):
            raise OSError("no pixel format")
        self.rc = gl.wglCreateContext(self.dc)
        if not self.rc or not gl.wglMakeCurrent(self.dc, self.rc):
            raise OSError("no GL context")
        self._program()
        swap = self._fn("wglSwapIntervalEXT", I, I)
        swap(0)                                 # 节拍由 present() 里的 DwmFlush 控制

    def _fn(self, name, res, *args):
        addr = gl.wglGetProcAddress(name.encode())
        if not addr:
            raise OSError("missing GL function " + name)
        return ctypes.WINFUNCTYPE(res, *args)(addr)

    def _program(self):
        fn = self._fn
        create, source = fn("glCreateShader", U, U), fn("glShaderSource", None, U, I, P, P)
        compile_, status = fn("glCompileShader", None, U), fn("glGetShaderiv", None, U, U, P)
        log = fn("glGetShaderInfoLog", None, U, I, P, P)
        self.prog = fn("glCreateProgram", U)()
        attach = fn("glAttachShader", None, U, U)
        for kind, src in ((0x8B31, VERT), (0x8B30, FRAG)):
            sh = create(kind)
            arr = (ctypes.c_char_p * 1)(src)
            source(sh, 1, arr, None)
            compile_(sh)
            ok = I()
            status(sh, 0x8B81, ctypes.byref(ok))
            if not ok.value:
                buf = ctypes.create_string_buffer(2048)
                log(sh, 2048, None, buf)
                raise OSError("shader: " + buf.value.decode("utf-8", "replace"))
            attach(self.prog, sh)
        fn("glLinkProgram", None, U)(self.prog)
        fn("glUseProgram", None, U)(self.prog)
        self._getloc = fn("glGetUniformLocation", I, U, ctypes.c_char_p)
        self._u = {1: fn("glUniform1f", None, I, F), 2: fn("glUniform2f", None, I, F, F),
                   3: fn("glUniform3f", None, I, F, F, F), 4: fn("glUniform4f", None, I, F, F, F, F)}
        u1i = fn("glUniform1i", None, I, I)
        self._active = fn("glActiveTexture", None, U)
        self._tex = (U * len(UNITS))()
        gl.glGenTextures(len(UNITS), self._tex)
        gl.glPixelStorei(0x0CF5, 1)
        for i, name in enumerate(UNITS):
            u1i(self._location(name), i)
            self._active(0x84C0 + i)
            gl.glBindTexture(0x0DE1, self._tex[i])
            wrap = 0x2901 if name == "tRad" else 0x812F
            for k, v in ((0x2801, 0x2601), (0x2800, 0x2601), (0x2802, wrap), (0x2803, 0x812F)):
                gl.glTexParameteri(0x0DE1, k, v)

    def _location(self, name):
        if name not in self._loc:
            self._loc[name] = self._getloc(self.prog, name.encode())
        return self._loc[name]

    # ---- 每帧 ----
    def uniform(self, name, *v):
        self._u[len(v)](self._location(name), *v)

    def texture(self, name, arr, key=None):
        """上传贴图（float32 0..1；HxW 或 HxWx3）。key 不变则跳过。"""
        if key is not None and self._keys.get(name) == key:
            return
        self._keys[name] = key
        data = np.ascontiguousarray(np.clip(arr, 0, 1) * 255 + 0.5, np.float32).astype(np.uint8)
        rgb = data.ndim == 3
        self._active(0x84C0 + UNITS.index(name))
        gl.glTexImage2D(0x0DE1, 0, 0x8051 if rgb else 0x8229, data.shape[1], data.shape[0], 0,
                        0x1907 if rgb else 0x1903, 0x1401, data.ctypes.data)

    def draw(self):
        gl.glViewport(0, 0, self.w, self.h)
        gl.glDisable(0x0C11)
        gl.glClear(0x4000)
        gl.glEnable(0x0C11)                     # 只画形状附近的像素，其余保持全透明
        for x, y, w, h in self.regions:
            x0, y0 = max(0, int(x)), max(0, int(y))
            gl.glScissor(x0, max(0, self.h - int(y + h)), max(0, int(x + w) - x0), max(0, int(y + h) - y0))
            gl.glDrawArrays(0x0004, 0, 3)

    def present(self):
        """画一帧，然后等系统合成器的下一拍 —— 即显示器原生刷新率。
        窗口化 OpenGL 的 SwapInterval 在部分驱动上不阻塞（实测 200+ fps 且不均匀），DwmFlush 才可靠。"""
        self.draw()
        gdi32.SwapBuffers(self.dc)
        dwm.DwmFlush()

    def place(self, x, y, w, h):
        self.w, self.h = int(w), int(h)
        user32.SetWindowPos(self.hwnd, wintypes.HWND(-1), int(x), int(y), self.w, self.h, SWP)

    def show(self, on):
        if bool(on) != self.visible:
            boost_refresh(on)
        self.visible = bool(on)
        user32.ShowWindow(self.hwnd, 4 if on else 0)

    def set_click_through(self, on):
        if on != self._through:
            self._through = on
            ex = user32.GetWindowLongW(self.hwnd, -20)
            user32.SetWindowLongW(self.hwnd, -20, (ex | WS_EX_TRANSPARENT) if on else (ex & ~WS_EX_TRANSPARENT))

    def pump(self):
        msg = wintypes.MSG()
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            user32.DispatchMessageW(ctypes.byref(msg))

    def destroy(self):
        self.show(False)
        gl.wglMakeCurrent(None, None)
        gl.wglDeleteContext(self.rc)
        user32.ReleaseDC(self.hwnd, self.dc)
        user32.DestroyWindow(self.hwnd)
        user32.UnregisterClassW(self._cls, self._hinst)
