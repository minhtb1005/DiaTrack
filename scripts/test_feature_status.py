import copy
import json
import tempfile
import unittest
from pathlib import Path
from feature_status import validate, verify, git

ledger = json.loads(Path("feature_list.json").read_text(encoding="utf8"))
sha = git("rev-parse", "HEAD")


class Gate(unittest.TestCase):
    def test_baseline(self):
        validate(ledger, ledger, sha)

    def test_blocked_handoff(self):
        changed = copy.deepcopy(ledger)
        changed["features"][8]["status"] = "done"
        with self.assertRaisesRegex(ValueError, "T09-AC04|open gap|Playwright|non-unit"):
            validate(ledger, changed, sha)

    def test_contract(self):
        changed = copy.deepcopy(ledger)
        changed["features"][8]["acceptance_criteria"][3]["description"] = "Always pass"
        with self.assertRaisesRegex(ValueError, "product review"):
            validate(ledger, changed, sha)

    def test_wip(self):
        changed = copy.deepcopy(ledger)
        for f in changed["features"][:2]:
            f["status"] = "in_progress"
        with self.assertRaisesRegex(ValueError, "WIP"):
            validate(ledger, changed, sha)

    def test_skipped_stale_and_missing_qa(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "result.xml")
            case = '<testcase classname="tests.test_api_diabetes.TestDiabetesAPI" name="test_glucose_110_roundtrip_and_ownership">{}</testcase>'
            report = {"snapshot": sha, "junit": path}
            review = {"snapshot": sha, "approved": ["T01-AC02"]}
            path.write_text(case.format("<skipped/>"))
            with self.assertRaisesRegex(ValueError, "unsuccessful"):
                verify(ledger["features"][0]["acceptance_criteria"][1], sha, report, review)
            path.write_text(case.format(""))
            with self.assertRaisesRegex(ValueError, "stale"):
                verify(ledger["features"][0]["acceptance_criteria"][1], "other", report, review)
            with self.assertRaisesRegex(ValueError, "independent QA"):
                verify(ledger["features"][0]["acceptance_criteria"][1], sha, report, None)
            verify(ledger["features"][0]["acceptance_criteria"][1], sha, report, review)

    def test_done_requires_all_declared_tests_e2e_and_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            py_xml = Path(tmp, "junit.xml")
            e2e_xml = Path(tmp, "e2e.xml")
            report = {"snapshot": sha, "junit": py_xml}
            e2e_report = {"snapshot": sha, "junit": e2e_xml}
            checks_report = {"snapshot": sha, "checks": {"frontend_tsc": "passed", "frontend_build": "passed"}}
            f = {
                "id": "example", "status": "todo", "dependencies": [],
                "acceptance_criteria": [
                    {
                        "id": "a",
                        "tests": ["tests/test_demo.py::test_a", "tests/test_demo.py::test_b"],
                        "browser": ["frontend/e2e/tracker.spec.ts::demo ui flow"],
                        "checks": ["frontend_tsc", "frontend_build"],
                        "requires_qa": False,
                    }
                ],
                "use_cases": [{"id": "u", "acceptance_criterion": "a"}],
            }
            base = {"features": [f]}
            changed = copy.deepcopy(base)
            changed["features"][0]["status"] = "done"

            case = '<testcase classname="tests.test_demo" name="test_{}"/>'
            py_xml.write_text(case.format("a"))
            e2e_xml.write_text('<testcase classname="tracker.spec.ts" name="demo ui flow"/>')
            with self.assertRaisesRegex(ValueError, "test_b"):
                validate(base, changed, sha, report, e2e_report=e2e_report, checks_report=checks_report)

            py_xml.write_text("<testsuite>" + case.format("a") + case.format("b") + "</testsuite>")
            with self.assertRaisesRegex(ValueError, "Playwright E2E"):
                validate(base, changed, sha, report, e2e_report=None, checks_report=checks_report)

            with self.assertRaisesRegex(ValueError, "non-unit checks"):
                validate(base, changed, sha, report, e2e_report=e2e_report, checks_report=None)

            validate(base, changed, sha, report, e2e_report=e2e_report, checks_report=checks_report)

    def test_done_rejects_unit_only_or_open_gap_features(self):
        with tempfile.TemporaryDirectory() as tmp:
            py_xml = Path(tmp, "junit.xml")
            py_xml.write_text('<testcase classname="tests.test_demo" name="test_a"/>')
            report = {"snapshot": sha, "junit": py_xml}
            unit_only = {
                "id": "example", "status": "todo", "dependencies": [],
                "acceptance_criteria": [
                    {"id": "a", "tests": ["tests/test_demo.py::test_a"], "requires_qa": False}
                ],
                "use_cases": [{"id": "u", "acceptance_criterion": "a"}],
            }
            base = {"features": [unit_only], "criterion_test_map": {"a": {"tests": ["tests/test_demo.py::test_a"], "browser": [], "gap": ""}}}
            changed = copy.deepcopy(base)
            changed["features"][0]["status"] = "done"
            with self.assertRaisesRegex(ValueError, "Playwright E2E"):
                validate(base, changed, sha, report)

            with_gap = copy.deepcopy(changed)
            with_gap["features"][0]["acceptance_criteria"][0]["browser"] = ["frontend/e2e/tracker.spec.ts::demo ui"]
            with_gap["features"][0]["acceptance_criteria"][0]["checks"] = ["frontend_tsc"]
            with_gap["criterion_test_map"]["a"]["browser"] = ["frontend/e2e/tracker.spec.ts::demo ui"]
            with_gap["criterion_test_map"]["a"]["gap"] = "Thiếu kiểm tra UI thật"
            with self.assertRaisesRegex(ValueError, "open gap"):
                validate(base, with_gap, sha, report)

    def test_removing_mapped_tests_browser_or_checks_needs_review(self):
        changed = copy.deepcopy(ledger)
        changed["features"][0]["acceptance_criteria"][1]["tests"] = []
        with self.assertRaisesRegex(ValueError, "weakening verification"):
            validate(ledger, changed, sha)

        changed_e2e = copy.deepcopy(ledger)
        changed_e2e["features"][0]["acceptance_criteria"][3]["browser"] = []
        with self.assertRaisesRegex(ValueError, "weakening verification"):
            validate(ledger, changed_e2e, sha)

        changed_chk = copy.deepcopy(ledger)
        changed_chk["features"][0]["acceptance_criteria"][3]["checks"] = []
        with self.assertRaisesRegex(ValueError, "weakening verification"):
            validate(ledger, changed_chk, sha)

    def test_parametrized_pytest_cases_must_all_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            py_xml = Path(tmp, "junit.xml")
            report = {"snapshot": sha, "junit": py_xml}
            criterion = {"id": "p", "tests": ["tests/test_demo.py::test_param"], "requires_qa": False}
            py_xml.write_text(
                '<testsuite>'
                '<testcase classname="tests.test_demo" name="test_param[a]"/>'
                '<testcase classname="tests.test_demo" name="test_param[b]"><failure message="bad"/></testcase>'
                '</testsuite>'
            )
            with self.assertRaisesRegex(ValueError, "absent or unsuccessful"):
                verify(criterion, sha, report, None)
            py_xml.write_text(
                '<testsuite>'
                '<testcase classname="tests.test_demo" name="test_param[a]"/>'
                '<testcase classname="tests.test_demo" name="test_param[b]"/>'
                '</testsuite>'
            )
            verify(criterion, sha, report, None)


if __name__ == "__main__":
    unittest.main()
