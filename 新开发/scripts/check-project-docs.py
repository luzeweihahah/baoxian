"""Check repository-relative Markdown links in maintained project entry points and skills."""

from pathlib import Path
import posixpath
import re
import subprocess
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[2]
ENTRY_POINTS = {
    "AGENTS.md", "README.md", "新开发/README.md", "新开发/docs/README.md",
}
INLINE_LINK = re.compile(r"\]\(\s*(?:<([^>]+)>|([^\s)]+))")
RUNTIME_ROOTS = (
    "新开发/config/hermes-insurance/",
    "新开发/apps/backend-python/baoxian_api/agent_runtime/skills/",
)


def check():
    tracked = set(subprocess.check_output(
        ["git", "-C", str(ROOT), "ls-files", "-z"], text=False,
    ).decode("utf-8").rstrip("\0").split("\0"))
    known = {path for path in tracked | ENTRY_POINTS if (ROOT / path).exists()}
    directories = {parent.as_posix() for path in known for parent in Path(path).parents}
    sources = ENTRY_POINTS | {path for path in tracked if path.endswith(".md") and path.startswith(RUNTIME_ROOTS)}
    errors = []
    for source in sorted(sources):
        file = ROOT / source
        if not file.is_file():
            errors.append(f"{source}: missing entry point")
            continue
        fence = None
        for number, line in enumerate(file.read_text(encoding="utf-8-sig").splitlines(), 1):
            marker = re.match(r"^\s*(```+|~~~+)", line)
            if marker and (fence is None or marker[1][0] == fence):
                fence = None if fence else marker[1][0]
                continue
            if fence:
                continue
            for match in INLINE_LINK.finditer(line):
                url = urlsplit(match[1] or match[2])
                if url.scheme or url.netloc or not url.path:
                    continue
                # Normalize lexically. Local, ignored and legacy files cannot satisfy the check.
                target = posixpath.normpath(
                    posixpath.join(posixpath.dirname(source), unquote(url.path)),
                )
                if target not in known and target not in directories:
                    errors.append(f"{source}:{number}: untracked or missing target {target}")
    return errors


if __name__ == "__main__":
    errors = check()
    if errors:
        print("\n".join(errors))
        raise SystemExit(1)
    print("Project entry-point and skill links passed.")
