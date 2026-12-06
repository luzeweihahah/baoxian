"""Launch an isolated pure-MCP Hermes Gateway (zero DB/MinIO/Redis credentials, no backend plugins)."""

import argparse
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys

REPO_NEW = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_NEW / "apps" / "backend-python"))

from baoxian_api.hermes_isolated_profile import (  # noqa: E402
    build_isolated_hermes_env,
    render_isolated_config_yaml,
    sync_managed_profile,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Hermes source directory")
    parser.add_argument("--deps", type=Path, default=None, help="Optional Hermes extra site-packages directory (e.g. ruamel.yaml)")
    parser.add_argument("--home", type=Path, required=True, help="Isolated HERMES_HOME directory")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback API server host")
    parser.add_argument("--port", type=int, default=8642, help="API server port")
    parser.add_argument("--api-key", default=os.environ.get("INSURANCE_GATEWAY_API_KEY", ""), help="Gateway API key")
    parser.add_argument("--mcp-base-url", default=os.environ.get("INSURANCE_MCP_BASE_URL", "http://127.0.0.1:3001"))
    parser.add_argument("--mcp-token", default=os.environ.get("INSURANCE_MCP_CLIENT_TOKEN", ""))
    parser.add_argument("--mcp-python", default=sys.executable, help="Python executable for the baoxian_api.insurance_mcp stdio subprocess")
    parser.add_argument("--model", default=None, help="Optional Hermes default model name")
    parser.add_argument("--model-provider", default=None, help="Optional Hermes model provider")
    parser.add_argument("--model-base-url", default=None, help="Optional OpenAI-compatible base URL")
    parser.add_argument("--crawl-enabled", action="store_true")
    parser.add_argument("--sync-only", action="store_true", help="Sync SOUL/config/playbooks without starting gateway")
    args = parser.parse_args()

    host = "127.0.0.1" if args.host == "localhost" else args.host
    if not ipaddress.ip_address(host).is_loopback:
        raise SystemExit("Isolated Hermes Gateway requires a loopback host")
    if not args.api_key or not args.mcp_token:
        raise SystemExit("--api-key and --mcp-token (or corresponding env vars) are required")

    home = args.home.expanduser().resolve()
    soul_template = REPO_NEW / "config" / "hermes-insurance" / "SOUL.md"
    playbook_dir = REPO_NEW / "config" / "hermes-insurance" / "skills" / "insurance-response-playbook"

    sync_result = sync_managed_profile(home, soul_template=soul_template, playbook_dir=playbook_dir)
    config_text = render_isolated_config_yaml(
        python_executable=args.mcp_python,
        mcp_base_url=args.mcp_base_url,
        mcp_client_token=args.mcp_token,
        crawl_enabled=args.crawl_enabled,
        mcp_pythonpath=str(REPO_NEW / "apps" / "backend-python"),
        model_default=args.model,
        model_provider=args.model_provider,
        model_base_url=args.model_base_url,
    )
    (home / "config.yaml").write_text(config_text, encoding="utf-8")

    env = build_isolated_hermes_env(
        os.environ,
        hermes_home=home,
        api_host=host,
        api_port=args.port,
        api_key=args.api_key,
    )
    py_paths = [str(args.source.resolve()), str(REPO_NEW / "apps" / "backend-python")]
    if args.deps is not None:
        py_paths.append(str(args.deps.resolve()))
    env["PYTHONPATH"] = os.pathsep.join(py_paths)

    if sync_result["needs_prompt_refresh"] and (home / "state.db").exists():
        subprocess.run(
            [sys.executable, "-m", "hermes_cli.main", "sessions", "refresh-prompts", "--json"],
            env=env,
            check=False,
        )

    if args.sync_only:
        print(json.dumps(sync_result, ensure_ascii=False))
        return 0

    proc = subprocess.run(
        [sys.executable, "-m", "hermes_cli.main", "gateway", "run", "--no-supervise"],
        env=env,
        check=False,
    )
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
