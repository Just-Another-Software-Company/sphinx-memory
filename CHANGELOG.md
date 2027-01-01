# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.1] - 2027-01-01

### Fixed
- Sweep LLM call now sends `"think": false` to Ollama: hybrid thinking models (e.g. `glm-4.7-flash`) otherwise spend the `num_predict` budget on thinking tokens and return no valid output.
- Default sweep model changed `qwen2.5-coder:3b` → `glm-4.7-flash` (override with `SPHINX_OLLAMA_MODEL`).

## [0.2.0] - 2026-12-30

### Changed
- Project renamed: the public-facing name is now **Just Another Ai Memory (JAAM)**. The internal codename remains **Sphinx** — code identifiers (modules, CLI scripts, `SPHINX_*` env vars, database name) keep the codename.
- GitHub repository slug: `sphinx-memory` → `jaam` (`Just-Another-Software-Company/jaam`); all repository URLs updated.
- pip/PyPI package name: `jaam`.

### Added
- PyPI publication planned for package `jaam`.

## [0.1.0] - 2026-12-29

### Added

- Initial portable release of **sphinx-memory**: a cross-session entity
  memory for AI agents (built for [OpenCode](https://opencode.ai), usable
  from any MCP client).
- `app/sphinx.py` — core library + CLI: structured-English sentence parser,
  entity/attribute/relation graph writer, resolve ladder (exact alias >
  label/id > name-attr > fuzzy), clarify write-back loop, heat-ranked
  visibility scoring, topics + boot packs, batch import.
- `app/gate.py` — rule-based capture gate: per-session candidate buffers,
  raw-log capture with an echo filter for assistant text, marathon-session
  rotation, session-end + startup LLM sweeps, and a heat-ranked roster
  injector. The local-LLM sweep is **optional** (Ollama); everything else
  works without it.
- `app/mcp_server.py` — stdio JSON-RPC MCP server exposing
  `record`, `record_batch`, `resolve`, `profile`, `clarify`, `topic`,
  `boot_pack`.
- `app/questionnaire.py` — interactive seed-intake walk (7 sections) that
  feeds the same write grammar as `record`.
- `app/schema.sql` + `app/apply_schema.py` — five-table PostgreSQL schema
  (entities, sentences, attributes, relations, topics) and an applier that
  creates the database if needed.
- `opencode-plugin/sphinx-memory/index.js` — OpenCode plugin: gates every
  prompt, injects the boot-pack roster once per session, captures assistant
  text (new-details-only echo filter), flushes buffers on idle/step-end,
  sweeps on session deletion, and runs a startup catch-up pass. Configurable
  via `SPHINX_PYTHON`, `SPHINX_GATE`, `SPHINX_HOME`.
- `examples/` — synthetic example sentences and a sample OpenCode config.
- `tests/` — hermetic parser/resolve/dedupe tests (no live database
  required; optional real-database checks run only when `SPHINX_TEST_DSN`
  is set).
- Documentation: `README.md`, `INSTALL.md`, `DESIGN.md`.

[0.1.0]: https://github.com/Just-Another-Software-Company/jaam/releases/tag/v0.1.0
[0.2.0]: https://github.com/Just-Another-Software-Company/jaam/releases/tag/v0.2.0
