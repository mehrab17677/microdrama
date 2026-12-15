"""Inspect VOSU through its MCP server: the tool list and free model information. Needs a stored sign-in (scripts/vosu_login.py).

    python -m scripts.vosu_check --out DIR                                   # tools/list -> DIR/vosu_tools.json, prints names
    python -m scripts.vosu_check --out DIR --call model_options --args '{...}'   # one free tool call -> DIR/vosu_<tool>.json

Tools that create or spend (generate, upscale, run, publish, ...) are refused unless --yes-spend is given.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SPENDING_WORDS = ("generate", "upscale", "run", "create", "publish", "schedule", "upload", "delete", "edit")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--call", help="tool name to call")
    parser.add_argument("--args", default="{}", help="tool arguments as JSON")
    parser.add_argument("--yes-spend", action="store_true", help="allow a tool that creates or spends")
    a = parser.parse_args(argv)

    from app.vendors import vosu

    a.out.mkdir(parents=True, exist_ok=True)
    if not a.call:
        tools = vosu.list_tools()
        (a.out / "vosu_tools.json").write_text(json.dumps(tools, indent=2, ensure_ascii=False))
        for t in tools:
            props = sorted(((t.get("inputSchema") or {}).get("properties") or {}).keys())
            print(f"{t.get('name')}: {', '.join(props)}")
        print(f"{len(tools)} tools -> {a.out / 'vosu_tools.json'}")
        return 0
    if any(w in a.call.lower() for w in SPENDING_WORDS) and not a.yes_spend:
        print(f"{a.call} may create or spend credit: pass --yes-spend only with the owner's go-ahead", file=sys.stderr)
        return 2
    result = vosu.call_tool(a.call, json.loads(a.args))
    path = a.out / f"vosu_{a.call}.json"
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False))
    print(f"{a.call} -> {path} ({len(json.dumps(result))} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
