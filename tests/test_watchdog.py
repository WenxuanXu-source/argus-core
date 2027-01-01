import io
import json
import runpy
from pathlib import Path

watchdog = runpy.run_path(str(Path(__file__).parents[1] / "scripts" / "watchdog.py"))


class Response(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None


class Opener:
    def __init__(self, payload):
        self.payload = payload

    def open(self, *_args, **_kwargs):
        return Response(json.dumps(self.payload).encode())


def test_watchdog_requires_database_and_scheduler(monkeypatch):
    monkeypatch.setattr(
        watchdog["urllib"].request,
        "build_opener",
        lambda *_args: Opener({"database": {"connected": False}, "scheduler": {"running": True}}),
    )
    assert watchdog["healthy"]() is False

    monkeypatch.setattr(
        watchdog["urllib"].request,
        "build_opener",
        lambda *_args: Opener({"database": {"connected": True}, "scheduler": {"running": True}}),
    )
    assert watchdog["healthy"]() is True
