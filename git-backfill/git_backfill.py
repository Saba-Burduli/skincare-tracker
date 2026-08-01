#!/usr/bin/env python3
"""Safely append dated development-log commits to an existing Git repository."""

from __future__ import annotations

import argparse
import logging
import os
import random
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


LOG = logging.getLogger("git_backfill")
LOG_PATH = Path("docs") / "development-log.md"
DEFAULT_MESSAGES = (
    "docs: record development progress for {date}",
    "docs: capture implementation notes for {date}",
    "docs: summarize completed work for {date}",
)
DEFAULT_ENTRY = "Documented completed work, implementation notes, and project progress."
ALLOWED_TEMPLATE_FIELDS = frozenset({"date", "index", "sequence", "time"})


class BackfillError(RuntimeError):
    """Raised for expected, user-actionable backfill failures."""


@dataclass(frozen=True)
class CommitPlan:
    """One planned, non-empty Git commit."""

    timestamp: datetime
    message: str
    entry: str
    sequence: int


@dataclass(frozen=True)
class Settings:
    repo: Path
    branch: str | None
    start: date
    end: date
    commits_per_day: tuple[int, int]
    weekdays: frozenset[int]
    working_start: time
    working_end: time
    timezone: ZoneInfo
    message_templates: tuple[str, ...]
    entry_template: str
    dry_run: bool
    push: bool
    skip_github_email_check: bool
    seed: int | None


def run_git(repo: Path, args: Sequence[str], *, env: dict[str, str] | None = None) -> str:
    """Run Git without a shell and return stripped standard output."""
    command = ["git", "-C", str(repo), *args]
    try:
        result = subprocess.run(
            command,
            check=True,
            text=True,
            capture_output=True,
            env=env,
        )
    except FileNotFoundError as error:
        raise BackfillError("Git is not installed or is not on PATH.") from error
    except subprocess.CalledProcessError as error:
        detail = error.stderr.strip() or error.stdout.strip() or "unknown Git error"
        raise BackfillError(f"Git command failed ({' '.join(args)}): {detail}") from error
    return result.stdout.strip()


def parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("Dates must use YYYY-MM-DD.") from error


def parse_commit_range(value: str) -> tuple[int, int]:
    match = re.fullmatch(r"(\d+)(?:-(\d+))?", value)
    if not match:
        raise argparse.ArgumentTypeError("Use a positive number or range, for example 2 or 1-3.")
    lower = int(match.group(1))
    upper = int(match.group(2) or lower)
    if lower < 1 or upper < lower:
        raise argparse.ArgumentTypeError("Commit counts must be positive and ordered, for example 1-3.")
    return lower, upper


def parse_weekdays(value: str) -> frozenset[int]:
    names = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
    values = [part.strip().lower()[:3] for part in value.split(",") if part.strip()]
    if not values or any(part not in names for part in values):
        raise argparse.ArgumentTypeError("Use comma-separated weekday names, for example mon,wed,fri.")
    return frozenset(names[part] for part in values)


def parse_working_hours(value: str) -> tuple[time, time]:
    match = re.fullmatch(r"(\d{2}:\d{2})-(\d{2}:\d{2})", value)
    if not match:
        raise argparse.ArgumentTypeError("Use HH:MM-HH:MM, for example 09:00-17:30.")
    try:
        start, end = (time.fromisoformat(item) for item in match.groups())
    except ValueError as error:
        raise argparse.ArgumentTypeError("Working hours must be valid 24-hour times.") from error
    if start >= end:
        raise argparse.ArgumentTypeError("Working-hours end must be after its start.")
    return start, end


def parse_timezone(value: str) -> ZoneInfo:
    try:
        return ZoneInfo(value)
    except ZoneInfoNotFoundError as error:
        raise argparse.ArgumentTypeError(f"Unknown IANA timezone: {value}") from error


def local_timezone() -> ZoneInfo:
    zone = datetime.now().astimezone().tzinfo
    return ZoneInfo(getattr(zone, "key", None) or "UTC")


def validate_template(template: str) -> str:
    fields = set(re.findall(r"{([^{}]+)}", template))
    unknown = fields - ALLOWED_TEMPLATE_FIELDS
    if unknown:
        raise argparse.ArgumentTypeError(
            f"Unknown template fields: {', '.join(sorted(unknown))}. "
            f"Allowed: {', '.join(sorted(ALLOWED_TEMPLATE_FIELDS))}."
        )
    try:
        template.format(date="2026-01-01", index=1, sequence=1, time="09:00")
    except (KeyError, ValueError) as error:
        raise argparse.ArgumentTypeError(f"Invalid template: {error}") from error
    return template


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Append chronologically dated development-log commits using real file changes."
    )
    parser.add_argument("--repo", required=True, type=Path, help="Path to the existing Git repository.")
    parser.add_argument("--branch", help="Required current branch. Defaults to the current branch.")
    parser.add_argument("--start", required=True, type=parse_date, help="First date (YYYY-MM-DD).")
    parser.add_argument("--end", required=True, type=parse_date, help="Last date (YYYY-MM-DD).")
    parser.add_argument(
        "--commits-per-day",
        required=True,
        type=parse_commit_range,
        metavar="N|MIN-MAX",
        help="Commits on each selected day, for example 2 or 1-3.",
    )
    parser.add_argument(
        "--days",
        type=parse_weekdays,
        default=parse_weekdays("mon,tue,wed,thu,fri"),
        help="Included weekdays (default: mon,tue,wed,thu,fri).",
    )
    parser.add_argument(
        "--working-hours",
        type=parse_working_hours,
        default=parse_working_hours("09:00-17:30"),
        help="Random timestamp window, HH:MM-HH:MM (default: 09:00-17:30).",
    )
    parser.add_argument(
        "--timezone",
        type=parse_timezone,
        default=local_timezone(),
        help="IANA timezone used in commit timestamps (default: local timezone).",
    )
    parser.add_argument(
        "--message-template",
        action="append",
        type=validate_template,
        dest="message_templates",
        help="Repeatable commit template; fields: {date}, {time}, {index}, {sequence}.",
    )
    parser.add_argument(
        "--entry-template",
        type=validate_template,
        default=DEFAULT_ENTRY,
        help="Development-log entry template; supports the same fields.",
    )
    parser.add_argument("--seed", type=int, help="Random seed for a reproducible plan.")
    parser.add_argument("--dry-run", action="store_true", help="Preview without changing files or Git.")
    parser.add_argument("--push", action="store_true", help="After committing, offer one explicit push prompt.")
    parser.add_argument(
        "--skip-github-email-check",
        action="store_true",
        help="Bypass GitHub CLI email verification. Use only after checking attribution yourself.",
    )
    return parser


def settings_from_args(args: argparse.Namespace) -> Settings:
    repo = args.repo.expanduser().resolve()
    if args.end < args.start:
        raise BackfillError("--end must not be earlier than --start.")
    templates = tuple(args.message_templates or DEFAULT_MESSAGES)
    return Settings(
        repo=repo,
        branch=args.branch,
        start=args.start,
        end=args.end,
        commits_per_day=args.commits_per_day,
        weekdays=args.days,
        working_start=args.working_hours[0],
        working_end=args.working_hours[1],
        timezone=args.timezone,
        message_templates=templates,
        entry_template=args.entry_template,
        dry_run=args.dry_run,
        push=args.push,
        skip_github_email_check=args.skip_github_email_check,
        seed=args.seed,
    )


def format_template(template: str, timestamp: datetime, index: int, sequence: int) -> str:
    return template.format(
        date=timestamp.date().isoformat(), time=timestamp.strftime("%H:%M"), index=index, sequence=sequence
    )


def build_plan(settings: Settings) -> list[CommitPlan]:
    """Create an ordered plan using random, unique working-hour timestamps."""
    generator = random.Random(settings.seed)
    start_seconds = settings.working_start.hour * 3600 + settings.working_start.minute * 60
    end_seconds = settings.working_end.hour * 3600 + settings.working_end.minute * 60
    candidates = list(range(start_seconds, end_seconds + 1))
    if settings.commits_per_day[1] > len(candidates):
        raise BackfillError(
            f"--commits-per-day cannot exceed {len(candidates)} for the selected working-hours window."
        )
    plans: list[CommitPlan] = []
    current = settings.start
    sequence = 1
    while current <= settings.end:
        if current.weekday() in settings.weekdays:
            count = generator.randint(*settings.commits_per_day)
            seconds = sorted(generator.sample(candidates, count))
            for index, second in enumerate(seconds, start=1):
                timestamp = datetime.combine(current, time.min, settings.timezone) + timedelta(seconds=second)
                message = format_template(generator.choice(settings.message_templates), timestamp, index, sequence)
                entry = format_template(settings.entry_template, timestamp, index, sequence)
                plans.append(CommitPlan(timestamp, message, entry, sequence))
                sequence += 1
        current += timedelta(days=1)
    return plans


def verify_repository(settings: Settings, plan: Sequence[CommitPlan]) -> str:
    """Return the validated target branch after non-mutating safety checks."""
    if not settings.repo.is_dir():
        raise BackfillError(f"Repository path does not exist: {settings.repo}")
    if run_git(settings.repo, ["rev-parse", "--is-inside-work-tree"]) != "true":
        raise BackfillError(f"Not a Git working tree: {settings.repo}")
    if run_git(settings.repo, ["status", "--porcelain=v1"]):
        raise BackfillError("Working tree or index is not clean. Commit/stash changes before backfilling.")
    branch = run_git(settings.repo, ["branch", "--show-current"])
    if not branch:
        raise BackfillError("Detached HEAD is not supported. Check out the target branch first.")
    if settings.branch and settings.branch != branch:
        raise BackfillError(f"Current branch is '{branch}', but --branch requested '{settings.branch}'.")
    try:
        remote_url = run_git(settings.repo, ["remote", "get-url", "origin"])
    except BackfillError as error:
        raise BackfillError("Remote 'origin' is required before backfilling.") from error
    if not remote_url:
        raise BackfillError("Remote 'origin' is required before backfilling.")
    if "github.com" not in remote_url.lower():
        LOG.warning("origin does not look like a GitHub remote: %s", remote_url)
    email = run_git(settings.repo, ["config", "--get", "user.email"])
    if not email:
        raise BackfillError("No repository git user.email is configured.")
    if not settings.skip_github_email_check:
        verify_github_email(email)
    if plan:
        head_date = run_git(settings.repo, ["show", "-s", "--format=%cI", "HEAD"])
        try:
            latest_existing = datetime.fromisoformat(head_date)
        except ValueError as error:
            raise BackfillError(f"Could not parse HEAD commit timestamp: {head_date}") from error
        if latest_existing >= plan[0].timestamp:
            raise BackfillError(
                "The first planned timestamp is not after HEAD's committer date. "
                "Appending it would create non-chronological history; use a branch whose HEAD predates the plan."
            )
    return branch


def verify_github_email(email: str) -> None:
    """Verify a Git email against the authenticated GitHub account through gh."""
    if shutil.which("gh") is None:
        raise BackfillError(
            "GitHub CLI ('gh') is required to verify user.email. Install/authenticate it, or explicitly use "
            "--skip-github-email-check after verifying attribution yourself."
        )
    try:
        user = subprocess.run(
            ["gh", "api", "user", "--jq", ".login"], check=True, text=True, capture_output=True
        ).stdout.strip()
        emails = subprocess.run(
            ["gh", "api", "user/emails", "--paginate", "--jq", ".[] | select(.verified == true) | .email"],
            check=True,
            text=True,
            capture_output=True,
        ).stdout.splitlines()
    except subprocess.CalledProcessError as error:
        detail = error.stderr.strip() or "GitHub authentication/email API access failed"
        raise BackfillError(
            "Could not verify git user.email with GitHub CLI: "
            f"{detail}. Run 'gh auth refresh -h github.com -s user:email', or explicitly bypass the check."
        ) from error
    noreply_match = re.fullmatch(r"(?:\d+\+)?([^@]+)@users\.noreply\.github\.com", email, re.IGNORECASE)
    matches_noreply_login = noreply_match is not None and noreply_match.group(1).casefold() == user.casefold()
    if email not in emails and not matches_noreply_login:
        raise BackfillError(
            f"git user.email '{email}' is not a verified email for authenticated GitHub user '{user}'."
        )


def append_log_entry(repo: Path, plan: CommitPlan) -> Path:
    """Append one meaningful log entry and return its repository-relative path."""
    log_path = repo / LOG_PATH
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if not log_path.exists():
        log_path.write_text("# Development log\n", encoding="utf-8")
    timestamp = plan.timestamp.strftime("%Y-%m-%d %H:%M %z")
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(f"\n## {timestamp}\n\n- {plan.entry}\n")
    return LOG_PATH


def commit_plan(settings: Settings, plan: Sequence[CommitPlan]) -> None:
    for item in plan:
        relative_path = append_log_entry(settings.repo, item)
        run_git(settings.repo, ["add", "--", str(relative_path)])
        environment = os.environ.copy()
        formatted = item.timestamp.isoformat()
        environment["GIT_AUTHOR_DATE"] = formatted
        environment["GIT_COMMITTER_DATE"] = formatted
        run_git(settings.repo, ["commit", "-m", item.message, "--", str(relative_path)], env=environment)
        LOG.info("Created %s — %s", item.timestamp.isoformat(), item.message)


def display_plan(plan: Sequence[CommitPlan]) -> None:
    print(f"Planned commits: {len(plan)}")
    print(f"Files changed: {LOG_PATH}")
    for item in plan:
        print(f"  {item.timestamp.isoformat()}  {item.message}")


def confirm_push(branch: str, count: int) -> bool:
    prompt = f"Push {count} created commit(s) with 'git push origin {branch}'? Type 'push' to continue: "
    try:
        return input(prompt).strip().casefold() == "push"
    except (EOFError, KeyboardInterrupt):
        print()
        return False


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        settings = settings_from_args(args)
        plan = build_plan(settings)
        if not plan:
            raise BackfillError("The selected date range and --days produced no commits.")
        branch = verify_repository(settings, plan)
        display_plan(plan)
        if settings.dry_run:
            LOG.info("Dry run complete; no files or Git history were changed.")
            return 0
        commit_plan(settings, plan)
        print(f"Created commits: {len(plan)}")
        print(f"Files changed: {LOG_PATH}")
        if settings.push:
            if confirm_push(branch, len(plan)):
                run_git(settings.repo, ["push", "origin", branch])
                LOG.info("Pushed %d commit(s) to origin/%s.", len(plan), branch)
            else:
                LOG.info("Push cancelled. Commits remain local on %s.", branch)
        else:
            LOG.info("Commits remain local. Re-run with --push to request an explicit push confirmation.")
        return 0
    except BackfillError as error:
        LOG.error("%s", error)
        return 2


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    sys.exit(main())
