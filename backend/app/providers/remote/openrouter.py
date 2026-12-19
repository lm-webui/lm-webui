"""
OpenRouter provider.

OpenAI-compatible gateway. Model ids are vendor-prefixed (`anthropic/claude-sonnet-4.5`), and
`/models` carries context length and input modalities, so listing is overridden to map those.
"""
from typing import List, Optional

from .openai_compat import OpenAICompatProvider
from ..schemas import ModelMetadata


class OpenRouterProvider(OpenAICompatProvider):
    """openrouter.ai."""

    def __init__(self, api_base: str = "https://openrouter.ai/api/v1"):
        super().__init__(provider_id="openrouter", name="OpenRouter", api_base=api_base)

    async def list_models(self, api_key: Optional[str] = None) -> List[ModelMetadata]:
        session = await self.get_session()
        key = self._decrypt_api_key(api_key)
        if not key:
            return []
        try:
            async with session.get(
                f"{self._api_base}/models",
                headers={"Authorization": f"Bearer {key}"},
            ) as resp:
                if resp.status != 200:
                    return []
                data = await resp.json()
                models = []
                for m in data.get("data", []):
                    mid = m.get("id")
                    if not mid:
                        continue
                    modalities = (m.get("architecture") or {}).get("input_modalities") or []
                    models.append(ModelMetadata(
                        id=mid,
                        name=m.get("name") or mid,
                        provider=self.id,
                        context_window=m.get("context_length") or 4096,
                        supports_vision="image" in modalities,
                    ))
                return models
        except Exception:
            return []
