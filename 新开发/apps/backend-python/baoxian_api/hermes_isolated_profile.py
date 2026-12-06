"""Isolated pure-MCP Hermes profile manager: zero backend credentials, managed SOUL sync, read-only playbooks."""

from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import stat
from typing import Any, Mapping


FORBIDDEN_BACKEND_ENV_PREFIXES = (
    "DATABASE_URL",
    "CRAWL_DATABASE_URL",
    "TEST_DATABASE_URL",
    "TEST_CRAWL_DATABASE_URL",
    "MINIO_",
    "REDIS_URL",
    "TEST_REDIS_URL",
    "INSURANCE_IDENTITY_DB",
    "BAOXIAN_ENABLE_INSURANCE_GATEWAY_PLUGIN",
)
MANIFEST_NAME = ".baoxian-managed-manifest.json"


def _sha256_bytes(data: bytes) -> str:
    return sha256(data).hexdigest()


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    if path.exists():
        try:
            path.chmod(stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
    tmp.write_text(content, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def build_isolated_hermes_env(
    base_env: Mapping[str, str],
    *,
    hermes_home: Path,
    api_host: str = "127.0.0.1",
    api_port: int = 8642,
    api_key: str,
) -> dict[str, str]:
    """Return a clean environment for isolated Hermes with zero DB/MinIO/Redis/plugin credentials."""
    clean = {
        k: v
        for k, v in base_env.items()
        if not any(k == prefix or k.startswith(prefix) for prefix in FORBIDDEN_BACKEND_ENV_PREFIXES)
    }
    clean.update(
        {
            "HERMES_HOME": str(hermes_home),
            "API_SERVER_ENABLED": "true",
            "API_SERVER_HOST": api_host,
            "API_SERVER_PORT": str(api_port),
            "API_SERVER_KEY": api_key,
            "HERMES_DISABLE_LAZY_INSTALLS": "1",
        }
    )
    return clean


def render_isolated_config_yaml(
    *,
    python_executable: str,
    mcp_base_url: str,
    mcp_client_token: str,
    crawl_enabled: bool = False,
    mcp_pythonpath: str | None = None,
    model_default: str | None = None,
    model_provider: str | None = None,
    model_base_url: str | None = None,
) -> str:
    """Render minimal pure-MCP Hermes config.yaml (no backend plugins, no skill_manage write tools)."""
    crawl_flag = "1" if crawl_enabled else "0"
    py_escaped = python_executable.replace("\\", "/")
    model_block = ""
    if model_default:
        lines = ["model:", f"  default: {json.dumps(model_default)}", "  context_length: 65536"]
        if model_provider:
            lines.append(f"  provider: {json.dumps(model_provider)}")
        if model_base_url:
            lines.append(f"  base_url: {json.dumps(model_base_url)}")
        model_block = "\n".join(lines) + "\n"
    pypath_line = ""
    if mcp_pythonpath:
        pypath_line = f"      PYTHONPATH: {json.dumps(mcp_pythonpath.replace(chr(92), '/'))}\n"
    return (
        "# Managed by baoxian_api.hermes_isolated_profile (pure-MCP isolated mode)\n"
        f"{model_block}"
        "platform_toolsets:\n"
        "  api_server: ['mcp-baoxian']\n"
        "plugins:\n"
        "  enabled: []\n"
        "tools:\n"
        "  tool_search:\n"
        "    enabled: 'off'\n"
        "memory:\n"
        "  memory_enabled: false\n"
        "  user_profile_enabled: false\n"
        "auxiliary:\n"
        "  background_review:\n"
        "    enabled: false\n"
        "  title_generation:\n"
        "    enabled: false\n"
        "mcp_servers:\n"
        "  baoxian:\n"
        f"    command: {json.dumps(py_escaped)}\n"
        "    args: ['-m', 'baoxian_api.insurance_mcp']\n"
        "    env:\n"
        f"{pypath_line}"
        f"      INSURANCE_MCP_BASE_URL: {json.dumps(mcp_base_url)}\n"
        f"      INSURANCE_MCP_CLIENT_TOKEN: {json.dumps(mcp_client_token)}\n"
        f"      INSURANCE_CRAWL_ENABLED: {json.dumps(crawl_flag)}\n"
    )


def _copy_readonly_tree(src_dir: Path, dst_dir: Path) -> dict[str, str]:
    digests: dict[str, str] = {}
    if dst_dir.exists():
        for existing in dst_dir.rglob("*"):
            if existing.is_file():
                try:
                    existing.chmod(stat.S_IWRITE | stat.S_IREAD)
                except OSError:
                    pass
        shutil.rmtree(dst_dir)
    dst_dir.mkdir(parents=True, exist_ok=True)
    for src_file in sorted(src_dir.rglob("*")):
        if not src_file.is_file():
            continue
        rel = src_file.relative_to(src_dir)
        target = dst_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = src_file.read_bytes()
        target.write_bytes(raw)
        try:
            target.chmod(stat.S_IREAD)
        except OSError:
            pass
        digests[rel.as_posix()] = _sha256_bytes(raw)
    return digests


def sync_managed_profile(
    hermes_home: Path,
    *,
    soul_template: Path,
    playbook_dir: Path | None = None,
) -> dict[str, Any]:
    """Atomically sync managed SOUL.md (with drift backup) and read-only playbooks into HERMES_HOME."""
    hermes_home.mkdir(parents=True, exist_ok=True)
    manifest_path = hermes_home / MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}

    template_text = soul_template.read_text(encoding="utf-8")
    template_hash = _sha256_bytes(template_text.encode("utf-8"))
    soul_path = hermes_home / "SOUL.md"

    drift_backup: str | None = None
    soul_changed = False
    if soul_path.exists():
        current_bytes = soul_path.read_bytes()
        current_hash = _sha256_bytes(current_bytes)
        last_managed_hash = manifest.get("soul_sha256")
        if current_hash != template_hash:
            if last_managed_hash and current_hash != last_managed_hash:
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                backup_path = hermes_home / f"SOUL.md.backup.{stamp}"
                backup_path.write_bytes(current_bytes)
                drift_backup = str(backup_path)
            _atomic_write_text(soul_path, template_text)
            soul_changed = True
    else:
        _atomic_write_text(soul_path, template_text)
        soul_changed = True

    playbook_changed = False
    playbook_digests = manifest.get("playbook_digests") or {}
    if playbook_dir is not None and playbook_dir.exists():
        incoming = {
            f.relative_to(playbook_dir).as_posix(): _sha256_bytes(f.read_bytes())
            for f in sorted(playbook_dir.rglob("*"))
            if f.is_file()
        }
        target_playbook = hermes_home / "managed-playbooks" / playbook_dir.name
        if incoming != playbook_digests or not target_playbook.exists():
            playbook_digests = _copy_readonly_tree(playbook_dir, target_playbook)
            playbook_changed = True

    updated_manifest = {
        "soul_sha256": template_hash,
        "playbook_digests": playbook_digests,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
    }
    _atomic_write_text(manifest_path, json.dumps(updated_manifest, ensure_ascii=False, indent=2))
    return {
        "soul_changed": soul_changed,
        "playbook_changed": playbook_changed,
        "needs_prompt_refresh": soul_changed or playbook_changed,
        "drift_backup": drift_backup,
        "soul_sha256": template_hash,
    }
