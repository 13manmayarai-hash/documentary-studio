"""The narration recorder's audio part is the only script the page may load, and it is the same on every kind of site."""
import threading
import urllib.error
import urllib.request

import pytest

from studio import export
from studio.server import make


def test_local_site_serves_the_recorder_only_with_the_session_key(tmp_path):
    srv, key = make(tmp_path / "s.db", tmp_path / "P", 0, "k")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    at = f"http://127.0.0.1:{srv.server_address[1]}/recorder.js"
    try:
        r = urllib.request.urlopen(f"{at}?key={key}")
        assert r.read() == export.RECORDER.read_bytes() and r.headers["Content-Type"].startswith("text/javascript")
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(at)
        assert e.value.code == 403
    finally:
        srv.shutdown()
        srv.server_close()


def test_the_recorder_cannot_send_sound_anywhere():
    code = export.RECORDER.read_text("utf-8")
    assert not any(w in code for w in ("fetch", "http", "XMLHttp", "WebSocket", "import"))
