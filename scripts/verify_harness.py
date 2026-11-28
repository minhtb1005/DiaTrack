"""Local harness verification entrypoint for session start, pre-commit, and pre-push."""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PILOT_DIR = ROOT / "test-results" / "feature-pilot"
HOOKS_DIR = ROOT / "scripts" / "hooks"
GIT_HOOKS_DIR = ROOT / ".git" / "hooks"


def _run(cmd, check=True):
    return subprocess.run(cmd, cwd=ROOT, check=check)


def _git_output(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True, encoding="utf8").strip()


def resolve_base_ref(explicit_base=None):
    if explicit_base:
        return explicit_base
    for candidate in ("origin/main", "main", "HEAD"):
        rc = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", candidate],
            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        ).returncode
        if rc == 0:
            return candidate
    return "HEAD"


def check_hooks_installed():
    if not GIT_HOOKS_DIR.is_dir():
        return []
    outdated = []
    for name in ("pre-commit", "pre-push"):
        src = HOOKS_DIR / name
        dst = GIT_HOOKS_DIR / name
        if not dst.is_file() or dst.read_text(encoding="utf8") != src.read_text(encoding="utf8"):
            outdated.append(name)
    return outdated


def print_ledger_summary():
    ledger = json.loads((ROOT / "feature_list.json").read_text(encoding="utf8"))
    by_status = {}
    for feat in ledger["features"]:
        by_status.setdefault(feat["status"], []).append(feat["id"])
    print("Feature ledger summary:")
    for status in ("in_progress", "blocked", "partial", "todo", "done"):
        items = by_status.get(status, [])
        if status == "done":
            print(f"  done: {len(items)}")
        else:
            print(f"  {status}: {items}")


def run_feature_status_gate(base, structural_only=False):
    cmd = [sys.executable, str(ROOT / "scripts" / "feature_status.py"), "--base", base]
    if structural_only:
        cmd.append("--structural-only")
    else:
        for flag, fname in (
            ("--pilot-report", "glucose.xml"),
            ("--e2e-report", "e2e.xml"),
            ("--checks-report", "checks.json"),
        ):
            report = PILOT_DIR / fname
            sha_file = Path(str(report) + ".sha")
            if report.is_file() and sha_file.is_file():
                cmd.extend([flag, str(report)])
    _run(cmd)


def main():
    parser = argparse.ArgumentParser(description="Verify DiaTrack harness invariants locally.")
    parser.add_argument("--mode", choices=("session", "pre-commit", "pre-push"), default="session")
    parser.add_argument("--base", default=None)
    args = parser.parse_args()

    base = resolve_base_ref(args.base)

    if args.mode == "pre-commit":
        _run(["git", "diff", "--cached", "--check"])
        _run([sys.executable, str(ROOT / "scripts" / "test_feature_status.py")])
        run_feature_status_gate(base, structural_only=True)
        return 0

    if args.mode == "pre-push":
        _run([sys.executable, str(ROOT / "scripts" / "test_feature_status.py")])
        if os.environ.get("HARNESS_ALLOW_DIRTY_PUSH") != "1":
            dirty_unstaged = subprocess.run(["git", "diff", "--quiet"], cwd=ROOT, check=False).returncode != 0
            dirty_staged = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT, check=False).returncode != 0
            if dirty_unstaged or dirty_staged:
                raise SystemExit(
                    "Refusing push with uncommitted changes to tracked files. "
                    "Commit/stash them or set HARNESS_ALLOW_DIRTY_PUSH=1."
                )
        skip_pilot = os.environ.get("HARNESS_SKIP_PILOT_ON_PUSH") == "1"
        run_feature_status_gate(base, structural_only=skip_pilot)
        return 0

    # session mode
    outdated = check_hooks_installed()
    if outdated:
        print(f"Warning: local git hooks missing/outdated: {', '.join(outdated)}. Run `python scripts/install_harness_hooks.py`.")
    _run(["git", "diff", "--check"])
    _run([sys.executable, str(ROOT / "scripts" / "test_feature_status.py")])
    run_feature_status_gate(base, structural_only=True)
    print_ledger_summary()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
