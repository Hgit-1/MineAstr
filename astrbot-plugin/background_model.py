"""Model calls for internal work that must not enter a player conversation."""
import asyncio
from typing import Any


async def generate_background(context: Any, provider_id: str, prompt: str) -> Any:
    """Use a fresh context even when the provider mutates its input list."""
    lookup = getattr(context, "get_provider_by_id", None)
    if callable(lookup):
        provider = lookup(provider_id)
        chat = getattr(provider, "text_chat", None)
        if not callable(chat):
            raise RuntimeError("指定的后台模型不支持独立文本请求")
        request = chat(prompt=prompt, contexts=[])
    else:
        # Compatibility only for older hosts without provider lookup. A
        # missing or failing configured provider must never switch pipelines.
        generator = getattr(context, "llm_generate", None)
        if not callable(generator):
            raise RuntimeError("当前 AstrBot 未提供 llm_generate")
        request = generator(chat_provider_id=provider_id, prompt=prompt)
    return await asyncio.wait_for(request, timeout=60.0)
