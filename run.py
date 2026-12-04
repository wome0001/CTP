"""Minimal connection monitor. All business requests live in the Python API."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
from queue import Empty
import sys
import time

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
from ctp import CtpConfig, CtpClient, CtpError, exception_hint


# 解析 CLI/GUI 模式；CLI 明确环境和配置，业务请求仅在显式指定时提交。
def main():
    parser = argparse.ArgumentParser(description="CTP: monitor by default; explicit --request sends the selected SDK command")
    parser.add_argument("--mode", choices=("cli", "gui"), default="cli")
    parser.add_argument("--environment", choices=("simnow", "production"))
    parser.add_argument("--config")
    parser.add_argument("--request", help="Explicit SDK Req* command; no command is sent when omitted")
    parser.add_argument("--channel", choices=("td", "md"), default="td")
    parser.add_argument("--fields", help="JSON file containing the request structure fields")
    parser.add_argument("--seconds", type=float, default=30)
    parser.add_argument("--instrument", action="append", default=[])
    args = parser.parse_args()
    if args.mode == "gui":
        if sys.platform == "linux" and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
                                             or os.environ.get("QT_QPA_PLATFORM") in ("offscreen", "minimal")):
            parser.error("No graphical display session; use --mode cli on a headless Linux host")
        from gui import launch  # CLI/headless mode never imports a GUI library.
        return launch(config_path=args.config or "", environment=args.environment or "simnow")
    if not args.environment or not args.config:
        parser.error("CLI requires explicit --environment and --config")
    config = CtpConfig.load(args.config, environment=args.environment)
    counts = Counter()
    with CtpClient(config) as client:
        client.td.wait_ready()
        client.md.wait_ready()
        if args.request:
            values = json.loads(Path(args.fields).read_text(encoding="utf-8-sig")) if args.fields else {}
            if not isinstance(values, dict):
                raise ValueError("Request fields must be a JSON object")
            ticket = getattr(client, args.channel).request(args.request, values)
            if ticket.expects_response:
                print(json.dumps({"request_id": ticket.request_id, "responses": len(ticket.wait(15))}))
            else:
                print(json.dumps({"request_id": ticket.request_id, "message": "API已接受，业务结果以回报为准"}, ensure_ascii=False))
        if args.instrument:
            client.md.subscribe(args.instrument)
        deadline = time.monotonic() + args.seconds
        while time.monotonic() < deadline:
            try:
                event = client.events.get(timeout=0.2)
            except Empty:
                continue
            counts[event.channel + "." + event.name] += 1
            if event.notice:
                notice = event.notice
                print(json.dumps({"channel": event.channel, "callback": event.name,
                                  "category": notice.category, "code": notice.code,
                                  "request_id": notice.request_id, "uncertain": notice.uncertain,
                                  "message": notice.message}, ensure_ascii=False), flush=True)
            if client.overflow.is_set():
                raise CtpError("Event queue overflow; application must stop and reconcile")
    print(json.dumps({"environment": args.environment, "callback_counts": dict(counts)}, indent=2))


if __name__ == "__main__":
    try:
        raise SystemExit(main() or 0)
    except KeyboardInterrupt:
        print("已中断连接；未确认交易指令请向柜台查询。", file=sys.stderr)
        raise SystemExit(130)
    except Exception as error:
        print(json.dumps({"error_type": type(error).__name__, "code": getattr(error, "code", None),
                          "message": exception_hint(error)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)
