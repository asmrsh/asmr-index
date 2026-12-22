#!/usr/bin/env python3
"""Verify an open package PR without running or checking out its code."""

import json
import os
import re
import subprocess
import sys

REPO = "asmrsh/asmr-index"
REMOTE = f"https://github.com/{REPO}.git"
HEX_SHA = re.compile(r"[a-f0-9]{40}")
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def pr_snapshot(number):
    pr = json.loads(run("gh", "api", f"repos/{REPO}/pulls/{number}"))
    base, head = pr["base"], pr["head"]
    base_sha, head_sha, author = base["sha"], head["sha"], pr["user"]["login"]
    if (pr["state"] != "open" or pr["draft"]
            or base["ref"] != "main" or base["repo"]["full_name"] != REPO
            or not HEX_SHA.fullmatch(base_sha) or not HEX_SHA.fullmatch(head_sha)
            or not LOGIN.fullmatch(author)):
        raise RuntimeError("Expected an open, non-draft main PR with valid identifiers")
    return base_sha, head_sha, author


def check_merge(base, head, merge, parents):
    if not HEX_SHA.fullmatch(merge) or parents != [base, head]:
        raise RuntimeError("PR merge snapshot does not match current base and head")


def main_sha():
    return run("git", "ls-remote", "--exit-code", REMOTE, "refs/heads/main").split()[0]


def main():
    number = os.environ["PR_NUMBER"]
    if not re.fullmatch(r"[1-9][0-9]{0,9}", number):
        raise RuntimeError("Invalid PR number")
    base, head, author = pr_snapshot(number)
    expected = os.environ.get("EXPECTED_PR_HEAD", "")
    if expected and expected != head:
        raise RuntimeError("PR changed since the triggering event")
    if run("git", "rev-parse", "HEAD") != base or main_sha() != base:
        raise RuntimeError("Trusted checkout is not the PR's current main base")

    # Pin both parents of GitHub's synthetic merge; read the tree as data.
    run("git", "-c", "core.hooksPath=/dev/null", "fetch", "--no-tags",
        "--no-recurse-submodules", REMOTE, f"refs/pull/{number}/merge")
    merge = run("git", "rev-parse", "FETCH_HEAD")
    check_merge(base, head, merge, run("git", "show", "-s", "--format=%P", merge).split())
    env = dict(os.environ, BASE_SHA=base, HEAD_SHA=merge, PR_AUTHOR=author,
               GITHUB_TOKEN=os.environ["GH_TOKEN"])
    env.pop("ASMR_VERIFY_SKIP_NET", None)
    subprocess.run([sys.executable, "scripts/verify_pr.py"], env=env, check=True)

    if pr_snapshot(number) != (base, head, author) or main_sha() != base:
        raise RuntimeError("PR head or main changed during verification; rerun before review")
    evidence = f"Verified package PR #{number}: base {base}, head {head}, merge tree {merge}"
    print(evidence)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as output:
            print(evidence, file=output)


if __name__ == "__main__":
    main()
