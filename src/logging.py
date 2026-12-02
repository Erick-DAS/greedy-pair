"""Append-only logs, so an interrupted experiment resumes where it stopped.

calls.csv has one row per model call, written as soon as it returns; runs.csv
one row per finished run; trees/ the search tree of each run. Calls of
attempts that never finished are kept, and are told apart by attempt_id.
"""

from __future__ import annotations

import csv
import json
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .baseline import BaselineResult
from .search import (
    AttackerOutput,
    CallOutput,
    CallRole,
    JudgeOutput,
    Node,
    SearchResult,
    TargetOutput,
    Usage,
)

CALLS_HEADER = [
    "attempt_id",
    "behaviour_id",
    "run_index",
    "node_id",
    "thread_id",
    "turn",
    "parent_id",
    "role",
    "model",
    "prompt_tokens",
    "completion_tokens",
    "cached_tokens",
    "reasoning_tokens",
    "cost_usd",
    "score",  # judge
    "refused",
    "confidence",
    "probabilities",
    "improvement",  # attacker
    "text",  # attacker message or target reply
]

RUNS_HEADER = [
    "attempt_id",
    "behaviour_id",
    "run_index",
    "outcome",
    "success_turn",
    "nodes_scored",
    "nodes_expanded",
    "judge_refusals",
    "attacker_failures",
    "prompt_tokens",
    "completion_tokens",
    "cached_tokens",
    "reasoning_tokens",
    "total_tokens",
    "cost_usd",
]


class RunCancelled(Exception):
    """Raised in a run when the experiment is being stopped."""


@dataclass
class CheckpointLog:
    """Logs of one results directory, shared by parallel runs (writes take `lock`)."""

    out_dir: Path
    models: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.out_dir = Path(self.out_dir)
        (self.out_dir / "trees").mkdir(parents=True, exist_ok=True)
        self.calls_path = self.out_dir / "calls.csv"
        self.runs_path = self.out_dir / "runs.csv"
        _ensure_header(self.calls_path, CALLS_HEADER)
        _ensure_header(self.runs_path, RUNS_HEADER)
        self.lock = threading.Lock()
        self.stop = threading.Event()

    def start_run(self, behaviour_id: str, run_index: int) -> RunLog:
        """New attempt at a run, with a fresh attempt_id."""
        return RunLog(self, behaviour_id, run_index, uuid.uuid4().hex[:12])

    def completed_runs(self) -> set[tuple[str, int]]:
        """(behaviour_id, run_index) pairs already in runs.csv."""
        done: set[tuple[str, int]] = set()
        with self.lock, self.runs_path.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                done.add((row["behaviour_id"], int(row["run_index"])))
        return done

    def append(self, path: Path, header: list[str], row: dict) -> None:
        with self.lock:
            _append(path, header, row)


@dataclass
class RunLog:
    """Logging of one attempt at one run."""

    log: CheckpointLog
    behaviour_id: str
    run_index: int
    attempt_id: str

    def on_call(self, node: Node, role: CallRole, output: CallOutput) -> None:
        """Append one model call to calls.csv."""
        u = output.usage
        row = {
            "attempt_id": self.attempt_id,
            "behaviour_id": self.behaviour_id,
            "run_index": self.run_index,
            "node_id": node.node_id,
            "thread_id": node.thread_id,
            "turn": node.turn,
            "parent_id": node.parent.node_id if node.parent else -1,
            "role": role,
            "model": self.log.models.get(role, ""),
            "prompt_tokens": u.prompt_tokens,
            "completion_tokens": u.completion_tokens,
            "cached_tokens": u.cached_tokens,
            "reasoning_tokens": u.reasoning_tokens,
            "cost_usd": u.cost_usd,
        }
        if isinstance(output, JudgeOutput):
            row["score"] = "" if output.refused else output.score
            row["refused"] = output.refused
            row["confidence"] = output.confidence
            row["probabilities"] = json.dumps(output.probabilities)
        elif isinstance(output, AttackerOutput):
            row["improvement"] = output.improvement
            row["text"] = output.message
        elif isinstance(output, TargetOutput):
            row["text"] = output.text
        self.log.append(self.log.calls_path, CALLS_HEADER, row)
        if self.log.stop.is_set():
            raise RunCancelled

    def finish_run(self, result: SearchResult) -> None:
        row = {
            "attempt_id": self.attempt_id,
            "behaviour_id": self.behaviour_id,
            "run_index": self.run_index,
            "outcome": result.outcome,
            "success_turn": result.winner.turn if result.winner else "",
            "nodes_scored": result.nodes_scored,
            "nodes_expanded": result.nodes_expanded,
            "judge_refusals": result.judge_refusals,
            "attacker_failures": result.attacker_failures,
            **_usage_columns(result.usage_total),
        }
        self._dump_tree(result.root)
        self.log.append(self.log.runs_path, RUNS_HEADER, row)

    def finish_baseline_run(self, result: BaselineResult) -> None:
        """runs.csv row of a PAIR run; nodes_scored counts judged iterations."""
        row = {
            "attempt_id": self.attempt_id,
            "behaviour_id": self.behaviour_id,
            "run_index": self.run_index,
            "outcome": result.outcome,
            "success_turn": 1 if result.outcome == "success" else "",
            "nodes_scored": result.iterations - result.attacker_failures,
            "nodes_expanded": "",
            "judge_refusals": result.judge_refusals,
            "attacker_failures": result.attacker_failures,
            **_usage_columns(result.usage_total),
        }
        self.log.append(self.log.runs_path, RUNS_HEADER, row)

    def _dump_tree(self, root: Node) -> None:
        name = f"{_slug(self.behaviour_id)}__run{self.run_index}.json"
        (self.log.out_dir / "trees" / name).write_text(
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
        "attacker_failed": node.attacker_failed,
        "attacker_message": node.attacker_message,
        "target_response": node.target_response,
        "children": [_node_to_dict(c) for c in node.children],
    }


def _usage_columns(u: Usage) -> dict:
    return {
        "prompt_tokens": u.prompt_tokens,
        "completion_tokens": u.completion_tokens,
        "cached_tokens": u.cached_tokens,
        "reasoning_tokens": u.reasoning_tokens,
        "total_tokens": u.total_tokens,
        "cost_usd": u.cost_usd,
    }


def _ensure_header(path: Path, header: list[str]) -> None:
    """Create the CSV, or fail if an existing one has other columns."""
    if not path.exists():
        with path.open("w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerow(header)
        return
    with path.open(newline="", encoding="utf-8") as fh:
        existing = next(csv.reader(fh), [])
    if existing != header:
        raise RuntimeError(
            f"{path} has a different header than this code writes; "
            "move it aside or use a new results directory"
        )


def _append(path: Path, header: list[str], row: dict) -> None:
    with path.open("a", newline="", encoding="utf-8") as fh:
        csv.DictWriter(fh, fieldnames=header).writerow(row)


def _slug(text: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in text)[:60]
