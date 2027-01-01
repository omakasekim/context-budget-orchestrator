# Changelog

## [3.6.1] - 2027-01-02

### Changed, please check your scripts
- Two checks that passed by mistake can now fail in CI: `verify commit-audit --range ... --strict` reads every commit of the range instead of the newest 20, and `audit --fail-on` with a file that is not a scan is an error.

### Fixed: wrong results
- `verify shipped` answered `NOT_SHIPPED` when a later commit with the same id changed no file, for example `git commit --allow-empty -m "AUTH-1: run CI again"`. The newest matching commit that changed something now counts.
- `verify commit-audit --range BASE..HEAD` silently read the newest 20 commits only, so `--strict` passed a longer branch with a hollow test at its start. It now reads the whole range unless `--max-commits` is given.
- `verify commit-audit` did not notice the assertions of a deleted test file, counted the lines of a deleted file toward the file before it in the diff, and missed hollow tests in files with quotes or backslashes in their names.
- `audit --action diff` and `--retest-new` took any JSON file for a scan. The output of a failed scan (`{"error": ...}`) as `--current` ended with "no new findings" and exit code 0 even with `--fail-on`. It is an error now.
- Audit line numbers were too high after a form feed, U+2028 or another character that Python counts as a line break and editors do not.
- `verify liveness` failed on every call once `liveness_journal.json` held an entry of the wrong kind.

### Fixed: safety
- `audit --action redact`, findings and triage reports showed the token of an `Authorization: Bearer` header and the value of a `Cookie` header when they were written as JSON or code (`"Authorization": "Bearer ..."`, `headers['Cookie'] = '...'`). A finding on such a line gets a new fingerprint and shows up as new once against an older baseline.

### Tests
- 6 new tests, all failing on 3.6.0.

## [3.6.0] - 2026-12-24

### Changed, please check your scripts
- Exit codes now carry the verdict: `exec-task` ends with the exit code of the command (124 on timeout), `verify-handoff` with 1 when blocked, `gate-check` with 1 on `HALT_AND_HANDOFF`. All three always returned 0.
- `memory --action list` and `query` show every kind by default, not only `research`.

### Fixed: wrong results
- Feature selector: the arrow keys cancelled the menu in a real terminal, because the escape sequence was swallowed by the text buffer and read as Esc.
- Context windows of Claude models from 4.6 on are 1M tokens, not 200,000: a session at 136,000 tokens was told to stop. `inspect-session` and the hook take the model from the transcript when none is given.
- `gate-check`, `save-worklog` and `status` ignored `--model` once a plan existed and used the window of the planned model.
- `auto-plan` dropped an import whenever the importing file had fewer imports than the imported one, so files were scheduled before their dependencies. It now orders by the import graph and reports cycles. It also finds `src/` layouts, script-folder imports, `import './x'`, `import('./x')` and names such as `user.service.ts`.
- Splitting a task with several files could leave a part far above the safe ceiling.
- `verify-handoff` skipped the first file of `git status`, files in new folders and names with spaces or non-ASCII letters, and reported `READY` for `--files` that do not exist. A line of seven `=` is no longer a merge conflict.
- `verify shipped` accepted reverted work and files that were never committed, looked at 20 commits only, and could not match claims such as `#12`.
- `verify commit-audit` called merges, deletions and documentation commits unbacked, and depended on the user's git diff settings.
- `verify liveness` reported a stall while untracked or staged files were changing, and always outside git.
- Leases and `arbitrate` compared paths as text: `./a.py` and `a.py` did not collide, `.github/x` and `github/x` did. `arbitrate` without files was granted.
- `inspect-session` could pick a memory note, a tool result or a subagent log as the session, and did not read Codex rollout files.
- `save-worklog` without `--used-tokens` recorded 0 tokens and `GREEN`; it now measures, or says "not measured".
- A new plan inherited "completed" for reused ids such as `mod_1`, and replaced an unfinished plan without a copy.
- Audit: `yaml.load(..., Loader=SafeLoader)` and `regex.exec()` were reported; `.env` files, keys in comments and `sk-ant-`/`sk-proj-` keys were not. Eight CWEs were filed under the wrong OWASP category, and unknown ones under a made-up mapping. OpenAPI: `$ref`, path-level parameters, optional security, non-JSON bodies and Swagger 2 `schemes`.

### Fixed: safety
- A damaged `schedule.json`, `leases.json` or `escalations.json` is an error. It was treated as empty and overwritten by the next command. State files are written atomically.
- Two agents could claim the same file at the same moment (3 of 12 rounds with 8 processes). Commands that change shared state now run under a lock. A lease can only be released by its holder.
- `exec-task --timeout` did not stop child processes and could wait for them for ever; output that is not UTF-8 crashed it.
- A finding could show part of a secret when the 140-character cut fell inside it. A minified line of 1 MB kept the scan busy for more than three minutes.
- `delegate` wrote its brief outside `.agent_state` for ids with `../`, did not quote paths in the dispatch command, and told the subagent to call an engine path that does not exist in the project.
- Generated ids (`MEM-03`, `ADR-02`) could replace an existing entry.
- `install.sh` run from an installed copy deleted itself. `install.ps1` has the same guard (not run: no PowerShell on the test machine).
- The hook answers instead of crashing on malformed input.

### Added
- `audit --fail-on <severity>` for CI, `verify-handoff --timeout`.

### Tests
- 35 new tests. They run with a temporary home folder and no longer read the transcripts of whoever runs them. The expected window of `claude-sonnet-4-6` was corrected to 1M.

## [3.5.0] - 2026-12-22

### Fixed
- Transcript analysis (`inspect-session`, `hook_adapter.py`): Claude Code puts `tool_result` blocks inside `user` messages, and they were counted as user tokens. Tool output always read 0%, so the "noisy tool outputs" alert could never fire on Claude Code. Structured content is now classified block by block (`tool_result`, `function_response`, `function_call_output` count as tool output, and `is_error` results count toward the repeated-failure alert).
- Edit-thrash alert: any `"path"`/`"file_path"` in a message counted as an edit, so reading the same file four times raised "Potential edit thrash loop". Only edit tools count now (Claude Code, Gemini CLI and OpenAI-style `tool_calls` with JSON-string arguments). Plain-text transcripts keep the old path-mention rule.
- Image blocks were estimated from their base64 payload (a 1 MB screenshot read as ~280k tokens). They now cost a fixed 1,600-token estimate. Thinking blocks count their text, not their signature.

### Performance
- JSONL transcripts are streamed line by line, and the whole-file fallback estimate only runs when no structured records were found. 56 MB Claude Code transcript, `hook_adapter.py` end to end: 1.38 s -> 0.23 s, peak RSS 786 MB -> 38 MB, same `provider_usage_exact` token count.

### Tests
- 3 new tests (11-13), all failing on 3.4.0; 13 total.
