"""Hermetic tests: OCR output shapes + file_context on-demand extraction fallback.

Run directly: python3 tests/unit/test_upload_fallback.py
"""
import asyncio
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def test_ocr_output_shapes():
    import app.services.file_processor as fp

    if "rapidocr" not in sys.modules:
        m = types.ModuleType("rapidocr")
        m.RapidOCR = type("RapidOCR", (), {})
        sys.modules["rapidocr"] = m

    class V3:
        txts = ("hello", " world ", "")

    box = [[0, 0], [1, 0], [1, 1], [0, 1]]
    saved = fp._get_ocr_engine
    try:
        fp._get_ocr_engine = lambda: (lambda img: V3())
        assert fp.FileProcessor()._ocr_image(object()) == "hello\nworld"

        fp._get_ocr_engine = lambda: (lambda img: ([(box, "line one", 0.9), (box, "line two", 0.8)], 0.12))
        assert fp.FileProcessor()._ocr_image(object()) == "line one\nline two"

        fp._get_ocr_engine = lambda: (lambda img: None)
        assert fp.FileProcessor()._ocr_image(object()) == ""
    finally:
        fp._get_ocr_engine = saved


def test_file_context_falls_back_when_extracted_null():
    import app.database as dbmod
    import app.services.file_processor as fp
    from app.capabilities import file_context as fc
    from app.capabilities.base import CapabilityContext
    from app.chat.schemas import ChatRequest

    tmp = tempfile.NamedTemporaryFile(suffix=".txt", delete=False)
    tmp.write(b"file body text")
    tmp.close()

    class FakeCursor:
        def execute(self, q, p):
            assert "file_path" in q

        def fetchone(self):
            return ("doc.txt", None, tmp.name)

    class FakeDB:
        def cursor(self):
            return FakeCursor()

        def close(self):
            pass

    saved_get_db = dbmod.get_db
    saved_process = fp.FileProcessor.process_file
    try:
        dbmod.get_db = lambda: FakeDB()
        fp.FileProcessor.process_file = lambda self, path, cid, uid=1: {
            "status": "success", "text": "extracted on demand"}
        cr = ChatRequest(message="summarize", sessionId="s", model="m", provider="p",
                         file_references=[{"media_id": 1}])
        ctx = CapabilityContext(chat_request=cr, user_id=1, provider_id="p", model_id="m",
                                provider=None, conversation_id="c1")
        res = asyncio.run(fc.execute(ctx))
        assert "extracted on demand" in res.text and "doc.txt" in res.text, res.text
    finally:
        dbmod.get_db = saved_get_db
        fp.FileProcessor.process_file = saved_process
        os.unlink(tmp.name)


if __name__ == "__main__":
    test_ocr_output_shapes()
    test_file_context_falls_back_when_extracted_null()
    print("upload-fallback-tests-ok")
