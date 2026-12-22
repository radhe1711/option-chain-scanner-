import pytest

from optionscan import instruments


@pytest.fixture(autouse=True)
def no_download(monkeypatch, tmp_path):
    """Tests never use the machine's own copy of Dhan's list, or fetch 28 MB of it."""
    def offline():
        raise OSError("no downloads in tests")
    monkeypatch.setattr(instruments, "CACHE", tmp_path / "instruments.json")
    monkeypatch.setattr(instruments, "_fetch", offline)
