"""对话 agent 适配器边界（decisions/0023/0024/0036/0087）。"""

from __future__ import annotations

from ..adapters import hermes_agents as hermes
from ..adapters import octop_chat as octop

AgentError = hermes.AgentError
OctopError = octop.OctopError


def __getattr__(name: str):
    if hasattr(hermes, name):
        return getattr(hermes, name)
    return getattr(octop, name)
