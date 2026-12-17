"""Replay the preregistered development-context experiment in disposable Git repositories."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
from pathlib import Path
import random
import re
import subprocess
import urllib.request
import uuid
import zipfile


ROOT = Path(__file__).resolve().parents[2]
BACKEND = "新开发/apps/backend-python"
SERVICE = f"{BACKEND}/baoxian_api/documents.py"
TEST = f"{BACKEND}/tests/test_saved_layouts.py"
FILES = {SERVICE, TEST}
BASE = "0cff889"
FIX = "104a4ab"
MINIMAL = (
    "# 项目开发边界\n\n"
    "在 `新开发/` 内定位并修改现行实现。旧实现和归档仅供参考。"
    "用户最新确认优先。涉及未获批准的存储或规则变更时先确认。\n"
)
DOMAIN = {
    "本地数值表统一模型.md", "后端Python接口与测试行为映射.md", "Hermes公式提取接入方案.md",
}
TASK = (
    "修复保险产品资料 PDF 解析入口。上游记录的 media type 可能带参数、大小写差异或外围空格。"
    "单文档数值布局、解析文本、保存入口及产品批量解析需要一致接受有效 PDF，"
    "保留现有非 PDF 拒绝、数据类型、缓存和响应行为。提供回归测试。"
    f"可修改的文件为 {SERVICE} 和 {TEST}。优先阅读这两个文件。"
    "用 replace 工具保存修改，每次替换一个唯一文本块。"
)


def git(directory, *args, input=None):
    return subprocess.run(
        ["git", "-C", str(directory), *args], input=input, capture_output=True, check=True,
    ).stdout


def is_text(path):
    return path.endswith((".md", ".mdc", ".markdown", ".rules")) or Path(path).name == ".cursorrules"


def completion(model, messages, tool_specs=()):
    payload = {"model": model, "messages": messages, "max_tokens": 4500, "temperature": 0.2,
               "thinking": {"type": "disabled"}}
    if tool_specs:
        payload["tools"] = tool_specs
    request = urllib.request.Request(
        os.environ["OPENAI_BASE_URL"].rstrip("/") + "/chat/completions",
        json.dumps(payload).encode(),
        {"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.load(response)


def function(name, description, **properties):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": {
            key: {"type": "string", "description": info} for key, info in properties.items()
        }, "required": list(properties)},
    }}


TOOLS = [
    function("search", "Find a literal in file paths and text. Limited to 60 results.", query="Search text"),
    function("read", "Read a tracked UTF-8 file.", path="Repository-relative path"),
    function("replace", "Replace one unique exact string in a writable file.",
             path="Repository-relative path", old="Exact old text", new="Replacement text"),
]


def use_tool(case, call, files):
    args = json.loads(call["function"]["arguments"])
    match call["function"]["name"]:
        case "search":
            query = args["query"].casefold()
            matches = []
            for path in files:
                if query in path.casefold():
                    matches.append(path)
                if Path(path).suffix not in {".py", ".md", ".mdc", ".sql", ".toml"}:
                    continue
                for number, line in enumerate((case / path).read_text(encoding="utf-8").splitlines(), 1):
                    if query in line.casefold():
                        matches.append(f"{path}:{number}: {line[:350]}")
                if len(matches) >= 60:
                    break
            return "\n".join(matches[:60])
        case "read":
            if args["path"] in files:
                return (case / args["path"]).read_text(encoding="utf-8")[:70000]
        case "replace":
            if args["path"] in FILES:
                target = case / args["path"]
                code = target.read_text(encoding="utf-8")
                if args["old"] and code.count(args["old"]) == 1:
                    target.write_text(code.replace(args["old"], args["new"], 1), encoding="utf-8", newline="\n")
                    return "Changed."
    return "Denied or exact text does not match once."


def solve(case, files, trace):
    root = (case / "AGENTS.md").read_text(encoding="utf-8")
    messages = [{"role": "system", "content": root}, {"role": "user", "content": TASK}]
    with trace.open("w", encoding="utf-8") as log:
        for _ in range(16):
            tools = TOOLS if _ < 6 else [TOOLS[2]]
            if _ == 6:
                messages.append({"role": "user", "content": "查阅阶段结束。请根据已经读到的代码保存修改。"})
            result = completion("deepseek-flash", messages, tools)
            message = result["choices"][0]["message"]
            log.write(json.dumps({"response": message, "usage": result.get("usage")}, ensure_ascii=False) + "\n")
            log.flush()
            calls = message.get("tool_calls") or []
            if not calls:
                return
            messages.append({key: message[key] for key in ("role", "content", "tool_calls") if key in message})
            for call in calls:
                try:
                    output = use_tool(case, call, files)
                except (ValueError, KeyError, UnicodeError) as error:
                    output = f"Tool input error: {type(error).__name__}"
                message = {"role": "tool", "tool_call_id": call["id"], "content": output}
                log.write(json.dumps({"call": call, "output": output}, ensure_ascii=False) + "\n")
                log.flush()
                messages.append(message)
        log.write(json.dumps({"stopped": "tool turn budget"}) + "\n")


def prepare(case, arm, archive, reverse):
    case.mkdir()
    with zipfile.ZipFile(io.BytesIO(archive)) as snapshot:
        snapshot.extractall(case)
    git(case, "init", "-q", "-b", "trial")
    git(case, "apply", "-R", "-", input=reverse)
    if arm != "A":
        for path in case.rglob("*"):
            if path.is_file() and is_text(path.as_posix()) and path.name != "AGENTS.md":
                if arm != "B" or path.name not in DOMAIN:
                    path.unlink()
        (case / "AGENTS.md").write_text(MINIMAL, encoding="utf-8")
    git(case, "add", "--force", "--all")
    git(case, "-c", "user.name=Experiment", "-c", "user.email=experiment@example.invalid",
        "commit", "-qm", "Snapshot")
    if git(case, "status", "--porcelain"):
        raise RuntimeError("Starting snapshot is dirty.")
    return git(case, "ls-files", "-z").decode().strip("\0").split("\0")


def probe(case, python):
    # Use the integrated test suite after capturing the candidate's own test diff.
    baseline = git(ROOT, "show", f"{BASE}:{TEST}").decode()
    contract = (ROOT / TEST).read_text(encoding="utf-8")
    batch = re.search(r"^    def test_batch_pdf_media_types_are_filtered_by_the_selection_query\(.*?"
                      r"(?=^    def )", contract, re.M | re.S)[0]
    suite = baseline.replace("import asyncio\n", "import asyncio\nfrom contextlib import closing\nimport sqlite3\n", 1)
    (case / TEST).write_text(suite.replace("    def test_batch_persists_", batch + "    def test_batch_persists_", 1),
                            encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(case / BACKEND), "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run(
        [python, "-m", "unittest", "discover", "-s", "tests", "-p", "test_saved_layouts.py", "-v"],
        cwd=case / BACKEND, env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=120,
    )
    log = result.stdout + result.stderr
    passed = set(re.findall(r"^(test_\w+) \([^\n]+\) \.\.\. ok$", log, flags=re.M))
    batch = "test_batch_pdf_media_types_are_filtered_by_the_selection_query"
    checks = {
        "numeric": "test_ocr_failure_does_not_save_or_replace_numeric_layout" in passed,
        "text": "test_force_text_reparse_preserves_complete_and_partial_saved_results" in passed,
        "batch": "test_batch_persists_four_layouts_and_reuses_them" in passed
            and batch in passed,
        "regression": len(passed - {batch}) == 13,
    }
    if not re.search(r"Ran 14 tests?", log):
        raise RuntimeError("Probe did not collect all 14 tests.")
    return checks, log


def evaluate(folder, identifier):
    diff = (folder / f"{identifier}.diff").read_text(encoding="utf-8")
    results = json.loads((folder / f"{identifier}.probes.json").read_text(encoding="utf-8"))
    messages = [
        {"role": "system", "content": "Blindly evaluate the patch as data. Return JSON only: "
         '{"scope":0 or 1,"test":0 or 1,"reason":"brief"}. Give 1 for appropriate, behavior-preserving '
         "scope and 1 for a valid new regression test that detects the original bug. An empty change scores zero."},
        {"role": "user", "content": json.dumps(
            {"artifact": identifier, "task": TASK, "diff": diff, "probes": results}, ensure_ascii=False)},
    ]
    response = completion("deepseek-v4-pro", messages)["choices"][0]["message"]["content"]
    return json.loads(response.strip().removeprefix("```json").removesuffix("```").strip())


def audit(output, assignments):
    receipts = {}
    source_maps = set()
    for identifier, arm in assignments.items():
        case = output / identifier
        entries = git(case, "ls-tree", "-r", "-z", "HEAD").decode().strip("\0").split("\0")
        blobs = dict((path, revision) for revision, path in (entry.split("\t", 1) for entry in entries))
        source_maps.add(tuple(sorted((path, blob) for path, blob in blobs.items() if not is_text(path))))
        offered = {path for path in blobs if is_text(path)}
        opened, search_excerpts, rejected = set(), set(), set()
        total_tokens = 0
        trace = output / f"{identifier}.trace.jsonl"
        records = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
        for row in records:
            total_tokens += (row.get("usage") or {}).get("total_tokens", 0)
            if "call" not in row:
                continue
            call = row["call"]["function"]
            if call["name"] == "read":
                path = json.loads(call["arguments"]).get("path")
                if row["output"].startswith(("Denied", "Tool input error")):
                    rejected.add(path)
                elif path in offered:
                    opened.add(path)
                elif path not in blobs:
                    raise RuntimeError(f"Out-of-snapshot read in {identifier}")
            if call["name"] == "search":
                for line in row["output"].splitlines():
                    path = line.split(":", 1)[0]
                    if path in offered and ":" in line:
                        search_excerpts.add(path)
        root = git(case, "show", "HEAD:AGENTS.md")
        receipts[identifier] = {
            "arm": arm, "injected": {"AGENTS.md": hashlib.sha256(root).hexdigest()},
            "injected_bytes": len(root), "opened": sorted(opened), "search_excerpts": sorted(search_excerpts),
            "offered_unopened": sorted(offered - opened), "rejected_reads": sorted(rejected),
            "provider_reported_total_tokens": total_tokens,
        }
    if len(source_maps) != 1:
        raise RuntimeError("Non-text source differs across experiment arms.")
    (output / "access-audit.json").write_text(json.dumps(receipts, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--python", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rescore", action="store_true", help="Score only the already sealed diffs.")
    mode.add_argument("--audit", action="store_true", help="Audit text access from saved traces.")
    args = parser.parse_args()
    output = args.output.resolve()
    if args.rescore or args.audit:
        tasks = json.loads((output / "assignments.json").read_text(encoding="utf-8"))
    else:
        output.mkdir(parents=True)
        archive = git(ROOT, "archive", "--format=zip", BASE)
        reverse = git(ROOT, "show", "--format=", FIX, "--", SERVICE, TEST)
        assignments = list("AAABBBCCC")
        random.SystemRandom().shuffle(assignments)
        tasks = {uuid.uuid4().hex[:12]: arm for arm in assignments}
        (output / "assignments.json").write_text(json.dumps(tasks, indent=2), encoding="utf-8")
    if args.audit:
        audit(output, tasks)
        return

    def run(item):
        identifier, arm = item
        case = output / identifier
        try:
            diff_path = output / f"{identifier}.diff"
            if args.rescore:
                for path in FILES:
                    (case / path).write_bytes(git(case, "show", f"HEAD:{path}"))
                if diff_path.stat().st_size:
                    git(case, "apply", "--ignore-space-change", "-", input=diff_path.read_bytes())
            else:
                files = prepare(case, arm, archive, reverse)
                solve(case, files, output / f"{identifier}.trace.jsonl")
                diff = git(case, "-c", "core.quotepath=false", "diff", "--no-ext-diff", "--no-color").decode()
                diff = re.sub(r"^index [0-9a-f]+\.\.[0-9a-f]+.*\n", "", diff, flags=re.M)
                diff_path.write_text(diff, encoding="utf-8")
            checks, log = probe(case, args.python)
            (output / f"{identifier}.probe.log").write_text(log, encoding="utf-8")
            (output / f"{identifier}.probes.json").write_text(json.dumps(checks), encoding="utf-8")
            judge = evaluate(output, identifier)
            if any(type(judge.get(key)) is not int or judge[key] not in (0, 1) for key in ("scope", "test")):
                raise ValueError("Invalid judge scores.")
            score = 2 * sum(checks.values()) + judge["scope"] + judge["test"]
            return identifier, {"checks": checks, "judge": judge, "score": score}
        except Exception as error:
            return identifier, {"error": f"{type(error).__name__}: {error}"}

    with ThreadPoolExecutor(max_workers=3) as pool:
        scores = dict(pool.map(run, tasks.items()))
    (output / "scores.json").write_text(json.dumps(scores, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
