# Installing sphinx-memory

## Prerequisites

| Requirement | Version | Needed for |
|---|---|---|
| Python | 3.10+ | core engine, gate, MCP server, questionnaire |
| PostgreSQL | 14+ | the entity graph (required) |
| psycopg | 3.1+ (`pip install "psycopg>=3.1"`) | Python↔PostgreSQL driver |
| Node.js | 18+ | the OpenCode plugin (only if you use OpenCode) |
| Ollama | any recent | **optional** — local-LLM raw-log sweep only |

The OpenCode plugin additionally assumes you run
[OpenCode](https://opencode.ai) and have a config file
(`~/.config/opencode/opencode.json` globally, or `.opencode/opencode.json`
per project).

## 1. Get the code

Clone (or copy) this repository somewhere on the host that runs OpenCode,
e.g. `~/src/sphinx-memory`. All commands below assume that checkout is your
working directory.

## 2. Install the Python dependency

```sh
pip install "psycopg>=3.1"
# or install the project metadata:
pip install .
```

Installing the project also provides console scripts (`sphinx`,
`sphinx-questionnaire`, `sphinx-gate`) if you prefer them over
`python3 app/sphinx.py ...`.

## 3. Database

Pick **one** of these:

**A. Let the applier create it (recommended).** Point `SPHINX_BASE_DSN` at
any database you may connect to (commonly `postgres` on the same server),
and `SPHINX_DSN` at the database you want sphinx-memory to use:

```sh
export SPHINX_BASE_DSN="postgresql://USER:PASSWORD@localhost:5432/postgres"
export SPHINX_DSN="postgresql://USER:PASSWORD@localhost:5432/sphinx"
python3 app/apply_schema.py
```

`apply_schema.py` creates the `sphinx` database if missing, applies
`app/schema.sql`, then prints the tables and indexes it found. Expected
ending output:

```
tables (5): ['attributes', 'entities', 'relations', 'sentences', 'topics']
...
OK: all five sphinx tables present
```

**B. Create it yourself.**

```sh
createdb sphinx                      # or: psql -c 'CREATE DATABASE sphinx'
psql "$SPHINX_DSN" -f app/schema.sql
```

> **Keep `SPHINX_DSN` exported** for every sphinx-memory command below —
> the built-in default is a neutral placeholder and will not connect
> anywhere. If you installed the console scripts, put the export in your
> shell profile or in the OpenCode config (next section).

## 4. Smoke-test the engine

```sh
export SPHINX_DSN="postgresql://USER:PASSWORD@localhost:5432/sphinx"

python3 app/sphinx.py record "Alice works at Acme Corp."
python3 app/sphinx.py resolve alice        # -> found, prints a profile block

python3 app/sphinx.py record-batch examples/sentences.txt
python3 app/sphinx.py topic demo "Demo topic" alice bob
python3 app/sphinx.py boot-pack demo       # compact boot-pack block
```

Optional seed intake (interactive walk, or `--emit` for a file-based walk):

```sh
python3 app/questionnaire.py
```

## 5. Register with OpenCode

Edit your OpenCode config. Two entries are involved: the **MCP server**
(read/write tools for the agent) and the **plugin** (automatic capture +
roster injection). A complete annotated example lives in
[examples/opencode.json](examples/opencode.json).

```json
{
  "$schema": "https://opencode.ai/config.json",
  "plugin": [
    "./plugins/sphinx-memory"
  ],
  "mcp": {
    "servers": {
      "sphinx-mcp": {
        "type": "local",
        "command": [
          "python3",
          "/absolute/path/to/sphinx-memory/app/mcp_server.py"
        ],
        "environment": {
          "SPHINX_DSN": "postgresql://USER:PASSWORD@localhost:5432/sphinx",
          "SPHINX_HOME": "/absolute/path/to/state-dir"
        }
      }
    }
  }
}
```

Notes:

- `mcp.servers` key name (`"sphinx-mcp"`) is what the agent sees; the
  plugin's roster text refers to these tools by name.
- The MCP server needs `SPHINX_DSN` in its `environment` (it does not read
  your shell profile).
- `SPHINX_HOME` is optional; default is `~/.sphinx`.

## 6. Install the plugin

Copy the plugin directory into your OpenCode plugins folder:

```sh
mkdir -p ~/.config/opencode/plugins
cp -r /absolute/path/to/sphinx-memory/opencode-plugin/sphinx-memory \
      ~/.config/opencode/plugins/
```

(per-project: `.opencode/plugins/sphinx-memory` instead; then the `"plugin"`
entry `"./plugins/sphinx-memory"` resolves relative to the project config).

The plugin resolves its helper script `gate.py` in this order:

1. `$SPHINX_GATE` if set (absolute path to `app/gate.py`);
2. otherwise `<plugin-dir>/../../app/gate.py` — i.e. the `app/` folder of
   the checkout the plugin was copied from.

If you copied the plugin *outside* the checkout, export `SPHINX_GATE`
before starting OpenCode:

```sh
export SPHINX_GATE="/absolute/path/to/sphinx-memory/app/gate.py"
export SPHINX_HOME="$HOME/.sphinx"        # optional, default shown
export SPHINX_PYTHON="python3"            # optional, default shown
```

The plugin log lands in `$SPHINX_HOME/plugin.log`.

## 7. Optional: Ollama (local-LLM sweep)

The sweep pass turns raw session logs into `inferred`-tier facts using a
local model. It is **optional**: with no server reachable, capture, gate,
buffers, flush, retrieval and boot packs all keep working, and raw logs
simply accumulate for a later pass.

```sh
# install Ollama (https://ollama.com), then:
ollama pull qwen2.5-coder:3b

export SPHINX_OLLAMA_URL="http://127.0.0.1:11434"   # default
export SPHINX_OLLAMA_MODEL="qwen2.5-coder:3b"      # default
```

`SPHINX_OLLAMA_URL` accepts either the base URL or the full
`/api/generate` endpoint. Reachability is probed before every rotation /
sweep / catch-up pass; when unreachable, those passes no-op silently.

## 8. Verify the installation

1. **Engine**: the step-4 smoke test above records and resolves a fact.
2. **Tests** (hermetic, no database touched):
   ```sh
   python3 tests/test_parse.py && python3 tests/test_resolve.py && python3 tests/test_dedupe.py
   # or, if you have pytest: pytest
   ```
3. **Plugin**: start OpenCode, send any prompt, then check
   `$SPHINX_HOME/plugin.log` for lines like:
   ```
   [...] active: boot pack on first prompt (context hook), gate per prompt, ...
   [...] gate: {"buffered": 0}
   [...] flush sid=...: {...}
   ```
   A `warning: gate.py not found at ...` line means `SPHINX_GATE` needs
   setting (step 6).
4. **MCP**: in OpenCode, ask the agent to list available tools — the
   `sphinx-mcp` server should expose `record`, `record_batch`, `resolve`,
   `profile`, `clarify`, `topic`, `boot_pack`.

## Uninstall

1. Remove the `"plugin"` entry and the `mcp.servers` entry from your
   OpenCode config; delete the copied plugin directory.
2. Optionally drop the database (`dropdb sphinx`) and remove `$SPHINX_HOME`
   (buffers, raw logs, resolve-hit counters, plugin log).
