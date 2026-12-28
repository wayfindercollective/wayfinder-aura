"""What the removed Personal style left on disk.

Personal kept the last 100 dictations in voice_profile.json to learn how someone
talks. Nothing reads that any more. The files are never deleted on their own: the
app says they are there and offers a Delete button.
"""

import json
from pathlib import Path
from typing import List, Optional

LEARNED_FILES = ("voice_profile.json", "voice_profile.json.corrupt")


def _holds_anything(path: Path) -> bool:
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return False
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # Damaged or unreadable: it can still hold someone's words.
        return True
    if not isinstance(data, dict):
        return bool(data)
    profile = data.get("profile")
    return bool(data.get("history")) or (
        any(profile.values()) if isinstance(profile, dict) else bool(profile))


def learned_files(config_dir: Optional[Path] = None) -> List[Path]:
    """The files Personal left behind that still hold something."""
    from wayfinder.utils.fs_security import restrict_owner_only
    from wayfinder.utils.platform import get_config_dir

    folder = Path(config_dir) if config_dir else get_config_dir()
    found = [folder / name for name in LEARNED_FILES if _holds_anything(folder / name)]
    for path in found:
        restrict_owner_only(path)
    return found


def delete_learned_files(config_dir: Optional[Path] = None) -> bool:
    """Delete them all. True when nothing is left.

    A file that is a link (someone keeps their settings elsewhere) goes together
    with what it points at: that is where the words are.
    """
    from wayfinder.utils.platform import get_config_dir

    folder = Path(config_dir) if config_dir else get_config_dir()
    for name in LEARNED_FILES:
        path = folder / name
        try:
            if path.is_symlink():
                path.resolve().unlink(missing_ok=True)
            path.unlink(missing_ok=True)
        except (OSError, RuntimeError) as e:  # RuntimeError: a link to itself
            print(f"[Personal] could not delete {name}: {e}")
    return not learned_files(folder)
