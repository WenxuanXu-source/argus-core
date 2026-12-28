from argus.storage import MARKER, find_data_volume


def test_finds_marked_volume(tmp_path):
    root = tmp_path / "ARGUS"
    root.mkdir()
    (root / MARKER).write_text("marker")
    status = find_data_volume(preferred=root)
    assert status.connected
    assert status.root == root
    assert status.degraded_reason is None


def test_degraded_when_no_volume(tmp_path, monkeypatch):
    monkeypatch.setattr("argus.storage.string.ascii_uppercase", "")
    status = find_data_volume(preferred=tmp_path / "missing")
    assert not status.connected
    assert status.root is None
    assert status.degraded_reason is not None


def test_real_hdd_present():
    status = find_data_volume()
    assert status.connected, "H:/ARGUS 标志文件应存在"