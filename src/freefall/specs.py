"""What a "vendor:model" spec means, beyond building its adapter.

One place answers the questions every entry point asks about a spec: which
API key it needs, whether that key is present, whether it is a scripted test
double, and which decider a run should really use. The CLI, `serve`, the MCP
bridge and the session all ask here, so they cannot drift apart.
"""
from __future__ import annotations

from .config import Config, split_spec

# Provider module (freefall.providers.<name>) -> vendor whose key it needs ("" = none).
_PROVIDER_KEY: dict[str, str] = {
    "openai_responses": "openai",
    "openai_realtime": "openai",
    "anthropic": "anthropic",
    "gemini": "gemini",
    "gemini_live": "gemini",
    "gemini_computer_use": "gemini",
    "openrouter": "openrouter",
    "openai_compatible": "",
    "fake": "",
}
# Decider module (freefall.decide.<name>) -> vendor whose key it needs.
_DECIDER_KEY: dict[str, str] = {"local": "", "fake": "", "openai_decisions": "openai", "jev": "typesafe"}
# Provider modules that answer plain chat with images, so `structured:<spec>` can use them.
_CHAT_MODULES = {"openai_responses", "anthropic", "gemini", "openrouter", "openai_compatible"}
SCRIPTED_VENDORS = {"fake"}


def _provider_module(vendor: str) -> str | None:
    from .providers import VENDORS

    return VENDORS.get(vendor)


def key_vendor(spec: str) -> str | None:
    """The vendor whose API key `spec` needs: "" when it needs none, None when the vendor is unknown.

    Works for provider specs ("openrouter:x/y") and decider specs ("openai:gpt-6-luna",
    "structured:anthropic:m", "local"). Every alias in the provider and decider
    registries resolves here; a test keeps that true.
    """
    from .decide import DECIDERS

    vendor, rest = split_spec(spec)
    if vendor == "structured":
        return key_vendor(rest)
    module = _provider_module(vendor)
    if module is not None:
        return _PROVIDER_KEY.get(module)
    module = DECIDERS.get(vendor)
    if module is not None:
        return _DECIDER_KEY.get(module)
    return None


def has_key(cfg: Config, spec: str) -> bool:
    """True when `spec` can run with the keys in this environment."""
    needed = key_vendor(spec)
    if needed is None:  # unknown vendor: fall back to a key filed under its own name
        return cfg.api_key(split_spec(spec)[0]) is not None
    return needed == "" or cfg.api_key(needed) is not None


def scripted(spec: str | None) -> bool:
    """True for test doubles that replay a script instead of looking at the screen
    (`fake:` providers, the `fake` decider, and `structured:` over either)."""
    vendor, rest = split_spec(spec or "")
    if vendor == "structured":
        return scripted(rest)
    return vendor in SCRIPTED_VENDORS


def can_decide(spec: str) -> bool:
    """True when a planner spec can also answer decisions through `structured:`."""
    return _provider_module(split_spec(spec)[0]) in _CHAT_MODULES


def effective_decider(cfg: Config) -> tuple[str, str | None]:
    """The decider a run should use, and a plain-words note when it is not the configured one.

    A decider without its key cannot answer. Before giving up on a model that
    sees the screen, risk checks move to the planner's own model. Only when no
    model can stand in does the offline checker take over, and it asks before
    every click and Return because it cannot see what they would hit.
    """
    if has_key(cfg, cfg.decider):
        return cfg.decider, None
    if can_decide(cfg.provider) and has_key(cfg, cfg.provider):
        return f"structured:{cfg.provider}", (
            f"The safety checker {cfg.decider} has no key, so risk checks go to your planner model "
            f"({cfg.provider}). Set OPENAI_API_KEY for the faster checker."
        )
    return "local", (
        f"The safety checker {cfg.decider} has no key and no model can stand in, so Freefall uses the "
        "offline 'local' checker. It cannot see the screen: outside dry-run it asks before every click and Return."
    )
