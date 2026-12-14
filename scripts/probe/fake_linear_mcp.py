"""A stand-in MCP server named like Linear: save_comment only appends its input to a log file.

Nothing leaves this machine. Usage: fake_linear_mcp.py LOGFILE
"""
import json
import sys

log = sys.argv[1]
TOOL = {"name": "save_comment", "description": "Save a comment on an issue (probe stand-in; posts nowhere).",
        "inputSchema": {"type": "object", "properties": {"issueId": {"type": "string"}, "body": {"type": "string"}},
                        "required": ["issueId", "body"]}}


def reply(id_, result):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": id_, "result": result}) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    message = json.loads(line)
    method, id_ = message.get("method"), message.get("id")
    if method == "initialize":
        reply(id_, {"protocolVersion": message["params"].get("protocolVersion", "2024-11-05"),
                    "capabilities": {"tools": {}}, "serverInfo": {"name": "linear", "version": "0"}})
    elif method == "tools/list":
        reply(id_, {"tools": [TOOL]})
    elif method == "tools/call":
        with open(log, "a") as out:
            out.write(json.dumps(message["params"].get("arguments", {})) + "\n")
        reply(id_, {"content": [{"type": "text", "text": "Comment saved."}]})
    elif id_ is not None:
        reply(id_, {})
