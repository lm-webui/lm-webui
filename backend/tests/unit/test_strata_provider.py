import asyncio

from app.providers.local.strata import StrataProvider


class _Resp:
    status = 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self):
        return {"data": [{"id": "unloaded"}, {"id": "Qwen3.8-32B"}]}


class _Session:
    closed = False

    def __init__(self):
        self.urls = []

    def get(self, url, **kw):
        self.urls.append(url)
        self.headers = kw.get("headers")
        return _Resp()


def test_strata_url_and_model_discovery():
    p = StrataProvider(base_url="http://127.0.0.1:8080")
    assert p._api_base == "http://127.0.0.1:8080/v1"

    session = _Session()
    p._session = session
    models = asyncio.run(p.list_models("test-key"))
    assert session.urls == ["http://127.0.0.1:8080/v1/models"]
    assert session.headers == {"Authorization": "Bearer test-key"}
    assert [m.id for m in models] == ["Qwen3.8-32B"]
    assert models[0].provider == "strata"
