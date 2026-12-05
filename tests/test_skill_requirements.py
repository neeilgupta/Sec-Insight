import re
from importlib.metadata import version
from pathlib import Path

SKILL = Path(__file__).parent.parent / "skill"


def _requirement_lines():
    text = (SKILL / "requirements.txt").read_text()
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]


def test_every_requirement_is_exact_pin():
    for line in _requirement_lines():
        assert re.match(r"^[A-Za-z0-9_.-]+==[^=\s]+$", line), line


def test_pins_match_dev_venv():
    for line in _requirement_lines():
        name, _, pinned = line.partition("==")
        assert pinned, f"not pinned: {line}"
        assert version(name) == pinned, name


def test_setup_requires_python_311():
    setup = (SKILL / "scripts" / "setup.sh").read_text()
    assert "(3, 11)" in setup
    candidates = re.search(r"for cand in (.+?); do", setup).group(1).split()
    assert "python3.10" not in candidates
