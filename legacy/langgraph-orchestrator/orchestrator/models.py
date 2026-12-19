"""Modellzugriff über den LiteLLM-Proxy. Jede Rolle ist ein LiteLLM-Alias."""
from __future__ import annotations

import os
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI

# Tests können hier eine Factory einhängen (role -> BaseChatModel).
_override: Any = None


def set_model_factory(factory) -> None:
    global _override
    _override = factory


def get_model(cfg: dict[str, Any], role: str) -> BaseChatModel:
    if _override is not None:
        return _override(role)
    mcfg = cfg["models"]
    alias = mcfg["roles"].get(role, role)
    api_key = os.environ.get(mcfg.get("api_key_env", ""), "") or "sk-local"
    return ChatOpenAI(
        model=alias,
        base_url=mcfg["base_url"],
        api_key=api_key,
        timeout=mcfg.get("request_timeout", 600),
        max_retries=2,
        temperature=0.2,
    )
