"""Run the pinned Hermes smoke tests in a fresh directory with loopback networking."""

import argparse
import os
import sys
import unittest
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True, help='Unpacked Hermes snapshot root')
    parser.add_argument('--run-dir', type=Path, required=True, help='New directory for the test and Hermes home')
    parser.add_argument('--backend-deps', type=Path, help='Backend site-packages available to runtime tests')
    parser.add_argument('--runtime', action='store_true', help='Run the numeric-table runtime tests')
    parser.add_argument('--real-samples', type=Path, help='Directory with the optional real PDF and layout samples')
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 14) or sys.prefix == sys.base_prefix:
        parser.error('Run with Python 3.14 from the isolated Hermes virtual environment')

    source = args.source.resolve()
    if not (source / 'run_agent.py').is_file() or not (source / 'uv.lock').is_file():
        parser.error('--source must point to the unpacked Hermes snapshot root')
    backend = Path(__file__).resolve().parents[1] / 'apps' / 'backend-python'
    backend_deps = args.backend_deps.resolve() if args.backend_deps else None
    samples = args.real_samples.resolve() if args.real_samples else None
    run_dir = args.run_dir.resolve()
    run_dir.mkdir(parents=True, exist_ok=False)
    hermes_home = run_dir / 'hermes-home'
    hermes_home.mkdir()
    (hermes_home / 'config.yaml').write_text(
        "tools:\n  tool_search:\n    enabled: 'off'\n"
        "model:\n  context_length: 65536\n"
        "memory:\n  memory_enabled: false\n  user_profile_enabled: false\n"
        "auxiliary:\n  background_review:\n    enabled: false\n",
        encoding='utf-8',
    )
    inherited = ('PATH', 'PATHEXT', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'LANG', 'LC_ALL')
    runtime_env = {name: os.environ[name] for name in inherited if name in os.environ}
    os.environ.clear()
    os.environ.update(runtime_env, HERMES_HOME=str(hermes_home), HERMES_DISABLE_LAZY_INSTALLS='1',
                      BAOXIAN_HERMES_SMOKE='1', HOME=str(run_dir), USERPROFILE=str(run_dir),
                      TEMP=str(run_dir), TMP=str(run_dir))
    if samples is not None:
        os.environ.update(NUMERIC_AGENT_EVAL_PDF_DIR=str(samples), NUMERIC_AGENT_EVAL_LAYOUT_DIR=str(samples))
    sys.dont_write_bytecode = True
    sys.path[:0] = [str(backend), str(source)]
    if backend_deps is not None:
        sys.path.append(str(backend_deps))
    os.chdir(run_dir)

    def loopback_only(event, args):
        if event == 'socket.getaddrinfo':
            host = args[0]
        elif event == 'socket.connect' and isinstance(args[1], tuple):
            host = args[1][0]
        else:
            return
        if host not in ('127.0.0.1', '::1', 'localhost', None):
            raise PermissionError(f'Hermes smoke test blocked a non-loopback connection to {host}')

    sys.addaudithook(loopback_only)
    print(f'Python {sys.version} from {sys.executable}', flush=True)
    print(f'Hermes source {source}', flush=True)
    pattern = 'test_agent_runtime.py' if args.runtime else 'test_hermes_host.py'
    tests = unittest.defaultTestLoader.discover(str(backend / 'tests'), pattern=pattern)
    result = unittest.TextTestRunner(verbosity=2).run(tests)
    for item in sorted(run_dir.rglob('*')):
        if item.is_file():
            print(f'Run file {item.relative_to(run_dir)}')
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
