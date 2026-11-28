"""Install tracked harness git hooks into .git/hooks without overwriting core.hooksPath."""
import os
import shutil
import stat
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "scripts" / "hooks"
DST_DIR = ROOT / ".git" / "hooks"


def main():
    if not DST_DIR.is_dir():
        raise SystemExit(f"Missing git hooks directory: {DST_DIR}")
    for name in ("pre-commit", "pre-push"):
        src = SRC_DIR / name
        dst = DST_DIR / name
        shutil.copyfile(src, dst)
        if os.name != "nt":
            dst.chmod(dst.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        print(f"Installed {dst.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
