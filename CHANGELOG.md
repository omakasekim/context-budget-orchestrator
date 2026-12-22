# Changelog

## [3.5.0] - 2026-12-22

### Fixed
- Transcript analysis (`inspect-session`, `hook_adapter.py`): Claude Code puts `tool_result` blocks inside `user` messages, and they were counted as user tokens. Tool output always read 0%, so the "noisy tool outputs" alert could never fire on Claude Code. Structured content is now classified block by block (`tool_result`, `function_response`, `function_call_output` count as tool output, and `is_error` results count toward the repeated-failure alert).
- Edit-thrash alert: any `"path"`/`"file_path"` in a message counted as an edit, so reading the same file four times raised "Potential edit thrash loop". Only edit tools count now (Claude Code, Gemini CLI and OpenAI-style `tool_calls` with JSON-string arguments). Plain-text transcripts keep the old path-mention rule.
- Image blocks were estimated from their base64 payload (a 1 MB screenshot read as ~280k tokens). They now cost a fixed 1,600-token estimate. Thinking blocks count their text, not their signature.

### Performance
- JSONL transcripts are streamed line by line, and the whole-file fallback estimate only runs when no structured records were found. 56 MB Claude Code transcript, `hook_adapter.py` end to end: 1.38 s -> 0.23 s, peak RSS 786 MB -> 38 MB, same `provider_usage_exact` token count.

### Tests
- 3 new tests (11-13), all failing on 3.4.0; 13 total.
