"""Record immutable comparison inputs, independently of the deployed pointer."""
import hashlib
import json
from pathlib import Path

DEV = Path(__file__).resolve().parents[2]
RUN = DEV / ".runtime"
CUT = RUN / "codex-cutover-20261212"
OUT = RUN / "review-refresh-31" / "baseline"
LINEAGE = RUN / "lineage-review-20261212"
ENGINE = "engine-7391c75630e41488b38e5fb4b30a3155ee33d418"


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def freeze():
    active = json.loads((CUT / "active.json").read_text(encoding="utf-8-sig"))
    release = CUT / active["release"]
    handoff = LINEAGE / "handoff-31/manifest.json"
    if active["release"] != "release-03" or sha(release / "seal.json") != active["sha256"]:
        raise ValueError("The comparison baseline has changed")
    if sha(handoff) != "e84fb21c68d1f80f394c8970c2b52c5fab3c36fe76f6b1ccad9a5330c1aa9548":
        raise ValueError("Unexpected handoff manifest")
    out = {"active": active, "files": {}}
    app = DEV / "apps/illustration-review"
    preview = RUN / "illustration-review"
    files = [handoff, DEV / "verified-materials/batch50-20261212/catalog.json",
             release / "seal.json", release / "manifest.json", CUT / "active.json"]
    bundles = list((release / "published").glob("*.json.gz"))
    ids = sorted(int(f.name.split(".")[0]) for f in bundles)
    if len(ids) != 31 or any(not (preview / f"review-current/{pid}.json").is_file() for pid in ids):
        raise ValueError("Incomplete release or preview")
    out["products"] = ids
    files.extend(bundles)
    for d in (app, release / "app", preview / "review-current"):
        files.extend(f for f in d.iterdir() if f.is_file())
    for base in (release, preview):
        modules = sorted((base / ENGINE).rglob("*.py"))
        if not modules:
            raise ValueError(f"Missing engine under {base}")
        files.extend(modules)
    for f in sorted(files):
        out["files"][f.relative_to(DEV).as_posix()] = sha(f)
    OUT.mkdir(parents=True, exist_ok=True)
    target = OUT / "pins.json"
    if target.exists():
        if json.loads(target.read_text(encoding="utf-8")) != out:
            raise ValueError("Source drift detected. Preserve the previous pins.")
    else:
        with target.open("x", encoding="utf-8") as stream:
            json.dump(out, stream, ensure_ascii=False, indent=2)
    print(active["release"], len(ids), "products", len(out["files"]), "files", sha(target))


if __name__ == "__main__":
    freeze()
