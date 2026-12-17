"""Read only the specified local Codex session's usage counters. Never copy transcript text."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
from uuid import UUID

FIELDS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens",
          "reasoning_output_tokens", "total_tokens")


def measure(path, session_id, dispatch=None, turn=None, *, agent=None, root_turn=None):
    seen = set()
    by_model = Counter()
    usage = Counter()
    completed = set()
    turns = set()
    matched = dispatch is None
    start = end = None
    last = {}
    effort = tier = None
    actual_agent = None
    with path.open("rb") as stream:
        for line in stream:
            if not line.endswith(b"\n"):
                continue  # active writer
            if dispatch and not matched and b'"role":"user"' in line[:320]:
                matched = dispatch.encode("utf8") in line
            if not any(t in line[:180] for t in (b'session_meta', b'token_usage_record', b'task_complete',
                                                 b'turn_context', b'thread_settings_applied')):
                continue
            record = json.loads(line)
            p = record["payload"]
            kind = record["type"]
            if kind == "session_meta":
                actual_agent = p.get("agent_path")
                if p.get("id") != session_id or (agent and agent != actual_agent):
                    raise ValueError("会话或 worker 路径不匹配")
                continue
            if kind == "event_msg" and p.get("type") == "thread_settings_applied":
                tier = p.get("thread_settings", {}).get("service_tier", tier)
            if turn and p.get("turn_id") != turn:
                continue
            if kind == "turn_context":
                effort = p.get("effort", effort)
            if kind == "event_msg" and p.get("type") == "task_complete":
                completed.add(p["turn_id"])
            # Native worker threads use their parent's session_id. Each thread has its own counters.
            if kind != "token_usage_record" or p.get("thread_id",p.get("session_id")) != session_id:
                continue
            if root_turn and p.get('root_turn_id')!=root_turn:
                raise ValueError('独立 worker 存在其他任务的调用，请指定当前任务对应的 turn')
            if p["response_id"] in seen:
                continue
            seen.add(p["response_id"])
            turns.add(p["turn_id"])
            by_model[p["model"]] += 1
            start = start or record["timestamp"]
            end = record["timestamp"]
            usage.update({k: p["usage"].get(k, 0) for k in FIELDS})
            last = p["turn_token_usage" if turn else "thread_token_usage"]
    if not matched or not seen:
        raise ValueError("未命中指定派工或未发现逐次用量记录")
    check = all(usage[k] == last.get(k, 0) for k in FIELDS)
    if not check:
        raise ValueError(f"逐次合计与会话计数不一致。逐次 {dict(usage)}，会话 {last}")
    if usage["total_tokens"] != usage["input_tokens"] + usage["output_tokens"]:
        raise ValueError("请检查此版本的计量口径")
    uncached = usage["input_tokens"] - usage["cached_input_tokens"]
    return dict(session=session_id, agent=actual_agent, dispatch=dispatch, turn=turn, model_calls=dict(by_model),
                effort=effort, service_tier=tier, first_record=start, last_record=end,
                turns=len(turns), completed=turns <= completed, counters_match=check, **usage,
                uncached_input_tokens=uncached, uncached_input_plus_output=uncached + usage["output_tokens"],
                input_cache_pct=round(usage["cached_input_tokens"]*100/max(1, usage["input_tokens"]), 2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", type=UUID, required=True)
    parser.add_argument("--turn", type=UUID)
    parser.add_argument("--dispatch")
    parser.add_argument("--agent", help="Expected native worker path, such as /root/example")
    parser.add_argument("--root-turn", type=UUID, help="Owning request for a single-task worker")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    root = Path(os.environ.get("CODEX_HOME", Path.home()/".codex"))/"sessions"
    paths = list(root.rglob(f"rollout-*-{args.session}.jsonl"))
    if len(paths) != 1:
        parser.error("本机 session 日志不唯一或不存在")
    result = measure(paths[0], str(args.session), args.dispatch, str(args.turn) if args.turn else None,
                     agent=args.agent, root_turn=str(args.root_turn) if args.root_turn else None)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        args.out.parent.mkdir(exist_ok=True, parents=True)
        args.out.write_text(text + "\n", encoding="utf8")
    print(text)


if __name__ == "__main__":
    main()
