"""CLI adapter interfaces and registry for CloseCode."""

from closecode.adapters.base import AdapterSpec, AgentState, BaseCliAdapter, DetectedAdapter
from closecode.adapters.registry import AdapterRegistry

__all__ = [
    "AdapterRegistry",
    "AdapterSpec",
    "AgentState",
    "BaseCliAdapter",
    "DetectedAdapter",
]
