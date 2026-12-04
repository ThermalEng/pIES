"""Minimal-privilege GitHub REST API client for stateless market submissions and webhooks."""

from __future__ import annotations

import base64
import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from pies_market_gateway.config import GatewaySettings
from pies_market_gateway.contracts import (
    GatewayValidationError,
    extract_submission_metadata_from_pr_body,
    load_safe_yaml,
    submission_version_label,
    validate_publishers_registry,
)

_LOG_TS_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z\s+")
_DIAGNOSTIC_MARKERS = (
    "market check failed:",
    "MarketValidationError:",
    "FAILED ",
    "E   ",
)
_MAX_LOG_TAIL_BYTES = 32_768
_MAX_DIAGNOSTIC_LINES = 5
_MAX_DIAGNOSTIC_CHARS = 500
_MAX_FEEDBACK_CHARS = 600


class GitHubGatewayError(Exception):
    """Raised when GitHub API communication fails or returns unexpected state."""


class SubmissionConflictError(Exception):
    """Raised when an open PR or submission branch already exists."""


@dataclass(frozen=True, slots=True)
class PullRequestResult:
    """Result of market PR creation or update."""

    pr_number: int
    pr_url: str
    branch: str


@dataclass(frozen=True, slots=True)
class SubmissionPullRequest:
    """Parsed market submission pull request discovered via GitHub Pulls API."""

    pr_number: int
    pr_url: str
    branch: str
    head_sha: str
    state: str
    merged: bool
    body: str
    submission: dict[str, Any]


@dataclass(frozen=True, slots=True)
class WorkflowFailureDiagnostics:
    """Concise CI failure summary extracted from failed Actions jobs/steps."""

    failed_jobs: tuple[str, ...] = ()
    failed_steps: tuple[str, ...] = ()
    diagnostic_lines: tuple[str, ...] = ()


def _format_submission_pr_body(submission_metadata: Mapping[str, Any]) -> str:
    return (
        "Automated pIES Market artifact submission.\n\n"
        "```json\n"
        f"{json.dumps(dict(submission_metadata), ensure_ascii=False, indent=2, sort_keys=True)}\n"
        "```\n"
    )


def _extract_pr_head_ref_and_sha(pr: Mapping[str, Any]) -> tuple[str, str]:
    head = pr.get("head")
    if isinstance(head, Mapping):
        return str(head.get("ref") or ""), str(head.get("sha") or "")
    return str(head or ""), ""


def _extract_repo_full_name(ref_obj: Any) -> str:
    if not isinstance(ref_obj, Mapping):
        return ""
    repo_obj = ref_obj.get("repo")
    if not isinstance(repo_obj, Mapping):
        return ""
    return str(repo_obj.get("full_name") or "").strip()


def _parse_trusted_submission_pr(
    pr: Mapping[str, Any],
    *,
    expected_repo: str,
    expected_base: str,
) -> SubmissionPullRequest | None:
    """Validate same-repo origin, target base branch, canonical submit branch, and JSON metadata."""
    base_obj = pr.get("base")
    if not isinstance(base_obj, Mapping):
        return None
    if str(base_obj.get("ref") or "") != expected_base:
        return None
    if _extract_repo_full_name(base_obj) != expected_repo:
        return None

    head_obj = pr.get("head")
    if not isinstance(head_obj, Mapping):
        return None
    # Strictly require same-repository head branch so external fork PRs cannot spoof submissions.
    if _extract_repo_full_name(head_obj) != expected_repo:
        return None

    branch = str(head_obj.get("ref") or "")
    head_sha = str(head_obj.get("sha") or "")
    body = str(pr.get("body") or "")
    sub = extract_submission_metadata_from_pr_body(body)
    if sub is None:
        return None

    expected_branch = f"submit/{sub['artifact_id']}-{submission_version_label(sub)}"
    if not re.fullmatch(
        rf"{re.escape(expected_branch)}(?:-resubmit-\d+(?:-[0-9a-f]{{4}})?)?",
        branch,
    ):
        return None

    merged = bool(pr.get("merged") or pr.get("merged_at"))
    return SubmissionPullRequest(
        pr_number=int(pr["number"]),
        pr_url=str(pr.get("html_url") or ""),
        branch=branch,
        head_sha=head_sha,
        state=str(pr.get("state") or ""),
        merged=merged,
        body=body,
        submission=sub,
    )


def _extract_diagnostic_lines(log_text: str) -> list[str]:
    stripped_lines = [_LOG_TS_PREFIX_RE.sub("", raw).strip() for raw in log_text.splitlines()]
    found: list[str] = []
    total_chars = 0

    def _add(text: str) -> bool:
        nonlocal total_chars
        cleaned = " ".join(text.split()).strip()
        if not cleaned or cleaned in found:
            return len(found) < _MAX_DIAGNOSTIC_LINES
        remaining = _MAX_DIAGNOSTIC_CHARS - total_chars
        if remaining <= 0:
            return False
        clipped = cleaned if len(cleaned) <= remaining else cleaned[: max(1, remaining - 1)] + "…"
        found.append(clipped)
        total_chars += len(clipped)
        return len(found) < _MAX_DIAGNOSTIC_LINES

    # 1) Parse structured `{"ok": false, "error": "..."}` emitted by `pies_market.check_pr --json`.
    joined = "\n".join(stripped_lines)
    decoder = json.JSONDecoder()
    idx = 0
    while idx < len(joined):
        brace = joined.find("{", idx)
        if brace == -1:
            break
        try:
            obj, end = decoder.raw_decode(joined, brace)
        except ValueError:
            idx = brace + 1
            continue
        idx = end
        if isinstance(obj, Mapping) and obj.get("ok") is False and isinstance(obj.get("error"), str):
            if not _add(f"market check failed: {obj['error']}"):
                return found

    # 2) Also match standard text diagnostic markers.
    for cleaned in stripped_lines:
        if not cleaned:
            continue
        if any(marker in cleaned for marker in _DIAGNOSTIC_MARKERS):
            if not _add(cleaned):
                break
    return found


def _is_bot_user(user: Any) -> bool:
    if not isinstance(user, Mapping):
        return False
    if str(user.get("type") or "").lower() == "bot":
        return True
    login = str(user.get("login") or "").lower()
    return login.endswith("[bot]")


class GitHubSubmissionClient:
    """Thin httpx client speaking GitHub REST v3 for market submissions and webhook lookups."""

    def __init__(self, settings: GatewaySettings) -> None:
        self._settings = settings
        self._owner, self._repo = self._split_repo(settings.market_repo)
        self._base_url = settings.github_api_base.rstrip("/")
        self._headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if settings.github_token:
            self._headers["Authorization"] = f"Bearer {settings.github_token}"

    @staticmethod
    def _split_repo(repo_slug: str) -> tuple[str, str]:
        parts = [p.strip() for p in repo_slug.split("/") if p.strip()]
        if len(parts) != 2:
            raise GitHubGatewayError(f"MARKET_REPO must be '<owner>/<repo>', got {repo_slug!r}")
        return parts[0], parts[1]

    def _client(self, *, timeout: float | None = None, follow_redirects: bool = False) -> httpx.Client:
        return httpx.Client(
            base_url=self._base_url,
            headers=self._headers,
            timeout=self._settings.http_timeout_seconds if timeout is None else timeout,
            follow_redirects=follow_redirects,
        )

    def _resolve_branch_commit(self, client: httpx.Client, branch_name: str) -> tuple[str, str]:
        ref_resp = client.get(
            f"/repos/{self._owner}/{self._repo}/git/ref/heads/{branch_name}"
        )
        if ref_resp.status_code >= 400:
            raise GitHubGatewayError(
                f"Failed to resolve branch {branch_name!r}: HTTP {ref_resp.status_code}"
            )
        commit_sha = str(ref_resp.json()["object"]["sha"])

        commit_resp = client.get(
            f"/repos/{self._owner}/{self._repo}/git/commits/{commit_sha}"
        )
        if commit_resp.status_code >= 400:
            raise GitHubGatewayError(
                f"Failed to read commit {commit_sha!r}: HTTP {commit_resp.status_code}"
            )
        tree_sha = str(commit_resp.json()["tree"]["sha"])
        return commit_sha, tree_sha

    @staticmethod
    def _parse_publishers_bytes(raw_bytes: bytes) -> dict[str, Any]:
        try:
            raw_text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GitHubGatewayError("Upstream publishers.yaml is not valid UTF-8") from exc
        try:
            parsed = load_safe_yaml(raw_text)
            return validate_publishers_registry(parsed)
        except GatewayValidationError as exc:
            raise GitHubGatewayError(f"Invalid publishers.yaml payload: {exc}") from exc

    def fetch_publishers_registry(self, *, timeout: float | None = None) -> dict[str, Any]:
        """Fetch and validate `publishers.yaml` from the configured base branch."""
        try:
            with self._client(timeout=timeout) as client:
                url = f"/repos/{self._owner}/{self._repo}/contents/publishers.yaml"
                resp = client.get(url, params={"ref": self._settings.market_base_branch})
                if resp.status_code >= 400:
                    raise GitHubGatewayError(
                        f"Failed to read publishers.yaml from GitHub: HTTP {resp.status_code}"
                    )
                body = resp.json()
        except httpx.HTTPError as exc:
            raise GitHubGatewayError(f"Failed to read publishers.yaml from GitHub: {exc}") from exc
        raw_bytes = base64.b64decode(body["content"])
        return self._parse_publishers_bytes(raw_bytes)

    def version_exists_on_base(self, base_dir: str) -> bool:
        """Check whether an exact version directory already exists on the configured base branch."""
        rel_dir = base_dir.strip("/")
        with self._client() as client:
            resp = client.get(
                f"/repos/{self._owner}/{self._repo}/contents/{rel_dir}",
                params={"ref": self._settings.market_base_branch},
            )
            if resp.status_code == 200:
                return True
            if resp.status_code == 404:
                return False
            raise GitHubGatewayError(
                f"Failed to check existing version directory {rel_dir!r}: HTTP {resp.status_code}"
            )

    def branch_exists(self, branch_name: str) -> bool:
        """Return True if a head branch ref already exists in the market repository."""
        with self._client() as client:
            resp = client.get(
                f"/repos/{self._owner}/{self._repo}/git/ref/heads/{branch_name}"
            )
            if resp.status_code == 200:
                return True
            if resp.status_code == 404:
                return False
            raise GitHubGatewayError(
                f"Failed to inspect branch {branch_name!r}: HTTP {resp.status_code}"
            )

    def parse_trusted_submission_pr(self, pr: Mapping[str, Any]) -> SubmissionPullRequest | None:
        """Verify same-repo submission origin and parse structured submission metadata."""
        return _parse_trusted_submission_pr(
            pr,
            expected_repo=self._settings.market_repo,
            expected_base=self._settings.market_base_branch,
        )

    def list_open_submission_prs(self) -> list[SubmissionPullRequest]:
        """List open same-repo submission PRs targeting the configured base branch."""
        result: list[SubmissionPullRequest] = []
        with self._client() as client:
            page = 1
            while True:
                resp = client.get(
                    f"/repos/{self._owner}/{self._repo}/pulls",
                    params={
                        "state": "open",
                        "base": self._settings.market_base_branch,
                        "per_page": 100,
                        "page": page,
                    },
                )
                if resp.status_code >= 400:
                    raise GitHubGatewayError(f"Failed to list open PRs: HTTP {resp.status_code}")
                pulls = resp.json()
                if not isinstance(pulls, list) or not pulls:
                    break
                for pr in pulls:
                    if isinstance(pr, Mapping):
                        parsed = self.parse_trusted_submission_pr(pr)
                        if parsed is not None:
                            result.append(parsed)
                if len(pulls) < 100:
                    break
                page += 1
        return result

    def find_closed_submission_pr(
        self, artifact_id: str, ver_label: str
    ) -> SubmissionPullRequest | None:
        """Find the latest closed unmerged same-repo submission PR matching `(artifact_id, ver_label)`."""
        matches: list[SubmissionPullRequest] = []
        with self._client() as client:
            page = 1
            while True:
                resp = client.get(
                    f"/repos/{self._owner}/{self._repo}/pulls",
                    params={
                        "state": "closed",
                        "base": self._settings.market_base_branch,
                        "sort": "updated",
                        "direction": "desc",
                        "per_page": 100,
                        "page": page,
                    },
                )
                if resp.status_code >= 400:
                    raise GitHubGatewayError(f"Failed to list closed PRs: HTTP {resp.status_code}")
                pulls = resp.json()
                if not isinstance(pulls, list) or not pulls:
                    break
                for pr in pulls:
                    if not isinstance(pr, Mapping):
                        continue
                    parsed = self.parse_trusted_submission_pr(pr)
                    if parsed is None or parsed.merged:
                        continue
                    if (
                        parsed.submission["artifact_id"] == artifact_id
                        and submission_version_label(parsed.submission) == ver_label
                    ):
                        matches.append(parsed)
                if matches or len(pulls) < 100:
                    break
                page += 1
        if not matches:
            return None
        matches.sort(key=lambda item: item.pr_number, reverse=True)
        return matches[0]

    def _find_open_pr_for_branch(self, client: httpx.Client, branch_name: str) -> int | None:
        url = f"/repos/{self._owner}/{self._repo}/pulls"
        resp = client.get(
            url,
            params={
                "state": "open",
                "head": f"{self._owner}:{branch_name}",
                "base": self._settings.market_base_branch,
            },
        )
        if resp.status_code >= 400:
            raise GitHubGatewayError(f"Failed to list open PRs: HTTP {resp.status_code}")
        pulls = resp.json()
        if isinstance(pulls, list) and pulls:
            return int(pulls[0]["number"])
        return None

    def _create_blobs(
        self, client: httpx.Client, files: Mapping[str, bytes]
    ) -> list[dict[str, str | None]]:
        tree_entries: list[dict[str, str | None]] = []
        for rel_path in sorted(files):
            blob_resp = client.post(
                f"/repos/{self._owner}/{self._repo}/git/blobs",
                json={
                    "content": base64.b64encode(files[rel_path]).decode("ascii"),
                    "encoding": "base64",
                },
            )
            if blob_resp.status_code >= 400:
                raise GitHubGatewayError(
                    f"Failed to create blob for {rel_path!r}: HTTP {blob_resp.status_code}"
                )
            tree_entries.append(
                {
                    "path": rel_path,
                    "mode": "100644",
                    "type": "blob",
                    "sha": str(blob_resp.json()["sha"]),
                }
            )
        return tree_entries

    def create_submission_pr(
        self,
        *,
        branch_name: str,
        files: Mapping[str, bytes],
        submission_metadata: Mapping[str, Any],
        pr_title: str,
        commit_message: str,
    ) -> PullRequestResult:
        """Create a single Git Data API commit on a new submission branch and open a PR."""
        with self._client() as client:
            existing_pr = self._find_open_pr_for_branch(client, branch_name)
            if existing_pr is not None:
                raise SubmissionConflictError(
                    f"An open submission PR (#{existing_pr}) already exists for branch {branch_name!r}"
                )

            base_commit_sha, base_tree_sha = self._resolve_branch_commit(
                client, self._settings.market_base_branch
            )
            tree_entries = self._create_blobs(client, files)

            tree_resp = client.post(
                f"/repos/{self._owner}/{self._repo}/git/trees",
                json={"base_tree": base_tree_sha, "tree": tree_entries},
            )
            if tree_resp.status_code >= 400:
                raise GitHubGatewayError(f"Failed to create git tree: HTTP {tree_resp.status_code}")
            new_tree_sha = str(tree_resp.json()["sha"])

            commit_resp = client.post(
                f"/repos/{self._owner}/{self._repo}/git/commits",
                json={
                    "message": commit_message,
                    "tree": new_tree_sha,
                    "parents": [base_commit_sha],
                },
            )
            if commit_resp.status_code >= 400:
                raise GitHubGatewayError(f"Failed to create git commit: HTTP {commit_resp.status_code}")
            new_commit_sha = str(commit_resp.json()["sha"])

            create_ref = client.post(
                f"/repos/{self._owner}/{self._repo}/git/refs",
                json={"ref": f"refs/heads/{branch_name}", "sha": new_commit_sha},
            )
            if create_ref.status_code == 422:
                raise SubmissionConflictError(
                    f"Submission branch {branch_name!r} already exists"
                )
            if create_ref.status_code >= 400:
                raise GitHubGatewayError(
                    f"Failed to create branch {branch_name!r}: HTTP {create_ref.status_code}"
                )

            pr_resp = client.post(
                f"/repos/{self._owner}/{self._repo}/pulls",
                json={
                    "title": pr_title,
                    "head": branch_name,
                    "base": self._settings.market_base_branch,
                    "body": _format_submission_pr_body(submission_metadata),
                },
            )
            if pr_resp.status_code == 422:
                raise SubmissionConflictError(f"Pull request conflict for branch {branch_name!r}")
            if pr_resp.status_code >= 400:
                raise GitHubGatewayError(f"Failed to create PR: HTTP {pr_resp.status_code}")
            pr_data = pr_resp.json()
            return PullRequestResult(
                pr_number=int(pr_data["number"]),
                pr_url=str(pr_data["html_url"]),
                branch=branch_name,
            )

    def update_submission_pr(
        self,
        *,
        pr_number: int,
        branch_name: str,
        base_dir: str,
        files: Mapping[str, bytes],
        submission_metadata: Mapping[str, Any],
        commit_message: str,
    ) -> PullRequestResult:
        """Append a non-force-push commit replacing `base_dir/` cleanly and update PR metadata."""
        dir_prefix = base_dir.strip("/") + "/"
        with self._client() as client:
            head_commit_sha, head_tree_sha = self._resolve_branch_commit(client, branch_name)
            tree_read = client.get(
                f"/repos/{self._owner}/{self._repo}/git/trees/{head_tree_sha}",
                params={"recursive": "1"},
            )
            if tree_read.status_code >= 400:
                raise GitHubGatewayError(
                    f"Failed to read PR head tree {head_tree_sha!r}: HTTP {tree_read.status_code}"
                )
            existing_dir_paths = {
                str(entry["path"])
                for entry in tree_read.json().get("tree", [])
                if entry.get("type") == "blob" and str(entry.get("path", "")).startswith(dir_prefix)
            }

            tree_entries = self._create_blobs(client, files)
            for stale_path in sorted(existing_dir_paths - set(files)):
                tree_entries.append(
                    {
                        "path": stale_path,
                        "mode": "100644",
                        "type": "blob",
                        "sha": None,
                    }
                )

            tree_resp = client.post(
                f"/repos/{self._owner}/{self._repo}/git/trees",
                json={"base_tree": head_tree_sha, "tree": tree_entries},
            )
            if tree_resp.status_code >= 400:
                raise GitHubGatewayError(f"Failed to create updated git tree: HTTP {tree_resp.status_code}")
            new_tree_sha = str(tree_resp.json()["sha"])

            commit_resp = client.post(
                f"/repos/{self._owner}/{self._repo}/git/commits",
                json={
                    "message": commit_message,
                    "tree": new_tree_sha,
                    "parents": [head_commit_sha],
                },
            )
            if commit_resp.status_code >= 400:
                raise GitHubGatewayError(
                    f"Failed to create update commit: HTTP {commit_resp.status_code}"
                )
            new_commit_sha = str(commit_resp.json()["sha"])

            pr_resp = client.patch(
                f"/repos/{self._owner}/{self._repo}/pulls/{pr_number}",
                json={"body": _format_submission_pr_body(submission_metadata)},
            )
            if pr_resp.status_code >= 400:
                raise GitHubGatewayError(
                    f"Failed to update PR #{pr_number} metadata: HTTP {pr_resp.status_code}"
                )

            ref_resp = client.patch(
                f"/repos/{self._owner}/{self._repo}/git/refs/heads/{branch_name}",
                json={"sha": new_commit_sha, "force": False},
            )
            if ref_resp.status_code == 422:
                raise SubmissionConflictError(
                    f"Concurrent update conflict on branch {branch_name!r}; retry submission"
                )
            if ref_resp.status_code >= 400:
                raise GitHubGatewayError(
                    f"Failed to advance branch {branch_name!r}: HTTP {ref_resp.status_code}"
                )

            pr_data = pr_resp.json()
            return PullRequestResult(
                pr_number=int(pr_data.get("number", pr_number)),
                pr_url=str(pr_data.get("html_url") or ""),
                branch=branch_name,
            )

    def get_pull_request(
        self, pr_number: int, *, timeout: float | None = None
    ) -> dict[str, Any]:
        """Fetch live pull request details from GitHub."""
        try:
            with self._client(timeout=timeout) as client:
                resp = client.get(f"/repos/{self._owner}/{self._repo}/pulls/{pr_number}")
                if resp.status_code >= 400:
                    raise GitHubGatewayError(
                        f"Failed to read PR #{pr_number}: HTTP {resp.status_code}"
                    )
                data = resp.json()
        except httpx.HTTPError as exc:
            raise GitHubGatewayError(f"Failed to read PR #{pr_number}: {exc}") from exc
        if not isinstance(data, dict):
            raise GitHubGatewayError(f"Unexpected PR #{pr_number} payload")
        return data

    def find_open_pr_by_head_sha(
        self,
        head_sha: str,
        *,
        branch_name: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any] | None:
        """Find an open PR targeting base branch whose live head SHA matches `head_sha`."""
        params: dict[str, Any] = {
            "state": "open",
            "base": self._settings.market_base_branch,
            "per_page": 100,
        }
        if branch_name:
            params["head"] = f"{self._owner}:{branch_name}"
        try:
            with self._client(timeout=timeout) as client:
                resp = client.get(f"/repos/{self._owner}/{self._repo}/pulls", params=params)
                if resp.status_code >= 400:
                    raise GitHubGatewayError(f"Failed to query open PRs: HTTP {resp.status_code}")
                pulls = resp.json()
        except httpx.HTTPError as exc:
            raise GitHubGatewayError(f"Failed to query open PRs: {exc}") from exc
        if not isinstance(pulls, list):
            return None
        for pr in pulls:
            if not isinstance(pr, dict):
                continue
            _, pr_sha = _extract_pr_head_ref_and_sha(pr)
            if pr_sha == head_sha:
                return pr
        return None

    def fetch_workflow_failure_diagnostics(
        self, run_id: int, *, budget_seconds: float | None = None
    ) -> WorkflowFailureDiagnostics:
        """Best-effort extraction of failed job/step names and concise diagnostic lines."""
        total_budget = (
            min(3.5, self._settings.http_timeout_seconds)
            if budget_seconds is None
            else max(0.0, budget_seconds)
        )
        if total_budget < 0.3:
            return WorkflowFailureDiagnostics()
        deadline = time.monotonic() + total_budget

        failed_jobs: list[str] = []
        failed_steps: list[str] = []
        diagnostic_lines: list[str] = []
        first_failed_job_id: int | None = None

        try:
            with self._client(timeout=min(2.0, total_budget), follow_redirects=True) as client:
                jobs_timeout = min(2.0, max(0.3, deadline - time.monotonic()))
                jobs_resp = client.get(
                    f"/repos/{self._owner}/{self._repo}/actions/runs/{run_id}/jobs",
                    params={"per_page": 100},
                    timeout=jobs_timeout,
                )
                if jobs_resp.status_code >= 400:
                    return WorkflowFailureDiagnostics()
                jobs = jobs_resp.json().get("jobs") or []

                for job in jobs:
                    if not isinstance(job, Mapping) or job.get("conclusion") != "failure":
                        continue
                    job_name = str(job.get("name") or "").strip()
                    if job_name:
                        failed_jobs.append(job_name)
                    if first_failed_job_id is None and isinstance(job.get("id"), int):
                        first_failed_job_id = int(job["id"])
                    for step in job.get("steps") or ():
                        if isinstance(step, Mapping) and step.get("conclusion") == "failure":
                            step_name = str(step.get("name") or "").strip()
                            if step_name and step_name not in failed_steps:
                                failed_steps.append(step_name)

                remaining_for_logs = deadline - time.monotonic()
                if first_failed_job_id is not None and remaining_for_logs >= 0.4:
                    try:
                        log_resp = client.get(
                            f"/repos/{self._owner}/{self._repo}/actions/jobs/{first_failed_job_id}/logs",
                            timeout=min(1.5, remaining_for_logs),
                        )
                        if log_resp.status_code == 200:
                            raw_tail = log_resp.content[-_MAX_LOG_TAIL_BYTES:]
                            diagnostic_lines = _extract_diagnostic_lines(
                                raw_tail.decode("utf-8", errors="replace")
                            )
                    except httpx.HTTPError:
                        diagnostic_lines = []
        except (httpx.HTTPError, ValueError):
            return WorkflowFailureDiagnostics(
                failed_jobs=tuple(failed_jobs),
                failed_steps=tuple(failed_steps),
                diagnostic_lines=tuple(diagnostic_lines),
            )

        return WorkflowFailureDiagnostics(
            failed_jobs=tuple(failed_jobs),
            failed_steps=tuple(failed_steps),
            diagnostic_lines=tuple(diagnostic_lines),
        )

    def fetch_pr_feedback_summary(
        self, pr_number: int, *, budget_seconds: float | None = None
    ) -> str | None:
        """Best-effort fetch of the latest 1-2 human review/issue comments on a closed PR."""
        total_budget = (
            min(3.0, self._settings.http_timeout_seconds)
            if budget_seconds is None
            else max(0.0, budget_seconds)
        )
        if total_budget < 0.3:
            return None
        deadline = time.monotonic() + total_budget
        entries: list[tuple[str, str]] = []
        try:
            with self._client(timeout=min(2.0, total_budget)) as client:
                comments_resp = client.get(
                    f"/repos/{self._owner}/{self._repo}/issues/{pr_number}/comments",
                    params={"per_page": 30},
                    timeout=min(1.5, max(0.3, deadline - time.monotonic())),
                )
                if comments_resp.status_code == 200 and isinstance(comments_resp.json(), list):
                    for item in comments_resp.json():
                        if not isinstance(item, Mapping) or _is_bot_user(item.get("user")):
                            continue
                        text = str(item.get("body") or "").strip()
                        if text:
                            ts = str(item.get("updated_at") or item.get("created_at") or "")
                            entries.append((ts, text))

                rem = deadline - time.monotonic()
                if rem >= 0.3:
                    reviews_resp = client.get(
                        f"/repos/{self._owner}/{self._repo}/pulls/{pr_number}/reviews",
                        params={"per_page": 30},
                        timeout=min(1.5, rem),
                    )
                    if reviews_resp.status_code == 200 and isinstance(reviews_resp.json(), list):
                        for item in reviews_resp.json():
                            if not isinstance(item, Mapping) or _is_bot_user(item.get("user")):
                                continue
                            text = str(item.get("body") or "").strip()
                            if text:
                                ts = str(item.get("submitted_at") or "")
                                entries.append((ts, text))
        except (httpx.HTTPError, ValueError):
            if not entries:
                return None

        if not entries:
            return None
        entries.sort(key=lambda pair: pair[0], reverse=True)
        selected = [text for _, text in entries[:2]]
        combined = "\n\n".join(selected).strip()
        if len(combined) > _MAX_FEEDBACK_CHARS:
            combined = combined[: _MAX_FEEDBACK_CHARS - 1].rstrip() + "…"
        return combined
