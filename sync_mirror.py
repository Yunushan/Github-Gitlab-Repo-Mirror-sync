#!/usr/bin/env python3
"""
sync_mirror.py — GitHub <-> GitLab repo synchronizer (one-way per run)

What this is:
  A small, practical "mirror" tool: it fetches from one remote and pushes to the other.
  Use it in CI to mirror on every push, or run it on a schedule / loop.

What this is NOT:
  A bidirectional merge engine. If both sides receive different new commits on the same
  branch, the push will (correctly) fail with a non-fast-forward error.

Key features:
  - Direction switch: GitHub -> GitLab or GitLab -> GitHub (one-way per run)
  - Sync on commit (CI push trigger) OR scheduled checks OR loop/poll mode
  - Options: branch filter, tags, prune, force-with-lease, atomic
  - Safer auth default: credential_store mode keeps tokens out of remote URLs
    and keeps them out of printed logs.

Environment variables (or CLI args):
  SYNC_DIRECTION: github_to_gitlab | gitlab_to_github

  GITHUB_REPO_URL: https://github.com/OWNER/REPO.git
  GITLAB_REPO_URL: https://gitlab.com/GROUP/REPO.git

  GITHUB_TOKEN: GitHub token/PAT (needed for private repos OR pushing to GitHub)
  GITLAB_TOKEN: GitLab token/PAT (needed for private repos OR pushing to GitLab)

  # Username to pair with tokens for HTTPS basic auth:
  # - GitHub commonly uses "x-access-token"
  # - GitLab commonly uses "oauth2"
  # - GitLab CI_JOB_TOKEN uses "gitlab-ci-token"
  GITHUB_HTTP_USER: x-access-token
  GITLAB_HTTP_USER: oauth2

  # Refs/options:
  SYNC_BRANCHES: "*" or "main,develop"
  SYNC_TAGS: true/false
  SYNC_PRUNE: true/false
  SYNC_FORCE: true/false
  SYNC_ATOMIC: true/false

  # Scheduling:
  SYNC_LOOP: true/false
  SYNC_INTERVAL_SECONDS: 1800
  SYNC_DELAY_SECONDS: 0
  SYNC_STATE_DIR: /path/to/persist/bare-mirror
  SYNC_AUTH_MODE: credential_store | url

Exit codes:
  - Any git failure exits non-zero (suitable for CI)
"""
from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional
from urllib.parse import quote, urlsplit, urlunsplit


def _truthy(val: Optional[str]) -> bool:
    if val is None:
        return False
    return val.strip().lower() in {"1", "true", "yes", "y", "on"}


def _split_csv(val: str) -> List[str]:
    return [v.strip() for v in val.split(",") if v.strip()]


def _sanitize(text: str) -> str:
    # Hide any embedded creds in URLs: https://user:pass@host -> https://****@host
    return re.sub(r"(https?://)[^/@]+@", r"\1****@", text)


def _print_cmd(cmd: List[str]) -> None:
    safe = " ".join(shlex.quote(_sanitize(c)) for c in cmd)
    print(f"+ {safe}", flush=True)


def run(cmd: List[str], cwd: Optional[Path] = None, env: Optional[dict] = None) -> None:
    _print_cmd(cmd)
    subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, check=True)


def run_capture(cmd: List[str], cwd: Optional[Path] = None, env: Optional[dict] = None) -> str:
    _print_cmd(cmd)
    res = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    return res.stdout


def with_https_token(url: str, username: str, token: Optional[str]) -> str:
    """
    Embed token as basic-auth password into an http(s) URL:
      https://user:TOKEN@host/path.git
    """
    if not token:
        return url

    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        return url

    netloc = parts.netloc.split("@", 1)[-1]  # strip any existing creds
    token_enc = quote(token, safe="")
    netloc = f"{username}:{token_enc}@{netloc}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def _credential_line(repo_url: str, username: str, token: str) -> Optional[str]:
    """
    Build a git-credential-store line with path included, e.g.
      https://user:token@github.com/OWNER/REPO.git

    Including the path prevents accidentally using the token for other repos on the same host.
    """
    parts = urlsplit(repo_url)
    if parts.scheme not in {"http", "https"}:
        return None
    host = parts.netloc.split("@", 1)[-1]
    token_enc = quote(token, safe="")
    netloc = f"{username}:{token_enc}@{host}"
    # store should not include query/fragment
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def _write_credentials_file(
    github_repo_url: str,
    github_http_user: str,
    github_token: Optional[str],
    gitlab_repo_url: str,
    gitlab_http_user: str,
    gitlab_token: Optional[str],
) -> Optional[Path]:
    """
    Writes a temporary git-credentials file containing repo-scoped creds for GitHub and/or GitLab.
    Returns path, or None if no usable creds provided.
    """
    entries: List[str] = []
    if github_token:
        line = _credential_line(github_repo_url, github_http_user, github_token)
        if line:
            entries.append(line)
    if gitlab_token:
        line = _credential_line(gitlab_repo_url, gitlab_http_user, gitlab_token)
        if line:
            entries.append(line)

    if not entries:
        return None

    fd, path = tempfile.mkstemp(prefix="git-credentials-", text=True)
    with os.fdopen(fd, "w") as f:
        for line in entries:
            f.write(line + "\n")
    os.chmod(path, 0o600)
    return Path(path)


@dataclass(frozen=True)
class Config:
    direction: str
    github_repo_url: str
    gitlab_repo_url: str
    github_token: Optional[str]
    gitlab_token: Optional[str]
    github_http_user: str
    gitlab_http_user: str

    branches: str
    include_tags: bool
    prune: bool
    force: bool
    atomic: bool

    state_dir: Optional[Path]
    loop: bool
    interval_seconds: int
    initial_delay_seconds: int

    auth_mode: str  # credential_store | url


def parse_args(argv: List[str]) -> Config:
    env = os.environ

    p = argparse.ArgumentParser(description="GitHub <-> GitLab repo synchronizer (one-way per run).")
    p.add_argument(
        "--direction",
        default=env.get("SYNC_DIRECTION", ""),
        help="github_to_gitlab or gitlab_to_github (or set SYNC_DIRECTION).",
    )
    p.add_argument("--github-repo-url", default=env.get("GITHUB_REPO_URL", ""), help="e.g. https://github.com/OWNER/REPO.git")
    p.add_argument("--gitlab-repo-url", default=env.get("GITLAB_REPO_URL", ""), help="e.g. https://gitlab.com/GROUP/REPO.git")

    p.add_argument("--github-token", default=env.get("GITHUB_TOKEN", ""), help="GitHub token/PAT (env GITHUB_TOKEN).")
    p.add_argument("--gitlab-token", default=env.get("GITLAB_TOKEN", ""), help="GitLab token/PAT (env GITLAB_TOKEN).")

    p.add_argument("--github-http-user", default=env.get("GITHUB_HTTP_USER", "x-access-token"), help="HTTPS username for GitHub token (default x-access-token).")
    p.add_argument("--gitlab-http-user", default=env.get("GITLAB_HTTP_USER", "oauth2"), help="HTTPS username for GitLab token (default oauth2; CI_JOB_TOKEN uses gitlab-ci-token).")

    p.add_argument(
        "--branches",
        default=env.get("SYNC_BRANCHES", "*"),
        help="Which branches to sync: '*' for all, or comma list like 'main,develop'. (env SYNC_BRANCHES)",
    )
    p.add_argument("--tags", action="store_true", default=_truthy(env.get("SYNC_TAGS")), help="Sync tags (env SYNC_TAGS=true).")
    p.add_argument("--prune", action="store_true", default=_truthy(env.get("SYNC_PRUNE", "true")), help="Prune deleted branches (default true).")
    p.add_argument("--force", action="store_true", default=_truthy(env.get("SYNC_FORCE")), help="Force push (DANGEROUS).")
    p.add_argument("--atomic", action="store_true", default=_truthy(env.get("SYNC_ATOMIC", "true")), help="Use --atomic (default true).")

    p.add_argument("--state-dir", default=env.get("SYNC_STATE_DIR", ""), help="Persist bare repo here between runs (for loop mode).")
    p.add_argument("--loop", action="store_true", default=_truthy(env.get("SYNC_LOOP")), help="Run forever, syncing every interval.")
    p.add_argument("--interval-seconds", type=int, default=int(env.get("SYNC_INTERVAL_SECONDS", "1800")), help="Loop interval (default 1800=30min).")
    p.add_argument("--delay-seconds", type=int, default=int(env.get("SYNC_DELAY_SECONDS", "0")), help="Initial delay before first sync.")

    p.add_argument(
        "--auth-mode",
        default=env.get("SYNC_AUTH_MODE", "credential_store"),
        choices=["credential_store", "url"],
        help="Auth mode: credential_store (default) or url (embed tokens in https URLs).",
    )

    args = p.parse_args(argv)

    direction = args.direction.strip().lower()
    if direction not in {"github_to_gitlab", "gitlab_to_github"}:
        raise SystemExit("ERROR: --direction / SYNC_DIRECTION must be 'github_to_gitlab' or 'gitlab_to_github'.")

    github_repo_url = args.github_repo_url.strip()
    gitlab_repo_url = args.gitlab_repo_url.strip()
    if not github_repo_url or not gitlab_repo_url:
        raise SystemExit("ERROR: Both --github-repo-url and --gitlab-repo-url (or env vars) are required.")

    state_dir = Path(args.state_dir).expanduser().resolve() if args.state_dir else None

    return Config(
        direction=direction,
        github_repo_url=github_repo_url,
        gitlab_repo_url=gitlab_repo_url,
        github_token=args.github_token.strip() or None,
        gitlab_token=args.gitlab_token.strip() or None,
        github_http_user=args.github_http_user.strip() or "x-access-token",
        gitlab_http_user=args.gitlab_http_user.strip() or "oauth2",
        branches=args.branches.strip() or "*",
        include_tags=bool(args.tags),
        prune=bool(args.prune),
        force=bool(args.force),
        atomic=bool(args.atomic),
        state_dir=state_dir,
        loop=bool(args.loop),
        interval_seconds=int(args.interval_seconds),
        initial_delay_seconds=int(args.delay_seconds),
        auth_mode=args.auth_mode,
    )


def ensure_git_available() -> None:
    try:
        out = run_capture(["git", "--version"])
        print(out.strip(), flush=True)
    except Exception as e:
        raise SystemExit(f"ERROR: git is required but not available: {e}")


def build_git_base_cmd(credentials_file: Optional[Path]) -> List[str]:
    """
    Returns base command like:
      ["git", "-c", "credential.helper=store --file /tmp/...", "-c", "credential.useHttpPath=true"]
    """
    base = ["git"]
    if credentials_file:
        base += [
            "-c",
            f"credential.helper=store --file {credentials_file}",
            "-c",
            "credential.useHttpPath=true",
        ]
    return base


def git_run(base: List[str], args: List[str], cwd: Optional[Path], env: dict) -> None:
    run(base + args, cwd=cwd, env=env)


def ensure_bare_clone(base: List[str], local_repo: Path, source_url: str, env: dict) -> None:
    if local_repo.exists():
        return
    local_repo.parent.mkdir(parents=True, exist_ok=True)
    git_run(base, ["clone", "--mirror", source_url, str(local_repo)], cwd=None, env=env)


def set_remote(base: List[str], local_repo: Path, name: str, url: str, env: dict) -> None:
    try:
        git_run(base, ["remote", "get-url", name], cwd=local_repo, env=env)
        git_run(base, ["remote", "set-url", name, url], cwd=local_repo, env=env)
    except subprocess.CalledProcessError:
        git_run(base, ["remote", "add", name, url], cwd=local_repo, env=env)


def fetch_source(base: List[str], local_repo: Path, env: dict) -> None:
    git_run(base, ["fetch", "--prune", "origin"], cwd=local_repo, env=env)


def build_refspecs(branches: str, include_tags: bool) -> List[str]:
    refspecs: List[str] = []
    b = branches.strip()
    if b == "*" or b.lower() in {"all", "all_branches"}:
        refspecs.append("refs/heads/*:refs/heads/*")
    else:
        for br in _split_csv(b):
            refspecs.append(f"refs/heads/{br}:refs/heads/{br}")

    if include_tags:
        refspecs.append("refs/tags/*:refs/tags/*")

    return refspecs


def push_target(
    base: List[str],
    local_repo: Path,
    target_remote: str,
    refspecs: List[str],
    prune: bool,
    force: bool,
    atomic: bool,
    env: dict,
) -> None:
    cmd = ["push"]
    if atomic:
        cmd.append("--atomic")
    if prune:
        cmd.append("--prune")
    if force:
        # force-with-lease is safer than --force: it refuses if the remote moved unexpectedly
        cmd.append("--force-with-lease")
    cmd.append(target_remote)
    cmd.extend(refspecs)
    git_run(base, cmd, cwd=local_repo, env=env)


def one_sync(cfg: Config) -> None:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"

    credentials_file: Optional[Path] = None
    try:
        # Build auth and git config depending on mode
        if cfg.auth_mode == "credential_store":
            credentials_file = _write_credentials_file(
                github_repo_url=cfg.github_repo_url,
                github_http_user=cfg.github_http_user,
                github_token=cfg.github_token,
                gitlab_repo_url=cfg.gitlab_repo_url,
                gitlab_http_user=cfg.gitlab_http_user,
                gitlab_token=cfg.gitlab_token,
            )
            git_base = build_git_base_cmd(credentials_file)
            github_url = cfg.github_repo_url
            gitlab_url = cfg.gitlab_repo_url
        else:
            git_base = ["git"]
            github_url = with_https_token(cfg.github_repo_url, cfg.github_http_user, cfg.github_token)
            gitlab_url = with_https_token(cfg.gitlab_repo_url, cfg.gitlab_http_user, cfg.gitlab_token)

        # Determine source/target by direction
        if cfg.direction == "github_to_gitlab":
            source_plain = cfg.github_repo_url
            target_plain = cfg.gitlab_repo_url
            source_url = github_url
            target_url = gitlab_url
        else:
            source_plain = cfg.gitlab_repo_url
            target_plain = cfg.github_repo_url
            source_url = gitlab_url
            target_url = github_url

        # Where to keep the bare repo
        if cfg.state_dir:
            local_repo = cfg.state_dir / "mirror.git"
            ensure_bare_clone(git_base, local_repo, source_url, env)
        else:
            tmp = tempfile.TemporaryDirectory(prefix="repo-mirror-")
            local_repo = Path(tmp.name) / "mirror.git"
            ensure_bare_clone(git_base, local_repo, source_url, env)

        # Ensure remotes are correct (important if repo is persisted between runs)
        set_remote(git_base, local_repo, "origin", source_url, env)
        set_remote(git_base, local_repo, "target", target_url, env)

        fetch_source(git_base, local_repo, env)

        refspecs = build_refspecs(cfg.branches, cfg.include_tags)
        print(f"Refspecs: {refspecs}", flush=True)
        print(f"Direction: {cfg.direction} | Source: {source_plain} -> Target: {target_plain}", flush=True)

        push_target(
            git_base,
            local_repo,
            "target",
            refspecs,
            prune=cfg.prune,
            force=cfg.force,
            atomic=cfg.atomic,
            env=env,
        )

        if not cfg.state_dir:
            tmp.cleanup()

    finally:
        if credentials_file and credentials_file.exists():
            try:
                credentials_file.unlink()
            except Exception:
                pass


def main(argv: List[str]) -> None:
    cfg = parse_args(argv)
    ensure_git_available()

    if cfg.initial_delay_seconds > 0:
        print(f"Delaying start by {cfg.initial_delay_seconds} seconds...", flush=True)
        time.sleep(cfg.initial_delay_seconds)

    if not cfg.loop:
        one_sync(cfg)
        return

    print(f"Loop mode enabled: syncing every {cfg.interval_seconds} seconds", flush=True)
    while True:
        try:
            one_sync(cfg)
        except subprocess.CalledProcessError as e:
            print(f"SYNC ERROR (git exited {e.returncode}): {e}", file=sys.stderr, flush=True)
        except Exception as e:
            print(f"SYNC ERROR: {e}", file=sys.stderr, flush=True)

        time.sleep(cfg.interval_seconds)


if __name__ == "__main__":
    main(sys.argv[1:])
