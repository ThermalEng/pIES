"""Pydantic v2 request and response contracts for job_runner's 5 fixed operations."""

from __future__ import annotations

from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator

TerminationReason = Literal[
    "normal",
    "cancelled",
    "timed_out",
    "oom",
    "failed",
]
StopReason = Literal["cancelled", "timed_out"]


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BuildPluginRequest(_StrictModel):
    plugin_id: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=64)
    source_rel: str = Field(min_length=1, max_length=256)
    requirements_rel: str | None = Field(default=None, min_length=1, max_length=256)
    pip_index_url: str | None = None
    timeout_seconds: int = Field(default=600, ge=10, le=3600)

    @field_validator("pip_index_url")
    @classmethod
    def _validate_pip_index_url(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise ValueError("pip_index_url must not contain whitespace or control characters")
        parsed = urlparse(value)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc or not parsed.hostname:
            raise ValueError("pip_index_url must be a valid http:// or https:// URL with host")
        return value


class BuildPluginResponse(_StrictModel):
    image: str
    plugin_id: str
    version: str
    built_at: str
    logs: list[str] = Field(default_factory=list)


class DeletePluginImageRequest(_StrictModel):
    plugin_id: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=64)
    force: bool = False


class DeletePluginImageResponse(_StrictModel):
    image: str
    plugin_id: str
    version: str
    deleted: bool
    status: Literal["deleted", "not_found"]


class StartStageRequest(_StrictModel):
    attempt_id: str = Field(min_length=1, max_length=128)
    stage_id: str = Field(min_length=1, max_length=128)
    image: str = Field(min_length=1, max_length=256)
    stage_execution_id: str | None = Field(default=None, min_length=1, max_length=128)
    workspace_rel: str | None = None
    command: list[str] | None = None
    environment: dict[str, str] = Field(default_factory=dict)
    cpu_cores: float = Field(gt=0)
    memory_mb: int = Field(gt=0)


class StageResources(_StrictModel):
    source: str = "docker_attrs"
    memory_limit_bytes: int | None = None
    cpu_limit_cores: float | None = None
    oom_killed: bool | None = None


class IterationsSummary(_StrictModel):
    present: bool
    count: int
    tail: list[Any]


class StageInspectResponse(_StrictModel):
    stage_execution_id: str
    attempt_id: str
    stage_id: str
    container_id: str
    container_name: str
    image: str
    workspace_rel: str
    reused: bool = False
    status: str
    running: bool
    exit_code: int | None = None
    termination_reason: TerminationReason | None = None
    started_at: str | None = None
    finished_at: str | None = None
    resources: StageResources
    iterations: IterationsSummary
    output_files: list[str] = Field(default_factory=list)
    stderr_tail: str = ""


class StageListResponse(_StrictModel):
    items: list[StageInspectResponse]
    total: int


class StopStageRequest(_StrictModel):
    reason: StopReason = "cancelled"
    grace_seconds: int = Field(ge=0, le=300)


class CleanupStageRequest(_StrictModel):
    force: bool = False


class CleanupStageResponse(_StrictModel):
    stage_execution_id: str
    status: Literal["cleaned"] = "cleaned"
    container_removed: bool
    workspace_removed: bool
