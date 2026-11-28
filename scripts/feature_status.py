"""Read-only PR check. The caller supplies reports and review decisions from CI."""
import argparse
import json
import os
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

BASELINE = "ac8c88d19b34de4fdc6e097d4e015ea98c602762"
ALLOWED_CHECKS = {"frontend_tsc", "frontend_build", "provenance_verify", "rag_benchmark"}
HARNESS_FILES = {
    ".github/workflows/feature-status.yml",
    ".github/CODEOWNERS",
    "scripts/feature_status.py",
    "scripts/run_feature_pilot.py",
    "scripts/test_feature_status.py",
    "scripts/verify_harness.py",
    "scripts/install_harness_hooks.py",
    "scripts/hooks/pre-commit",
    "scripts/hooks/pre-push",
    "init.sh",
    "docs/feature-pilot-qa.json",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _format_failures(failures):
    summary = " | ".join(failures)
    hints = []
    if any("missing or stale" in f or "absent or unsuccessful" in f for f in failures):
        hints.append(
            "- Missing/stale/failing test evidence: run "
            "`python scripts/run_feature_pilot.py --base origin/main --run-e2e --run-checks` "
            "on the clean committed HEAD and pass `--pilot-report`, `--e2e-report`, `--checks-report`."
        )
    if any("open gap" in f or "out of sync" in f for f in failures):
        hints.append(
            "- Open gap / sync mismatch: close the implementation gap, keep acceptance_criteria[*] and "
            "criterion_test_map identical in feature_list.json, and re-run the pilot suite."
        )
    if any("independent QA missing" in f for f in failures):
        hints.append(
            "- Independent QA missing: either get an APPROVED PR review on HEAD from QA_REVIEWERS/PRODUCT_REVIEWERS "
            "or update docs/feature-pilot-qa.json after fresh-context QA verification on this HEAD."
        )
    if any("product review" in f for f in failures):
        hints.append(
            "- Contract/weakening blocked: revert contract/test removals or request an APPROVED PR review "
            "on HEAD from a reviewer in PRODUCT_REVIEWERS."
        )
    return summary if not hints else f"{summary}\nHOW TO FIX:\n" + "\n".join(hints)


def indexed(rows):
    result = {}
    for row in rows:
        key = row["id"]
        require(isinstance(key, str) and key and key not in result, f"Invalid or duplicate ID: {key}")
        result[key] = row
    return result


def test_nodes(criterion):
    nodes = criterion.get("tests", [])
    pattern = r"tests/(?:\w+/)*test_\w+\.py::(?:\w+::)?test_\w+"
    require(isinstance(nodes, list) and all(isinstance(n, str) and re.fullmatch(pattern, n) for n in nodes),
            f"{criterion['id']}: expected explicit pytest test IDs")
    return nodes


def browser_nodes(criterion):
    nodes = criterion.get("browser", [])
    pattern = r"frontend/e2e/[\w.-]+\.spec\.ts::.+"
    require(isinstance(nodes, list) and all(isinstance(n, str) and re.fullmatch(pattern, n) and n.split("::", 1)[1].strip() for n in nodes),
            f"{criterion['id']}: expected explicit Playwright E2E test IDs")
    return nodes


def check_nodes(criterion):
    checks = criterion.get("checks", [])
    require(isinstance(checks, list) and all(isinstance(c, str) and c in ALLOWED_CHECKS for c in checks),
            f"{criterion['id']}: invalid non-unit check names")
    return checks


def _match_playwright_cases(root, spec_path, title):
    short = spec_path.removeprefix("frontend/e2e/")
    accepted_classes = {short, f"e2e/{short}", spec_path}
    matched = []
    for case in root.iter("testcase"):
        cls = (case.get("classname") or "").replace("\\", "/")
        name = case.get("name") or ""
        if cls in accepted_classes and (name == title or name.endswith(" \u203a " + title)):
            matched.append(case)
    return matched


def verify_mapping(criterion, criterion_map=None):
    ac = criterion["id"]
    nodes = test_nodes(criterion)
    browsers = browser_nodes(criterion)
    checks = check_nodes(criterion)
    require(nodes or browsers or checks, f"{ac}: no tests, browser E2E, or checks mapped")

    if criterion_map is not None and ac in criterion_map:
        entry = criterion_map[ac]
        gap = (entry.get("gap") or "").strip() if isinstance(entry, dict) else ""
        require(not gap, f"{ac}: open gap in criterion_test_map: {gap}")
        require(entry.get("tests", []) == nodes and entry.get("browser", []) == browsers,
                f"{ac}: out of sync with criterion_test_map")
    return nodes, browsers, checks


def verify(criterion, snapshot, report, review, e2e_report=None, checks_report=None, criterion_map=None):
    ac = criterion["id"]
    nodes, browsers, checks = verify_mapping(criterion, criterion_map=criterion_map)

    if nodes:
        require(report and report["snapshot"] == snapshot, f"{ac}: missing or stale report")
        root = ET.parse(report["junit"]).getroot()
        for node in nodes:
            path, *classes, name = node.split("::")
            classname = ".".join([path[:-3].replace("/", "."), *classes])
            cases = [
                c for c in root.iter("testcase")
                if c.get("classname") == classname
                and (c.get("name") == name or (c.get("name") or "").startswith(name + "["))
            ]
            exact = [c for c in cases if c.get("name") == name]
            require(
                cases and (not exact or len(exact) == len(cases) == 1)
                and not any(c.find(tag) is not None for c in cases for tag in ("failure", "error", "skipped")),
                f"{ac}: {node} absent or unsuccessful",
            )

    if browsers:
        require(e2e_report and e2e_report["snapshot"] == snapshot, f"{ac}: missing or stale Playwright E2E report")
        e2e_root = ET.parse(e2e_report["junit"]).getroot()
        for item in browsers:
            spec_path, title = item.split("::", 1)
            cases = _match_playwright_cases(e2e_root, spec_path, title)
            require(len(cases) == 1 and not any(cases[0].find(tag) is not None for tag in ("failure", "error", "skipped")),
                    f"{ac}: E2E {item} absent or unsuccessful")

    if checks:
        require(checks_report and checks_report["snapshot"] == snapshot, f"{ac}: missing or stale non-unit checks report")
        results = checks_report.get("checks", {})
        for chk in checks:
            require(results.get(chk) == "passed", f"{ac}: non-unit check {chk} absent or unsuccessful")

    if criterion.get("requires_qa", True):
        require(review and review["snapshot"] == snapshot and ac in review["approved"], f"{ac}: independent QA missing")


def contract(feature):
    return (feature["use_cases"], feature["dependencies"],
            [{k: v for k, v in c.items() if k not in ("tests", "browser", "checks", "requires_qa")}
             for c in feature["acceptance_criteria"]])


def _requires_e2e(feature):
    if "requires_e2e" in feature:
        return feature["requires_e2e"]
    return feature.get("level") != "security"


def _non_meta_keys(feature, previous):
    ignored = {"acceptance_criteria", "evidence", "requires_e2e"}
    return any(feature.get(k) != previous.get(k) for k in feature.keys() | previous.keys() if k not in ignored)


def needs_acceptance(previous, feature, affected):
    if feature["status"] != "done":
        return False
    if feature["id"] in affected or previous.get("status") != "done":
        return True
    if contract(previous) != contract(feature):
        return True
    if _non_meta_keys(feature, previous):
        return True
    if _requires_e2e(previous) and not _requires_e2e(feature):
        return True
    prior_ac = indexed(previous.get("acceptance_criteria", []))
    for new in feature["acceptance_criteria"]:
        old = prior_ac.get(new["id"])
        if old is None:
            return True
        if set(test_nodes(old)) - set(test_nodes(new)):
            return True
        if set(browser_nodes(old)) - set(browser_nodes(new)):
            return True
        if set(check_nodes(old)) - set(check_nodes(new)):
            return True
        if old.get("requires_qa", True) and not new.get("requires_qa", True):
            return True
    return False


def acceptance_criteria(base, current, affected):
    previous = indexed(base["features"])
    return [criterion for feature in current["features"]
            if needs_acceptance(previous.get(feature["id"], {}), feature, affected)
            for criterion in feature["acceptance_criteria"]]


def validate(base, current, snapshot, report=None, review=None, product_approved=False, affected=(),
             e2e_report=None, checks_report=None, structural_only=False):
    old, new = indexed(base["features"]), indexed(current["features"])
    require(not (old.keys() - new.keys()) or product_approved, "Feature removed without product review")
    require(sum(f["status"] == "in_progress" for f in new.values()) <= 1, "WIP exceeds one")
    criterion_map = current.get("criterion_test_map")
    seen = set()
    for key, f in new.items():
        status, deps = f["status"], f["dependencies"]
        require(status in {"todo", "partial", "done", "blocked", "in_progress"}, f"{key}: unknown status")
        require(key not in deps and all(d in new for d in deps), f"{key}: invalid dependency")
        stack, visited = list(deps), set()
        while stack:
            dep = stack.pop()
            require(dep != key and dep in new, f"{key}: invalid dependency graph")
            if dep not in visited:
                visited.add(dep)
                stack.extend(new[dep]["dependencies"])
        if status == "in_progress" or (status == "done" and old.get(key, {}).get("status") != "done"):
            require(all(new[d]["status"] == "done" for d in deps), f"{key}: unfinished dependency")
        ac, uc = indexed(f["acceptance_criteria"]), indexed(f["use_cases"])
        require(ac and uc and not seen.intersection(set(ac) | set(uc)) and ac.keys().isdisjoint(uc), f"{key}: invalid IDs")
        seen.update(ac)
        seen.update(uc)
        require(all(u["acceptance_criterion"] in ac for u in uc.values()), f"{key}: dangling criterion")
        prior = old.get(key, {})
        contract_changed = prior and contract(prior) != contract(f)
        require(not contract_changed or product_approved, f"{key}: contract needs product review")
        require(type(_requires_e2e(f)) is bool, f"{key}: invalid E2E flag")
        weakened = False
        if prior and _requires_e2e(prior) and not _requires_e2e(f):
            weakened = True
            require(product_approved, f"{key}: disabling E2E requirement needs product review")
        prior_ac = indexed(prior.get("acceptance_criteria", []))
        for cid, criterion in ac.items():
            nodes = test_nodes(criterion)
            browsers = browser_nodes(criterion)
            checks = check_nodes(criterion)
            require(type(criterion.get("requires_qa", True)) is bool, f"{cid}: invalid QA flag")
            previous = prior_ac.get(cid, {})
            old_nodes = test_nodes(previous) if previous else []
            old_browsers = browser_nodes(previous) if previous else []
            old_checks = check_nodes(previous) if previous else []
            if (nodes != old_nodes or browsers != old_browsers or checks != old_checks
                    or criterion.get("requires_qa", True) != previous.get("requires_qa", True)):
                if (set(old_nodes) - set(nodes)
                        or set(old_browsers) - set(browsers)
                        or set(old_checks) - set(checks)
                        or (previous.get("requires_qa", True) and not criterion.get("requires_qa", True))):
                    weakened = True
                    require(product_approved, f"{cid}: weakening verification needs product review")
        if status == "blocked":
            require(isinstance(f.get("blocked_reason"), str) and f["blocked_reason"].strip(), f"{key}: missing blocker")
        if (prior and not weakened and key not in affected and f["status"] == prior["status"]
                and contract(prior) == contract(f) and not _non_meta_keys(f, prior)):
            # Adding coverage to a historical done feature does not re-accept the whole feature.
            continue
        if f == prior and key not in affected:
            continue
        if status == "partial":
            ref = f.get("implementation_ref", "")
            require(ref in git("ls-files").splitlines() and f.get("remaining_criteria") and set(f["remaining_criteria"]) <= ac.keys(),
                    f"{key}: cite implementation and remaining criteria")
        if needs_acceptance(prior, f, affected):
            errors = []
            if not any(test_nodes(ac[aid]) for aid in ac):
                errors.append(f"{key}: done requires mapped pytest tests")
            if _requires_e2e(f) and not any(browser_nodes(ac[aid]) for aid in ac):
                errors.append(f"{key}: done requires Playwright E2E browser tests")
            if not any(check_nodes(ac[aid]) for aid in ac):
                errors.append(f"{key}: done requires non-unit verification checks")
            for aid in ac:
                try:
                    if structural_only:
                        verify_mapping(ac[aid], criterion_map=criterion_map)
                    else:
                        verify(ac[aid], snapshot, report, review, e2e_report=e2e_report,
                               checks_report=checks_report, criterion_map=criterion_map)
                except ValueError as error:
                    errors.append(str(error))
            require(not errors, _format_failures(errors))


def git(*args):
    return subprocess.check_output(["git", *args], text=True, encoding="utf8").strip()


def read_base(ref):
    merge_base = git("merge-base", ref, "HEAD")
    ledger_ref = merge_base
    if not git("ls-tree", ledger_ref, "feature_list.json"):
        require(git("merge-base", BASELINE, "HEAD") == BASELINE, "Missing migration baseline")
        ledger_ref = BASELINE
    return merge_base, json.loads(git("show", ledger_ref + ":feature_list.json"))


def _has_external_reviewer(reviewers, pr_author):
    return bool(set(reviewers) - ({pr_author} if pr_author else set()))


def pilot_evidence(snapshot, junit, e2e_junit=None, checks_path=None, qa_approved=False, allow_local_qa=True):
    report = None
    if junit:
        require(Path(str(junit) + ".sha").read_text().strip() == snapshot, "Stale pilot snapshot")
        report = {"snapshot": snapshot, "junit": junit}
    e2e_report = None
    if e2e_junit:
        require(Path(str(e2e_junit) + ".sha").read_text().strip() == snapshot, "Stale E2E snapshot")
        e2e_report = {"snapshot": snapshot, "junit": e2e_junit}
    checks_report = None
    if checks_path:
        require(Path(str(checks_path) + ".sha").read_text().strip() == snapshot, "Stale checks snapshot")
        checks_report = {"snapshot": snapshot, "checks": json.loads(Path(checks_path).read_text(encoding="utf8"))}

    ledger = json.loads(Path("feature_list.json").read_text(encoding="utf8"))
    if qa_approved:
        approved = [
            c["id"]
            for f in ledger["features"]
            for c in f["acceptance_criteria"]
            if test_nodes(c) or browser_nodes(c) or check_nodes(c)
        ]
        return report, {"snapshot": snapshot, "approved": approved}, e2e_report, checks_report

    if not allow_local_qa:
        return report, {"snapshot": snapshot, "approved": []}, e2e_report, checks_report

    review = json.loads(Path("docs/feature-pilot-qa.json").read_text(encoding="utf8"))
    files = review["reviewed_files"]
    scopes = review.get("reviewed_scopes", {})
    approved = []
    for f in ledger["features"]:
        for c in f["acceptance_criteria"]:
            nodes = test_nodes(c)
            browsers = browser_nodes(c)
            if not (nodes or browsers) or c["id"] not in review["approved"]:
                continue
            if review.get("reviewed_tests", {}).get(c["id"], []) != nodes:
                continue
            if browsers and review.get("reviewed_browser", {}).get(c["id"], []) != browsers:
                continue
            scope = scopes.get(c["id"])
            expected = {
                "tests/conftest.py", "pyproject.toml", "scripts/run_feature_pilot.py",
                *(node.split("::")[0] for node in nodes),
                *(b.split("::", 1)[0] for b in browsers),
            }
            if isinstance(scope, list) and scope:
                expected.update(scope)
            else:
                expected.add("src")
                if browsers:
                    expected.update({"frontend/app", "frontend/components", "frontend/lib"})
            if expected <= files.keys() and all(git("rev-parse", "HEAD:" + path) == files[path] for path in expected):
                approved.append(c["id"])
    return report, {"snapshot": snapshot, "approved": approved}, e2e_report, checks_report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--pilot-report", type=Path)
    parser.add_argument("--e2e-report", type=Path)
    parser.add_argument("--checks-report", type=Path)
    parser.add_argument("--affected", action="append", default=[])
    parser.add_argument("--structural-only", action="store_true")
    args = parser.parse_args()
    require(not (args.structural_only and (args.pilot_report or args.e2e_report or args.checks_report)),
            "Cannot combine --structural-only with execution reports")
    merge_base, base = read_base(args.base)
    changed = git("diff", "--name-only", merge_base, "HEAD").splitlines()
    product = any(p.startswith(("src/", "frontend/", "tests/", "data/")) or p == "pyproject.toml" for p in changed)
    current = json.loads(Path("feature_list.json").read_text(encoding="utf8"))
    affected = set(args.affected) | set(current.get("affected_features", []))
    require(not product or affected, "Declare affected_features for product/test changes")
    require(affected <= indexed(current["features"]).keys(), "Unknown affected feature")
    approvers = set(os.environ.get("PRODUCT_REVIEWERS", "").split())
    pr_author = os.environ.get("PR_AUTHOR", "")
    decisions = {}
    for review in json.loads(os.environ.get("PR_REVIEWS", "[]")):
        if review["state"] != "COMMENTED":
            decisions[review["user"]["login"]] = review
    approved = any(name in approvers and name != pr_author
                   and r["state"] == "APPROVED" and r["commit_id"] == git("rev-parse", "HEAD")
                   for name, r in decisions.items())
    if pr_author and _has_external_reviewer(approvers, pr_author) and any(p in HARNESS_FILES for p in changed):
        require(approved, "Harness/workflow changes require product review")
    snapshot = git("rev-parse", "HEAD")
    qa_approvers = set((os.environ.get("QA_REVIEWERS") or os.environ.get("PRODUCT_REVIEWERS") or "").split())
    qa_approved = any(name in qa_approvers and name != pr_author
                      and r["state"] == "APPROVED" and r["commit_id"] == snapshot
                      for name, r in decisions.items())
    allow_local_qa = not (pr_author and _has_external_reviewer(qa_approvers, pr_author))
    report, qa, e2e_report, checks_report = pilot_evidence(
        snapshot, args.pilot_report, args.e2e_report, args.checks_report,
        qa_approved=qa_approved, allow_local_qa=allow_local_qa,
    ) if (args.pilot_report or args.e2e_report or args.checks_report) else (None, None, None, None)
    if report or e2e_report or checks_report:
        outcomes = {}
        criterion_map = current.get("criterion_test_map")
        for criterion in acceptance_criteria(base, current, affected):
            try:
                verify(criterion, snapshot, report, qa, e2e_report=e2e_report,
                       checks_report=checks_report, criterion_map=criterion_map)
                outcomes[criterion["id"]] = "passed"
            except ValueError as error:
                outcomes[criterion["id"]] = str(error)
        out_anchor = args.pilot_report or args.e2e_report or args.checks_report
        result = {"snapshot": snapshot, "criteria": outcomes}
        out_anchor.with_name("criteria.json").write_text(json.dumps(result, indent=2), encoding="utf8")
        failures = [v for v in outcomes.values() if v not in ("passed", "unmapped")]
        require(not failures, _format_failures(failures))
    validate(base, current, snapshot, report, qa, approved, affected,
             e2e_report=e2e_report, checks_report=checks_report,
             structural_only=args.structural_only)
    print("Feature status check passed")
