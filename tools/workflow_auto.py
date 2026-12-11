"""Run one Codex-plan -> DeepSeek-execute -> Codex-review task.

All subprocesses receive argument arrays rather than shell command strings.
Durable state and raw stage logs live under .harness/runs/<task>/auto/.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / "docs" / "workflow"
RUNS = ROOT / ".harness" / "runs"
DSH_PACKAGE = "@deepseek-ai/dsh@0.1.5-rc.3"
DENIED_PARTS = {
    ".git", ".harness", ".venv", ".codex", ".codex_backups",
    "node_modules", "agent_sessions", "qq_sessions", "wechat_sessions",
    "agent_workspace", "qq_workspace", "bar", "gpt-sovits",
    "whisper_models", "generated_images", "tts_output",
}


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def safe_task_file(name):
    if not isinstance(name, str) or not name or "\\" in name or ":" in name:
        raise ValueError(f"Invalid task file path: {name!r}")
    pure = Path(name)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise ValueError(f"Invalid task file path: {name!r}")
    parts = tuple(part.lower() for part in pure.parts)
    if any(part in DENIED_PARTS or part.startswith(".env") for part in parts):
        raise ValueError(f"Private/runtime path in task plan: {name!r}")
    candidate = (ROOT / pure).resolve()
    if not candidate.is_relative_to(ROOT):
        raise ValueError(f"Task file escapes workspace: {name!r}")
    if candidate.exists() and not candidate.is_file():
        raise ValueError(f"Task path must be a file: {name!r}")
    return pure.as_posix()


def call(command, label, run_dir, timeout, env=None, check=True):
    base_label = label
    number = 2
    while (run_dir / f"{label}.stdout.log").exists() or (run_dir / f"{label}.stderr.log").exists():
        label = f"{base_label}-retry-{number}"
        number += 1
    stdout_path = run_dir / f"{label}.stdout.log"
    stderr_path = run_dir / f"{label}.stderr.log"
    print(f"[{timestamp()}] {label} started", flush=True)
    with stdout_path.open("w", encoding="utf-8") as stdout, stderr_path.open("w", encoding="utf-8") as stderr:
        process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL,
                                   stdout=stdout, stderr=stderr, env=env)
        try:
            code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            else:
                process.kill()
            process.wait()
            raise RuntimeError(f"{label} timed out after {timeout}s; see {stderr_path}")
    print(f"[{timestamp()}] {label} exit={code}", flush=True)
    if code and check:
        raise RuntimeError(f"{label} failed (exit {code}); see {stderr_path}")
    return stdout_path, stderr_path, code


def codex_command(prompt, schema, output, model, effort):
    return ["codex", "exec", "-C", str(ROOT), "-m", model,
            "-c", f"model_reasoning_effort={effort}",
            "--sandbox", "read-only", "--ephemeral",
            "--output-schema", str(schema), "-o", str(output), prompt]


def dsh_command(prompt):
    return ["npx.cmd" if os.name == "nt" else "npx", "--yes", DSH_PACKAGE,
            "--profile", "headless", prompt]


def list_git_paths(*options):
    value = subprocess.check_output(["git", "ls-files", "-z", *options], cwd=ROOT)
    return {item.decode("utf-8", errors="surrogateescape") for item in value.split(b"\0") if item}


def tracked_fingerprints():
    records = {}
    for name in list_git_paths("--cached"):
        path = ROOT / name
        if path.is_file() and path.stat().st_size <= 8 * 1024 * 1024:
            records[name.replace("\\", "/")] = hashlib.sha256(path.read_bytes()).hexdigest()
    return records


def changed_outside_scope(before, allowed):
    after = {name: value for name, value in tracked_fingerprints().items() if name != "_untracked"}
    old_tracked = {name: value for name, value in before.items() if name != "_untracked"}
    tracked_changed = {name for name in old_tracked.keys() | after.keys()
                       if old_tracked.get(name) != after.get(name)}
    untracked_now = list_git_paths("--others", "--exclude-standard")
    new_files = untracked_now - set(before["_untracked"])
    changed = tracked_changed | {name.replace("\\", "/") for name in new_files}
    return sorted(changed - allowed)


def coordinator_verification(state, run_dir, attempt):
    """Independently run only explicitly listed Python unittest files."""
    record_path = run_dir / f"verification-{attempt}.json"
    if record_path.is_file():
        return load_json(record_path)
    candidates = list(dict.fromkeys(
        state["allowed_files"] + state.get("reference_files", [])))
    test_files = [name for name in candidates
                  if name.startswith("tests/") and Path(name).name.startswith("test_")
                  and name.endswith(".py") and (ROOT / name).is_file()]
    records = []
    for index, name in enumerate(test_files, 1):
        path = Path(name)
        command = [sys.executable, "-m", "unittest", "discover", "-s", str(path.parent),
                   "-p", path.name, "-v"]
        temp_dir = run_dir / f"verify-temp-{attempt}-{index}"
        temp_dir.mkdir(exist_ok=True)
        env = os.environ.copy()
        env["TEMP"] = str(temp_dir)
        env["TMP"] = str(temp_dir)
        for secret in ("DEEPSEEK_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY"):
            env.pop(secret, None)
        stdout, stderr, code = call(command, f"verify-{attempt}-{index}", run_dir,
                                    600, env, check=False)
        records.append({"file": name, "command": command, "exit_code": code,
                        "stdout": str(stdout), "stderr": str(stderr)})
    save_json(record_path, records)
    return records


def markdown_items(items):
    return "\n".join(f"{number}. {item}" for number, item in enumerate(items, 1)) or "无。"


def make_task(task_id, plan, request):
    files = [safe_task_file(name) for name in plan["allowed_files"]]
    references = [safe_task_file(name) for name in plan["reference_files"]]
    if len(files) != len(set(files)):
        raise ValueError("Task plan repeats an allowed file")
    if not plan["goal"].strip() or not plan["steps"] or not plan["success_criteria"]:
        raise ValueError("Task plan is missing a goal, steps, or success criteria")
    if any(name.startswith("docs/workflow/") for name in files):
        raise ValueError("Executor cannot edit workflow control files")
    body = (
        f"# 任务 {task_id}：{plan['title']}\n\n"
        "- 状态：待执行\n- 规划者：Codex\n- 执行者：DeepSeek Harness（deepseek-flash）\n"
        f"- 目标：{plan['goal']}\n- 原始需求：{request}\n"
        "- 允许修改的具体文件：" + ("、".join(f"`{name}`" for name in files) or "无；本任务仅检查") + "\n"
        "- 只读参考文件：" + ("、".join(f"`{name}`" for name in references) or "无") + "\n"
        f"- 执行报告：`docs/workflow/results/{task_id}.md`\n"
        "- 本地运行产物：`.harness/runs/" + task_id + "/`\n\n"
        "## 执行步骤\n\n" + markdown_items(plan["steps"]) + "\n\n"
        "## 验证命令或检查\n\n" + markdown_items(plan["checks"]) + "\n\n"
        "## 完成标准\n\n" + markdown_items(plan["success_criteria"]) + "\n\n"
        "## 停止条件\n\n" + markdown_items(plan["stop_conditions"]) + "\n"
    )
    return body, files, references


def make_review(task_id, review, attempt):
    label = {"pass": "通过", "rework": "需返工", "blocked": "阻塞"}[review["verdict"]]
    return (
        f"# 验收 {task_id}\n\n- 验收者：Codex\n- 结论：{label}\n"
        f"- 验收时间：{timestamp()}\n- 执行轮次：{attempt}\n\n"
        f"## 结论\n\n{review['summary']}\n\n"
        "## 证据\n\n" + markdown_items(review["evidence"]) + "\n\n"
        "## 问题\n\n" + markdown_items(review["findings"]) + "\n\n"
        "## 返工要求\n\n" + markdown_items(review["required_changes"]) + "\n"
    )


def next_id():
    task_dir = WORKFLOW / "tasks"
    used = [int(path.stem) for path in task_dir.glob("[0-9][0-9][0-9].md")]
    return f"{max(used, default=0) + 1:03d}"


def run_task(args):
    task_id = args.resume or next_id()
    if not re.fullmatch(r"[0-9]{3}", task_id):
        raise ValueError("Task ID must be exactly three digits")
    run_dir = RUNS / task_id / "auto"
    state_path = run_dir / "state.json"
    task_path = WORKFLOW / "tasks" / f"{task_id}.md"
    result_path = WORKFLOW / "results" / f"{task_id}.md"
    review_path = WORKFLOW / "reviews" / f"{task_id}.md"
    run_dir.mkdir(parents=True, exist_ok=True)
    if args.resume:
        if not state_path.is_file():
            raise ValueError(f"No saved automation state for {task_id}")
        state = load_json(state_path)
        if state["status"] == "passed":
            raise ValueError(f"Task {task_id} is already complete")
        if state["status"] in {"blocked", "needs_replan"}:
            raise ValueError(f"Task {task_id} needs a new plan or user input")
        if state["status"] == "error":
            previous_phase = state.get("resume_from")
            if previous_phase == "review_pending" and result_path.is_file():
                state["status"] = "review_pending"
            elif previous_phase == "executing":
                state["attempt"] = max(0, state["attempt"] - 1)
                state["status"] = "ready"
            else:
                state["status"] = "ready" if task_path.is_file() else "planning"
            state.pop("error", None)
            save_json(state_path, state)
    else:
        if any(path.exists() for path in (state_path, task_path, result_path, review_path)):
            raise ValueError(f"Task {task_id} already exists")
        state = {"task_id": task_id, "request": args.request, "status": "planning",
                 "attempt": 0, "max_reworks": args.max_reworks, "created_at": timestamp()}
        save_json(state_path, state)

    try:
        if not task_path.exists():
            plan_out = run_dir / "plan.json"
            prompt = (
                "You are the planner in this repository's Codex/DeepSeek workflow. "
                "Read AGENTS.md, docs/workflow/rules.md, and relevant code. Do not edit files. "
                "Return exactly one bounded task as JSON matching the provided schema. "
                "List specific allowed_files the executor may modify; use [] for a read-only task. "
                "List specific reference_files it must inspect and snapshot, including relevant tests. "
                "Never list the result report in either file list. "
                "No credentials, sessions, real bot messages, commits, pushes or service startup. "
                f"User request: {state['request']}"
            )
            call(codex_command(prompt, WORKFLOW / "schemas" / "plan.json", plan_out,
                               args.codex_model, args.codex_effort),
                 "plan", run_dir, 600)
            plan = load_json(plan_out)
            body, files, references = make_task(task_id, plan, state["request"])
            task_path.write_text(body, encoding="utf-8")
            state["allowed_files"] = files
            state["reference_files"] = references
            state["status"] = "planned"
            save_json(state_path, state)

        allowed = set(state["allowed_files"])
        if "baseline" not in state:
            baseline = tracked_fingerprints()
            baseline["_untracked"] = sorted(list_git_paths("--others", "--exclude-standard"))
            save_json(run_dir / "baseline.json", baseline)
            state["baseline"] = "baseline.json"
            files = list(dict.fromkeys(state["allowed_files"] + state.get("reference_files", [])))
            if not files:
                files = ["docs/workflow/rules.md"]
            snapshot_stdout, _, _ = call(
                [sys.executable, str(ROOT / "tools" / "workflow_snapshot.py"),
                 "--task", task_id, "--files", *files],
                "snapshot", run_dir, 60)
            state["snapshot"] = snapshot_stdout.read_text(encoding="utf-8").strip()
            state["status"] = "ready"
            save_json(state_path, state)

        while state["attempt"] <= state["max_reworks"] or state["status"] == "review_pending":
            if state["status"] != "review_pending":
                state["attempt"] += 1
                attempt = state["attempt"]
                state["status"] = "executing"
                save_json(state_path, state)
                if result_path.is_file():
                    archive = run_dir / f"previous-result-before-execute-{attempt}.md"
                    archive.write_text(result_path.read_text(encoding="utf-8"), encoding="utf-8")
                result_path.unlink(missing_ok=True)
                temp_dir = run_dir / f"temp-{attempt}"
                temp_dir.mkdir(exist_ok=True)
                prompt = (
                    f"Execute task {task_id} in this workspace. Read AGENTS.md, "
                    f"docs/workflow/rules.md, docs/workflow/tasks/{task_id}.md and the result template. "
                    f"The orchestration baseline snapshot is {state['snapshot']}. "
                    "Only change the allowed business files and the designated results file. "
                    "Harness startup uses the system TEMP/TMP outside the workspace. "
                    f"For Python tests only, set TEMP/TMP inside the shell to {temp_dir}, "
                    "then restore them before the shell exits. "
                    "Run the required checks. Preserve separate raw logs and exit codes for every test attempt. "
                    "Keep the result report concise: cite raw log paths and brief summaries; "
                    "do not paste full command output or stack traces into the report. "
                    f"Write docs/workflow/results/{task_id}.md with status 待验收, 阻塞, or 执行失败. "
                    "Do not commit, push, start external services, or contact real users. "
                    + (f"Apply the feedback in docs/workflow/reviews/{task_id}.md. " if attempt > 1 else "")
                )
                call(dsh_command(prompt), f"execute-{attempt}", run_dir, 1800)
                if not result_path.is_file():
                    raise RuntimeError(f"Executor exited without {result_path}")
                result = result_path.read_text(encoding="utf-8")
                if not re.search(r"^- 状态：(待验收|阻塞|执行失败)\s*$", result, re.MULTILINE):
                    raise RuntimeError(f"Executor report has no valid status: {result_path}")
                state["status"] = "review_pending"
                save_json(state_path, state)

            attempt = state["attempt"]
            verification = coordinator_verification(state, run_dir, attempt)
            before = load_json(run_dir / state["baseline"])
            coordinator_files = set(state.get("coordinator_files", []))
            outside = changed_outside_scope(
                before, allowed | coordinator_files |
                {f"docs/workflow/results/{task_id}.md",
                 f"docs/workflow/reviews/{task_id}.md"})
            (run_dir / f"outside-scope-{attempt}.json").write_text(
                json.dumps(outside, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            review_out = run_dir / f"review-{attempt}.json"
            prompt = (
                f"Review task {task_id} as Codex. Read AGENTS.md, docs/workflow/rules.md, "
                f"docs/workflow/tasks/{task_id}.md, docs/workflow/results/{task_id}.md, "
                f"the initial snapshot at {state['snapshot']}, and original logs under {run_dir}. "
                f"Check actual code and completion criteria. Outside-scope changes detected by the runner: {outside}. "
                f"Coordinator-authored files during this run (not executor changes): {sorted(coordinator_files)}. "
                f"Independent coordinator Python test results are in {run_dir / f'verification-{attempt}.json'}: {verification}. "
                "If the executor was blocked only by its sandbox, independently passing tests may satisfy "
                "the test requirement; inspect all other criteria before deciding. "
                "Do not edit files. Return JSON matching the schema with verdict pass, rework or blocked, "
                "citing concrete evidence. If outside-scope changes are real, do not pass. "
                "Do not assume a summarized test result is reliable without its log. "
                "Read only the relevant sections of large raw logs; do not copy full logs into your JSON. "
                "If the work is acceptable, pass; otherwise give precise corrective steps."
            )
            call(codex_command(prompt, WORKFLOW / "schemas" / "review.json", review_out,
                               args.codex_model, args.codex_effort),
                 f"review-{attempt}", run_dir, 600)
            review = load_json(review_out)
            if review.get("verdict") not in {"pass", "rework", "blocked"}:
                raise ValueError("Reviewer returned an invalid verdict")
            if outside and review["verdict"] == "pass":
                review["verdict"] = "blocked"
                review["findings"].append("Runner detected changes outside the allowed file list: " + ", ".join(outside))
            review_text = make_review(task_id, review, attempt)
            review_path.write_text(review_text, encoding="utf-8")
            (run_dir / f"review-{attempt}.md").write_text(review_text, encoding="utf-8")
            if review["verdict"] == "pass":
                state["status"] = "passed"
                task_text = task_path.read_text(encoding="utf-8")
                task_path.write_text(re.sub(r"(?m)^- 状态：.*$", f"- 状态：已验收（见 `../reviews/{task_id}.md`）", task_text, count=1), encoding="utf-8")
                save_json(state_path, state)
                print(f"Task {task_id} passed. Review: {review_path}")
                return 0
            if review["verdict"] == "blocked":
                state["status"] = "blocked"
                save_json(state_path, state)
                print(f"Task {task_id} blocked. Review: {review_path}")
                return 2
            if attempt > state["max_reworks"]:
                state["status"] = "needs_replan"
                save_json(state_path, state)
                print(f"Task {task_id} exceeded rework limit. Review: {review_path}")
                return 2
            state["status"] = "rework_pending"
            save_json(state_path, state)
        return 2
    except Exception as error:
        state["resume_from"] = state["status"]
        state["status"] = "error"
        state["error"] = str(error)
        save_json(state_path, state)
        print(f"Task {task_id} stopped: {error}", file=sys.stderr)
        return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    request = parser.add_mutually_exclusive_group(required=True)
    request.add_argument("--request", help="A single, bounded development request")
    request.add_argument("--resume", help="Resume a saved three-digit task ID")
    parser.add_argument("--max-reworks", type=int, choices=range(0, 4), default=2)
    parser.add_argument("--codex-model", default="gpt-6-sol",
                        help="Codex model for planning and review (default: gpt-6-sol)")
    parser.add_argument("--codex-effort", choices=("low", "medium", "high", "xhigh", "max"),
                        default="medium", help="Codex reasoning effort (default: medium)")
    args = parser.parse_args()
    if args.request and not args.request.strip():
        parser.error("Request cannot be empty")
    RUNS.mkdir(parents=True, exist_ok=True)
    lock = RUNS / "workflow-auto.lock"
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        parser.error(f"Another run or stale lock exists: {lock}")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(f"pid={os.getpid()} utc={timestamp()}\n")
        return run_task(args)
    finally:
        lock.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
