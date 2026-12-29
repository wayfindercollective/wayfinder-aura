"""Inside the container: one window, Aura's own delivery code, four checks per delivery.

1. The words arrived, or Aura said they did not.
2. The user's earlier copy is back, text, picture or files (or the clipboard holds
   what Aura said it holds).
3. No key went out beyond what that delivery needs. Keys are read off the
   portal's D-Bus calls, outside Aura's code.
4. No modifier is left held.
"""
import ast
import json
import os
import random
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import tkinter
import urllib.parse
import zlib

sys.dont_write_bytecode = True
sys.path.insert(0, "/aura/src")
from cases import CASES  # noqa: E402  (beside this file)

XDOTOOL = "/usr/bin/xdotool"   # the check's own keys: never through the portal
PLAIN = "Move the meeting to Thursday, then tell Sam."
ACCENTS = "Grüße, naïve café"  # the US layout lacks these: Aura pastes them
EMAIL = "Hi Sarah,\n\nThanks for the update.\n\nBest,\nAlex"
FLAT = "Hi Sarah, Thanks for the update. Best, Alex"


def picture(side=384):
    """A PNG of noise: about 440 KB, more than a pipe or one X request holds."""
    noise = random.Random(7)
    rows = b"".join(b"\0" + noise.randbytes(side * 3) for _ in range(side))

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


# What the user copied before these deliveries, instead of a line of text.
COPIES = {"picture": ("image/png", picture()),
          "files": ("text/uri-list", b"file:///tmp/holiday%20photo.png\r\nfile:///tmp/notes.txt\r\n")}
COPIES["game-picture"] = COPIES["picture"]

ROOTS = ("_set_clipboard_from_worker", "_get_clipboard_from_worker",
         "_restore_clipboard_from_worker", "_serve_watched_clipboard", "_linux_paste_into_game")


def bound_names(node):
    """The module-level names a top-level statement binds (not function locals)."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        yield node.name
        return
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        yield from (alias.asname or alias.name.split(".")[0] for alias in node.names)
    elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
        yield node.id
    for child in ast.iter_child_nodes(node):
        yield from bound_names(child)


def app_window(path):
    """A Tk window carrying the app's own clipboard methods, and whatever they
    call, taken from wayfinder_main.py without importing the whole app."""
    with open(path, encoding="utf-8") as source:
        tree = ast.parse(source.read())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "WayfinderApp")
    methods = {m.name: m for m in cls.body if isinstance(m, ast.FunctionDef)}
    missing = [name for name in ROOTS[:3] if name not in methods]
    if missing:
        raise SystemExit(f"the app no longer has {missing}: update tests/desktop/driver.py")

    wanted, attributes, queue = {}, set(), list(ROOTS)
    while queue:
        name = queue.pop()
        if name not in methods:
            attributes.add(name)
        elif name not in wanted:
            wanted[name] = methods[name]
            queue += [n.attr for n in ast.walk(methods[name]) if isinstance(n, ast.Attribute)
                      and isinstance(n.value, ast.Name) and n.value.id == "self"]

    # The module-level functions, constants and imports those methods use.
    defines = {}
    for index, node in enumerate(tree.body):
        if node is not cls:
            for name in bound_names(node):
                defines.setdefault(name, set()).add(index)
    def used(node):
        return [n.id for n in ast.walk(node) if isinstance(n, ast.Name)]
    needed, queue = set(), [name for m in wanted.values() for name in used(m)]
    while queue:
        for index in defines.get(queue.pop(), ()):
            if index not in needed:
                needed.add(index)
                queue += used(tree.body[index])
    scope = {"__name__": "aura_under_check", "__file__": path}
    for index in sorted(needed):
        try:
            exec(compile(ast.Module([tree.body[index]], []), path, "exec"), scope)
        except ImportError as exc:   # the UI toolkit and such; a use would fail loudly
            print(f"note: line {tree.body[index].lineno} of the app not loaded: {exc}")

    class Window(tkinter.Tk):
        pass

    for name, node in wanted.items():
        local = {}
        exec(compile(ast.Module([node], []), path, "exec"), scope, local)
        setattr(Window, name, local[name])
    window = Window()
    for node in ast.walk(methods["__init__"]):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Attribute) and target.attr in attributes:
                    try:
                        setattr(window, target.attr, ast.literal_eval(node.value))
                    except ValueError:
                        pass
    window.geometry("200x80+0+0")
    window.title("aura")
    window.update()
    return window


def run(*argv, timeout=20):
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout).stdout


def spin(seconds):
    time.sleep(seconds)


def key(*names):
    for name in names:
        run(XDOTOOL, "key", name)
        spin(0.25)


def clipboard():
    """The clipboard as a line of text reads it; a picture comes out as nonsense."""
    return subprocess.run(["wl-paste", "--no-newline"], capture_output=True,
                          timeout=8).stdout.decode("utf-8", "replace")


def user_copies(text):
    subprocess.run(["wl-copy", "--", text], stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=10)
    spin(0.6)


def user_copies_data(kind, data):
    subprocess.run(["wl-copy", "--type", kind], input=data, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=10)
    spin(0.6)


def serve_cells(text):
    """Another program, run on its own: a spreadsheet's copy. The text comes at
    once and the picture after 3 s, and meanwhile nothing else is answered."""
    from wayfinder.core import wayland_clipboard, wayland_wire

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.connect(wayland_wire.socket_path())
        wire = wayland_wire.Wire(sock, None)
        found = wayland_clipboard._selection(wire)
        source = wire.new_id()
        wire.send(found.manager, 0, struct.pack("=I", source))   # create_data_source
        for mime in ("text/plain;charset=utf-8", "UTF8_STRING", "image/png"):
            wire.send(source, 0, wayland_wire.pack_string(mime))
        wire.send(found.device, 0, struct.pack("=I", source))    # set_selection
        wire.send(found.device, 1)
        while True:
            obj, opcode, body = wire.event()
            if obj == source and opcode == 1:                    # something else was copied
                return
            if obj == source and opcode == 0:                    # send
                mime, fd = wayland_wire.string(body, 0), wire.fds.pop(0)
                if mime == "image/png":
                    time.sleep(3)
                try:
                    os.set_blocking(fd, True)
                    with os.fdopen(fd, "wb") as pipe:
                        pipe.write(picture() if mime == "image/png" else text.encode())
                except OSError:
                    pass                                         # nobody waits for it now


def user_copies_cells(text):
    subprocess.Popen([sys.executable, __file__, "--serve-cells", text],
                     stdout=subprocess.DEVNULL)
    spin(0.6)


def held(kind):
    """What the clipboard gives a Wayland program as *kind*."""
    try:
        return subprocess.run(["wl-paste", "--no-newline", "--type", kind],
                              capture_output=True, timeout=8).stdout
    except subprocess.TimeoutExpired:
        return b""


def x11_held(kind):
    """The same as an X11 program reads it. Not xclip: it takes any property that
    changes on its window for the next piece, and cuts a large picture short."""
    from Xlib import X, display

    server = display.Display()
    try:
        window = server.screen().root.create_window(
            0, 0, 1, 1, 0, X.CopyFromParent, event_mask=X.PropertyChangeMask)
        where = server.intern_atom("DESKTOP_CHECK")

        def wait(wanted):
            until = time.monotonic() + 5
            while time.monotonic() < until:
                while server.pending_events():
                    event = server.next_event()
                    if wanted(event):
                        return event
                spin(0.005)
            return None

        def take():
            found = window.get_full_property(where, X.AnyPropertyType)
            window.delete_property(where)
            server.flush()
            return found

        window.convert_selection(server.intern_atom("CLIPBOARD"), server.intern_atom(kind),
                                 where, X.CurrentTime)
        answer = wait(lambda e: e.type == X.SelectionNotify)
        if answer is None or not answer.property:
            return b""
        first = take()
        if first.property_type != server.intern_atom("INCR"):
            return bytes(first.value)
        data = bytearray()
        while wait(lambda e: e.type == X.PropertyNotify and e.atom == where
                   and e.state == X.PropertyNewValue):
            piece = take()
            if not len(piece.value):
                return bytes(data)
            data += bytes(piece.value)
        return b""
    finally:
        server.close()


def offered():
    return set(run("wl-paste", "--list-types", timeout=8).split())


def copy_faults(case, delivery, before):
    """Faults when the copied picture or files are not there to be pasted again."""
    kind, data = COPIES[delivery]
    until = time.monotonic() + 3   # a game paste gives it back a moment later
    while held(kind) != data:
        if time.monotonic() > until:
            return [f"the copied {kind} did not come back: clipboard offers {sorted(offered())}"]
        spin(0.2)
    faults = []
    missing = before - offered()
    if missing:
        faults.append(f"the copy came back without {sorted(missing)}")
    if case == "x11-kwrite":   # KWin hands it to X11 programs while one is in front
        found = x11_held(kind)
        if found != data:
            faults.append(f"an X11 program gets {len(found)} bytes of {kind}, not the {len(data)} copied")
    return faults


def kwin(script):
    path = f"/tmp/kwin-{time.monotonic_ns()}.js"
    with open(path, "w") as handle:
        handle.write(script)
    number = run("busctl", "--user", "call", "org.kde.KWin", "/Scripting",
                 "org.kde.kwin.Scripting", "loadScript", "ss", path, path).split()[-1]
    run("busctl", "--user", "call", "org.kde.KWin", f"/Scripting/Script{number}",
        "org.kde.kwin.Script", "run")


def windows():
    """[(class, caption, is active)] as KWin lists them."""
    mark = f"WINDOW{time.monotonic_ns()}"
    kwin('for (const w of workspace.windowList()) '
         f'console.info("{mark}|" + w.resourceClass + "|" + w.caption + "|" + (w === workspace.activeWindow));')
    spin(0.3)
    with open("/tmp/kwin.log", errors="replace") as log:
        rows = [line.rstrip("\n").split(f"{mark}|", 1)[1] for line in log if f"{mark}|" in line]
    return [(r.split("|")[0].lower(), r.split("|")[1], r.endswith("|true")) for r in rows]


def focus(wm_class):
    kwin('for (const w of workspace.windowList()) '
         f'if (w.resourceClass.toLowerCase().includes("{wm_class}")) '
         '{ workspace.activeWindow = w; break; }')
    spin(0.6)
    if not any(active and wm_class in cls for cls, _caption, active in windows()):
        raise RuntimeError(f"could not bring {wm_class} to the front: {windows()}")


def wait_for_window(wm_class, caption=""):
    until = time.monotonic() + 45
    while time.monotonic() < until:
        if any(wm_class in cls and caption in title.lower() for cls, title, _ in windows()):
            spin(2.0)   # mapped is not yet ready for keys
            return
        spin(0.5)
    raise RuntimeError(f"no {wm_class} window after 45 s: {windows()}")


# -- keys, as the portal received them ----------------------------------------
CODES = {29: "Ctrl", 97: "Ctrl", 42: "Shift", 54: "Shift", 56: "Alt", 100: "AltGr", 125: "Meta",
         126: "Meta", 47: "V", 57: "Space", 14: "Backspace", 28: "Enter", 15: "Tab", 1: "Escape"}
SYMS = {0xFFE3: "Ctrl", 0xFFE4: "Ctrl", 0xFFE1: "Shift", 0xFFE2: "Shift", 0xFFE9: "Alt",
        0xFFEA: "Alt", 0xFE03: "AltGr", 0xFFEB: "Meta", 0xFFEC: "Meta", 0x76: "V", 0x56: "V",
        0x20: "Space", 0xFF08: "Backspace", 0xFF0D: "Enter", 0xFF09: "Tab", 0xFF1B: "Escape"}
KEY_LOG = "/tmp/portal-keys.log"
XDOTOOL_LOG = "/tmp/xdotool.log"
KEY_CALL = re.compile(rb"member=NotifyKeyboard(Keycode|Keysym)\b.*?\n\s*int32 (-?\d+)"
                      rb"\n\s*uint32 (\d+)\n", re.S)
READ = {KEY_LOG: 0, XDOTOOL_LOG: 0}   # how far each log has been read


def unread(path):
    if not os.path.exists(path):
        return b""
    with open(path, "rb") as log:
        log.seek(READ[path])
        return log.read()


def new_keys():
    """[(name, pressed)] sent to the portal since the last call. Each key is
    returned exactly once: the next read starts where this one ended."""
    events, end = [], 0
    for call in KEY_CALL.finditer(unread(KEY_LOG)):
        kind, value = call[1].decode(), int(call[2])
        table = CODES if kind == "Keycode" else SYMS
        events.append((table.get(value, f"{kind.lower()} {value}"), call[3] == b"1"))
        end = call.end()
    READ[KEY_LOG] += end
    return events


def new_xdotool_calls():
    data = unread(XDOTOOL_LOG)
    end = data.rfind(b"\n") + 1
    READ[XDOTOOL_LOG] += end
    return data[:end].decode("utf-8", "replace").splitlines()


def stray_keys(when):
    """A fault for anything Aura sent outside a delivery."""
    events, calls = new_keys(), new_xdotool_calls()
    sent = [name if down else f"{name} released" for name, down in events] + calls
    return [f"Aura sent keys {when}: {sent}"] if sent else []


def key_faults(delivery, text, events, xdotool_calls):
    faults = []
    pressed = [name for name, down in events if down]
    if delivery == "typed":
        characters = [name for name in pressed if name != "Shift"]
        foreign = [n for n in characters if n in ("Ctrl", "Alt", "Meta", "Backspace", "Enter",
                                                  "Tab", "Escape")]
        if foreign or len(characters) != len(text):
            faults.append(f"typing {len(text)} characters pressed {len(characters)} keys"
                          + (f", among them {foreign}" if foreign else ""))
    elif pressed != ["Ctrl", "V"]:
        faults.append(f"a paste needs Ctrl+V only; Aura pressed {pressed}")
    held = {}
    for name, down in events:
        held[name] = held.get(name, 0) + (1 if down else -1)
    left = [name for name, count in held.items() if count]
    if left:
        faults.append(f"pressed and released do not match for {left}")
    if xdotool_calls:
        faults.append(f"Aura also sent keys through xdotool: {xdotool_calls}")
    return faults


# -- reading what each window holds --------------------------------------------
def saved_file(want):
    """What KWrite saves. Asked again until it matches, for a busy machine."""
    until = time.monotonic() + 4
    while True:
        key("ctrl+s")
        spin(0.8)
        with open("/tmp/note.txt", encoding="utf-8") as handle:
            found = handle.read().rstrip("\n")
        if found == want or time.monotonic() > until:
            return found


def command_line(said):
    """What stands on the shell's line. After a refused paste this does what the
    message says (Space, then Ctrl+Shift+V), so that advice is checked too."""
    if os.path.exists("/tmp/line.txt"):
        os.remove("/tmp/line.txt")
    key("space")
    if said:
        key("ctrl+shift+v")
    key("ctrl+g")
    spin(0.5)
    if not os.path.exists("/tmp/line.txt"):
        return None
    with open("/tmp/line.txt", encoding="utf-8", errors="replace") as handle:
        return handle.read().strip()


def page():
    """(has the keyboard, contents, load) as the Firefox page titles its window."""
    for cls, caption, _active in windows():
        if "firefox" in cls and caption.count("#") >= 3:
            _name, focused, contents, load = caption.split("#")[:4]
            return focused == "true", urllib.parse.unquote(contents), load.split()[0]
    return False, None, None


def page_when(wanted, seconds):
    """The page once wanted(page) holds, or as it stands after that long."""
    until = time.monotonic() + seconds
    while True:
        now = page()
        if wanted(now) or time.monotonic() > until:
            return now
        spin(0.2)


def reset(case):
    """Empty the window before a delivery. A Firefox page must hold the keyboard
    first: without it a button cannot be clicked, and that case would pass
    having tested nothing."""
    if case in ("kwrite", "x11-kwrite"):
        key("ctrl+a", "Delete", "ctrl+s")
        return
    if case == "konsole":
        return
    empty = "" if case == "firefox-textbox" else "NOT-CLICKED"
    before = now = page_when(lambda now: now[0], 10)
    if before[0]:
        if case == "firefox-textbox":
            key("ctrl+a", "Delete")
            load = before[2]
        else:
            key("F5")   # a new load, so an earlier click is not seen again
            load = None

        def ready(now):
            return now[:2] == (True, empty) and (now[2] == load if load else now[2] != before[2])
        now = page_when(ready, 15)
        if ready(now):
            return
    raise RuntimeError(f"the page is not ready (keyboard, contents, load): {now}; {windows()}")


def tell(line):
    """A line run.py reads, on a line of its own even if Aura printed half of one."""
    sys.stdout.write(f"\n{line}\n")
    sys.stdout.flush()


def check(case, delivery, expected, injector, kwin_keys, wm_class, last, app):
    text = {"typed": PLAIN, "email": EMAIL}.get(delivery, ACCENTS)
    flat = FLAT if delivery == "email" else text
    faults = []
    focus(wm_class)
    reset(case)
    mine, before = f"the user's own copy before {delivery}", None
    if delivery in COPIES:
        user_copies_data(*COPIES[delivery])
        before = offered()
    elif delivery == "cells":
        mine = "Q1\t1200\nQ2\t1350"
        user_copies_cells(mine)
    else:
        user_copies(mine)
    focus(wm_class)
    faults += stray_keys("between deliveries")

    said = None
    # run.py reads these two lines: after the first there is no second start,
    # and a delivery that never returns is a failed one.
    tell(f"DELIVERY {delivery}")
    try:
        if delivery == "game-picture":
            from wayfinder.core import linux_game_chat
            app._linux_paste_into_game(text, linux_game_chat.frontmost_app()[0])
        elif delivery == "email":
            injector.inject_text_with_line_breaks(EMAIL, FLAT)
        else:
            injector.inject_text(text)
    except injector.InjectionError as exc:
        said = str(exc)
    except Exception as exc:
        said = f"{type(exc).__name__}: {exc}"
        faults.append(f"Aura's delivery raised {said}")
    tell(f"RETURNED {delivery}")
    spin(1.0)
    events, xdotool_calls = new_keys(), new_xdotool_calls()
    stuck = kwin_keys.stuck_modifiers() if kwin_keys else None
    after = clipboard()

    # 2. the clipboard
    if said is None and delivery in COPIES:
        faults += copy_faults(case, delivery, before)
    elif said is None:
        if after != mine:
            faults.append(f"the user's copy did not come back: clipboard holds {after[:80]!r}")
    elif "on the clipboard" in said:
        if after != flat:
            faults.append(f"Aura said the text is on the clipboard; it holds {after[:80]!r}")
    elif delivery in COPIES:
        faults += copy_faults(case, delivery, before)
    elif after != mine:
        faults.append(f"refused, yet the clipboard changed to {after[:80]!r}")

    # 3 and 4. the keys
    faults += key_faults(delivery, text, events, xdotool_calls)
    if stuck is not False:
        faults.append("KWin counts a modifier as held" if stuck
                      else "could not ask KWin whether a modifier is held")

    # 1. the words
    if expected == "arrive" and said is not None:
        faults.append(f"the words should arrive here; Aura said: {said}")
    if expected == "say" and said is None:
        faults.append("nothing can arrive here, yet Aura reported no problem")
    if case == "firefox-button":
        contents = page()[1]
        if contents != "NOT-CLICKED":
            faults.append("the focused button was CLICKED" if contents == "CLICKED"
                          else f"could not read the page: {contents!r}")
    else:
        if case == "konsole":
            found = command_line(said)
            want = flat
        else:
            want = "" if said is not None else text
            if case == "firefox-textbox":
                found = page_when(lambda now: now[1] == want, 3)[1]
            else:
                found = saved_file(want)
        if found != want:
            what = "following the message" if case == "konsole" and said is not None else "the window"
            faults.append(f"{what} should give {want!r}, found {found!r}")

    if last:
        spin(3.0)   # a key sent late still counts
        faults += stray_keys("after the last delivery")

    outcome = "arrived" if said is None else "said it could not"
    return {"delivery": delivery, "outcome": outcome, "faults": faults}


def main():
    if sys.argv[1] == "--serve-cells":
        serve_cells(sys.argv[2])
        return
    case = sys.argv[1]
    wm_class, deliveries = CASES[case]
    monitor = subprocess.Popen(
        ["stdbuf", "-oL", "dbus-monitor", "--session",
         "type='method_call',interface='org.freedesktop.portal.RemoteDesktop'"],
        stdout=open(KEY_LOG, "w"), stderr=subprocess.DEVNULL)

    from wayfinder.core import injector, portal_keyboard
    try:
        from wayfinder.core import kwin_keys
    except ImportError:
        kwin_keys = None
    app = app_window("/aura/wayfinder_main.py")
    injector.set_portal_clipboard_hooks(app._set_clipboard_from_worker,
                                        app._get_clipboard_from_worker,
                                        app._restore_clipboard_from_worker)
    errors, finished = [], threading.Event()

    def work():
        keyboard = portal_keyboard.keyboard()
        keyboard.start(log=lambda *_: None)
        until = time.monotonic() + 20
        while not keyboard.ready() and time.monotonic() < until:
            spin(0.8)
            if keyboard.state == portal_keyboard.PortalKeyboard.WAITING:
                key("Return")
        if not keyboard.ready():
            raise RuntimeError(f"portal keyboard not ready: {keyboard.state} {keyboard.detail}")
        wait_for_window(wm_class, "desktop check" if wm_class == "firefox" else "")
        for delivery, expected in deliveries.items():
            result = check(case, delivery, expected, injector, kwin_keys, wm_class,
                           last=delivery == list(deliveries)[-1], app=app)
            tell("CHECK " + json.dumps(result))
        finished.set()

    def guarded():
        try:
            work()
        except BaseException as exc:   # reported to the runner, never a silent pass
            import traceback
            traceback.print_exc()
            errors.append(f"{type(exc).__name__}: {exc}")
        finally:
            app.after(0, app.destroy)

    threading.Thread(target=guarded, daemon=True).start()
    app.mainloop()
    if not errors and not finished.is_set():
        errors.append("the app window closed before the checks finished")
    monitor.terminate()
    tell("RESULT " + json.dumps({"error": errors[0] if errors else None}))


if __name__ == "__main__":
    main()
