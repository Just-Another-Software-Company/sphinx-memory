#!/usr/bin/env python3
"""sphinx-memory MCP server — cross-session entity memory.

Stdio JSON-RPC (protocol 2024-11-05). Talks directly to your sphinx
PostgreSQL graph via the sphinx module (no HTTP hop). Register it in your
OpenCode config (opencode.json) under mcp.servers, e.g. as "sphinx-mcp"
(see examples/opencode.json).

Env: SPHINX_DSN  PostgreSQL DSN for the entity graph (required in practice;
                the built-in default is a placeholder).
"""
import sys
import os
import json
import datetime as dt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sphinx  # noqa: E402

SERVER_INFO = {"name": "sphinx-mcp", "version": "1.0.0"}

CONF_ENUM = {"enum": ["operator", "session", "inferred"]}
SCOPE_ENUM = {"enum": ["global", "session"]}

TOOLS = [
    {
        "name": "record",
        "description": "Record one structured-English sentence into the sphinx "
                       "entity graph. Grammar: '<subj> <verb> <obj>' (verbs: "
                       "likes/owns/works at/lives in/manages/depends on/member "
                       "of), '<subj> is <value|a kind|digits>', '<subj> has "
                       "<key> <value>', 'my <kin> <name> ...'. Bare names "
                       "resolve to canonical entities first; ambiguous refs "
                       "are logged only, never auto-merged.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sentence": {"type": "string"},
                "confidence": {**CONF_ENUM,
                               "description": "default operator"},
                "scope": {**SCOPE_ENUM, "description": "default global"},
                "session_id": {"type": "string"},
                "as_of": {"type": "string",
                          "description": "ISO date YYYY-MM-DD"},
            },
            "required": ["sentence"],
        },
    },
    {
        "name": "record_batch",
        "description": "Record a file of sentences, one per line; '#' starts "
                       "a comment. Path must exist on the host running this "
                       "server.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "resolve",
        "description": "Resolve a reference to entity candidates (exact alias "
                       "> label/id > name-attr > fuzzy). Returns status: "
                       "found / ambiguous / not-found with matches.",
        "inputSchema": {
            "type": "object",
            "properties": {"ref": {"type": "string"}},
            "required": ["ref"],
        },
    },
    {
        "name": "profile",
        "description": "Compact readable profile block for one entity: "
                       "attributes with confidence/as_of/scope/staleness, "
                       "computed age from birth, bidirectional relations. "
                       "Use for on-demand mid-session lookups.",
        "inputSchema": {
            "type": "object",
            "properties": {"ref": {"type": "string"}},
            "required": ["ref"],
        },
    },
    {
        "name": "clarify",
        "description": "Write back a clarified reference: agent supplies the "
                       "answer sentence (e.g. the correct entity id or 'no "
                       "match, create person X'). Answer is required — this "
                       "tool never prompts interactively.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "answer": {"type": "string"},
            },
            "required": ["ref", "answer"],
        },
    },
    {
        "name": "topic",
        "description": "Create/replace a topic cluster: id, label, and the "
                       "entity ids that belong to it (used by boot_pack).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "label": {"type": "string"},
                "entities": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["id", "label", "entities"],
        },
    },
    {
        "name": "boot_pack",
        "description": "Assemble a topic's boot pack: profile blocks for every "
                       "entity in the topic, ready for session-start "
                       "injection. Unknown topics return the list of known "
                       "topics.",
        "inputSchema": {
            "type": "object",
            "properties": {"topic": {"type": "string"}},
            "required": ["topic"],
        },
    },
]

# --- dispatch ---


def _as_date(v):
    if not v:
        return None
    try:
        return dt.date.fromisoformat(v)
    except ValueError:
        raise ValueError(f"as_of must be YYYY-MM-DD, got {v!r}")


def call_tool(name, args):
    if name == "record":
        with sphinx.connect() as conn:
            return sphinx.record(
                conn, args["sentence"],
                confidence=args.get("confidence"),
                scope=args.get("scope"),
                session_id=args.get("session_id"),
                as_of=_as_date(args.get("as_of")))
    if name == "record_batch":
        path = args.get("path")
        if not path or not os.path.isfile(path):
            return {"error": f"path not found: {path!r}"}
        with sphinx.connect() as conn:
            return {"results": sphinx.record_batch(conn, path)}
    if name == "resolve":
        with sphinx.connect() as conn:
            r = sphinx.resolve(conn, args["ref"])
        if r.get("status") == "found":
            sphinx.note_resolve_hit(r["matches"][0][0])  # heat signal
        return r
    if name == "profile":
        with sphinx.connect() as conn:
            r = sphinx.resolve(conn, args["ref"])
            if r["status"] == "found":
                sphinx.note_resolve_hit(r["matches"][0][0])  # heat signal
                return {"ref": args["ref"],
                        "profile": sphinx.profile(conn, r["matches"][0][0])}
            if r["status"] == "ambiguous":
                return {"ref": args["ref"], "status": "ambiguous",
                        "matches": r["matches"],
                        "hint": "re-call profile with a more specific ref "
                                "(full name or entity id), or clarify"}
            return {"ref": args["ref"], "status": "not-found",
                    "hint": "use clarify to write back the correction"}
    if name == "clarify":
        with sphinx.connect() as conn:
            res = sphinx.clarify(conn, args["ref"], answer=args["answer"])
        if res.get("entity_id"):
            sphinx.note_resolve_hit(res["entity_id"])  # heat signal
        return res
    if name == "topic":
        with sphinx.connect() as conn:
            return {"result": sphinx.topic_set(conn, args["id"],
                                               args["label"],
                                               args["entities"])}
    if name == "boot_pack":
        with sphinx.connect() as conn:
            return {"pack": sphinx.boot_pack(conn, args["topic"])}
    return {"error": f"Unknown tool: {name}"}


def handle_rpc(line):
    try:
        msg = json.loads(line)
        msg_id = msg.get("id")
        method = msg.get("method")

        if method == "initialize":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg_id,
                    "result": {"tools": TOOLS}}
        if method == "tools/call":
            params = msg.get("params", {})
            res = call_tool(params.get("name"), params.get("arguments", {}))
            return {"jsonrpc": "2.0", "id": msg_id,
                    "result": {"content": [{"type": "text",
                                            "text": json.dumps(res)}]}}
        if method == "notifications/initialized":
            return None
        return {"jsonrpc": "2.0", "id": msg_id,
                "error": {"code": -32601,
                          "message": f"Method not found: {method}"}}
    except Exception as e:
        return {"jsonrpc": "2.0", "id": None,
                "error": {"code": -32703, "message": str(e)}}


def main():
    sys.stderr.write("sphinx MCP Server started\n")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        resp = handle_rpc(line)
        if resp:
            print(json.dumps(resp))
            sys.stdout.flush()


if __name__ == "__main__":
    main()