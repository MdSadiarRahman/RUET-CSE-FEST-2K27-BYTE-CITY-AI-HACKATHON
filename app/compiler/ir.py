from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List


class CompilationError(Exception):
    """Raised when a ruleset cannot be compiled (triggers HTTP 422)."""


@dataclass
class CompiledRuleset:
    version: str
    default_decision: str
    default_reason: str
    rules: List[Dict[str, Any]]
    referenced_facts: List[str]
