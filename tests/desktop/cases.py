"""What each case delivers and what must happen.

Shared by driver.py, which does the deliveries, and run.py, which rejects a
report that checked fewer of them than are listed here.
"""
# case -> (window class, {delivery: what must happen})
#   "arrive": the words are in the window.  "say": they cannot be, Aura says so.
#   "either": one or the other, never silence.
ALL_ARRIVE = {"typed": "arrive", "email": "arrive", "accents": "arrive"}
CASES = {
    "kwrite": ("kwrite", ALL_ARRIVE),
    "x11-kwrite": ("kwrite", ALL_ARRIVE),
    "konsole": ("konsole", {"typed": "arrive", "email": "either", "accents": "either"}),
    "firefox-textbox": ("firefox", ALL_ARRIVE),
    # No "typed": typed letters and spaces press a focused button by nature.
    "firefox-button": ("firefox", {"email": "say", "accents": "say"}),
}
