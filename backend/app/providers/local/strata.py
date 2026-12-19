"""
Strata provider — a local OpenAI-compatible server (https://github.com/Niko1221/Strata).

Speaks OpenAI's wire protocol on /v1, no key needed on loopback. `/models` reports only the
loaded model (or the literal id "unloaded" while nothing is loaded), so it is listed unfiltered.
"""
from typing import List, Optional

from ..remote.openai_compat import OpenAICompatProvider
from ..schemas import ModelMetadata


class StrataProvider(OpenAICompatProvider):
    """A local Strata server."""

    def __init__(self, base_url: str = "http://127.0.0.1:8080/v1"):
        if not base_url.endswith("/v1"):
            base_url = base_url.rstrip("/") + "/v1"
        super().__init__(provider_id="strata", name="Strata", api_base=base_url)

    async def list_models(self, api_key: Optional[str] = None) -> List[ModelMetadata]:
        # Strata may run with an API key (Authorization: Bearer <key>) or none locally.
        session = await self.get_session()
        key = self._decrypt_api_key(api_key)
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        try:
            async with session.get(f"{self._api_base}/models", headers=headers) as resp:
                if resp.status != 200:
                    return []
                data = await resp.json()
                return [
                    ModelMetadata(id=m["id"], name=m["id"], provider=self.id, supports_vision=False)
                    for m in data.get("data", [])
                    if m.get("id") and m["id"] != "unloaded"
                ]
        except Exception:
            return []
