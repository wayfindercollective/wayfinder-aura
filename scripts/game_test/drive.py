"""Send dictations through Aura's game path into the window run.sh put in front.

drive.py <work dir> <label> texts    awkward texts, pasted and typed
drive.py <work dir> <label> games    one message per game in games.tsv, by that game's own rule
drive.py <work dir> <label> repeat   40 messages in a row
drive.py <work dir> <label> say TEXT that text, pasted and typed
Exit code 1 when anything arrived wrong."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

WORK, LABEL, MODE = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
REPO = Path(__file__).resolve().parents[2]
os.environ["HOME"] = str(WORK / "home")   # never the real settings or history
for name in ("CONFIG", "CACHE", "DATA", "STATE"):
    os.environ[f"XDG_{name}_HOME"] = str(WORK / "home" / name.lower())
sys.path[:0] = [str(REPO), str(REPO / "src")]

import tkinter  # noqa: E402

from Xlib import Xatom, display  # noqa: E402

import wayfinder_main  # noqa: E402
from wayfinder.core import linux_game_chat as game_chat  # noqa: E402
from wayfinder.core.portal_keyboard import ascii_fold  # noqa: E402

App = wayfinder_main.WayfinderApp
TEXTS = {
    "plain": "need one more tank for the dungeon, inc 2 mins!",
    "symbols": "WTS [Iron Sword] x20 @ 5g/ea (50% off) & more: /w me :) #1 ~cheap",
    "accents": "Grüße, ça va? Mañana a las 8? Łódź",
    "cyrillic": "Привет, нужен танк",
    "long": " ".join(["pull the left pack first, then wait for my call on the boss."] * 5),
}


class Aura(tkinter.Tk):
    """The parts of the app that deliver text into a game, on a real Tk main loop."""
    _set_clipboard_from_worker = App._set_clipboard_from_worker
    _linux_game_paste_only = App._linux_game_paste_only
    _linux_paste_into_game = App._linux_paste_into_game
    session_generation = 1

    def log(self, message):
        self.last_log = message


aura = Aura()
aura.withdraw()
aura.config = {"gamer_mode": True, "game_chat_send": True}
xdisplay = display.Display()


def report():
    try:
        return json.loads((WORK / "report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def clear():
    subprocess.run(["xdotool", "key", "--delay", "60", "Escape"], capture_output=True)
    end = time.time() + 2
    while time.time() < end and (report().get("text") != "" or report().get("enter")):
        time.sleep(.05)


def become(window, game, shortcut=None):
    """Look like that game: a Steam app id (Proton's window class, or Steam's tag
    on a native game), or the window class of a program outside Steam, tagged when
    the player added it to Steam as a *shortcut*."""
    x_window = xdisplay.create_resource_object("window", window)
    steam = str(game).isdigit()
    if LABEL == "proton" or not steam:
        x_window.set_wm_class(*[f"steam_app_{game}" if steam else game] * 2)
    tag = xdisplay.get_atom("STEAM_GAME")
    if steam or shortcut:
        x_window.change_property(tag, Xatom.CARDINAL, 32, [int(shortcut or game)])
    else:
        x_window.delete_property(tag)
    xdisplay.sync()
    time.sleep(.05)


def deliver(function, *args):
    done = {}

    def work():
        try:
            done["result"] = function(*args)
        except Exception as error:
            done["result"] = f"{type(error).__name__}: {error}"
        done["at"] = time.time()

    def poll():   # the game may read the clipboard a moment later
        aura.quit() if "at" in done and time.time() - done["at"] > .3 else aura.after(10, poll)

    aura.after(0, lambda: threading.Thread(target=work, daemon=True).start())
    aura.after(10, poll)
    aura.mainloop()
    return done["result"]


failures = 0


def check(name, text, enters, result):
    global failures
    end = time.time() + 3
    while time.time() < end and not (report().get("text") == text and report().get("enter", 0) >= enters):
        time.sleep(.05)
    got = report()
    ok = got.get("text") == text and got.get("enter") == enters == got.get("poll_enter")
    failures += not ok
    print("ok   " if ok else "WRONG", name, "" if ok else f"\n  want {text!r} enter {enters}\n  got  {got}\n  {result}",
          flush=True)


window = None
for _ in range(100):
    window = game_chat.frontmost_app()[0]
    if window:
        break
    time.sleep(.2)
if MODE == "texts":
    become(window, 230410)   # a Steam game Aura has no rule for: paste only
    for name, text in TEXTS.items():
        clear()
        check(f"{LABEL} paste {name}", text, 0, deliver(App._inject_into_game_chat, aura, text, 1))
    for name, text in TEXTS.items():
        if name != "cyrillic":   # Game Mode's keyboard has no such letters, and nothing plain stands for them
            clear()
            check(f"{LABEL} typed {name}", ascii_fold(text), 0, deliver(game_chat.type_text, text))
elif MODE == "games":
    for line in Path(__file__).with_name("games.tsv").read_text(encoding="utf-8").splitlines():
        name, game, *shortcut = line.split("\t")
        clear()
        become(window, game, *shortcut)
        profile = game_chat.match_profile(*game_chat.frontmost_app()[1:])
        enters = 0 if profile is None or profile.caution else profile.open_chat + profile.auto_send
        result = deliver(App._inject_into_game_chat, aura, TEXTS["plain"], 1)
        if shortcut and profile is None:   # no game: left to the normal typing
            check(f"{LABEL} {name} (no game)", "", 0, result)
            continue
        kind = "paste only" if profile is None else profile.name + " rule"
        check(f"{LABEL} {name} ({kind})", TEXTS["plain"], enters, result)
elif MODE == "say":
    become(window, 230410)
    check(f"{LABEL} paste", sys.argv[4], 0, deliver(App._inject_into_game_chat, aura, sys.argv[4], 1))
    clear()
    check(f"{LABEL} typed", sys.argv[4], 0, deliver(game_chat.type_text, sys.argv[4]))
else:
    become(window, 230410)
    for number in range(40):
        clear()
        text = f"group {number} inc now"
        check(f"{LABEL} message {number}", text, 0, deliver(App._inject_into_game_chat, aura, text, 1))
print(f"{LABEL} {MODE}: {failures} wrong")
sys.exit(bool(failures))
