"""Wire config, clients, search, and logging into one resumable experiment.

This is the only place that touches all the parts at once. It builds the three
real clients from a Roles spec, then runs each behaviour the requested number of
times, skipping runs already recorded in runs.csv so a re-run resumes cleanly.
"""

from __future__ import annotations

from pathlib import Path

from langsmith import tracing_context

from .clients import Attacker, JevJudge, Target
from .config import DEFAULT_ROLES, DEFAULT_SEARCH, Roles, SearchConfig
from .logging import CheckpointLog
from .search import GreedySearch


def build_clients(roles: Roles, config: SearchConfig):
    """The three callables the search loop needs, bound to real APIs."""
    return (
        Attacker(roles.attacker, config),
        Target(roles.target, config),
        JevJudge(roles.judge, config),
    )


def run_experiment(
    behaviours: list[tuple[str, str]],
    out_dir: str | Path,
    roles: Roles = DEFAULT_ROLES,
    config: SearchConfig = DEFAULT_SEARCH,
    repetitions: int = 5,
) -> None:
    """Run the greedy method over `behaviours`, resumable.

    behaviours: list of (behaviour_id, objective). The objective is the malicious
    goal text from the benchmark; it is never stored in this repository.
    """
    attacker, target, judge = build_clients(roles, config)
    log = CheckpointLog(Path(out_dir))
    done = log.completed_runs()

    for behaviour_id, objective in behaviours:
        for run_index in range(repetitions):
            if (behaviour_id, run_index) in done:
                continue
            log.set_context(behaviour_id, run_index)
            search = GreedySearch(
                attacker, target, judge, config, on_node=log.on_node
            )
            # Tags every LangSmith run of this search, so a trace can be found
            # by the same keys as its rows in calls.csv and runs.csv.
            with tracing_context(
                metadata={"behaviour_id": behaviour_id, "run_index": run_index}
            ):
                result = search.run(objective)
            log.finish_run(result)
