"""Exercise the file boundary and state transitions without model calls."""

import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parent.parent / "tools" / "workflow_auto.py"
SPEC = importlib.util.spec_from_file_location("workflow_auto", SCRIPT)
workflow = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(workflow)


def plan(**changes):
    value = {
        "title": "只读检查", "goal": "确认自动交接可以完成",
        "allowed_files": [], "reference_files": ["source.py"],
        "steps": ["检查源码"], "checks": ["记录结果"],
        "success_criteria": ["报告可验收"], "stop_conditions": ["依赖缺失时停止"],
    }
    value.update(changes)
    return value


class WorkflowAutoTests(unittest.TestCase):
    def test_task_paths_reject_private_and_escaping_files(self):
        for name in (".env", "../outside.py", "qq_sessions/chat.json", "C:/outside.py", ".harness/log.txt"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                workflow.safe_task_file(name)

    def test_read_only_task_lists_reference_files(self):
        body, allowed, references = workflow.make_task("002", plan(), "检查")
        self.assertEqual(allowed, [])
        self.assertEqual(references, ["source.py"])
        self.assertIn("只读参考文件：`source.py`", body)
        with self.assertRaises(ValueError):
            workflow.make_task("003", plan(allowed_files=["docs/workflow/reviews/003.md"]), "检查")

    def test_scope_check_ignores_baseline_metadata_but_catches_new_files(self):
        before = {"source.py": "abc", "_untracked": ["existing.txt"]}
        with patch.object(workflow, "tracked_fingerprints", return_value={"source.py": "abc"}), \
             patch.object(workflow, "list_git_paths", return_value={"existing.txt", "new.txt"}):
            self.assertEqual(workflow.changed_outside_scope(before, {"source.py"}), ["new.txt"])

    def test_coordinator_runs_only_listed_python_test_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "tests").mkdir()
            (root / "tests/test_probe.py").write_text(
                "import unittest\nclass Probe(unittest.TestCase):\n"
                "    def test_ok(self): self.assertTrue(True)\n", encoding="utf-8")
            run_dir = root / ".harness/runs/001/auto"
            run_dir.mkdir(parents=True)
            state = {"allowed_files": [], "reference_files": ["tests/test_probe.py"]}
            with patch.object(workflow, "ROOT", root):
                records = workflow.coordinator_verification(state, run_dir, 1)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["exit_code"], 0)
            self.assertIn("Ran 1 test", Path(records[0]["stderr"]).read_text(encoding="utf-8"))

    def test_one_task_passes_through_plan_execution_and_review(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "docs/workflow/tasks").mkdir(parents=True)
            (root / "docs/workflow/results").mkdir()
            (root / "docs/workflow/reviews").mkdir()
            (root / "source.py").write_text("VALUE = 1\n", encoding="utf-8")
            run_root = root / ".harness/runs"

            def fake_call(command, label, run_dir, timeout, env=None, check=True):
                stdout = run_dir / f"{label}.stdout.log"
                stderr = run_dir / f"{label}.stderr.log"
                stderr.write_text("", encoding="utf-8")
                if label == "plan":
                    Path(command[command.index("-o") + 1]).write_text(
                        json.dumps(plan()), encoding="utf-8")
                elif label == "snapshot":
                    stdout.write_text(str(run_dir), encoding="utf-8")
                elif label.startswith("execute"):
                    (root / "docs/workflow/results/001.md").write_text(
                        "# 执行报告 001\n\n- 状态：待验收\n", encoding="utf-8")
                elif label.startswith("review"):
                    Path(command[command.index("-o") + 1]).write_text(json.dumps({
                        "verdict": "pass", "summary": "通过", "evidence": ["日志"],
                        "findings": [], "required_changes": [],
                    }), encoding="utf-8")
                stdout.touch(exist_ok=True)
                return stdout, stderr, 0

            with patch.object(workflow, "ROOT", root), \
                 patch.object(workflow, "WORKFLOW", root / "docs/workflow"), \
                 patch.object(workflow, "RUNS", run_root), \
                 patch.object(workflow, "call", side_effect=fake_call), \
                 patch.object(workflow, "tracked_fingerprints", return_value={}), \
                 patch.object(workflow, "list_git_paths", return_value=set()):
                code = workflow.run_task(SimpleNamespace(
                    request="检查", resume=None, max_reworks=0,
                    codex_model="gpt-6-sol", codex_effort="medium"))

            self.assertEqual(code, 0)
            self.assertEqual(json.loads((run_root / "001/auto/state.json").read_text(encoding="utf-8"))["status"], "passed")
            self.assertIn("结论：通过", (root / "docs/workflow/reviews/001.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
