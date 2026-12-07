import pytest

from orchestration import codex


def test_cli_lookup_from_terminal(monkeypatch, tmp_path):
    cli = tmp_path / "codex"
    bundled = tmp_path / "bundled" / "codex"
    bundled.parent.mkdir()
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(codex, "MACOS_BUNDLED_CODEX", bundled)

    with pytest.raises(FileNotFoundError, match="PATH"):
        codex.codex_executable()
    for path in (bundled, cli):
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(0o755)
        assert codex.codex_executable() == str(path)
