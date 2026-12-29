"""What each case delivers and what must happen.

Shared by driver.py, which does the deliveries, and run.py, which rejects a
report that checked fewer of them than are listed here.
"""
# case -> (window class, {delivery: what must happen})
#   "arrive": the words are in the window.  "say": they cannot be, Aura says so.
#   "either": one or the other, never silence.
ALL_ARRIVE = {"typed": "arrive", "email": "arrive", "accents": "arrive"}
# A paste over a copied picture or files: the words arrive and the copy is back.
# "cells" is text copied with a picture that takes seconds: the text comes back.
# "game-picture" is the paste a game gets (an X11 window, as a game is).
KEEPS = {"picture": "arrive", "files": "arrive", "cells": "arrive"}
CASES = {
    "kwrite": ("kwrite", {**ALL_ARRIVE, **KEEPS}),
    "x11-kwrite": ("kwrite", {**ALL_ARRIVE, **KEEPS, "game-picture": "arrive"}),
    "konsole": ("konsole", {"typed": "arrive", "email": "either", "accents": "either"}),
    "firefox-textbox": ("firefox", {**ALL_ARRIVE, **KEEPS}),
    # No "typed": typed letters and spaces press a focused button by nature.
    "firefox-button": ("firefox", {"email": "say", "accents": "say"}),
}
