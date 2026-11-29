"""Docker container metadata resource observation and /work/out/iterations.jsonl parsing."""

from __future__ import annotations

import json
from collections import deque
from pathlib import Path
from typing import Any

from pies_job_runner.models import IterationsSummary, StageResources


def collect_stage_resources(attrs: dict[str, Any]) -> StageResources:
    """Read container CPU/memory limits and OOMKilled status directly from Docker attrs."""
    host_config = attrs.get("HostConfig") or {}
    state = attrs.get("State") or {}

    mem_limit_raw = host_config.get("Memory")
    memory_limit_bytes = (
        mem_limit_raw if isinstance(mem_limit_raw, int) and mem_limit_raw > 0 else None
    )

    nano_cpus = host_config.get("NanoCpus")
    cpu_limit_cores = (
        nano_cpus / 1_000_000_000 if isinstance(nano_cpus, int) and nano_cpus > 0 else None
    )

    oom_killed_raw = state.get("OOMKilled")
    oom_killed = oom_killed_raw if isinstance(oom_killed_raw, bool) else None

    return StageResources(
        memory_limit_bytes=memory_limit_bytes,
        cpu_limit_cores=cpu_limit_cores,
        oom_killed=oom_killed,
    )


def read_iterations_summary(out_dir: Path, tail_limit: int = 20) -> IterationsSummary:
    """Read line count and tail entries from ``/work/out/iterations.jsonl`` if present."""
    iterations_path = out_dir / "iterations.jsonl"
    try:
        resolved_root = out_dir.resolve()
        if (
            out_dir.is_symlink()
            or iterations_path.is_symlink()
            or not iterations_path.resolve().is_relative_to(resolved_root)
            or not iterations_path.is_file()
        ):
            return IterationsSummary(present=False, count=0, tail=[])
    except OSError:
        return IterationsSummary(present=False, count=0, tail=[])

    count = 0
    tail_raw: deque[str] = deque(maxlen=max(0, tail_limit))
    try:
        with iterations_path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                stripped = line.strip()
                if not stripped:
                    continue
                count += 1
                if tail_limit > 0:
                    tail_raw.append(stripped)
    except OSError:
        return IterationsSummary(present=True, count=0, tail=[])

    tail: list[Any] = []
    for item in tail_raw:
        try:
            tail.append(json.loads(item))
        except ValueError:
            tail.append(item)
    return IterationsSummary(present=True, count=count, tail=tail)
