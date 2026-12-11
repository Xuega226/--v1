from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from desktop_autonomy import DesktopAutonomyManager
from desktop_projects import DesktopProjectManager
from markdown_quality import inspect_markdown, resolve_workspace_file


class MarkdownQualityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "docs").mkdir()
        self.document = self.root / "docs/report.md"
        self.document.write_text("# 报告\n\n内容\n", encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def inspect(self, text, sections=()):
        return inspect_markdown(text, "docs/report.md", self.root, sections)

    def test_concrete_defects_have_locations_and_evidence(self):
        text = "# 报告\n\n### 跳级\n内容\n## 重复\n内容\n## 重复\n内容\n## 空章节\n"
        result = self.inspect(text, ["结论"])
        findings = {item["code"]: item for item in result["findings"]}
        self.assertEqual(3, findings["heading_jump"]["line"])
        self.assertEqual(7, findings["duplicate_heading"]["line"])
        self.assertEqual("## 重复", findings["duplicate_heading"]["evidence"])
        self.assertEqual(9, findings["empty_section"]["line"])
        self.assertIn("结论", findings["missing_section"]["message"])
        self.assertTrue(all(item["suggestion"] for item in result["findings"]))

    def test_good_document_does_not_invent_issues(self):
        (self.root / "docs/other (one).md").write_text("内容", encoding="utf-8")
        text = '# 报告\n\n简介\n## 结论\n内容\n[结论](#结论)\n[文件](other%20(one).md "说明")\n'
        result = self.inspect(text, ["结论"])
        self.assertEqual([], result["findings"])
        self.assertEqual("未发现所检查的问题", result["summary"])

    def test_no_required_sections_are_inferred(self):
        result = self.inspect("# 自由文档\n\n内容\n")
        self.assertEqual([], result["findings"])
        self.assertTrue(any("不推断" in item for item in result["limitations"]))

    def test_missing_title_is_explicit(self):
        result = self.inspect("这是没有标题的文档。")
        self.assertEqual("missing_title", result["findings"][0]["code"])
        self.assertEqual(1, result["findings"][0]["line"])

    def test_same_heading_under_different_parents_is_not_duplicate(self):
        result = self.inspect("# 报告\n## 一\n### 结论\n内容\n## 二\n### 结论\n内容\n[第二](#结论-1)")
        self.assertEqual([], result["findings"])

    def test_code_comments_and_escaped_examples_are_not_links_or_headings(self):
        text = "# 报告\n\n```md\n### 跳级\n[x](missing.md)\n```\n~~~\n# 假标题\n~~~\n" \
               "`[代码](missing.md)`\n``含 ` 的 [代码](missing.md)``\n<!--\n[x](missing.md)\n-->\n" \
               "    [缩进代码](missing.md)\n\\[转义](missing.md)\n"
        self.assertEqual([], self.inspect(text)["findings"])

    def test_setext_headings_are_supported(self):
        result = self.inspect("报告\n====\n\n介绍\n结论\n----\n内容\n[结论](#结论)")
        self.assertEqual([], result["findings"])

    def test_inline_code_and_comment_in_title_preserve_anchor(self):
        result = self.inspect("# 报告\n内容\n## `name` <!--说明-->\n内容\n[x](#name)")
        self.assertEqual([], result["findings"])

    def test_long_malformed_links_and_code_runs_terminate(self):
        for value in ("[" * 100000, "[x](" * 20000, "text " + "`x``y" * 15000):
            result = self.inspect("# 报告\n正文\n" + value)
            self.assertEqual("checked", result["status"])

    def test_inline_reference_images_and_anchors(self):
        text = "# 报告\n\n[文件](missing.md)\n![图](missing.png)\n[文内](#失踪)\n" \
               "[引用][ref]\n[无定义][none]\n[ref]: <missing-two.md>\n"
        findings = self.inspect(text)["findings"]
        self.assertEqual([3, 4, 5, 6, 7], [item["line"] for item in findings])
        self.assertEqual(3, sum(item["code"] == "missing_local_target" for item in findings))
        self.assertTrue(any(item["code"] == "undefined_reference" for item in findings))

    def test_local_boundary_and_protected_targets_are_not_probed(self):
        text = "# 报告\n\n[x](../../outside.md)\n[x](../.env)\n"
        with patch.object(Path, "exists", side_effect=AssertionError("禁止探测越界目标")):
            findings = self.inspect(text)["findings"]
        self.assertEqual(2, len(findings))
        self.assertTrue(all(item["code"] == "unchecked_local_target" for item in findings))

    def test_external_links_and_cross_file_anchor_are_not_claimed_checked(self):
        (self.root / "docs/other.md").write_text("不是目标锚点", encoding="utf-8")
        result = self.inspect("# 报告\n内容\n[x](https://example.invalid/no-page)\n[x](other.md#not-present)")
        self.assertEqual([], result["findings"])
        self.assertTrue(any("跨文件锚点" in item for item in result["limitations"]))

    def test_invalid_address_does_not_crash_check(self):
        result = self.inspect("# 报告\n内容\n[x](http://[broken)")
        self.assertEqual("invalid_link", result["findings"][0]["code"])

    def test_link_budget_and_finding_limit_are_visible(self):
        result = self.inspect("# 报告\n" + "[x](missing.md)\n" * 1002)
        self.assertEqual("partial", result["coverage"])
        self.assertEqual(1000, result["finding_count"])
        self.assertEqual(100, len(result["findings"]))
        self.assertTrue(any("后续链接未检查" in item for item in result["limitations"]))

    def test_workspace_sibling_and_absolute_paths_are_rejected(self):
        for value in ("../sibling/report.md", str(self.root / "docs/report.md"), ".env.md"):
            with self.assertRaises(ValueError):
                resolve_workspace_file(self.root, value)

    @unittest.skipUnless(os.name == "nt", "真实目录联接仅适用于 Windows")
    def test_real_junction_escape_rejected(self):
        outside = Path(self.temp.name + "-outside")
        outside.mkdir()
        junction = self.root / "alias"
        try:
            completed = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(outside)], capture_output=True)
            self.assertEqual(0, completed.returncode)
            with self.assertRaises(ValueError):
                resolve_workspace_file(self.root, "alias/report.md")
        finally:
            if junction.exists():
                os.rmdir(junction)
            outside.rmdir()


class MarkdownAutonomyIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.document = self.workspace / "report.md"
        self.document.write_text("# 报告\n\n初始内容\n", encoding="utf-8")
        self.manager = DesktopAutonomyManager(str(self.root / "state.json"), str(self.root / "drafts"), str(self.workspace))
        self.now = 1_786_435_200.0
        self.snapshot = {"projects": [{"project_id": "p1", "title": "研究项目", "archived": False,
            "artifacts": [{"path": "report.md", "required_sections": ["结论"]}],
            "open_opportunities": [{"opportunity_id": "o1", "kind": "document_review",
                "title": "检查 Markdown 结构与本地链接", "rationale": "项目需要文档检查",
                "target": "report.md", "evidence": ["对象：report.md"], "status": "proposed", "value_score": .9}]}]}

    def tearDown(self):
        self.temp.cleanup()

    def queue(self, *, readable=True):
        self.manager.enable_default_grant(project_id="p1" if readable else "", now=self.now)
        queued = self.manager.sync_projects(self.snapshot, now=self.now)
        self.assertEqual(1, len(queued))
        return queued[0]

    def run_job(self):
        job = self.manager.process_next(now=self.now + 1)
        self.assertEqual("completed", job["status"], job["error"])
        return job, Path(job["draft_path"]).read_text(encoding="utf-8")

    def test_current_full_document_read_only_report_and_adoption(self):
        self.queue()
        current = "# 报告\n" + "正文\n" * 2500 + "## 结论\n内容\n[x](missing.md)\n"
        self.document.write_text(current, encoding="utf-8")
        original = self.document.read_bytes()
        with patch("desktop_autonomy.resolve_workspace_file", wraps=resolve_workspace_file) as resolver:
            job, content = self.run_job()
        self.assertTrue(resolver.called)
        self.assertEqual("checked", job["document_review"]["status"])
        self.assertEqual(hashlib.sha256(original).hexdigest(), job["document_review"]["sha256"])
        self.assertEqual(2504, job["document_review"]["findings"][0]["line"])
        self.assertIn("report.md:2504", content)
        self.assertEqual(original, self.document.read_bytes())
        self.assertTrue(job["review"]["passed"])
        prepared = self.manager.prepare_adoption(job["job_id"])
        self.assertEqual(content, prepared["content"])
        self.assertTrue(prepared["target_relative_path"].startswith("adopted/"))
        self.assertEqual(1, self.manager.snapshot(self.now + 2)["unread_inbox_count"])
        self.assertIn("发现 1 项", self.manager.snapshot(self.now + 2)["inbox"][0]["message"])
        self.assertIn("原文结果：发现 1 项", job["review"]["summary"])
        reopened = DesktopAutonomyManager(str(self.root / "state.json"), str(self.root / "drafts"), str(self.workspace))
        self.assertEqual(job["document_review"], reopened.snapshot(self.now + 2)["jobs"][0]["document_review"])

    def test_clean_document_does_not_report_missing_unrequired_sections(self):
        self.snapshot["projects"][0]["artifacts"][0].pop("required_sections")
        self.queue()
        job, content = self.run_job()
        self.assertEqual([], job["document_review"]["findings"])
        self.assertIn("未发现所检查的问题", content)

    def test_many_long_findings_still_produce_bounded_report(self):
        self.queue()
        self.document.write_text("# 报告\n## 结论\n内容\n" + ("[x](" + "缺" * 240 + ".md)\n") * 130, encoding="utf-8")
        original = self.document.read_bytes()
        job, content = self.run_job()
        self.assertEqual(130, job["document_review"]["finding_count"])
        self.assertLess(job["document_review"]["displayed_count"], 100)
        self.assertIn("展示额度限制", content)
        self.assertLess(len(content.encode("utf-8")), 100_000)
        self.assertEqual(original, self.document.read_bytes())

    def test_no_read_permission_never_opens_document(self):
        self.queue(readable=False)
        with patch("desktop_autonomy.resolve_workspace_file", side_effect=AssertionError("无权读取")):
            job, content = self.run_job()
        self.assertEqual("skipped", job["document_review"]["status"])
        self.assertIn("未执行文档检查", content)
        self.assertNotIn("未发现所检查的问题", content)

    def test_unregistered_target_never_opens_document(self):
        self.snapshot["projects"][0]["artifacts"] = []
        self.queue()
        with patch("desktop_autonomy.resolve_workspace_file", side_effect=AssertionError("未登记")):
            job, _ = self.run_job()
        self.assertEqual("skipped", job["document_review"]["status"])

    def test_missing_oversize_invalid_encoding_and_sensitive_document(self):
        cases = [None, b"a" * 200001, b"\xff\xfe", b"# title\napi_key=abcdefghijk"]
        for data in cases:
            with self.subTest(data_kind=type(data).__name__):
                manager = DesktopAutonomyManager(str(self.root / f"s-{cases.index(data)}.json"), str(self.root / f"d-{cases.index(data)}"), str(self.workspace))
                manager.enable_default_grant(project_id="p1", now=self.now)
                if data is None:
                    self.document.unlink()
                else:
                    self.document.write_bytes(data)
                manager.sync_projects(self.snapshot, now=self.now)
                job = manager.process_next(now=self.now + 1)
                self.assertEqual("completed", job["status"])
                self.assertEqual("skipped", job["document_review"]["status"])
                self.assertNotIn("abcdefghijk", json.dumps(job))

    def test_private_and_outside_registered_paths_rejected(self):
        for index, target in enumerate(("../outside.md", ".env.md", "qq_sessions/chat.md")):
            self.snapshot["projects"][0]["artifacts"][0]["path"] = target
            self.snapshot["projects"][0]["open_opportunities"][0].update(target=target, opportunity_id=f"o-{index}")
            self.manager.enable_default_grant(project_id="p1", now=self.now)
            self.manager.sync_projects(self.snapshot, now=self.now)
            with patch.object(Path, "open", side_effect=AssertionError("受保护对象不能打开")):
                grant = self.manager._state["grants"][0]
                result = self.manager._check_markdown_document(self.manager._state["jobs"][-1], grant)
            self.assertEqual("skipped", result["status"])

    def test_different_documents_with_same_title_are_both_queued(self):
        project = self.snapshot["projects"][0]
        project["artifacts"].append({"path": "second.md"})
        second = deepcopy(project["open_opportunities"][0])
        second.update(target="second.md", opportunity_id="o2")
        project["open_opportunities"].append(second)
        self.manager.enable_default_grant(project_id="p1", now=self.now)
        self.assertEqual(2, len(self.manager.sync_projects(self.snapshot, now=self.now)))

    def test_punctuation_in_file_names_does_not_merge_different_documents(self):
        project = self.snapshot["projects"][0]
        project["artifacts"] = [{"path": "a-b.md"}, {"path": "ab.md"}]
        project["open_opportunities"][0]["target"] = "a-b.md"
        second = deepcopy(project["open_opportunities"][0])
        second.update(target="ab.md", opportunity_id="o2")
        project["open_opportunities"].append(second)
        self.manager.enable_default_grant(project_id="p1", now=self.now)
        self.assertEqual(2, len(self.manager.sync_projects(self.snapshot, now=self.now)))

    def test_same_document_different_opportunity_title_remains_duplicate(self):
        self.queue()
        self.snapshot["projects"][0]["open_opportunities"][0].update(opportunity_id="o-new", title="另一个标题")
        self.assertEqual([], self.manager.sync_projects(self.snapshot, now=self.now + 1))

    def test_revoked_grant_stops_execution(self):
        self.queue()
        self.manager.revoke_grant(self.manager._state["grants"][0]["grant_id"], now=self.now + .5)
        self.assertIsNone(self.manager.process_next(now=self.now + 1))
        self.assertFalse(any((self.root / "drafts").iterdir()))

    def test_registered_markdown_task_creates_actual_review_opportunity(self):
        projects = DesktopProjectManager(str(self.root / "projects.json"))
        task = {"task_id": "t1", "title": "研究报告", "goal_id": "g1", "status": "completed",
                "steps": [{"status": "completed", "output": {"relative_path": "report.md", "required_sections": ["结论"]}}]}
        observed = projects.observe_task(task, now=self.now)
        self.assertEqual(["结论"], observed["project"]["artifacts"][0]["required_sections"])
        self.assertEqual("document_review", observed["new_opportunities"][0]["kind"])
        self.manager.enable_default_grant(project_id=observed["project"]["project_id"], now=self.now)
        self.assertEqual(1, len(self.manager.sync_projects(projects.snapshot(self.now), now=self.now)))
        job, _ = self.run_job()
        self.assertEqual("missing_section", job["document_review"]["findings"][0]["code"])


if __name__ == "__main__":
    unittest.main()
