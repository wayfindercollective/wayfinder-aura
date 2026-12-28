"""Which modifier keys KWin counts as held (KDE Plasma on Wayland).

KDE's on-screen keyboard can leave Alt, Ctrl or Meta held with no key down
(see ``PortalKeyboard.clear_modifiers``). KWin says which it counts as held, so
Aura presses keys only when there is something to take off.
"""
from __future__ import annotations

import struct

from . import wayland_wire

_INTERFACE = "org_kde_kwin_keystate"
_VERSION = 5          # the first that reports the modifiers
_ALT, _CONTROL, _META = 3, 4, 6
_PRESSED = 3          # held down; 1 and 2 are the user's own sticky keys


def _stuck(wire: wayland_wire.Wire) -> "bool | None":
    wire.list_globals()
    if wire.offered.get(_INTERFACE, (0, 0))[1] < _VERSION:
        return None
    keys = wire.bind(_INTERFACE, _VERSION)
    wire.send(keys, 0)   # fetchStates
    states: "dict[int, int]" = {}

    def on_state(obj, opcode, body):
        if obj == keys and opcode == 0:
            key, state = struct.unpack_from("=II", body)
            states[key] = state

    wire.roundtrip(on_state)
    if not {_ALT, _CONTROL, _META} <= states.keys():
        return None
    return any(states[key] == _PRESSED for key in (_ALT, _CONTROL, _META))


def stuck_modifiers(timeout: float = 0.5) -> "bool | None":
    """True when Alt, Ctrl or Meta counts as held, False when none does, None
    when it cannot be told: no Wayland socket to ask, or an older KWin.
    Ask it only while no key is physically down."""
    return wayland_wire.ask(_stuck, timeout)
