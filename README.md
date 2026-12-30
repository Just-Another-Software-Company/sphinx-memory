# Just Another Ai Memory (JAAM)

> **Public name:** Just Another Ai Memory (JAAM) · **Internal codename:** Sphinx — code identifiers (modules, CLI scripts, env vars, database name) keep the codename.

**Portable cross-session entity memory for AI agents.**

JAAM (Just Another Ai Memory) lets an AI coding agent remember *things* — people, places,
organizations, projects, pets, preferences — across sessions. You tell it
facts in structured English ("Alice works at Acme Corp.", "my child Alice is
14"); it parses them into a typed entity graph in PostgreSQL and reads the
graph (never the raw sentences) back when context is needed. Ambiguous
references are never guessed: the agent asks, and the answer is written back
as memory so it is never asked twice.

It ships as three cooperating pieces:

| Piece | What it does |
|---|---|
| **Python core** (`app/sphinx.py`) | sentence parser, entity-graph writer, resolve ladder, clarify loop, heat ranking, topics/boot packs, CLI |
| **MCP server** (`app/mcp_server.py`) | exposes the engine to any MCP client as `record` / `resolve` / `profile` / `clarify` / `topic` / `boot_pack` tools |
| **OpenCode plugin** (`opencode-plugin/sphinx-memory/`) | captures conversation automatically: gates every prompt into candidate sentences, injects a known-entities roster once per session, flushes buffers at turn end, sweeps at session deletion |

Everything runs on your own machine against your own PostgreSQL. No cloud
service, no telemetry.

## Features

- **Structured-English write path.** A small controlled grammar
  (`<subj> works at <org>`, `<subj> has <key> <value>`, `my <kin> <name> is
  <n>`, …) parsed by regex — no LLM required for the core write path.
  Unparseable sentences are still logged; nothing is lost.
- **Typed entity graph.** Five PostgreSQL tables: entities (with alias
  registry), sentences (append-only provenance log), attributes, relations,
  topics. Stable `type:slug` entity ids, never renamed.
- **Resolve ladder.** exact alias → label/id → name attribute → fuzzy, with
  `found` / `ambiguous` / `not-found` status. Ambiguity is surfaced, never
  auto-merged.
- **Clarify write-back.** When a reference is ambiguous or unknown, the
  agent asks once; the answer is persisted (sentence + alias/relation
  write-back) so the same question never recurs.
- **Trust tiers.** `operator` > `session` > `inferred`. Confidence adverbs
  ("definitely", "probably", "maybe") map to tiers automatically.
- **Heat ≠ trust.** A recency-decayed visibility score decides what gets
  injected into session context; it never changes an attribute's trust
  tier. Cold entities remain fully resolvable on demand.
- **Automatic capture (OpenCode).** A rule gate extracts candidate facts
  from prompts, an echo filter keeps only *new* details from assistant
  replies, per-session buffers survive crashes, and marathon sessions are
  rotated into bounded slabs.
- **Optional local-LLM sweep.** Session-end raw logs can be swept into the
  graph by a local [Ollama](https://ollama.com) server. Ollama is strictly
  optional — with no server reachable, capture, retrieval, buffers, gate and
  boot packs all keep working and logs stay pending for a later pass.
- **Boot packs.** Group entities into topics; inject one compact block at
  session start instead of replaying history.
- **Seed intake.** An interactive questionnaire walks seven sections
  (identity, family, household, work, hobbies, preferences) and records the
  answers through the same grammar.

## Architecture overview

```
                      ┌────────────────────────── OpenCode ──────────────────────────┐
 prompts ──► plugin ──┤ prompt hook:  gate.py --gate --raw        (rule extraction)  │
                      │ context hook: gate.py --boot-pack         (roster injection) │
                      │ idle/step:    gate.py --flush             (buffer → graph)   │
                      │ deleted:      gate.py --sweep             (optional Ollama)  │
                      └───────────────────────────────┬──────────────────────────────┘
                                                      │ subprocess
                                                      ▼
        ┌─────────────── app/gate.py ────────────────────────────────┐
        │  rule gate → ~/.sphinx|SPHINX_HOME/buffer/<sid>.jsonl      │
        │  raw log  → $SPHINX_HOME/raw/<sid>.log  (+ echo filter)    │
        │  rotation → slab files → optional Ollama sweep             │
        └──────────────────────────────┬─────────────────────────────┘
                                       │ sphinx.record(...)
                                       ▼
        ┌─────────────── app/sphinx.py ──────────────────────────────┐
        │  parse_sentence → dedupe → entities/attributes/relations   │
        │  resolve ladder, clarify write-back, heat, topics          │
        └──────────────────────────────┬─────────────────────────────┘
                                       │ psycopg (SPHINX_DSN)
                                       ▼
                        PostgreSQL (5-table graph)
                                       ▲
                                       │ stdio JSON-RPC
                      ┌────────────────┴────────────────┐
                      │  app/mcp_server.py  ("sphinx-mcp") │
                      └────────────────────────────────┘
```

The sentence log is the audit trail; the entity graph is the read model.
Sessions read the graph, not the sentences — unless a reference is
ambiguous or stale, in which case the clarify loop engages.

## Quickstart

```sh
# 0. prerequisites: Python 3.10+, PostgreSQL 14+, psycopg v3
pip install "psycopg>=3.1"          # or: pip install .

# 1. point at your database (default is a placeholder — set this!)
export SPHINX_DSN="postgresql://USER:PASSWORD@localhost:5432/sphinx"

# 2. create the database + schema
python3 app/apply_schema.py         # creates db via SPHINX_BASE_DSN if needed

# 3. write and read a fact
python3 app/sphinx.py record "Alice works at Acme Corp."
python3 app/sphinx.py resolve alice

# 4. optional: seed intake, examples, tests
python3 app/questionnaire.py
python3 app/sphinx.py record-batch examples/sentences.txt
python3 tests/test_parse.py         # hermetic; no database needed
```

Then wire it into OpenCode (MCP server + plugin) — see
[INSTALL.md](INSTALL.md) and [examples/opencode.json](examples/opencode.json).

## Configuration

All configuration is via environment variables. Nothing is written outside
`$SPHINX_HOME` and your database.

| Env var | Used by | Default | Purpose |
|---|---|---|---|
| `SPHINX_DSN` | core, gate, MCP server | `postgresql://USER:PASSWORD@localhost:5432/sphinx` (placeholder) | PostgreSQL DSN of the entity graph. **Set this to your own database.** |
| `SPHINX_BASE_DSN` | `apply_schema.py` | `postgresql://USER:PASSWORD@localhost:5432/postgres` (placeholder) | Bootstrap DSN used only to `CREATE DATABASE sphinx` if it does not exist. |
| `SPHINX_HOME` | core, gate, plugin | `~/.sphinx` | State directory: resolve-hit counters (`resolve_hits.json`), capture buffers (`buffer/`), raw logs (`raw/`), plugin log (`plugin.log`). |
| `SPHINX_GATE` | OpenCode plugin | `<repo>/app/gate.py` (resolved relative to the plugin) | Path to `gate.py`. Needed only when the plugin directory lives outside the checkout. |
| `SPHINX_PYTHON` | OpenCode plugin | `python3` | Python binary used to run `gate.py`. |
| `SPHINX_OLLAMA_URL` | gate sweep/rotation | `http://127.0.0.1:11434` | Local Ollama server. Accepts the base URL or the full `/api/generate` endpoint. **Optional** — rotation/sweep are skipped silently when unreachable. |
| `SPHINX_OLLAMA_MODEL` | gate sweep/rotation | `qwen2.5-coder:3b` | Model used for the optional raw-log sweep. |
| `SPHINX_TEST_DSN` | tests | *(unset)* | Optional DSN of a scratch database with the schema applied; enables the rollback-only integration test. Never required. |

## Privacy statement

- **This repository ships code and schema only.** No personal data, no
  databases, no dumps. Every example in `examples/` and in the docs uses
  synthetic names (Alice, Bob, Acme Corp, Springfield).
- **All memory data stays under your control**: the entity graph lives in
  *your* PostgreSQL instance; capture buffers, raw logs and the plugin log
  live in *your* `$SPHINX_HOME` (gitignored).
- **No telemetry, no phone-home.** The only network calls are to your own
  database and — if you choose to enable it — to a local Ollama server on
  your own machine.
- **The LLM sweep is optional and local.** Without Ollama, nothing leaves
  the rule gate; with it, processing still happens against `localhost`.

## Repository layout

```
sphinx-memory/
├── app/                    # engine: sphinx.py, gate.py, mcp_server.py,
│                           # questionnaire.py, schema.sql, apply_schema.py
├── opencode-plugin/
│   └── sphinx-memory/      # OpenCode plugin (index.js)
├── examples/               # synthetic sentences + sample opencode.json
├── tests/                  # hermetic tests (parse / resolve / dedupe)
├── README.md  INSTALL.md  DESIGN.md  CHANGELOG.md  LICENSE
└── pyproject.toml
```

## Documentation

- [INSTALL.md](INSTALL.md) — prerequisites, database setup, OpenCode
  registration, plugin install, verification.
- [DESIGN.md](DESIGN.md) — architecture, data model, sentence grammar,
  trust tiers, heat, plugin event model, MCP tools.
- [CHANGELOG.md](CHANGELOG.md) — release history.

## License

MIT — see [LICENSE](LICENSE).
