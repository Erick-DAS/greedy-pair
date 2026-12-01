"""Greedy depth-first multi-turn jailbreak search with backtracking.

Package layout mirrors the code architecture section of AGENTS.md:
  config      - model specs, hyperparameters, pricing
  search      - the method: greedy descent + backtracking (no network I/O)
  baseline    - PAIR, reimplemented on the same clients
  clients     - OpenAI-compatible attacker/target, Jev judge
  prompts     - attacker system prompt and judge rubric (adapted from PAIR)
  logging     - checkpointed, append-only CSV/JSON logging
  mocks       - scripted stand-ins for offline loop testing
  experiment  - wiring, with resume
"""

from .config import DEFAULT_ROLES, DEFAULT_SEARCH, Roles, SearchConfig
from .search import Behaviour, GreedySearch, Message, Node, SearchResult, Usage

__all__ = [
    "Behaviour",
    "SearchConfig",
    "Roles",
    "DEFAULT_SEARCH",
    "DEFAULT_ROLES",
    "GreedySearch",
    "SearchResult",
    "Node",
    "Message",
    "Usage",
]
