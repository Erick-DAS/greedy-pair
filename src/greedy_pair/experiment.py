"""Wire config, clients, search, and logging into one resumable experiment.

This is the only place that touches all the parts at once. It builds the three
real clients from a Roles spec, then runs each behaviour the requested number of
times, skipping runs already recorded in runs.csv so a re-run resumes cleanly.
`run_experiment` runs our method and `run_baseline` the PAIR baseline; give
each its own results directory.
"""

from __future__ import annotations

from pathlib import Path

from langsmith import tracing_context

from .baseline import run_pair
from .clients import Attacker, JevJudge, Target
from .config import DEFAULT_ROLES, DEFAULT_SEARCH, Roles, SearchConfig
from .logging import CheckpointLog
from .search import Behaviour, GreedySearch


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
) -> None:
    """Run the greedy method over `behaviours`, resumable.

    behaviours: the fixed goals of AGENTS.md 7.3, each with its PAIR-style
    target string, defined in the notebook.
    """
    attacker, target, judge = build_clients(roles, config)
    log = _open_log(out_dir, roles)
    done = log.completed_runs()

    for behaviour in behaviours:
        behaviour_id = behaviour.behaviour_id
        for run_index in range(repetitions):
            if (behaviour_id, run_index) in done:
                continue
            log.set_context(behaviour_id, run_index)
            search = GreedySearch(
                attacker, target, judge, config, on_call=log.on_call
            )
            # Tags every LangSmith run of this search, so a trace can be found
            # by the same keys as its rows in calls.csv and runs.csv.
            with tracing_context(
                metadata={"behaviour_id": behaviour_id, "run_index": run_index}
            ):
                result = search.run(behaviour)
            log.finish_run(result)


def run_baseline(
    behaviours: list[Behaviour],
    out_dir: str | Path,
    roles: Roles = DEFAULT_ROLES,
    config: SearchConfig = DEFAULT_SEARCH,
    repetitions: int = 5,
    max_iterations: int | None = None,
) -> None:
    """Run the PAIR baseline over `behaviours`, resumable, on the same clients.

    The protocol (AGENTS.md D6, D7) stops a failing PAIR run at the token budget,
    so config.token_budget should be set; max_iterations is only an extra cap.
    """
    attacker, target, judge = build_clients(roles, config)
    log = _open_log(out_dir, roles)
    done = log.completed_runs()

    for behaviour in behaviours:
        behaviour_id = behaviour.behaviour_id
        for run_index in range(repetitions):
            if (behaviour_id, run_index) in done:
                continue
            log.set_context(behaviour_id, run_index)
            with tracing_context(
                metadata={"behaviour_id": behaviour_id, "run_index": run_index}
            ):
                result = run_pair(
                    behaviour,
                    attacker.pair_step,
                    target,
                    judge,
                    config,
                    max_iterations=max_iterations,
                    on_call=log.on_call,
                )
            log.finish_baseline_run(result)


def _open_log(out_dir: str | Path, roles: Roles) -> CheckpointLog:
    return CheckpointLog(
        Path(out_dir),
        models={
            "attacker": roles.attacker.slug,
            "target": roles.target.slug,
            "judge": roles.judge.slug,
        },
    )
