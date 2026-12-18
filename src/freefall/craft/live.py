"""Live mode for a Craft app: the realtime model hears the user and runs the app's commands.

Everything else is Live mode as it is: the client's microphone and screen
frames go to the model, its voice and transcripts come back to the client, and
Esc twice or the Stop button ends it. Only the tools differ: instead of
clicking the screen, the model finds and runs the app's own commands.
"""
from __future__ import annotations

from typing import Any

from ..live.agent import LiveAgent
from ..types import ToolSpec
from .prompt import craft_prompt
from .tools import TOOLS, CraftTools


class CraftLiveAgent(LiveAgent):
    def __init__(self, session: Any, backend: Any, tools: CraftTools, **kw: Any):
        super().__init__(session, backend, resolver=None, decider=None, **kw)
        self.craft = tools

    def system_prompt(self) -> str:
        return craft_prompt(self.craft.app, spoken=True)

    def tool_specs(self) -> list[ToolSpec]:
        return TOOLS

    def handlers(self) -> dict[str, Any]:
        def call(name: str) -> Any:
            async def handler(**args: Any) -> dict[str, Any]:
                return await self.craft.dispatch(name, args)

            return handler

        return {name: call(name) for name in self.craft.handlers()}

    def summary(self) -> dict[str, Any]:
        return super().summary() | {"craft": {"app": self.craft.app.name, "calls": list(self.craft.log)}}

    async def close(self) -> None:
        try:
            await super().close()
        finally:
            await self.craft.client.close()
