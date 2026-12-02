"""Minimal-privilege GitHub REST API client for stateless market PR creation."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from pies_market_gateway.config import GatewaySettings
from pies_market_gateway.contracts import (
    GatewayValidationError,
    load_safe_yaml,
    validate_publishers_registry,
)


class GitHubGatewayError(Exception):
    """Raised when GitHub API communication fails or returns unexpected state."""


class SubmissionConflictError(Exception):
    """Raised when an open PR or submission branch already exists."""


@dataclass(frozen=True, slots=True)
class PullRequestResult:
    """Result of market PR creation."""

    pr_number: int
    pr_url: str
    branch: str


class GitHubSubmissionClient:
    """Thin httpx client speaking GitHub REST v3 for reading `publishers.yaml` and opening PRs."""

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

    def _client(self) -> httpx.Client:
        return httpx.Client(
            base_url=self._base_url,
            headers=self._headers,
            timeout=self._settings.http_timeout_seconds,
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

    def fetch_publishers_registry(self) -> dict[str, Any]:
        """Fetch and validate `publishers.yaml` from the configured base branch."""
        with self._client() as client:
            url = f"/repos/{self._owner}/{self._repo}/contents/publishers.yaml"
            resp = client.get(url, params={"ref": self._settings.market_base_branch})
            if resp.status_code >= 400:
                raise GitHubGatewayError(
                    f"Failed to read publishers.yaml from GitHub: HTTP {resp.status_code}"
                )
            body = resp.json()
        raw_bytes = base64.b64decode(body["content"])
        return self._parse_publishers_bytes(raw_bytes)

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

            tree_entries: list[dict[str, str]] = []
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

            pr_body = (
                "Automated pIES Market artifact submission (stateless gateway; zero plaintext email).\n\n"
                "```json\n"
                f"{json.dumps(dict(submission_metadata), ensure_ascii=False, indent=2, sort_keys=True)}\n"
                "```\n"
            )
            pr_resp = client.post(
                f"/repos/{self._owner}/{self._repo}/pulls",
                json={
                    "title": pr_title,
                    "head": branch_name,
                    "base": self._settings.market_base_branch,
                    "body": pr_body,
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
