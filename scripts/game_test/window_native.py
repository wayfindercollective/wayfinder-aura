"""A game-like native Linux window (sdl2, sdl3 or glfw) for run.sh; same JSON report as window_proton.c."""
import ctypes as C, json, os, sys, time
kind, out, fps = sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 30
S = dict(text="", enter=0, poll_enter=0, poll_paste=0, pastes=0)
def dump():
    open(out + ".tmp", "w").write(json.dumps(S)); os.replace(out + ".tmp", out)
def reset(): S.update(text="", enter=0, poll_enter=0, poll_paste=0, pastes=0)
prev = [0, 0]
def poll(e, v):
    if e and not prev[0]: S["poll_enter"] += 1; dump()
    if v and not prev[1]: S["poll_paste"] += 1; dump()
    prev[:] = [e, v]
if kind.startswith("sdl"):
    v3 = kind == "sdl3"; L = C.CDLL("libSDL3.so.0" if v3 else "libSDL2-2.0.so.0")
    L.SDL_Init(0x20)
    L.SDL_GetClipboardText.restype = C.c_char_p; L.SDL_CreateWindow.restype = C.c_void_p
    L.SDL_GetKeyboardState.restype = C.POINTER(C.c_uint8)
    if v3:
        w = L.SDL_CreateWindow(b"AuraGameNative", 1280, 800, C.c_uint64(0x1)); L.SDL_StartTextInput(C.c_void_p(w))
        KD, TI = 0x300, 0x303
    else:
        w = L.SDL_CreateWindow(b"AuraGameNative", 0, 0, 1280, 800, 0x1); L.SDL_StartTextInput(); KD, TI = 0x300, 0x303
    if not w: L.SDL_GetError.restype = C.c_char_p; raise SystemExit(L.SDL_GetError())
    L.SDL_GetWindowSurface.restype = C.c_void_p; L.SDL_GetWindowSurface(C.c_void_p(w)); L.SDL_UpdateWindowSurface(C.c_void_p(w))
    ev = (C.c_uint8 * 128)(); dump()
    while True:
        while L.SDL_PollEvent(C.byref(ev)):
            b = bytes(ev); t = int.from_bytes(b[:4], "little")
            if t == TI:
                if v3: s = C.cast(int.from_bytes(b[24:32], "little"), C.c_char_p).value
                else: s = b[12:44].split(b"\0")[0]
                S["text"] += s.decode("utf-8", "replace"); dump()
            elif t == KD:
                # SDL2: scancode at 16, sym 20, mod 24 (u16). SDL3: scancode 24, key 28, mod 32 (u16)
                o = 24 if v3 else 16
                sc = int.from_bytes(b[o:o+4], "little"); mod = int.from_bytes(b[o+8:o+10], "little"); sym = int.from_bytes(b[o+4:o+8], "little")
                if sc == 40: S["enter"] += 1
                elif sc == 41: reset()
                elif sym == ord("v") and mod & 0xC0:
                    S["text"] += (L.SDL_GetClipboardText() or b"").decode("utf-8", "replace"); S["pastes"] += 1
                dump()
        k = L.SDL_GetKeyboardState(None); poll(k[40], (k[224] or k[228]) and k[25])
        L.SDL_UpdateWindowSurface(C.c_void_p(w)); time.sleep(1 / fps)
else:
    L = C.CDLL("libglfw.so.3")
    try: L.glfwInitHint(0x00050003, 0x00060004)  # X11, like games under gamescope
    except Exception: pass
    if not L.glfwInit(): raise SystemExit("glfw init failed")
    L.glfwCreateWindow.restype = C.c_void_p; 
    w = C.c_void_p(L.glfwCreateWindow(1280, 800, b"AuraGameNative", None, None)); GL = C.CDLL("libGL.so.1"); L.glfwMakeContextCurrent(w); L.glfwSwapInterval(0); L.glfwGetClipboardString.restype = C.c_char_p
    CH = C.CFUNCTYPE(None, C.c_void_p, C.c_uint); KY = C.CFUNCTYPE(None, C.c_void_p, *[C.c_int] * 4)
    @CH
    def ch(_w, c): S["text"] += chr(c); dump()
    @KY
    def ky(_w, key, sc, act, mod):
        if act != 1: return
        if key == 257: S["enter"] += 1
        elif key == 256: reset()
        elif key == 86 and mod & 2: S["text"] += (L.glfwGetClipboardString(w) or b"").decode("utf-8", "replace"); S["pastes"] += 1
        dump()
    L.glfwSetCharCallback(w, ch); L.glfwSetKeyCallback(w, ky); dump()
    while True:
        GL.glClear(0x4000); L.glfwSwapBuffers(w); L.glfwPollEvents(); poll(L.glfwGetKey(w, 257), L.glfwGetKey(w, 341) and L.glfwGetKey(w, 86)); time.sleep(1 / fps)
