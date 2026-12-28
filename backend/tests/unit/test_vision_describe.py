"""Vision describe mode with a configured OpenAI-compatible vision provider."""
import asyncio
from types import SimpleNamespace

from app.capabilities import vision
from app.capabilities.base import CapabilityContext


def _run(mode, monkeypatch, desc="a bar chart"):
    ctx = CapabilityContext(
        chat_request=SimpleNamespace(message="describe this chart", file_references=[{"id": 1}]),
        user_id=1,
        vision_mode=mode,
    )
    monkeypatch.setattr(vision, "collect_image_data_uris", lambda refs: ["data:image/png;base64,AA"])
    monkeypatch.setattr(vision, "_compat_provider", lambda vc: object())
    monkeypatch.setattr(vision, "_user_vision_model", lambda uid: "vl-model")

    async def fake_describe(prov, images, message=""):
        return desc

    monkeypatch.setattr(vision, "_describe", fake_describe)
    result = asyncio.run(vision.execute(ctx))
    return ctx, result


def test_compat_provider_describe_returns_text(monkeypatch):
    ctx, result = _run("describe", monkeypatch)
    assert result.ready is True
    assert result.text == "a bar chart"
    assert ctx.vision_description == "a bar chart"


def test_compat_provider_describe_failure_falls_back_to_direct(monkeypatch):
    ctx, result = _run("describe", monkeypatch, desc="")
    assert result.ready is True
    assert ctx.vision_mode == "direct"
