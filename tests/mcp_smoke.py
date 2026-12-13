"""Verify real stdio protocol, tool discovery and harmless environment call."""
import argparse
import asyncio
import json
import os
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

parser = argparse.ArgumentParser()
parser.add_argument("--plugin", required=True)
parser.add_argument("--report", required=True)
parser.add_argument("--library", default="", help="Optional disposable library for protocol roundtrip checks")
parser.add_argument("--native-library", default="", help="Optional active disposable library for native screenshot protocol checks")
args = parser.parse_args()

async def main():
    params = StdioServerParameters(command="powershell", args=["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(Path(args.plugin) / "server/launch.ps1")], env=dict(os.environ))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            tools = await session.list_tools()
            env = await session.call_tool("endnote_environment", {})
            assert not env.isError, env
            version = json.loads((Path(args.plugin) / "plugin.json").read_text(encoding="utf-8-sig"))["version"]
            assert env.structuredContent["plugin_version"] == version
            preview = next(t for t in tools.tools if t.name == "endnote_preview_import")
            assert preview.annotations.readOnlyHint
            result = {"server": init.serverInfo.model_dump(), "tool_count": len(tools.tools), "tools": [t.name for t in tools.tools], "environment": env.model_dump(mode="json")}
            if args.native_library:
                native = await session.call_tool("endnote_inspect_native", {"library": args.native_library})
                assert not native.isError, native
                assert any(c.type == "image" for c in native.content)
                assert native.structuredContent["native_open_verified"]
                result["native_screenshot_protocol"] = native.structuredContent
            if args.library:
                if Path(args.library).name != "EndNotePluginDemo.enl":
                    raise ValueError("MCP integration is restricted to EndNotePluginDemo.enl.")
                begin = await session.call_tool("endnote_begin_session", {"library": args.library})
                assert not begin.isError, begin
                content = begin.structuredContent
                sid = content["session"]
                rows = await session.call_tool("endnote_list_records", {"session": sid, "ids": [63]})
                assert not rows.isError, rows
                record = rows.structuredContent["records"][0]
                save = await session.call_tool("endnote_save_enrichment", {"session": sid, "updates": [{"id": 63, "doi": record["electronic_resource_number"], "translated_title": record["translated_title"]}]})
                assert not save.isError, save
                groups = await session.call_tool("endnote_list_groups", {"session": sid})
                assert not groups.isError and any(g["name"] == "汽车排放老化与毒性" for g in groups.structuredContent["groups"]), groups
                result["protocol_write_and_group_roundtrip"] = True
                result["disposable_session"] = sid
            Path(args.report).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({"tool_count": len(tools.tools), "environment_call_passed": True, "report": args.report}, ensure_ascii=False))

asyncio.run(main())
