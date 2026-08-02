# Repo Mirror Sync — GitHub ↔ GitLab

A small, CI-friendly repo **mirroring** tool: sync **GitHub → GitLab** *or* **GitLab → GitHub**, controlled by one variable.

This is designed for the boring-but-useful job of keeping two Git remotes in lockstep (branches and optionally tags). It works great for:

- migrating gradually from one platform to the other
- “hot standby” mirrors / backups
- teams split across GitHub/GitLab for policy reasons
- keeping an internal GitLab mirror of a public GitHub repo (or the reverse)

## What it does (and doesn’t)

✅ Mirrors Git refs:
- branches (all or selected)
- tags (optional)
- deletes remote branches that were deleted on the source (optional “prune”)

❌ Not a merge engine:
- If **both sides** get different new commits on the **same branch**, the mirror push will fail
  with a *non-fast-forward* error (this is Git protecting you from rewriting history).

## Requirements

- Python 3.8+
- `git` available in PATH
- HTTPS access to both remotes (tokens recommended)

> Using SSH keys is possible, but this project intentionally focuses on HTTPS tokens because it fits CI/CD well.

## Files

- `sync_mirror.py` — the synchronizer (one-way per run)
- `examples/github-actions-mirror-to-gitlab.yml` — GitHub Actions template
- `examples/gitlab-ci-mirror-to-github.yml` — GitLab CI template
- `LICENSE` — 0BSD

---

## Quick start

### 1) Set environment variables

#### GitHub → GitLab (mirror)
```bash
export SYNC_DIRECTION=github_to_gitlab
export GITHUB_REPO_URL="https://github.com/OWNER/REPO.git"
export GITLAB_REPO_URL="https://gitlab.com/GROUP/REPO.git"

export GITHUB_TOKEN="..."   # needed if GitHub repo is private
export GITLAB_TOKEN="..."   # needed to push to GitLab
```

#### GitLab → GitHub (mirror)
```bash
export SYNC_DIRECTION=gitlab_to_github
export GITHUB_REPO_URL="https://github.com/OWNER/REPO.git"
export GITLAB_REPO_URL="https://gitlab.com/GROUP/REPO.git"

export GITLAB_TOKEN="..."   # needed if GitLab repo is private
export GITHUB_TOKEN="..."   # needed to push to GitHub
```

### 2) Run once

```bash
python3 sync_mirror.py
```

---

## Configuration

All options can be set via environment variables or CLI args.

### Direction

- `SYNC_DIRECTION=github_to_gitlab`  
- `SYNC_DIRECTION=gitlab_to_github`

### Branch selection

- `SYNC_BRANCHES=*` (default) — sync all branches
- `SYNC_BRANCHES=main` — sync only `main`
- `SYNC_BRANCHES=main,develop,release` — sync a list

### Tags / prune / safety switches

- `SYNC_TAGS=true|false` (default: false)
- `SYNC_PRUNE=true|false` (default: true)
- `SYNC_ATOMIC=true|false` (default: true)

Force push is **off by default**:

- `SYNC_FORCE=true` enables `git push --force-with-lease`  
  (still dangerous, but safer than `--force`)

### Scheduling

You usually run the script from CI on every push, but you can also poll:

- `SYNC_LOOP=true` — run forever
- `SYNC_INTERVAL_SECONDS=1800` — 30 minutes
- `SYNC_DELAY_SECONDS=15` — start delay

If you use loop mode, set a persistent state directory (faster, less bandwidth):

- `SYNC_STATE_DIR=/var/lib/repo-mirror/myrepo`

### Auth mode

Default is safer:

- `SYNC_AUTH_MODE=credential_store` (default)  
  Writes a **temporary** `git-credentials` file (mode 0600), includes repo path, deletes it after run.
  Tokens do **not** get embedded in URLs in logs.

Optional:

- `SYNC_AUTH_MODE=url`  
  Embeds tokens into HTTPS URLs as `https://user:TOKEN@host/repo.git`.  
  (Convenient, but easier to leak in logs if you’re not careful.)

### Token usernames

These are just the “username” part of HTTPS basic auth when using tokens.

- GitHub: `GITHUB_HTTP_USER=x-access-token` (default)
- GitLab: `GITLAB_HTTP_USER=oauth2` (default)
- GitLab CI Job Token: `GITLAB_HTTP_USER=gitlab-ci-token`

---

## CI setup

### GitHub Actions → mirror to GitLab

See `examples/github-actions-mirror-to-gitlab.yml`.

Typical setup:

1. Add **secret**: `GITLAB_TOKEN` (GitLab PAT with push access)
2. Add **variable**: `GITLAB_REPO_URL` (like `https://gitlab.com/GROUP/REPO.git`)
3. Commit workflow in `.github/workflows/`

This mirrors on every push, and also supports a 30-min schedule.

### GitLab CI → mirror to GitHub

See `examples/gitlab-ci-mirror-to-github.yml`.

Typical setup:

1. Add GitLab CI/CD **variable**: `GITHUB_TOKEN` (GitHub PAT with push access)
2. Set `GITHUB_REPO_URL` to your target GitHub repo
3. Commit `.gitlab-ci.yml` (or use the example template)
4. Optional: create a GitLab **Pipeline Schedule** for periodic syncs

---

## Avoiding infinite “ping-pong” pipelines

If both sides are configured to mirror on push, you can create an endless loop:

- GitHub push triggers GitLab mirror job
- That GitLab push triggers GitHub mirror job
- Repeat until the universe runs out of runner minutes

Fixes:
- Mirror only in one direction, OR
- Use a bot account and skip CI when the actor/committer is the bot, OR
- Restrict mirroring to one branch (e.g., only `main`), OR
- Use schedules instead of push triggers on one side

---

## Notes / edge cases

- **Git LFS (Large File Storage):** mirroring LFS objects may require `git-lfs` installed and additional steps.
- **Protected branches:** ensure the token/bot user has permission to push to protected branches.
- **Rewrites:** if you routinely rewrite history (rebases, squashes) and want the mirror to follow, enable `SYNC_FORCE=true` knowingly.

---

## License

0BSD — see [`LICENSE`](LICENSE).
