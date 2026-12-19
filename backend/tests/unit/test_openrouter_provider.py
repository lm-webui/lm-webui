import asyncio

from app.providers.remote.openrouter import OpenRouterProvider
from app.providers.schemas import GenerateRequest


class _Resp:
    status = 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self):
        return {"data": [
            {"id": "anthropic/claude-sonnet-4.5", "name": "Claude Sonnet 4.5", "context_length": 200000,
             "architecture": {"input_modalities": ["text", "image"]}},
            {"id": "deepseek/deepseek-chat", "context_length": 64000,
             "architecture": {"input_modalities": ["text"]}},
        ]}


class _Session:
    closed = False

    def __init__(self):
        self.urls = []

    def get(self, url, **kw):
        self.urls.append(url)
        return _Resp()


def test_openrouter_model_metadata():
    p = OpenRouterProvider()
    p._session = _Session()
    models = asyncio.run(p.list_models("sk-or-test"))
    assert p._session.urls == ["https://openrouter.ai/api/v1/models"]
    assert [m.id for m in models] == ["anthropic/claude-sonnet-4.5", "deepseek/deepseek-chat"]
    assert models[0].supports_vision and models[0].context_window == 200000
    assert models[0].name == "Claude Sonnet 4.5"
    assert not models[1].supports_vision and models[1].name == "deepseek/deepseek-chat"


def test_vendor_prefix_does_not_pick_completion_tokens():
    p = OpenRouterProvider()
    gpt = p._build_payload(GenerateRequest(model="openai/gpt-4o", messages=[]))
    o3 = p._build_payload(GenerateRequest(model="openai/o3", messages=[]))
    mini = p._build_payload(GenerateRequest(model="o3-mini", messages=[]))
    assert "max_tokens" in gpt and "max_completion_tokens" not in gpt
    assert "max_completion_tokens" in o3 and "max_completion_tokens" in mini
