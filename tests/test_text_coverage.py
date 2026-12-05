import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from text_coverage import coverage, money_amounts, money_found, visible_text


def test_visible_text_drops_hidden_and_ixheader():
    html = (
        "<html><body><ix:header><span>hidden facts</span></ix:header>"
        '<div style="display:none">secret</div><div style="color:red; DISPLAY: none">too</div>'
        "<p>shown text</p></body></html>"
    )
    visible = visible_text(html)
    assert "".join(visible.split()) == "showntext"


def test_coverage_ratio():
    assert coverage(["a" * 30, " ".join("b" * 40)], "c " * 100) == 0.70


def test_money_amounts():
    prose = "Revenue was $1,234 million, up from $5.6\xa0billion, of $2 trillion total. Fee $3."
    amounts = money_amounts(prose)
    assert amounts == {"$1,234 million", "$5.6 billion", "$2 trillion"}
    assert money_found(amounts, ["we had $1,234\nmillion", "and $2 trillion"]) == (2, 3)
