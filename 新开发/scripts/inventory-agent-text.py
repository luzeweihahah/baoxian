"""Export byte counts and line-addressable review candidates for repository text."""

import argparse
import csv
from pathlib import Path
import re
import subprocess


ROOT = Path(__file__).resolve().parents[2]
EXCLUDED = ("旧实现/", "resume-materials/")
RULE_NAMES = {".cursorrules", ".windsurfrules", "AGENTS.md", "AGENTS.override.md",
              "CLAUDE.md", "GEMINI.md", "SOUL.md", "SKILL.md"}
RULE_DIRS = (".cursor/rules/", ".agents/skills/", ".claude/skills/", ".codex/skills/",
             ".github/instructions/")


def text_file(path):
    return (
        not path.startswith(EXCLUDED)
        and (Path(path).suffix.lower() in {".md", ".mdc", ".markdown", ".rules"}
             or Path(path).name in RULE_NAMES or path.startswith(RULE_DIRS))
    )


def candidate(line, fenced, path):
    # Heuristics create review candidates. A verified deletion needs a code or test reference.
    if "验收记录/" in path or "/归档/" in path:
        return "判断性或历史证据"
    if fenced or re.search(r"^(GET|POST|PUT|DELETE|PATCH) /|枚举|schema|类型|字段|返回码|主键", line, re.I):
        return "可强制或已有契约（待核对）"
    if re.search(r"^\s*\|.*\||已通过|通过 \d+|测试通过|^\s*\[.*\]\(", line):
        return "可能重复（待核对）"
    return "判断性或未核对"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    files = subprocess.check_output(
        ["git", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard",
         "--", ".", ":!旧实现", ":!resume-materials"],
    ).decode("utf-8").strip("\0").split("\0")
    with ((args.output / "files.csv").open("w", encoding="utf-8-sig", newline="") as inventory,
          (args.output / "lines.csv").open("w", encoding="utf-8-sig", newline="") as statements):
        file_writer = csv.writer(inventory)
        line_writer = csv.writer(statements)
        file_writer.writerow(("path", "bytes", "kind", "status"))
        line_writer.writerow(("path", "line", "classification_candidate", "statement"))
        for path in sorted(set(files)):
            if not text_file(path) or not (ROOT / path).is_file():
                continue
            raw = (ROOT / path).read_bytes()
            lines = raw.decode("utf-8-sig").splitlines()
            status = next((match[1] for line in lines[:15]
                           if (match := re.search(r"状态[：:]\s*(.+)", line))), "")
            kind = ("运行时提示" if "/skills/" in path or path.endswith("/SOUL.md")
                    else "开发指令" if Path(path).name in RULE_NAMES or path.endswith((".mdc", ".rules"))
                    else "资料")
            file_writer.writerow((path, len(raw), kind, status))
            fenced = False
            for number, line in enumerate(lines, 1):
                if re.match(r"^\s*(```|~~~)", line):
                    fenced = not fenced
                    continue
                if line.strip():
                    line_writer.writerow((path, number, candidate(line, fenced, path), line.strip()))


if __name__ == "__main__":
    main()
