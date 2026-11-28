"""Run the synthetic pytest, Playwright E2E, and non-unit checks for accepted features.

CI artifacts under test-results/feature-pilot/:
- glucose.xml (+ .sha)
- e2e.xml (+ .sha)
- checks.json (+ .sha)
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from feature_status import acceptance_criteria, browser_nodes, check_nodes, git, read_base, require, test_nodes


ROOT = Path(__file__).resolve().parents[1]
PILOT_DIR = ROOT / "test-results" / "feature-pilot"
REPORT = PILOT_DIR / "glucose.xml"
E2E_REPORT = PILOT_DIR / "e2e.xml"
CHECKS_REPORT = PILOT_DIR / "checks.json"
INTEGRATION_SPECS = {
    "triage-handoff.integration.spec.ts",
    "triage-review.integration.spec.ts",
    "medications.integration.spec.ts",
    "care-workflows.integration.spec.ts",
    "tasks-1-7-live.spec.ts",
}


def _copy_if_exists(src: Path, dst: Path):
    if src.is_dir():
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    elif src.is_file():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)


def _merge_junit(xml_paths: list[Path], dest: Path):
    root = ET.Element("testsuites")
    for xml_path in xml_paths:
        if not xml_path.is_file():
            continue
        parsed = ET.parse(xml_path).getroot()
        if parsed.tag == "testsuite":
            root.append(parsed)
        else:
            for suite in parsed.findall("testsuite"):
                root.append(suite)
    dest.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(dest, encoding="utf-8", xml_declaration=True)


def _run_pytest(nodes: list[str], snapshot: str) -> int:
    if not nodes:
        return 0
    PILOT_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        workspace = Path(temp)
        shutil.copytree(ROOT / "src", workspace / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copytree(ROOT / "tests", workspace / "tests", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        _copy_if_exists(ROOT / "pyproject.toml", workspace / "pyproject.toml")
        _copy_if_exists(ROOT / "scripts", workspace / "scripts")
        _copy_if_exists(ROOT / "data" / "raw" / "nutrition" / "foods", workspace / "data" / "raw" / "nutrition" / "foods")
        _copy_if_exists(ROOT / "data" / "evaluation", workspace / "data" / "evaluation")
        _copy_if_exists(ROOT / "docs" / "project_requirements.json", workspace / "docs" / "project_requirements.json")
        # Corpus verification is a separate startup contract. This pilot runs without a clinical index.
        (workspace / "pilot_fixture.py").write_text(
            "import pytest\n"
            "@pytest.fixture(scope='session', autouse=True)\n"
            "def isolated_corpus():\n"
            "    from unittest.mock import patch\n"
            "    with patch('src.shared.corpus_provenance.validate_serving_index'):\n"
            "        yield\n",
            encoding="utf-8",
        )
        env = {key: os.environ[key] for key in ("PATH", "SystemRoot", "WINDIR", "COMSPEC", "LANG")
               if key in os.environ}
        env.update(TMP=temp, TEMP=temp, TMPDIR=temp, USERPROFILE=temp, HOME=temp,
                   PYTHONPATH=str(workspace), MONITOR_SCHEDULER_DISABLE="true",
                   PYTHON_DOTENV_DISABLED="1", PYTHONUTF8="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-p", "pilot_fixture", *nodes, "-q", f"--junitxml={REPORT}"],
            cwd=workspace, env=env, check=False,
        ).returncode
    if REPORT.is_file():
        REPORT.with_suffix(".xml.sha").write_text(snapshot + "\n", encoding="ascii")
    return result


def _run_e2e(browsers: list[str], snapshot: str) -> int:
    if not browsers:
        return 0
    PILOT_DIR.mkdir(parents=True, exist_ok=True)
    frontend_dir = ROOT / "frontend"
    npx_cmd = "npx.cmd" if os.name == "nt" else "npx"
    mock_specs = sorted({b.split("::", 1)[0].removeprefix("frontend/e2e/") for b in browsers} - INTEGRATION_SPECS)
    int_specs = sorted({b.split("::", 1)[0].removeprefix("frontend/e2e/") for b in browsers} & INTEGRATION_SPECS)
    titles = sorted({b.split("::", 1)[1] for b in browsers})
    grep_pattern = "|".join(re.escape(t) for t in titles)

    xml_outputs: list[Path] = []
    exit_code = 0
    tsconfig_clean = subprocess.run(
        ["git", "diff", "--quiet", "--", "frontend/tsconfig.json"], cwd=ROOT, check=False,
    ).returncode == 0
    try:
        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)
            if mock_specs:
                mock_xml = temp_path / "mock-e2e.xml"
                env = os.environ.copy()
                env["PLAYWRIGHT_JUNIT_OUTPUT_NAME"] = str(mock_xml)
                rc = subprocess.run(
                    [npx_cmd, "playwright", "test", *[f"e2e/{s}" for s in mock_specs],
                     "--config=playwright.config.ts", "--workers=1", "--reporter=junit", "-g", grep_pattern],
                    cwd=frontend_dir, env=env, check=False,
                ).returncode
                exit_code = exit_code or rc
                xml_outputs.append(mock_xml)

            if int_specs:
                int_xml = temp_path / "int-e2e.xml"
                db_dir = ROOT / "test-results" / "triage-e2e" / f"pilot-{os.getpid()}"
                env = os.environ.copy()
                env["PYTHON_BIN"] = sys.executable
                env["TRIAGE_E2E_DB_DIR"] = str(db_dir)
                env["TRIAGE_E2E_API_PORT"] = "8108"
                env["NEXT_PUBLIC_API_URL"] = "http://127.0.0.1:8108"
                env["PLAYWRIGHT_JUNIT_OUTPUT_NAME"] = str(int_xml)
                rc = subprocess.run(
                    [npx_cmd, "playwright", "test", *[f"e2e/{s}" for s in int_specs],
                     "--config=playwright.triage-integration.config.ts", "--workers=1", "--reporter=junit", "-g", grep_pattern],
                    cwd=frontend_dir, env=env, check=False,
                ).returncode
                exit_code = exit_code or rc
                xml_outputs.append(int_xml)

            if xml_outputs:
                _merge_junit(xml_outputs, E2E_REPORT)
    finally:
        if tsconfig_clean:
            subprocess.run(["git", "checkout", "--", "frontend/tsconfig.json"], cwd=ROOT, check=False)
    if E2E_REPORT.is_file():
        E2E_REPORT.with_suffix(".xml.sha").write_text(snapshot + "\n", encoding="ascii")
    return exit_code


def _run_checks(checks: list[str], snapshot: str) -> int:
    if not checks:
        return 0
    PILOT_DIR.mkdir(parents=True, exist_ok=True)
    frontend_dir = ROOT / "frontend"
    npx_cmd = "npx.cmd" if os.name == "nt" else "npx"
    npm_cmd = "npm.cmd" if os.name == "nt" else "npm"
    results: dict[str, str] = {}
    exit_code = 0

    for chk in checks:
        if chk == "frontend_tsc":
            rc = subprocess.run([npx_cmd, "tsc", "--noEmit"], cwd=frontend_dir, check=False).returncode
            results[chk] = "passed" if rc == 0 else "failed"
            exit_code = exit_code or rc
        elif chk == "frontend_build":
            rc = subprocess.run([npm_cmd, "run", "build"], cwd=frontend_dir, check=False).returncode
            results[chk] = "passed" if rc == 0 else "failed"
            exit_code = exit_code or rc
        elif chk == "provenance_verify":
            index_db = ROOT / "embeddings" / "pdf_db_nvidia_verified_20261102_v2" / "chroma.sqlite3"
            if not index_db.is_file():
                results[chk] = "missing_corpus_index"
                exit_code = exit_code or 1
            else:
                rc = subprocess.run([sys.executable, str(ROOT / "scripts" / "audit_corpus_provenance.py")], cwd=ROOT, check=False).returncode
                results[chk] = "passed" if rc == 0 else "failed"
                exit_code = exit_code or rc
        elif chk == "rag_benchmark":
            index_dir = ROOT / "embeddings" / "pdf_db_nvidia_verified_20261102_v2"
            if not index_dir.is_dir():
                results[chk] = "missing_corpus_index"
                exit_code = exit_code or 1
            else:
                rc = subprocess.run([sys.executable, str(ROOT / "scripts" / "benchmark_verified_index.py")], cwd=ROOT, check=False).returncode
                results[chk] = "passed" if rc == 0 else "failed"
                exit_code = exit_code or rc
        else:
            results[chk] = "not_run"
            exit_code = exit_code or 1

    CHECKS_REPORT.write_text(json.dumps(results, indent=2), encoding="utf-8")
    CHECKS_REPORT.with_suffix(".json.sha").write_text(snapshot + "\n", encoding="ascii")
    return exit_code


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--affected", action="append", default=[])
    parser.add_argument("--run-e2e", action="store_true")
    parser.add_argument("--run-checks", action="store_true")
    args = parser.parse_args()

    ledger = json.loads((ROOT / "feature_list.json").read_text(encoding="utf8"))
    _, base = read_base(args.base)
    affected = set(args.affected) | set(ledger.get("affected_features", []))
    criteria = acceptance_criteria(base, ledger, affected)

    for artifact in (REPORT, REPORT.with_suffix(".xml.sha"), E2E_REPORT, E2E_REPORT.with_suffix(".xml.sha"),
                     CHECKS_REPORT, CHECKS_REPORT.with_suffix(".json.sha"), PILOT_DIR / "criteria.json"):
        artifact.unlink(missing_ok=True)

    if not criteria:
        print("No features require acceptance tests")
        return 0

    missing = [c["id"] for c in criteria if not (test_nodes(c) or browser_nodes(c) or check_nodes(c))]
    require(not missing, "No tests mapped: " + ", ".join(missing))

    nodes = sorted({node for c in criteria for node in test_nodes(c)})
    browsers = sorted({b for c in criteria for b in browser_nodes(c)})
    checks = sorted({chk for c in criteria for chk in check_nodes(c)})
    snapshot = git("rev-parse", "HEAD")

    rc = _run_pytest(nodes, snapshot)
    if args.run_e2e:
        rc = _run_e2e(browsers, snapshot) or rc
    if args.run_checks:
        rc = _run_checks(checks, snapshot) or rc
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
