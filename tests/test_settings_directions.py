"""Every "Settings → …" the app or its help prints names a place that exists."""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "src/wayfinder/ui/basic_settings.py").read_text(encoding="utf-8")
SECTIONS = set(re.findall(r'self\._section\(\s*\w+,\s*"([^"]+)"', PAGE))
ROWS = set(re.findall(r'self\._row\(\s*\w+,\s*"([^"]+)"', PAGE))
# The desktop's, Windows' or a cloud provider's own settings, not Aura's.
ELSEWHERE = ("Keyboard", "Privacy & security", "Apps", "API Keys")
ARROW = re.compile(r"(?<!System )\bSettings\s+[→▸]\s+(.{0,80})", re.S)


def _texts(path):
    """The strings a Python file can print (docstrings left out), or a document."""
    source = path.read_text(encoding="utf-8")
    if path.suffix != ".py":
        yield source.replace("**", "")
        return
    tree = ast.parse(source)
    skip = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            skip.update(id(part) for part in node.values)
            yield "".join(p.value if isinstance(p, ast.Constant) else "…" for p in node.values)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            yield node.value


def _wrong_directions(path):
    for text in _texts(path):
        for match in ARROW.finditer(text):
            where = re.sub(r"\s+", " ", match.group(1))
            if where.startswith(ELSEWHERE):
                continue
            place, _, rest = where.partition(" → ")
            if any(place.startswith(row) for row in ROWS) and not rest:
                continue
            if not any(place.startswith(name) for name in SECTIONS):
                yield where
            elif rest and not any(rest.startswith(row) for row in ROWS):
                yield where


def test_settings_directions_name_an_existing_place():
    assert {"Audio", "Hotkey & System"} <= SECTIONS and {"Microphone", "UI scale"} <= ROWS
    files = [
        ROOT / "wayfinder_main.py", *sorted((ROOT / "src/wayfinder").rglob("*.py")),
        ROOT / "SUPPORT.md", ROOT / "docs/PERMISSIONS-AND-FIRST-RUN.md",
        ROOT / "scripts/steamdeck/README.md", ROOT / "README.md", ROOT / "PRIVACY.md",
        ROOT / "INSTALL-UBUNTU.md", ROOT / "WEBSITE_COPY_BRIEF.md",
    ]
    wrong = {str(path.relative_to(ROOT)): list(_wrong_directions(path)) for path in files}
    assert {name: found for name, found in wrong.items() if found} == {}
