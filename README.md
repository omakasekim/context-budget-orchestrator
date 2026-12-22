<p align="center">
  <strong>English</strong> | <a href="README.ko.md">한국어</a> | <a href="README.zh.md">中文</a> | <a href="README.es.md">Español</a>
</p>

# context-budget-orchestrator

[![Version 3.5](https://img.shields.io/badge/Version-3.5%20Universal-06B6D4?style=for-the-badge)](scripts/budget_engine.py)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B%20Stdlib%20Only-3B82F6?style=for-the-badge)](scripts/budget_engine.py)
[![Multi-Harness](https://img.shields.io/badge/Harnesses-Claude%20%7C%20Gemini%20%7C%20Codex%20%7C%20Copilot%20%7C%20OpenClaw%20%7C%20OpenCode%20%7C%20DeepSeek%20%7C%20Grok-10B981?style=for-the-badge)](references/HOOKS.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-8B5CF6?style=for-the-badge)](LICENSE)

A **zero-dependency, zero-bloat, universal AI Orchestrator Skill** built to handle complex software engineering and research projects lasting **minutes to hours** across **Claude Code, Gemini CLI, OpenAI Codex CLI, GitHub Copilot CLI, OpenClaw, OpenCode, DeepSeek Harness (`dsh`), and xAI Grok CLI**.

## Six Pillars — Zero Bloat

Most GitHub orchestrator skills either bloat your system prompt with 600+ lines of prose or only solve one narrow problem. `context-budget-orchestrator` keeps `SKILL.md` razor-lean (~100 lines) while backing it with a single Python 3.9+ stdlib engine covering every stage of autonomous work:

1. **Research & Organize Information (`memory`)** — Store structured research notes, sources, tags, architectural decisions (`record-decision`), and dead ends inside a canonical typed graph (`.agent_state/context_graph.json`) linked to tasks and files.
2. **Write & Execute Verified Code (`exec-task` + `compress-output`)** — Execute builds and tests with automatic 70–95% noisy-log compression and graph execution receipts so verbose stack traces never rot the context window.
3. **Delegate to Specialized Subagents (`delegate` + `lease`)** — Generate token-budgeted briefs for `researcher`, `architect`, `implementer`, `reviewer`, and `verifier` roles with atomic TTL file-conflict locks and ready-to-run dispatch commands across all 8 harnesses.
4. **Long-Horizon Graph Memory (`context_graph.json` + `query-graph` + `resume-context`)** — Traverse upstream dependencies to load **only the pruned relevant subgraph** (under an optional `--token-budget` cap) plus git drift detection and epoch counters across hours-long multi-session work.
5. **Work with Extensive Skill Libraries (`discover-skills`)** — Scan all installed CLI skill directories using **YAML frontmatter metadata only** to route to the exact 1–2 needed companion skills without loading 40 full skill files into context.
6. **Proactive Context-Budget Safety (`inspect-session` + `auto-plan` + `gate-check` + `verify-handoff`)** — Extracts exact provider `usage` tokens from JSONL transcripts, flags edit thrash loops & tool bloat, auto-discovers Python/JS/TS import DAGs into file-disjoint `parallel_waves`, enforces a **68% safe ceiling**, and verifies AST syntax/tests before any handoff.
7. **Built-In Defensive Security & Code Audit Engine (`audit`)** — Modular zero-dependency static scanner across **30 CWE vulnerability & misconfiguration classes** + custom JSON rules (`--rules-file`), **OpenAPI contract security audit** (`openapi`), **natural-language scope** (`--scope-nl`), **SHA-256 finding deduplication**, **baseline diffing & `--retest-new` regression gate**, **compliance crosswalk** (OWASP Top 10:2021, PCI-DSS v4.0, SOC 2 CC, ISO 27001:2022), **7-Question Triage Gate**, **secret/PII redaction**, and **6 export formats** (`json`, `sarif`, `html`, `junit`, `csv`, `md`).
8. **Ground-Truth Agent Verification & Referee Kernel (`verify`)** — Never trust an agent's self-reported "done": adjudicates claims from real git ancestry (`shipped` — exit `0` `SHIPPED` / exit `1` `NOT_SHIPPED`), catches hollow `assert True` tests, skipped assertions & doc-only code claims (`commit-audit`), detects silent spin/oscillation loops from real workspace deltas (`liveness` — `MOVING` vs `STALLED`), arbitrates multi-agent file & shipped-dependency locks (`arbitrate` — `GRANTED` vs `REFUSED`), and queues unresolved blockers for humans (`escalate`).
9. **Automatic Interactive Checkbox Feature Selector (`configure`)** — Launches automatically on interactive install and on first prompt in any workspace so users can choose exactly which modules to enable using **`↑`/`↓` arrow keys** (or `j`/`k`), **`Space`** to toggle `[✓]`/`[ ]`, **`a`/`n`/`d`** (all/none/defaults), and **`Enter`** to confirm (`q`/`Esc` cancel), with built-in presets (`minimal`, `standard`, `security`, `full`) and an automatic multi-select schema fallback for chat-based CLIs without raw TTY.

## What is New in 3.5.0

- `inspect-session` and the hook adapter stream JSONL transcripts line by line and only run the whole-file token estimate when a transcript has no structured records. On a 56 MB Claude Code transcript the `PreToolUse` hook went from 1.38 s and 786 MB RSS to 0.23 s and 38 MB, same reported usage.
- Claude Code tool results (which arrive inside `user` messages) now count as tool output, so the noisy-tool-output alert can fire. Before, tool output always read 0%.
- Edit-thrash detection counts edit tools (`Edit`, `Write`, `MultiEdit`, `replace`, `write_file`, `apply_patch`, ...), not every tool call that names a file, so reading a file four times no longer triggers it.
- Image blocks are charged a fixed 1,600-token estimate instead of the size of their base64 data, and thinking-block signatures are no longer counted as text.

See [CHANGELOG.md](CHANGELOG.md).

## Supported Harnesses & Models

| Harness | Global Skill Path (wired by `install.sh`) | Native Telemetry / Dispatch |
| --- | --- | --- |
| **Claude Code** | `~/.claude/skills/context-budget-orchestrator` | Exact JSONL `usage`, `PreToolUse` hook, `claude -p` |
| **Gemini CLI** | `~/.gemini/skills/context-budget-orchestrator` | `usageMetadata`, `BeforeTool` hook, `gemini -p` |
| **OpenAI Codex CLI** | `~/.agents/skills/context-budget-orchestrator` | `total_tokens`, `AGENTS.md`, `codex exec` |
| **GitHub Copilot CLI** | `~/.copilot/skills/context-budget-orchestrator` | `/skills reload`, `.github/skills/`, `gh copilot -p` |
| **OpenCode** | `~/.config/opencode/skills/context-budget-orchestrator` | Provider-prefixed models (`provider/model`), `opencode run` |
| **OpenClaw** | `~/.openclaw/skills/context-budget-orchestrator` | `~/.openclaw/sessions`, `openclaw agent run` |
| **DeepSeek Harness (`dsh`)** | `~/.agents/skills/context-budget-orchestrator` | `deepseek-v4` (1M), `v3`/`r1`, `DEEPSEEK_SESSION`, `dsh run` |
| **xAI Grok CLI** | `~/.agents/skills/context-budget-orchestrator` | `grok-4` (256K), `grok-code-fast`, `GROK_SESSION`, `grok -p` |
| **Hermes Agent & Antigravity** | `~/.hermes/skills/` · `~/.gemini/config/skills/` | Auto-wired by both `install.sh` and Windows `install.ps1` |

## 1-Command Installation

```bash
git clone https://github.com/omakasekim/context-budget-orchestrator.git
cd context-budget-orchestrator

# macOS / Linux
bash install.sh

# Windows (PowerShell)
pwsh ./install.ps1
```

### Installer Options

```bash
bash install.sh --doctor          # Verify Python 3.9+, optional tiktoken, all 8 harness paths & full test suite
bash install.sh --project .       # Install directly into ./.agents/skills/ and ./.github/skills/ for team repos
bash install.sh --no-prompt       # Skip the interactive checkbox feature selector (CI / non-interactive use)
bash install.sh --copy            # Copy instead of symlinking (for symlink-restricted environments)
bash install.sh --uninstall       # Cleanly remove all global links and installed files
```

## Architecture

```mermaid
flowchart LR
  A[Any CLI Harness] --> B[inspect-session + discover-skills]
  A --> C[auto-plan / plan-schedule]
  C --> D[Parallel Waves + Atomic Leases]
  C --> E[context_graph.json Typed Memory]
  D --> F[delegate: Specialist Subagent Briefs]
  F --> G[exec-task + compress-output]
  G --> H[memory + record-decision]
  H --> I[verify-handoff + save-worklog]
  I --> J[Fresh Session: resume-context / query-graph]
  E --> J
```

## CLI Subcommands (`scripts/budget_engine.py` — all support `--json`)

`configure` · `inspect-session` · `discover-skills` · `auto-plan` · `plan-schedule` · `gate-check` · `lease` · `delegate` · `memory` · `record-decision` · `exec-task` · `compress-output` · `audit` · `verify` · `verify-handoff` · `save-worklog` · `query-graph` · `resume-context` · `status`

## Additional Docs

- [SKILL.md](SKILL.md) · [references/ARCHITECTURE.md](references/ARCHITECTURE.md) · [references/HOOKS.md](references/HOOKS.md) · [references/SECURITY_AUDIT.md](references/SECURITY_AUDIT.md) · [references/TRUTH_VERIFICATION.md](references/TRUTH_VERIFICATION.md) · [references/PROMPT_RECIPES.md](references/PROMPT_RECIPES.md)

## License

[MIT](LICENSE)
