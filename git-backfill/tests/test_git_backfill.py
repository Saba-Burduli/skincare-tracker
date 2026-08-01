from __future__ import annotations

import subprocess
import tempfile
import unittest
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import git_backfill as backfill


class ParsingTests(unittest.TestCase):
    def test_commit_range_accepts_fixed_and_random_counts(self) -> None:
        self.assertEqual(backfill.parse_commit_range("2"), (2, 2))
        self.assertEqual(backfill.parse_commit_range("1-3"), (1, 3))

    def test_default_schedule_includes_every_calendar_day(self) -> None:
        args = backfill.build_parser().parse_args(
            [
                "--repo", ".", "--start", "2030-01-01", "--end", "2030-01-07", "--commits-per-day", "1",
            ]
        )
        self.assertEqual(args.days, frozenset(range(7)))

    def test_plan_is_ordered_reproducible_and_within_hours(self) -> None:
        settings = backfill.Settings(
            repo=Path("."),
            branch="main",
            start=date(2030, 1, 7),
            end=date(2030, 1, 8),
            commits_per_day=(2, 2),
            weekdays=frozenset({0, 1}),
            working_start=time(9, 0),
            working_end=time(17, 0),
            timezone=ZoneInfo("UTC"),
            message_templates=("docs: progress {sequence}",),
            entry_template="Progress item {sequence}.",
            dry_run=True,
            push=False,
            skip_github_email_check=True,
            seed=7,
        )
        plan = backfill.build_plan(settings)
        self.assertEqual(plan, backfill.build_plan(settings))
        self.assertEqual(len(plan), 4)
        self.assertEqual(plan, sorted(plan, key=lambda item: item.timestamp))
        self.assertTrue(all(9 <= item.timestamp.hour <= 17 for item in plan))


class RepositoryTests(unittest.TestCase):
    def run_git(self, repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
        return subprocess.run(
            ["git", "-C", str(repo), *args], check=True, text=True, capture_output=True, env=env
        ).stdout.strip()

    def initialize_repository(self, repo: Path) -> None:
        self.run_git(repo, "init", "-b", "main")
        self.run_git(repo, "config", "user.name", "Test User")
        self.run_git(repo, "config", "user.email", "test@example.com")
        self.run_git(repo, "remote", "add", "origin", "git@github.com:example/project.git")
        (repo / "README.md").write_text("test\n", encoding="utf-8")
        self.run_git(repo, "add", "README.md")
        initial_env = {"GIT_AUTHOR_DATE": "2029-01-01T09:00:00+00:00", "GIT_COMMITTER_DATE": "2029-01-01T09:00:00+00:00"}
        self.run_git(repo, "commit", "-m", "initial", env=initial_env)

    def test_dry_run_does_not_create_a_log_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            self.initialize_repository(repo)
            exit_code = backfill.main(
                [
                    "--repo", str(repo), "--branch", "main", "--start", "2030-01-07", "--end", "2030-01-07",
                    "--commits-per-day", "1", "--skip-github-email-check", "--dry-run", "--seed", "1",
                ]
            )
            self.assertEqual(exit_code, 0)
            self.assertFalse((repo / "docs" / "development-log.md").exists())

    def test_commits_are_non_empty_and_use_planned_dates(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            self.initialize_repository(repo)
            settings = backfill.Settings(
                repo=repo,
                branch="main",
                start=date(2030, 1, 7),
                end=date(2030, 1, 7),
                commits_per_day=(2, 2),
                weekdays=frozenset({0}),
                working_start=time(9, 0),
                working_end=time(17, 0),
                timezone=ZoneInfo("UTC"),
                message_templates=("docs: progress {sequence}",),
                entry_template="Progress item {sequence}.",
                dry_run=False,
                push=False,
                skip_github_email_check=True,
                seed=9,
            )
            plan = backfill.build_plan(settings)
            self.assertEqual(backfill.verify_repository(settings, plan), "main")
            backfill.commit_plan(settings, plan)
            self.assertEqual(self.run_git(repo, "rev-list", "--count", "HEAD"), "3")
            log = (repo / "docs" / "development-log.md").read_text(encoding="utf-8")
            self.assertIn("Progress item 1.", log)
            self.assertIn("Progress item 2.", log)
            dates = self.run_git(repo, "log", "-2", "--format=%aI|%cI").splitlines()
            observed = [
                tuple(datetime.fromisoformat(value.replace("Z", "+00:00")) for value in pair.split("|"))
                for pair in dates
            ]
            expected = [(item.timestamp, item.timestamp) for item in reversed(plan)]
            self.assertEqual(observed, expected)


if __name__ == "__main__":
    unittest.main()
