"""Bundle downloads: one task for a model's diffusion + encoder + VAE files, with
per-file retries (resuming from .part) and byte-weighted aggregate progress."""
import asyncio
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


from app.services.gguf_downloader import GGUFDownloadManager

PAYLOAD = b"x" * 4096


def _server(state: dict):
    """Local HTTP server; state maps path -> "ok" | "flaky" | "404"."""
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            mode = state.get(self.path, "404")
            hits = state.setdefault(f"hits:{self.path}", 0) + 1
            state[f"hits:{self.path}"] = hits
            if mode == "ok" or (mode == "flaky" and hits > 2):
                self.send_response(200)
                self.send_header("Content-Length", str(len(PAYLOAD)))
                self.end_headers()
                self.wfile.write(PAYLOAD)
            elif mode == "flaky":
                self.send_response(503)
                self.end_headers()
            else:
                self.send_response(404)
                self.end_headers()

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _manager(tmp_path):
    m = GGUFDownloadManager()
    m.RETRY_DELAYS = (0.01, 0.01, 0.01)
    # Localhost is blocked by the SSRF guard; the test server lives there on purpose.
    m._validate_url = lambda url: True
    return m


async def _wait(m, task_id, timeout=10):
    for _ in range(timeout * 100):
        t = m.download_tasks[task_id]
        if t["status"] in ("completed", "failed", "cancelled"):
            return t
        await asyncio.sleep(0.01)
    raise AssertionError(f"task stuck: {m.download_tasks[task_id]}")


def test_bundle_retries_flaky_file_and_downloads_all(tmp_path):
    state = {"/a": "ok", "/b": "flaky", "/c": "ok"}
    srv, base = _server(state)
    try:
        m = _manager(tmp_path)
        files = [
            {"url": f"{base}/a", "filename": "a.safetensors", "target_dir": tmp_path / "diffusion_models", "size_bytes": len(PAYLOAD)},
            {"url": f"{base}/b", "filename": "b.safetensors", "target_dir": tmp_path / "text_encoders", "size_bytes": len(PAYLOAD)},
            {"url": f"{base}/c", "filename": "c.safetensors", "target_dir": tmp_path / "vae", "size_bytes": len(PAYLOAD)},
        ]
        task = asyncio.run(_run(m, files))
        assert task["status"] == "completed", task
        assert task["progress"] == 100
        assert [f["attempts"] for f in task["files"]] == [1, 3, 1]
        assert all((Path(f["target_dir"]) / f["filename"]).read_bytes() == PAYLOAD for f in task["files"])
        assert state["hits:/b"] == 3
    finally:
        srv.shutdown()


def test_bundle_does_not_retry_404(tmp_path):
    state = {"/a": "ok", "/missing": "404"}
    srv, base = _server(state)
    try:
        m = _manager(tmp_path)
        files = [
            {"url": f"{base}/a", "filename": "a.safetensors", "target_dir": tmp_path, "size_bytes": len(PAYLOAD)},
            {"url": f"{base}/missing", "filename": "m.safetensors", "target_dir": tmp_path, "size_bytes": len(PAYLOAD)},
        ]
        task = asyncio.run(_run(m, files))
        assert task["status"] == "failed"
        assert "m.safetensors" in task["error"] and "404" in task["error"]
        assert task["files"][1]["attempts"] == 1
        assert state["hits:/missing"] == 1
        assert task["files"][0]["status"] == "completed"
    finally:
        srv.shutdown()


async def _run(m, files):
    task_id = await m.start_bundle(files, "Test Model")
    return await _wait(m, task_id)
