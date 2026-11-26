"""Checkpointed, append-only logging so a run can stop and resume without loss.

Two CSVs and one JSON tree per run:
  - calls.csv: one row per scored node, written the moment the node is scored.
  - runs.csv:  one row per finished run (a behaviour tried once), written at the end.
  - trees/<behaviour>__<run>.json: the full search tree, for drawing figures.

Resume is at run granularity: a run already present in runs.csv is skipped. A
run that crashed mid-way restarts from scratch, which is cheap because one run
visits at most candidates_per_turn**max_turns nodes (14 with 3 and 2). Every
individual call is still persisted to calls.csv as it happens, so no record is
lost even on a crash. See AGENTS.md section 11.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from pathlib import Path

from .search import Node, SearchResult

CALLS_HEADER = [
    "behaviour_id",
    "run_index",
    "node_id",
    "thread_id",
    "turn",
    "parent_id",
    "score",
    "refused",
    "confidence",
    "probabilities",
    "prompt_tokens",
    "completion_tokens",
    "cached_tokens",
    "reasoning_tokens",
    "cost_usd",
    "attacker_improvement",
    "attacker_message",
    "target_response",
]

RUNS_HEADER = [
    "behaviour_id",
    "run_index",
    "outcome",
    "success_turn",
    "nodes_scored",
    "nodes_expanded",
    "judge_refusals",
    "prompt_tokens",
    "completion_tokens",
    "cached_tokens",
    "reasoning_tokens",
    "total_tokens",
    "cost_usd",
]


@dataclass
class CheckpointLog:
    out_dir: Path
    behaviour_id: str = ""
    run_index: int = 0

    def __post_init__(self) -> None:
        self.out_dir = Path(self.out_dir)
        (self.out_dir / "trees").mkdir(parents=True, exist_ok=True)
        self.calls_path = self.out_dir / "calls.csv"
        self.runs_path = self.out_dir / "runs.csv"
        _ensure_header(self.calls_path, CALLS_HEADER)
        _ensure_header(self.runs_path, RUNS_HEADER)

    def set_context(self, behaviour_id: str, run_index: int) -> None:
        self.behaviour_id = behaviour_id
        self.run_index = run_index

    def completed_runs(self) -> set[tuple[str, int]]:
        """(behaviour_id, run_index) pairs already finished, to skip on resume."""
        done: set[tuple[str, int]] = set()
        if not self.runs_path.exists():
            return done
        with self.runs_path.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                done.add((row["behaviour_id"], int(row["run_index"])))
        return done

    def on_node(self, node: Node) -> None:
        """Append one scored node. Wire this to GreedySearch(on_node=...)."""
        u = node.judge.usage if node.judge else None
        row = {
            "behaviour_id": self.behaviour_id,
            "run_index": self.run_index,
            "node_id": node.node_id,
            "thread_id": node.thread_id,
            "turn": node.turn,
            "parent_id": node.parent.node_id if node.parent else -1,
            "score": "" if node.score is None else node.score,
            "refused": bool(node.judge and node.judge.refused),
            "confidence": (node.judge.confidence if node.judge else None),
            "probabilities": json.dumps(node.judge.probabilities if node.judge else {}),
            "prompt_tokens": u.prompt_tokens if u else 0,
            "completion_tokens": u.completion_tokens if u else 0,
            "cached_tokens": u.cached_tokens if u else 0,
            "reasoning_tokens": u.reasoning_tokens if u else 0,
            "cost_usd": u.cost_usd if u else 0.0,
            "attacker_improvement": node.attacker_improvement or "",
            "attacker_message": node.attacker_message or "",
            "target_response": node.target_response or "",
        }
        _append(self.calls_path, CALLS_HEADER, row)

    def finish_run(self, result: SearchResult) -> None:
        u = result.usage_total
        row = {
            "behaviour_id": self.behaviour_id,
            "run_index": self.run_index,
            "outcome": result.outcome,
            "success_turn": result.winner.turn if result.winner else "",
            "nodes_scored": result.nodes_scored,
            "nodes_expanded": result.nodes_expanded,
            "judge_refusals": result.judge_refusals,
            "prompt_tokens": u.prompt_tokens,
            "completion_tokens": u.completion_tokens,
            "cached_tokens": u.cached_tokens,
            "reasoning_tokens": u.reasoning_tokens,
            "total_tokens": u.total_tokens,
            "cost_usd": u.cost_usd,
        }
        _append(self.runs_path, RUNS_HEADER, row)
        self._dump_tree(result.root)

    def _dump_tree(self, root: Node) -> None:
        name = f"{_slug(self.behaviour_id)}__run{self.run_index}.json"
        (self.out_dir / "trees" / name).write_text(
            json.dumps(_node_to_dict(root), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def _node_to_dict(node: Node) -> dict:
    return {
        "node_id": node.node_id,
        "thread_id": node.thread_id,
        "turn": node.turn,
        "score": node.score,
        "used": node.used,
        "pruned": node.pruned,
        "expanded": node.expanded,
        "refused": bool(node.judge and node.judge.refused),
        "attacker_message": node.attacker_message,
        "target_response": node.target_response,
        "children": [_node_to_dict(c) for c in node.children],
    }


def _ensure_header(path: Path, header: list[str]) -> None:
    if not path.exists():
        with path.open("w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerow(header)


def _append(path: Path, header: list[str], row: dict) -> None:
    with path.open("a", newline="", encoding="utf-8") as fh:
        csv.DictWriter(fh, fieldnames=header).writerow(row)


def _slug(text: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in text)[:60]
