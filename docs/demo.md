# Larkspur 2.4 release runbook

This runbook ships **Larkspur 2.4**, a fictional notes app, to the stable channel. Run each
step *in order* from the `release/2.4` branch and keep the
[release notes draft](https://example.com/larkspur/notes) open while you work.

> [!WARNING]
> Freeze merges to `main` before you tag. A late merge means a second build and a second review.

## Schedule

| Step                  | Owner        |   When    |      Status |
|:----------------------|:-------------|:---------:|------------:|
| Freeze `main`         | Release lead | Mon 09:00 |        done |
| Build and sign        | CI           | Mon 10:30 |        done |
| Staged rollout to 10% | Release lead | Tue 14:00 | in progress |
| Full rollout          | On call      | Thu 09:00 |     waiting |

## Rollout script

```python
from larkspur import deploy

STAGES = [10, 50, 100]  # percent of users

def roll_out(version: str, dry_run: bool = False) -> None:
    """Ship one version in stages and stop on errors."""
    for pct in STAGES:
        if deploy.error_rate(version) > 0.02:
            raise RuntimeError(f"halting {version} at {pct}%")
        deploy.set_rollout(version, pct, dry_run=dry_run)
```

## Before you ship

- [x] Changelog reviewed
- [x] Database migration tested on a copy of production
- [ ] Release notes published
- [ ] Status page updated

## Rollback

1. Pause the rollout from the deploy dashboard.
2. Redeploy the last good build.
   - Find it with `make last-good`.
   - Check the version it reports on `/healthz`.
3. Post a short note in the release channel.
