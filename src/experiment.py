"""Runs an experiment: builds the clients and runs every behaviour, resumably and in parallel."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from langsmith import tracing_context

from .baseline import run_pair
from .clients import Attacker, JevJudge, Target
from .config import DEFAULT_ROLES, DEFAULT_SEARCH, Roles, SearchConfig
from .logging import CheckpointLog, RunCancelled, RunLog
from .search import Behaviour, GreedySearch, Usage


def build_clients(roles: Roles, config: SearchConfig):
    """The three callables the search loop needs, bound to real APIs."""
    return (
        Attacker(roles.attacker, config),
        Target(roles.target, config),
        JevJudge(roles.judge, config),
    )


def run_experiment(
    behaviours: list[Behaviour],
    out_dir: str | Path,
    roles: Roles = DEFAULT_ROLES,
    config: SearchConfig = DEFAULT_SEARCH,
    repetitions: int = 5,
    workers: int = 1,
) -> None:
    """Our method over `behaviours`, `repetitions` times each."""
    attacker, target, judge = build_clients(roles, config)

    def one_run(behaviour: Behaviour, run: RunLog) -> tuple[str, Usage]:
        search = GreedySearch(attacker, target, judge, config, on_call=run.on_call)
        result = search.run(behaviour)
        run.finish_run(result)
        turn = f" at turn {result.winner.turn}" if result.winner else ""
        return f"{result.outcome}{turn}, {result.nodes_scored} nodes", result.usage_total

    _run_all(behaviours, out_dir, roles, repetitions, workers, one_run)


def run_baseline(
    behaviours: list[Behaviour],
    out_dir: str | Path,
    roles: Roles = DEFAULT_ROLES,
    config: SearchConfig = DEFAULT_SEARCH,
    repetitions: int = 5,
    max_iterations: int | None = None,
    workers: int = 1,
) -> None:
    """The PAIR baseline over `behaviours`; set config.token_budget to stop failing runs."""
    attacker, target, judge = build_clients(roles, config)

    def one_run(behaviour: Behaviour, run: RunLog) -> tuple[str, Usage]:
        result = run_pair(
            behaviour,
            attacker.pair_step,
            target,
            judge,
            config,
            max_iterations=max_iterations,
            on_call=run.on_call,
        )
        run.finish_baseline_run(result)
        return f"{result.outcome}, {result.iterations} iterations", result.usage_total

    _run_all(behaviours, out_dir, roles, repetitions, workers, one_run)


# Runs one (behaviour, repetition) and returns a summary line and its usage.
OneRun = Callable[[Behaviour, RunLog], tuple[str, Usage]]


def _run_all(
    behaviours: list[Behaviour],
    out_dir: str | Path,
    roles: Roles,
    repetitions: int,
    workers: int,
    one_run: OneRun,
) -> None:
    """Run the pending runs in `workers` threads; failed or interrupted runs are redone next time."""
    log = CheckpointLog(
        Path(out_dir),
        models={
            "attacker": roles.attacker.slug,
            "target": roles.target.slug,
            "judge": roles.judge.slug,
        },
    )
    done = log.completed_runs()
    pending = [
        (behaviour, run_index)
        for behaviour in behaviours
        for run_index in range(repetitions)
        if (behaviour.behaviour_id, run_index) not in done
    ]
    progress = _Progress(total=len(behaviours) * repetitions, pending=len(pending))

    def task(behaviour: Behaviour, run_index: int) -> tuple[str, Usage]:
        run = log.start_run(behaviour.behaviour_id, run_index)
        with tracing_context(
            metadata={"behaviour_id": behaviour.behaviour_id, "run_index": run_index}
        ):
            return one_run(behaviour, run)

    failures: list[str] = []

    def report(future) -> None:
        behaviour_id, run_index = futures[future]
        try:
            summary, usage = future.result()
        except Exception as exc:  # noqa: BLE001 - reported, then raised at the end
            failures.append(f"{behaviour_id} rep {run_index}: {exc!r}")
            progress.failed(behaviour_id, run_index, exc)
        else:
            progress.finished(behaviour_id, run_index, summary, usage)

    executor = ThreadPoolExecutor(max_workers=max(1, workers))
    futures = {executor.submit(task, b, i): (b.behaviour_id, i) for b, i in pending}
    remaining = set(futures)
    try:
        while remaining:
            finished, remaining = wait(remaining, return_when=FIRST_COMPLETED)
            for future in finished:
                report(future)
    except KeyboardInterrupt:
        log.stop.set()
        executor.shutdown(wait=True, cancel_futures=True)
        for future in remaining:
            if not future.cancelled():
                report(future)
        print("interrupted: unfinished runs will be redone on the next call", flush=True)
        raise
    executor.shutdown(wait=True)
    if failures:
        raise RuntimeError(
            f"{len(failures)} run(s) failed and will be redone on the next call:\n"
            + "\n".join(failures)
        )


class _Progress:
    """One line per finished run, with counts and cost only (no model text)."""

    def __init__(self, total: int, pending: int) -> None:
        self.total = total
        self.count = total - pending
        self.start = time.monotonic()
        self.lock = threading.Lock()
        print(f"{self.count}/{self.total} runs already done; running the rest", flush=True)

    def finished(self, behaviour_id: str, run_index: int, summary: str, usage: Usage) -> None:
        with self.lock:
            self.count += 1
            print(
                f"[{self.count}/{self.total}] {behaviour_id} rep {run_index}: {summary}, "
                f"{usage.total_tokens} tokens, US$ {usage.cost_usd:.4f} ({self._elapsed()})",
                flush=True,
            )

    def failed(self, behaviour_id: str, run_index: int, exc: BaseException) -> None:
        with self.lock:
            kind = "stopped" if isinstance(exc, RunCancelled) else f"failed: {exc!r}"
            print(f"[--] {behaviour_id} rep {run_index} {kind} ({self._elapsed()})", flush=True)

    def _elapsed(self) -> str:
        return f"{(time.monotonic() - self.start) / 60:.1f} min elapsed"
