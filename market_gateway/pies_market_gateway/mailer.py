"""SMTP delivery helpers for OTP verification and submission lifecycle notifications."""

from __future__ import annotations

import smtplib
import time
from collections.abc import Sequence
from email.message import EmailMessage

from pies_market_gateway.config import GatewaySettings


class MailerDeliveryError(Exception):
    """Sanitized SMTP delivery failure never leaking SMTP credentials or raw recipient lists."""


def _step_timeout(deadline: float | None, fallback: float) -> float:
    if deadline is None:
        return fallback
    remaining = deadline - time.monotonic()
    if remaining <= 0.1:
        raise MailerDeliveryError("SMTP delivery deadline exceeded")
    return min(fallback, remaining)


def _apply_socket_deadline(smtp: smtplib.SMTP, deadline: float | None, fallback: float) -> None:
    if deadline is None:
        return
    step_timeout = _step_timeout(deadline, fallback)
    sock = getattr(smtp, "sock", None)
    if sock is not None and hasattr(sock, "settimeout"):
        sock.settimeout(step_timeout)


def _wrap_deadline_smtp(smtp: smtplib.SMTP, deadline: float | None, fallback: float) -> None:
    """Re-arm socket timeout from the single absolute deadline before every SMTP getreply()."""
    if deadline is None:
        return
    orig_getreply = getattr(smtp, "getreply", None)
    if not callable(orig_getreply):
        return

    def _bounded_getreply() -> tuple[int, bytes]:
        _apply_socket_deadline(smtp, deadline, fallback)
        return orig_getreply()

    smtp.getreply = _bounded_getreply  # type: ignore[method-assign]


def _send_email(
    *,
    settings: GatewaySettings,
    to_email: str,
    subject: str,
    body: str,
    timeout: float = 15.0,
    deadline: float | None = None,
) -> None:
    msg = EmailMessage()
    msg["From"] = settings.smtp_from
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(body, charset="utf-8")

    connect_timeout = _step_timeout(deadline, timeout)
    try:
        smtp = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=connect_timeout)
        if deadline is None:
            with smtp:
                if settings.smtp_use_tls:
                    smtp.ehlo()
                    smtp.starttls()
                    smtp.ehlo()
                if settings.smtp_username:
                    smtp.login(settings.smtp_username, settings.smtp_password)
                smtp.send_message(msg)
        else:
            try:
                _wrap_deadline_smtp(smtp, deadline, timeout)
                if settings.smtp_use_tls:
                    _apply_socket_deadline(smtp, deadline, timeout)
                    smtp.ehlo()
                    _apply_socket_deadline(smtp, deadline, timeout)
                    smtp.starttls()
                    _apply_socket_deadline(smtp, deadline, timeout)
                    smtp.ehlo()
                if settings.smtp_username:
                    _apply_socket_deadline(smtp, deadline, timeout)
                    smtp.login(settings.smtp_username, settings.smtp_password)
                _apply_socket_deadline(smtp, deadline, timeout)
                smtp.send_message(msg)
            finally:
                # Close socket directly under tight webhook deadlines instead of waiting on QUIT.
                close_fn = getattr(smtp, "close", None)
                if callable(close_fn):
                    close_fn()
    except (smtplib.SMTPException, OSError) as exc:
        raise MailerDeliveryError("Failed to deliver email via SMTP") from exc


def send_otp_email(
    *,
    settings: GatewaySettings,
    to_email: str,
    otp_code: str,
    ttl_seconds: int,
) -> None:
    """Send a short-lived OTP verification code with transparent public contact notice."""
    body = (
        f"您的 pIES Market 验证码为：{otp_code}\n"
        f"Your pIES Market verification code is: {otp_code}\n\n"
        f"验证码有效期为 {ttl_seconds} 秒（Valid for {ttl_seconds} seconds）。\n\n"
        "验证通过后，该邮箱将作为维护者公开联系方式随投稿记录及市场页面展示，"
        "方便其他工程技术人员与您交流和共同改进作品。\n"
        "Once verified, this email will be displayed as the public maintainer contact in "
        "the submission record and public market so other engineers can reach out for "
        "discussion and collaboration.\n\n"
        "此邮件由 pIES Market 系统自动发送验证码，请勿直接回复。"
        "如非本人操作或有任何疑问，请联系 pies@team.maopao.fun。\n"
        "This verification code was sent automatically by pIES Market. Please do not reply directly; "
        "if you have any questions or did not request this code, contact pies@team.maopao.fun.\n"
    )
    _send_email(
        settings=settings,
        to_email=to_email,
        subject="pIES Market verification code / 验证码",
        body=body,
    )


def send_ci_failure_email(
    *,
    settings: GatewaySettings,
    to_email: str,
    artifact_id: str,
    ver_label: str,
    pr_number: int,
    pr_url: str,
    run_url: str,
    failed_jobs: Sequence[str] = (),
    failed_steps: Sequence[str] = (),
    diagnostic_lines: Sequence[str] = (),
    timeout: float = 15.0,
    deadline: float | None = None,
) -> None:
    """Send concise CI validation failure diagnostics and same-version resubmission guidance."""
    lines = [
        f"您投稿的制品 {artifact_id} ({ver_label}) 未通过自动校验。",
        f"Your submission {artifact_id} ({ver_label}) failed automated market validation.",
        "",
        f"PR 链接 / Pull Request: #{pr_number} ({pr_url})",
    ]
    if run_url:
        lines.append(f"自动校验日志 / Actions Run: {run_url}")
    if failed_jobs:
        lines.append(f"失败任务 / Failed Job(s): {', '.join(failed_jobs)}")
    if failed_steps:
        lines.append(f"失败步骤 / Failed Step(s): {', '.join(failed_steps)}")
    if diagnostic_lines:
        lines.extend(["", "诊断摘要 / Diagnostic Summary:", *diagnostic_lines])
    lines.extend(
        [
            "",
            "如何修改并重新提交 / How to fix and resubmit:",
            (
                "请在本地修正问题后，使用同一邮箱重新提交相同版本（无需升级版本号）。"
                f"网关将自动向原 PR #{pr_number} 追加新提交并重新触发校验。"
            ),
            (
                "Please fix the issue locally and resubmit the same version with the same email "
                f"(no version bump needed). The gateway will update PR #{pr_number} and re-run checks."
            ),
        ]
    )
    _send_email(
        settings=settings,
        to_email=to_email,
        subject=f"[pIES Market] 自动校验未通过 / CI Failed: {artifact_id} ({ver_label}) PR #{pr_number}",
        body="\n".join(lines) + "\n",
        timeout=timeout,
        deadline=deadline,
    )


def send_pr_merged_email(
    *,
    settings: GatewaySettings,
    to_email: str,
    artifact_id: str,
    ver_label: str,
    pr_number: int,
    pr_url: str,
    market_public_url: str,
    timeout: float = 15.0,
    deadline: float | None = None,
) -> None:
    """Send notification that a submission PR was approved and merged to main."""
    body = (
        f"恭喜！您投稿的制品 {artifact_id} ({ver_label}) 已审核通过并合入 pIES-Market 主分支。\n"
        f"Great news! Your submission {artifact_id} ({ver_label}) has been approved and merged "
        "into the pIES-Market main branch.\n\n"
        f"PR 链接 / Pull Request: #{pr_number} ({pr_url})\n"
        f"公共静态市场 / Public Market: {market_public_url}\n\n"
        "公共静态市场索引通常会在数分钟内自动构建并发布更新。感谢您的贡献！\n"
        "The static public market index will rebuild and publish automatically within a few minutes. "
        "Thank you for contributing!\n"
    )
    _send_email(
        settings=settings,
        to_email=to_email,
        subject=(
            f"[pIES Market] 投稿已审核通过 / Approved & Merged: "
            f"{artifact_id} ({ver_label}) PR #{pr_number}"
        ),
        body=body,
        timeout=timeout,
        deadline=deadline,
    )


def send_pr_closed_email(
    *,
    settings: GatewaySettings,
    to_email: str,
    artifact_id: str,
    ver_label: str,
    pr_number: int,
    pr_url: str,
    feedback_summary: str | None = None,
    timeout: float = 15.0,
    deadline: float | None = None,
) -> None:
    """Send notification that a submission PR was closed without merging."""
    lines = [
        f"您投稿的制品 {artifact_id} ({ver_label}) 对应的投稿 PR #{pr_number} 已被关闭（未合入）。",
        f"Your submission PR #{pr_number} for {artifact_id} ({ver_label}) was closed without merging.",
        "",
        f"PR 链接 / Pull Request: #{pr_number} ({pr_url})",
    ]
    if feedback_summary and feedback_summary.strip():
        lines.extend(["", "审核说明 / Reviewer Notes:", feedback_summary.strip()])
    lines.extend(
        [
            "",
            "如您已根据反馈完成修改，可使用同一邮箱重新提交该制品以发起新的审核 PR。",
            "If you address the feedback, you may resubmit using the same email to open a new review PR.",
        ]
    )
    _send_email(
        settings=settings,
        to_email=to_email,
        subject=f"[pIES Market] 投稿已关闭 / Submission Closed: {artifact_id} ({ver_label}) PR #{pr_number}",
        body="\n".join(lines) + "\n",
        timeout=timeout,
        deadline=deadline,
    )
