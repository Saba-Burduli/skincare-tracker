# Git Backfill

`git_backfill.py` is a Python 3.12 CLI for safely appending dated, non-empty development-log commits to an existing GitHub repository. It only changes `docs/development-log.md` and makes each commit with matching `GIT_AUTHOR_DATE` and `GIT_COMMITTER_DATE` values.

It is intended for documenting genuine historical work. Do not use it to misrepresent authorship or activity.

## Safety guarantees

- Refuses dirty working trees, detached HEAD, wrong branches, missing `origin`, and absent repository `user.email`.
- Verifies the configured email against the authenticated GitHub account through GitHub CLI (`gh`). The verification can only be bypassed with the explicit `--skip-github-email-check` flag.
- Refuses plans whose first timestamp is not after `HEAD`'s committer date, preventing a non-chronological parent/child timeline.
- Creates real file changes only; no empty commits and no unrelated source modifications.
- Defaults to local-only commits. `--push` still requires typing `push` at an interactive confirmation prompt before running `git push origin <branch>`.

## Requirements and installation

- Python 3.12 or later
- Git
- GitHub CLI, authenticated with the `user:email` scope (`gh auth refresh -h github.com -s user:email`)

No third-party Python packages are required. Clone/copy this directory, then run it directly:

```bash
python3.12 git_backfill.py --help
```

Run the tests with:

```bash
python3.12 -m unittest discover -s tests -v
```

## Usage

Preview an every-calendar-day schedule before changing anything:

```bash
python3.12 git_backfill.py \
  --repo ./my-project \
  --start 2026-07-01 \
  --end 2026-07-31 \
  --commits-per-day 1-3 \
  --dry-run
```

Create local commits on the branch currently checked out. Passing `--branch` makes the required branch explicit:

```bash
python3.12 git_backfill.py \
  --repo ./my-project \
  --branch main \
  --start 2026-08-03 \
  --end 2026-08-14 \
  --days mon,wed,fri \
  --commits-per-day 1-2 \
  --working-hours 09:30-17:45 \
  --timezone Europe/Tbilisi \
  --message-template 'docs: capture progress for {date}' \
  --message-template 'docs: record implementation notes for {date}' \
  --entry-template 'Completed a documented progress update for {date} at {time}.' \
  --seed 42
```

Create commits and offer an explicit, interactive push confirmation:

```bash
python3.12 git_backfill.py \
  --repo ./my-project \
  --branch main \
  --start 2026-08-03 \
  --end 2026-08-14 \
  --commits-per-day 1-3 \
  --push
```

The preview always shows the commit count, timestamp, message, and changed file. With `--push`, after creation it prompts:

```text
Push 8 created commit(s) with 'git push origin main'? Type 'push' to continue:
```

Only the exact word `push` sends commits to GitHub. Any other input leaves them local.

## Options

| Option | Purpose |
| --- | --- |
| `--repo PATH` | Existing Git repository to update. |
| `--branch NAME` | Branch that must already be checked out; defaults to current branch. |
| `--start`, `--end` | Inclusive ISO dates. |
| `--commits-per-day N` or `MIN-MAX` | Fixed or random count on each included day. |
| `--days mon,...` | Included weekdays; defaults to every calendar day. |
| `--working-hours HH:MM-HH:MM` | Random timestamp window; defaults to `09:00-17:30`. |
| `--timezone IANA_NAME` | Timestamp timezone; defaults to the local timezone. |
| `--message-template TEXT` | Repeatable commit-message template. |
| `--entry-template TEXT` | Development-log entry template. |
| `--seed INT` | Reproducible random schedule. |
| `--dry-run` | Print plan without file or Git changes. |
| `--push` | Request an explicit post-commit push confirmation. |
| `--skip-github-email-check` | Explicitly bypass GitHub email verification. |

Templates support `{date}`, `{time}`, `{index}`, and `{sequence}`.

## Operational notes

The tool appends commits; it does not rewrite history. Therefore, the target branch's current `HEAD` must predate the first planned timestamp. If the work needs to appear before existing commits, use a separate branch that already has the appropriate historical base, then review and merge it with a workflow that preserves the intended order.

Before using the bypass flag, compare `git config user.email` with the verified email registered at GitHub. GitHub CLI cannot always access private email addresses unless it has the `user:email` scope.
