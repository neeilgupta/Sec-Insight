"""The skill bundle must contain every backend module it imports."""

import zipfile

from scripts import build_skill


def test_bundle_builds_and_includes_passages(tmp_path, monkeypatch):
    monkeypatch.setattr(build_skill, "DIST", tmp_path)
    names = zipfile.ZipFile(build_skill.build()).namelist()
    assert "sec-insight/backend/retrieval/passages.py" in names
