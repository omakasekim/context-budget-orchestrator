#!/usr/bin/env python3
"""Exhaustive unittest suite for context-budget-orchestrator (all capabilities + multi-harness)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ENGINE_PATH = SCRIPT_DIR / "budget_engine.py"
HOOK_PATH = SCRIPT_DIR / "hook_adapter.py"
sys.path.insert(0, str(SCRIPT_DIR))

import budget_engine  # noqa: E402


class FlagshipV3OrchestratorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self._tmp.name).resolve() / "ws"
        self.home = Path(self._tmp.name).resolve() / "home"
        self.workspace.mkdir()
        self.home.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_cli(
        self,
        *cli_args: str,
        env_override: dict | None = None,
        stdin_text: str | None = None,
    ) -> tuple[int, dict]:
        env = os.environ.copy()
        # Never read the real transcripts, skills or settings of whoever runs the tests.
        env["HOME"] = env["USERPROFILE"] = str(self.home)
        for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "APPDATA", "MODEL_CONTEXT_LIMIT"):
            env.pop(key, None)
        if env_override:
            env.update(env_override)
        proc = subprocess.run(
            [sys.executable, str(ENGINE_PATH), *cli_args, "--json"],
            cwd=str(self.workspace),
            env=env,
            input=stdin_text,
            capture_output=True,
            text=True,
            check=False,
        )
        payload = json.loads(proc.stdout) if proc.stdout.strip() else {}
        return proc.returncode, payload

    def test_01_multi_harness_models_and_token_estimation(self) -> None:
        self.assertEqual(budget_engine.resolve_context_limit("deepseek/deepseek-v4"), 1_000_000)
        self.assertEqual(budget_engine.resolve_context_limit("xai/grok-4"), 256_000)
        self.assertEqual(budget_engine.resolve_context_limit("anthropic/claude-sonnet-4-6"), 1_000_000)
        self.assertEqual(budget_engine.resolve_context_limit("google/gemini-2.5-pro"), 1_048_576)
        self.assertEqual(budget_engine.resolve_context_limit("openai/gpt-5-codex"), 400_000)

        (self.workspace / "sample.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n" * 40, encoding="utf-8")
        (self.workspace / "blob.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR")
        tokens, count, skipped = budget_engine.measure_path_tokens(self.workspace)
        self.assertEqual(count, 1)
        self.assertGreater(tokens, 100)
        self.assertTrue(any("blob.bin" in s for s in skipped))

    def test_02_inspect_session_provider_usage_and_rot_detection(self) -> None:
        transcript = self.workspace / "deepseek_session.jsonl"
        records = [
            {"role": "user", "content": "Migrate payments"},
            {"role": "assistant", "content": '{"path": "src/pay.py"}', "usage": {"prompt_tokens": 130000, "completion_tokens": 12000}},
            {"role": "tool", "type": "tool_result", "content": "Traceback error: failed\n" * 200},
            {"role": "tool", "type": "tool_result", "content": "Traceback error: failed\n" * 200},
            {"role": "tool", "type": "tool_result", "content": "Traceback error: failed\n" * 200},
            {"role": "assistant", "content": '{"path": "src/pay.py"} {"path": "src/pay.py"} {"path": "src/pay.py"}'},
        ]
        transcript.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

        rc, data = self._run_cli(
            "inspect-session",
            "--model",
            "deepseek-v3",
            "--limit",
            "200000",
            env_override={"DEEPSEEK_SESSION": str(transcript)},
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["detected_source"], "env:DEEPSEEK_SESSION")
        self.assertEqual(data["telemetry_mode"], "provider_usage_exact")
        self.assertEqual(data["used_tokens"], 142000)
        self.assertEqual(data["status"], "CRITICAL_HANDOFF")
        self.assertGreaterEqual(len(data["rot_alerts"]), 2)

    def test_03_auto_plan_imports_and_parallel_waves(self) -> None:
        src = self.workspace / "src"
        src.mkdir()
        (src / "utils.py").write_text("def clean(x): return x.strip()\n", encoding="utf-8")
        (src / "auth.py").write_text("from src import utils\ndef verify(t): return utils.clean(t)\n", encoding="utf-8")
        (src / "billing.py").write_text("def charge(n): return n * 100\n", encoding="utf-8")

        rc, plan = self._run_cli("auto-plan", "--path", "src", "--action", "Refactor", "--workspace", str(self.workspace))
        self.assertEqual(rc, 0)
        self.assertEqual(plan["discovered_files"], 3)
        self.assertGreaterEqual(plan["import_edges_detected"], 1)
        self.assertTrue(plan["parallel_waves"][0]["parallel_safe"])

    def test_04_memory_research_delegation_exec_task_and_skill_router(self) -> None:
        (self.workspace / "auth.py").write_text("def verify(x):\n    return x == 'ok'\n", encoding="utf-8")
        (self.workspace / "billing.py").write_text("def bill(x):\n    return x * 2\n", encoding="utf-8")

        # Create a mock installed skill directory to verify zero-bloat metadata routing
        mock_skills = self.workspace / ".agents" / "skills" / "jwt-auditor"
        mock_skills.mkdir(parents=True)
        (mock_skills / "SKILL.md").write_text(
            "---\nname: jwt-auditor\ndescription: Audits JWT RS256 signatures and auth middleware security.\n---\n# Body\n",
            encoding="utf-8",
        )

        tasks = [
            {"id": "t_research", "title": "Research JWT RS256 best practices", "role": "researcher", "files_to_read": ["auth.py"], "expected_output_tokens": 1000, "dependencies": []},
            {"id": "t_impl", "title": "Implement JWT auth verifier", "role": "implementer", "files_to_read": ["auth.py"], "expected_output_tokens": 1500, "dependencies": ["t_research"]},
            {"id": "t_bill", "title": "Update billing math", "role": "implementer", "files_to_read": ["billing.py"], "expected_output_tokens": 1000, "dependencies": []},
        ]
        rc, _ = self._run_cli("plan-schedule", "--objective", "Harden auth & billing", "--workspace", str(self.workspace), "--tasks-json", json.dumps(tasks))
        self.assertEqual(rc, 0)

        # Store organized research memory linked to t_impl
        rc, mem_add = self._run_cli(
            "memory",
            "--action",
            "add",
            "--kind",
            "research",
            "--title",
            "RFC 8725 JWT BCP",
            "--content",
            "Pin alg header to RS256 and validate iss/aud/exp strictly.",
            "--source",
            "https://datatracker.ietf.org/doc/html/rfc8725",
            "--tags",
            "jwt,security,auth",
            "--tasks",
            "t_impl",
            "--files",
            "auth.py",
            "--workspace",
            str(self.workspace),
        )
        self.assertEqual(rc, 0)
        self.assertEqual(mem_add["memory"]["kind"], "research")

        # Query memory
        rc, mem_q = self._run_cli("memory", "--action", "query", "--query", "RS256 jwt", "--workspace", str(self.workspace))
        self.assertEqual(rc, 0)
        self.assertEqual(mem_q["count"], 1)

        # Discover matching skills (metadata-only)
        rc, sk = self._run_cli("discover-skills", "--query", "jwt auth", "--workspace", str(self.workspace))
        self.assertEqual(rc, 0)
        self.assertTrue(any(m["name"] == "jwt-auditor" for m in sk["matches"]))

        # Delegate t_impl to specialized implementer subagent targeting OpenCode harness
        rc, deleg = self._run_cli(
            "delegate",
            "--task-id",
            "t_impl",
            "--role",
            "implementer",
            "--harness",
            "opencode",
            "--workspace",
            str(self.workspace),
        )
        self.assertEqual(rc, 0)
        self.assertTrue(Path(deleg["brief_path"]).is_file())
        self.assertIn("opencode run", deleg["dispatch_command"])
        self.assertIn("RFC 8725 JWT BCP", deleg["brief_markdown"])
        self.assertTrue(any(s["name"] == "jwt-auditor" for s in deleg["recommended_skills"]))
        self.assertIsNotNone(deleg["lease"])

        # Execute code verification via exec-task and confirm receipt persisted
        rc, ex = self._run_cli(
            "exec-task",
            "--task-id",
            "t_impl",
            "--cmd",
            f"{sys.executable} -c \"import auth; assert auth.verify('ok')\"",
            "--workspace",
            str(self.workspace),
        )
        self.assertEqual(rc, 0)
        self.assertTrue(ex["passed"])

    def test_05_multi_agent_leases_conflict_guard_and_splitting(self) -> None:
        (self.workspace / "shared.py").write_text("X = 1\n", encoding="utf-8")
        tasks = [
            {"id": "t1", "title": "Edit A", "files_to_read": ["shared.py"], "expected_output_tokens": 1000, "dependencies": []},
            {"id": "t2", "title": "Edit B", "files_to_read": ["shared.py"], "expected_output_tokens": 1000, "dependencies": []},
        ]
        self._run_cli("plan-schedule", "--workspace", str(self.workspace), "--tasks-json", json.dumps(tasks))
        rc, _ = self._run_cli("lease", "--action", "claim", "--task-id", "t1", "--agent-id", "grok-1", "--workspace", str(self.workspace))
        self.assertEqual(rc, 0)
        rc_conf, err_conf = self._run_cli("lease", "--action", "claim", "--task-id", "t2", "--agent-id", "codex-2", "--workspace", str(self.workspace))
        self.assertEqual(rc_conf, 1)
        self.assertIn("File conflict", err_conf["error"])

    def test_06_compress_verify_worklog_resume_and_hook(self) -> None:
        noisy = "\n".join(["start"] + [f"ok line {i}" for i in range(160)] + ["ERROR: auth.py:12 boom"] + ["end"] * 20)
        rc, comp = self._run_cli("compress-output", "--max-lines", "40", stdin_text=noisy)
        self.assertEqual(rc, 0)
        self.assertGreater(comp["tokens_saved_pct"], 55.0)
        self.assertIn("ERROR: auth.py:12 boom", comp["compressed_text"])

        good_py = self.workspace / "ok.py"
        good_py.write_text("def hi():\n    return 'hi'\n", encoding="utf-8")
        rc, ver = self._run_cli("verify-handoff", "--files", "ok.py", "--workspace", str(self.workspace))
        self.assertEqual(rc, 0)
        self.assertTrue(ver["handoff_ready"])

        # Save worklog increments handoff_epoch and writes WORKLOG.md + context_graph.json
        rc, saved = self._run_cli(
            "save-worklog",
            "--objective",
            "Long-horizon 4-hour migration",
            "--resume-pointer",
            "Resume at ok.py:1",
            "--used-tokens",
            "62000",
            "--limit",
            "100000",
            "--workspace",
            str(self.workspace),
        )
        self.assertEqual(rc, 0)
        self.assertEqual(saved["handoff_epoch"], 1)
        self.assertTrue(Path(saved["graph_path"]).is_file())

        rc, res = self._run_cli("resume-context", "--workspace", str(self.workspace))
        self.assertEqual(rc, 0)
        self.assertEqual(res["handoff_epoch"], 1)

        hook_proc = subprocess.run(
            [sys.executable, str(HOOK_PATH), "--model", "grok-4", "--limit", "100000"],
            input=json.dumps({"extra_tokens": 72000}),
            env={**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home)},
            capture_output=True,
            text=True,
            check=True,
        )
        hook_resp = json.loads(hook_proc.stdout)
        self.assertEqual(hook_resp["status"], "CRITICAL_HANDOFF")

    def test_07_security_bug_audit_triage_redact_and_scope(self) -> None:
        # 1. Scope guard
        rc, sc = self._run_cli(
            "audit",
            "--action",
            "init-scope",
            "--in-scope",
            "src/",
            "--out-of-scope",
            "fixtures/",
            "--authorization",
            "Authorized repo audit",
            "--workspace",
            str(self.workspace),
        )
        self.assertEqual(rc, 0)
        self.assertTrue(Path(sc["scope_path"]).is_file())

        # 2. Vulnerable source file vs excluded fixture file
        src = self.workspace / "src"
        src.mkdir()
        (src / "vuln.py").write_text(
            "import subprocess, pickle\n"
            "def run(cmd, uid, blob):\n"
            "    cursor.execute(f'SELECT * FROM users WHERE id={uid}')\n"
            "    subprocess.run(cmd, shell=True)\n"
            "    return pickle.loads(blob)\n",
            encoding="utf-8",
        )
        fix = self.workspace / "fixtures"
        fix.mkdir()
        (fix / "ignored.py").write_text("eval(user_data)\n", encoding="utf-8")

        rc, scan = self._run_cli(
            "audit",
            "--action",
            "scan",
            "--path",
            ".",
            "--save-graph",
            "--create-tasks",
            "--workspace",
            str(self.workspace),
        )
        self.assertEqual(rc, 0)
        self.assertGreaterEqual(scan["total_findings"], 3)
        self.assertEqual(scan["by_severity"]["CRITICAL"], 3)
        # Excluded fixtures/ must not be scanned
        self.assertFalse(any("fixtures/" in f["file"] for f in scan["findings"]))
        self.assertEqual(scan["remediation_tasks_created"], 1)
        self.assertTrue(Path(scan["graph_path"]).is_file())

        # 3. 7-Question Triage Gate (incomplete vs complete)
        rc, need = self._run_cli("audit", "--action", "triage", "--title", "SQLi", "--severity", "CRITICAL", "--workspace", str(self.workspace))
        self.assertEqual(rc, 0)
        self.assertEqual(need["verdict"], "NEEDS_EVIDENCE")

        rc, valid = self._run_cli(
            "audit",
            "--action",
            "triage",
            "--title",
            "SQL Injection in user lookup",
            "--severity",
            "CRITICAL",
            "--cwe",
            "CWE-89",
            "--location",
            "src/vuln.py:3",
            "--poc",
            "pytest tests/test_sqli.py",
            "--impact",
            "Full database read/write",
            "--remediation",
            "Use parameterized queries",
            "--in-scope-confirmed",
            "--reproducible",
            "--evidence-redacted",
            "--workspace",
            str(self.workspace),
        )
        self.assertEqual(rc, 0)
        self.assertEqual(valid["verdict"], "VALID_FINDING")
        self.assertEqual(valid["passed_gates"], 7)

        # 4. Evidence redactor
        raw_secret = "Authorization: Bearer supersecret123\nEmail: alice@corp.io\nKey: AKIA1234567890ABCDEF\n"
        rc, red = self._run_cli("audit", "--action", "redact", stdin_text=raw_secret)
        self.assertEqual(rc, 0)
        self.assertGreaterEqual(red["redactions_applied"], 3)
        self.assertNotIn("supersecret123", red["redacted_text"])
        self.assertNotIn("AKIA1234567890ABCDEF", red["redacted_text"])
        self.assertNotIn("alice@corp.io", red["redacted_text"])

    def test_08_openapi_compliance_nl_scope_custom_rules_diff_and_reports(self) -> None:
        # 1. Custom rule + NL scope + deduplication + multi-format exports (JSON/SARIF/HTML/JUnit/CSV/MD)
        src = self.workspace / "api"
        src.mkdir()
        (src / "handler.py").write_text(
            "import hashlib\n"
            "def f1():\n"
            "    h = hashlib.md5(b'a')\n"
            "    h = hashlib.md5(b'a')\n"  # identical snippet triggers fingerprint dedupe
            "    return h\n"
            "def f3(): return LEGACY_UNSAFE_CALL()\n",
            encoding="utf-8",
        )
        skip_dir = self.workspace / "ignored_dir"
        skip_dir.mkdir()
        (skip_dir / "skip.py").write_text("eval(x)\n", encoding="utf-8")

        custom_rules = self.workspace / "custom_rules.json"
        custom_rules.write_text(
            json.dumps([{"id": "CUSTOM-LEGACY", "cwe": "CWE-477", "severity": "HIGH", "pattern": "LEGACY_UNSAFE_CALL", "title": "Legacy unsafe helper"}]),
            encoding="utf-8",
        )

        rc, scan1 = self._run_cli(
            "audit",
            "--action",
            "scan",
            "--path",
            ".",
            "--scope-nl",
            "only api/* no ignored_dir/*",
            "--rules-file",
            str(custom_rules),
            "--formats",
            "json,sarif,html,junit,csv,md",
            "--workspace",
            str(self.workspace),
        )
        self.assertEqual(rc, 0)
        self.assertEqual(scan1["rules_evaluated"], 31)
        self.assertGreaterEqual(scan1["duplicates_collapsed"], 1)
        self.assertTrue(any(f["rule_id"] == "CUSTOM-LEGACY" for f in scan1["findings"]))
        self.assertIn("owasp", scan1["compliance_summary"])
        self.assertIn("pci_dss", scan1["compliance_summary"])
        self.assertIn("soc2", scan1["compliance_summary"])
        self.assertIn("iso27001", scan1["compliance_summary"])

        # Verify all 6 exported report formats exist and parse cleanly
        reports = scan1["exported_reports"]
        for fmt in ("json", "sarif", "html", "junit", "csv", "md"):
            self.assertIn(fmt, reports)
            self.assertTrue(Path(reports[fmt]).is_file())
        sarif_doc = json.loads(Path(reports["sarif"]).read_text(encoding="utf-8"))
        self.assertEqual(sarif_doc["version"], "2.1.0")
        self.assertIn("<testsuite", Path(reports["junit"]).read_text(encoding="utf-8"))
        self.assertIn("Compliance Audit Report", Path(reports["html"]).read_text(encoding="utf-8"))

        # 2. Baseline diffing & --retest-new regression filter
        baseline_path = Path(reports["json"])
        (src / "handler.py").write_text(
            (src / "handler.py").read_text(encoding="utf-8") + "DEBUG = True\n",
            encoding="utf-8",
        )
        rc, retest = self._run_cli(
            "audit",
            "--action",
            "scan",
            "--path",
            ".",
            "--scope-nl",
            "only api/* no ignored_dir/*",
            "--rules-file",
            str(custom_rules),
            "--retest-new",
            str(baseline_path),
            "--workspace",
            str(self.workspace),
        )
        self.assertEqual(rc, 0)
        self.assertEqual(retest["total_findings"], 1)
        self.assertEqual(retest["findings"][0]["rule_id"], "DEBUG-ENABLED")

        curr_path = self.workspace / "current_scan.json"
        curr_path.write_text(json.dumps(retest), encoding="utf-8")
        rc, diff_out = self._run_cli(
            "audit",
            "--action",
            "diff",
            "--baseline",
            str(baseline_path),
            "--current",
            str(curr_path),
            "--workspace",
            str(self.workspace),
        )
        self.assertEqual(rc, 0)
        self.assertTrue(diff_out["regression_detected"])
        self.assertEqual(diff_out["new_count"], 1)

        # 3. OpenAPI static contract audit
        spec_path = self.workspace / "openapi.json"
        spec_path.write_text(
            json.dumps(
                {
                    "openapi": "3.0.3",
                    "servers": [{"url": "http://api.example.com"}],
                    "paths": {
                        "/admin/users": {
                            "post": {
                                "parameters": [{"name": "api_key", "in": "query"}],
                                "requestBody": {"content": {"application/json": {}}},
                            }
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        rc, oapi = self._run_cli(
            "audit",
            "--action",
            "openapi",
            "--spec",
            str(spec_path),
            "--workspace",
            str(self.workspace),
        )
        self.assertEqual(rc, 0)
        rule_ids = {f["rule_id"] for f in oapi["findings"]}
        self.assertIn("OPENAPI-CLEARTEXT-SERVER", rule_ids)
        self.assertIn("OPENAPI-UNAUTH-ENDPOINT", rule_ids)
        self.assertIn("OPENAPI-SECRET-IN-QUERY", rule_ids)
        self.assertIn("OPENAPI-MISSING-SCHEMA", rule_ids)

    def test_09_truth_verifier_shipped_commit_audit_liveness_arbitrate_and_escalate(self) -> None:
        # Setup git repo with one real shipped commit (AUTH1) and one hollow-test commit (AUTH3)
        subprocess.run(["git", "init", "-b", "main"], cwd=str(self.workspace), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=str(self.workspace), check=True)
        subprocess.run(["git", "config", "user.name", "Dev"], cwd=str(self.workspace), check=True)

        (self.workspace / "auth.py").write_text("def login(u, p):\n    return bool(u and p)\n", encoding="utf-8")
        subprocess.run(["git", "add", "auth.py"], cwd=str(self.workspace), check=True)
        subprocess.run(["git", "commit", "-m", "AUTH1: implement login endpoint"], cwd=str(self.workspace), check=True, capture_output=True)

        # 1. verify shipped -> AUTH1 SHIPPED (exit 0), AUTH2 NOT_SHIPPED (exit 1)
        rc1, v1 = self._run_cli("verify", "--action", "shipped", "--claim", "AUTH1", "--files", "auth.py", "--workspace", str(self.workspace))
        self.assertEqual(rc1, 0)
        self.assertEqual(v1["verdict"], "SHIPPED")

        rc2, v2 = self._run_cli("verify", "--action", "shipped", "--claim", "AUTH2", "--workspace", str(self.workspace))
        self.assertEqual(rc2, 1)
        self.assertEqual(v2["verdict"], "NOT_SHIPPED")

        # 2. commit-audit catches hollow assert True test
        (self.workspace / "test_auth.py").write_text("def test_login():\n    assert True\n", encoding="utf-8")
        subprocess.run(["git", "add", "test_auth.py"], cwd=str(self.workspace), check=True)
        subprocess.run(["git", "commit", "-m", "AUTH3: add login tests"], cwd=str(self.workspace), check=True, capture_output=True)

        rc_ca, ca = self._run_cli("verify", "--action", "commit-audit", "--max-commits", "1", "--strict", "--workspace", str(self.workspace))
        self.assertEqual(rc_ca, 1)
        self.assertEqual(ca["unbacked_count"], 1)
        flag_codes = {f["code"] for f in ca["results"][0]["flags"]}
        self.assertIn("HOLLOW_ASSERT_TRUE", flag_codes)

        # 3. liveness detects STALLED after 3 identical world fingerprints
        rc_l1, l1 = self._run_cli("verify", "--action", "liveness", "--stall-threshold", "3", "--workspace", str(self.workspace))
        rc_l2, l2 = self._run_cli("verify", "--action", "liveness", "--stall-threshold", "3", "--workspace", str(self.workspace))
        rc_l3, l3 = self._run_cli("verify", "--action", "liveness", "--stall-threshold", "3", "--workspace", str(self.workspace))
        self.assertEqual(rc_l1, 0)
        self.assertEqual(l1["verdict"], "MOVING")
        self.assertEqual(rc_l2, 0)
        self.assertEqual(rc_l3, 1)
        self.assertEqual(l3["verdict"], "STALLED")
        self.assertEqual(l3["reason"], "NO_WORLD_DELTA")

        # 4. arbitrate enforces active leases and shipped upstream dependencies
        self._run_cli("lease", "--action", "claim", "--task-id", "AUTH1", "--agent-id", "worker-A", "--files", "auth.py", "--workspace", str(self.workspace))
        rc_ref, arb_ref = self._run_cli(
            "verify",
            "--action",
            "arbitrate",
            "--agent-id",
            "worker-B",
            "--files",
            "auth.py",
            "--deps",
            "AUTH2",
            "--require-shipped-deps",
            "--workspace",
            str(self.workspace),
        )
        self.assertEqual(rc_ref, 1)
        self.assertEqual(arb_ref["verdict"], "REFUSED")
        ref_codes = {r["code"] for r in arb_ref["refusals"]}
        self.assertIn("LEASE_HELD_BY_OTHER", ref_codes)
        self.assertIn("DEPENDENCY_NOT_SHIPPED", ref_codes)

        rc_ok, arb_ok = self._run_cli(
            "verify",
            "--action",
            "arbitrate",
            "--agent-id",
            "worker-B",
            "--files",
            "other.py",
            "--deps",
            "AUTH1",
            "--require-shipped-deps",
            "--workspace",
            str(self.workspace),
        )
        self.assertEqual(rc_ok, 0)
        self.assertEqual(arb_ok["verdict"], "GRANTED")

        # 5. escalate queue add -> list -> resolve
        rc_e, esc = self._run_cli(
            "verify",
            "--action",
            "escalate",
            "--sub-action",
            "add",
            "--title",
            "AUTH2 missing from git",
            "--detail",
            "Agent claimed shipped but no commit exists",
            "--workspace",
            str(self.workspace),
        )
        self.assertEqual(rc_e, 0)
        self.assertEqual(esc["open_count"], 1)
        eid = esc["item"]["id"]

        rc_st, st = self._run_cli("status", "--workspace", str(self.workspace))
        self.assertEqual(rc_st, 0)
        self.assertEqual(st["open_escalations"], 1)

        rc_res, esc_res = self._run_cli("verify", "--action", "escalate", "--sub-action", "resolve", "--id", eid, "--workspace", str(self.workspace))
        self.assertEqual(rc_res, 0)
        self.assertTrue(esc_res["resolved"])

    def test_10_interactive_feature_selector_configure_and_presets(self) -> None:
        # 1. Fresh workspace -> configure --show reports unconfigured + 8-item multi-select schema
        rc_show, show = self._run_cli("configure", "--show", "--workspace", str(self.workspace))
        self.assertEqual(rc_show, 0)
        self.assertFalse(show["configured"])
        self.assertEqual(len(show["prompt_schema"]["options"]), 8)
        self.assertTrue(show["prompt_schema"]["multi_select"])

        # 2. Non-interactive without flags -> returns prompt_required without blocking
        rc_ni, ni = self._run_cli("configure", "--non-interactive", "--workspace", str(self.workspace))
        self.assertEqual(rc_ni, 0)
        self.assertEqual(ni["mode"], "prompt_required")

        # 3. Preset selection persists .agent_state/features.json
        rc_pre, pre = self._run_cli("configure", "--preset", "security", "--workspace", str(self.workspace))
        self.assertEqual(rc_pre, 0)
        self.assertTrue(pre["configured"])
        self.assertTrue(pre["features"]["security_audit"])
        self.assertFalse(pre["features"]["skill_router"])
        self.assertTrue((self.workspace / ".agent_state" / "features.json").is_file())

        # 4. Fine-grained --enable / --disable updates persisted config and surfaces in status
        rc_ed, ed = self._run_cli(
            "configure",
            "--enable",
            "skill_router",
            "--disable",
            "security_audit",
            "--workspace",
            str(self.workspace),
        )
        self.assertEqual(rc_ed, 0)
        self.assertTrue(ed["features"]["skill_router"])
        self.assertFalse(ed["features"]["security_audit"])

        rc_st, st = self._run_cli("status", "--workspace", str(self.workspace))
        self.assertEqual(rc_st, 0)
        self.assertTrue(st["features_configured"])
        self.assertIn("skill_router", st["enabled_features"])
        self.assertNotIn("security_audit", st["enabled_features"])

        # 5. Direct unit test of interactive ANSI checkbox TUI (Up/Down, Space toggle, All/None, Enter, Esc)
        import io
        from contextlib import redirect_stdout
        from unittest import mock

        sys.path.insert(0, str(SCRIPT_DIR))
        import feature_selector  # type: ignore

        initial = feature_selector.default_feature_map()
        # Move DOWN (idx 1 = auto_plan_waves), SPACE (toggle off), UP (idx 0 = budget_gates),
        # UP (wrap to idx 7 = security_audit), SPACE (toggle on), ENTER (confirm)
        keys = iter(["DOWN", "SPACE", "UP", "UP", "SPACE", "ENTER"])
        buf = io.StringIO()
        with mock.patch.object(feature_selector, "_read_key", side_effect=lambda: next(keys)):
            with redirect_stdout(buf):
                picked = feature_selector.run_interactive_tui(initial)
        self.assertIsNotNone(picked)
        assert picked is not None
        self.assertFalse(picked["auto_plan_waves"])
        self.assertTrue(picked["security_audit"])
        self.assertTrue(picked["budget_gates"])
        self.assertIn("[✓]", buf.getvalue())
        self.assertIn("[ ]", buf.getvalue())

        # Select none ('n'), toggle first ('SPACE'), confirm ('ENTER')
        keys_none = iter(["n", "SPACE", "ENTER"])
        with mock.patch.object(feature_selector, "_read_key", side_effect=lambda: next(keys_none)):
            with redirect_stdout(io.StringIO()):
                picked_min = feature_selector.run_interactive_tui(initial)
        assert picked_min is not None
        self.assertEqual([k for k, v in picked_min.items() if v], ["budget_gates"])

        # Cancel via ESC returns None
        keys_esc = iter(["DOWN", "ESC"])
        with mock.patch.object(feature_selector, "_read_key", side_effect=lambda: next(keys_esc)):
            with redirect_stdout(io.StringIO()):
                cancelled = feature_selector.run_interactive_tui(initial)
        self.assertIsNone(cancelled)

    def _claude_transcript(self, records: list) -> Path:
        path = self.workspace / "claude_session.jsonl"
        path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
        return path

    @staticmethod
    def _tool_use(name: str, file_path: str, idx: int) -> dict:
        return {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": f"t{idx}", "name": name, "input": {"file_path": file_path}}],
            },
        }

    def test_11_claude_tool_results_count_as_tool_output(self) -> None:
        big_log = "build step ok\n" * 400
        records = [
            {"type": "user", "message": {"role": "user", "content": "run the build"}},
            self._tool_use("Bash", "", 0),
            {"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "t0", "content": big_log}]}},
            {"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": big_log}]}]}},
        ]
        info = budget_engine.analyze_transcript(self._claude_transcript(records))
        bd = info["breakdown"]
        self.assertGreater(bd["tool_output"], 0)
        self.assertGreater(bd["tool_output"], bd["user"] * 10)
        self.assertTrue(any("Noisy tool outputs" in a for a in info["rot_alerts"]))

    def test_12_edit_thrash_counts_edits_not_reads(self) -> None:
        reads = [self._tool_use("Read", "/repo/notes.md", i) for i in range(6)]
        info = budget_engine.analyze_transcript(self._claude_transcript(reads))
        self.assertFalse(any("thrash" in a for a in info["rot_alerts"]), info["rot_alerts"])

        edits = [self._tool_use("Edit", "/repo/app.py", i) for i in range(4)]
        info = budget_engine.analyze_transcript(self._claude_transcript(reads + edits))
        thrash = [a for a in info["rot_alerts"] if "thrash" in a]
        self.assertEqual(len(thrash), 1)
        self.assertIn("/repo/app.py (4x)", thrash[0])
        self.assertNotIn("notes.md", thrash[0])

        # OpenAI-style tool_calls with JSON-string arguments are recognized too.
        openai = [
            {"role": "assistant", "content": None, "tool_calls": [{"type": "function", "function": {
                "name": "write_file", "arguments": json.dumps({"path": "out.txt", "content": "x"})}}]}
            for _ in range(4)
        ]
        info = budget_engine.analyze_transcript(self._claude_transcript(openai))
        self.assertTrue(any("out.txt (4x)" in a for a in info["rot_alerts"]), info["rot_alerts"])

    def test_13_image_blocks_use_fixed_estimate_not_base64_size(self) -> None:
        b64 = "QUJD" * 250000  # ~1 MB of base64
        records = [{"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t0", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64}}]}]}}]
        info = budget_engine.analyze_transcript(self._claude_transcript(records))
        self.assertEqual(info["breakdown"]["tool_output"], budget_engine.IMAGE_BLOCK_TOKEN_ESTIMATE)

    # ------------------------------------------------------------------
    # Regressions fixed after 3.5.0
    # ------------------------------------------------------------------

    def _ws(self, *cli_args: str, **kw) -> tuple[int, dict]:
        return self._run_cli(*cli_args, "--workspace", str(self.workspace), **kw)

    def _git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.email=dev@example.com", "-c", "user.name=Dev", "-c", "commit.gpgsign=false", *args],
            cwd=str(self.workspace), check=True, capture_output=True, text=True,
        ).stdout

    def _commit(self, message: str, **files: str) -> None:
        for name, text in files.items():
            path = self.workspace / name.replace("__", "/").replace("_DOT_", ".")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self._git("add", "-A")
        self._git("commit", "-m", message)

    def _plan(self, tasks: list, *extra: str) -> dict:
        rc, plan = self._ws("plan-schedule", "--tasks-json", json.dumps(tasks), *extra)
        self.assertEqual(rc, 0, plan)
        return plan

    def test_14_current_claude_models_have_their_real_window(self) -> None:
        for name in ("claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5", "claude-fable-5-2", "claude-opus-4-6"):
            self.assertEqual(budget_engine.resolve_context_limit(name), 1_000_000, name)
        for name in ("claude-opus-4-5", "claude-haiku-4-5", "claude-sonnet-4-5-20250929", "claude-opus-4-1", "claude-opus-4-20250514"):
            self.assertEqual(budget_engine.resolve_context_limit(name), 200_000, name)

    def test_15_gate_check_uses_the_window_of_the_given_model(self) -> None:
        self._plan([{"id": "t1", "title": "A"}], "--model", "gemini-2.5-pro")
        rc, gate = self._ws("gate-check", "--task-id", "t1", "--model", "claude-haiku-4-5", "--used-tokens", "190000")
        self.assertEqual(gate["context_limit"], 200_000)
        self.assertEqual(gate["decision"], "HALT_AND_HANDOFF")
        self.assertEqual(rc, 1)
        # Same model as the plan: an explicit --limit given at planning time is kept.
        self._plan([{"id": "t1", "title": "A"}], "--model", "gpt-4o", "--limit", "90000")
        rc, gate = self._ws("gate-check", "--task-id", "t1", "--model", "gpt-4o", "--used-tokens", "100")
        self.assertEqual((rc, gate["context_limit"], gate["decision"]), (0, 90000, "PROCEED"))

    def test_16_claude_scan_ignores_files_that_are_not_transcripts(self) -> None:
        proj = self.home / ".claude" / "projects" / "p"
        for sub in ("memory", "sess/tool-results", "sess/subagents"):
            (proj / sub).mkdir(parents=True)
        usage = {"type": "assistant", "message": {"role": "assistant", "content": [], "usage": {"input_tokens": 5000, "output_tokens": 1}}}
        (proj / "sess.jsonl").write_text(json.dumps(usage) + "\n", encoding="utf-8")
        os.utime(proj / "sess.jsonl", (1_000_000, 1_000_000))
        (proj / "memory" / "MEMORY.md").write_text("note", encoding="utf-8")
        (proj / "sess" / "tool-results" / "x.txt").write_text("log", encoding="utf-8")
        (proj / "sess" / "subagents" / "agent-1.jsonl").write_text("{}\n", encoding="utf-8")
        rc, data = self._run_cli("inspect-session")
        self.assertEqual(rc, 0)
        self.assertTrue(data["transcript_path"].endswith("sess.jsonl"), data["transcript_path"])
        self.assertEqual(data["used_tokens"], 5001)

    def test_17_codex_rollout_token_counts(self) -> None:
        path = self.workspace / "rollout.jsonl"
        records = [
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hello " * 50}]}},
            {"type": "response_item", "payload": {"type": "function_call_output", "output": "line\n" * 900}},
            {"type": "event_msg", "payload": {"type": "token_count", "info": {
                "total_token_usage": {"input_tokens": 900000, "output_tokens": 9000, "total_tokens": 909000},
                "last_token_usage": {"input_tokens": 41000, "cached_input_tokens": 30000, "output_tokens": 1000, "total_tokens": 42000}}}},
        ]
        path.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")
        info = budget_engine.analyze_transcript(path)
        self.assertEqual(info["tokens"], 42000)  # what is in the window now, not the session total
        self.assertGreater(info["breakdown"]["tool_output"], info["breakdown"]["user"])
        self.assertGreater(info["breakdown"]["user"], 0)

    def test_18_auto_plan_orders_every_import_and_survives_cycles(self) -> None:
        files = {
            "app.py": "import service\n",
            "service.py": "import models\nimport helpers\n",
            "models.py": "X = 1\n", "helpers.py": "Y = 1\n",
            "cyc_a.py": "import cyc_b\n", "cyc_b.py": "import cyc_a\nimport models\n",
            "web/user.service.ts": "export const u = 1;\n",
            "web/main.ts": "import './user.service';\nconst x = import('./lazy');\n",
            "web/lazy.ts": "export {};\n",
        }
        for name, text in files.items():
            (self.workspace / name).parent.mkdir(parents=True, exist_ok=True)
            (self.workspace / name).write_text(text, encoding="utf-8")
        rc, plan = self._ws("auto-plan")
        self.assertEqual(rc, 0, plan)
        order = {t["files_to_read"][0]: i for i, t in enumerate(plan["tasks"])}
        wave = {t["files_to_read"][0]: t["parallel_wave"] for t in plan["tasks"]}
        for before, after in (("models.py", "service.py"), ("helpers.py", "service.py"), ("service.py", "app.py"),
                              ("models.py", "cyc_b.py"), ("web/user.service.ts", "web/main.ts"), ("web/lazy.ts", "web/main.ts")):
            self.assertLess(order[before], order[after], (before, after))
            self.assertLess(wave[before], wave[after], (before, after))
        self.assertEqual(plan["import_cycles"], [["cyc_a.py", "cyc_b.py"]])

    def test_19_auto_plan_resolves_src_layout_packages(self) -> None:
        pkg = self.workspace / "src" / "shop"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "zbase.py").write_text("X = 1\n", encoding="utf-8")
        (pkg / "api.py").write_text("from shop.zbase import X\n", encoding="utf-8")
        _, plan = self._ws("auto-plan", "--path", "src")
        by_file = {t["files_to_read"][0]: t for t in plan["tasks"]}
        self.assertIn(by_file["src/shop/zbase.py"]["id"], by_file["src/shop/api.py"]["dependencies"])

    def test_20_split_parts_all_fit_the_ceiling(self) -> None:
        (self.workspace / "small.py").write_text("a = 1\n" * 50, encoding="utf-8")
        (self.workspace / "huge.py").write_text("value = compute(1, 2)\n" * 12000, encoding="utf-8")
        for out in (1000, 200_000):
            plan = self._plan([{"id": "big", "title": "Big", "files_to_read": ["small.py", "huge.py"], "expected_output_tokens": out}], "--limit", "60000")
            self.assertGreater(len(plan["tasks"]), 2)
            for t in plan["tasks"]:
                self.assertLessEqual(t["estimated_tokens"], plan["safe_ceiling_tokens"], t["id"])
            self.assertGreaterEqual(sum(t["expected_output_tokens"] for t in plan["tasks"]), out)

    def test_21_new_plan_does_not_inherit_completion_or_lose_the_old_plan(self) -> None:
        self._plan([{"id": "mod_1", "title": "Refactor: a.py"}, {"id": "mod_2", "title": "Refactor: b.py"}])
        self._ws("lease", "--action", "complete", "--task-id", "mod_1")
        plan = self._plan([{"id": "mod_1", "title": "Refactor: other.py"}])
        _, res = self._ws("resume-context")
        self.assertEqual([t["id"] for t in res["next_batch_tasks"]], ["mod_1"])
        self.assertTrue(any("mod_2" in w for w in plan["warnings"]), plan["warnings"])
        self.assertEqual(len(list((self.workspace / ".agent_state" / "archive").glob("schedule_*.json"))), 1)
        # Re-planning the same task keeps its completion.
        self._ws("lease", "--action", "complete", "--task-id", "mod_1")
        self._plan([{"id": "mod_1", "title": "Refactor: other.py"}])
        _, res = self._ws("resume-context")
        self.assertEqual(res["pending_count"], 0)

    def test_22_damaged_state_is_reported_and_never_overwritten(self) -> None:
        self._ws("memory", "--action", "add", "--title", "keep", "--content", "important")
        sched = self.workspace / ".agent_state" / "schedule.json"
        damaged = sched.read_text(encoding="utf-8")[:-20]
        sched.write_text(damaged, encoding="utf-8")
        rc, data = self._ws("memory", "--action", "add", "--title", "new", "--content", "x")
        self.assertEqual(rc, 1)
        self.assertIn("schedule.json", data["error"])
        self.assertEqual(sched.read_text(encoding="utf-8"), damaged)

    def test_23_generated_ids_never_replace_an_entry(self) -> None:
        add = ("memory", "--action", "add", "--content", "c")
        self._ws(*add, "--title", "one")
        self._ws(*add, "--title", "custom", "--id", "MEM-03")
        self._ws(*add, "--title", "three")
        _, listed = self._ws("memory", "--action", "list")
        self.assertEqual(sorted(m["title"] for m in listed["memories"]), ["custom", "one", "three"])
        self._ws("record-decision", "--decision", "a", "--id", "ADR-02")
        _, dec = self._ws("record-decision", "--decision", "b")
        self.assertEqual(dec["total_decisions"], 2)

    def test_24_memory_list_shows_every_kind_by_default(self) -> None:
        self._ws("memory", "--action", "add", "--kind", "fact", "--title", "port", "--content", "8080")
        _, listed = self._ws("memory", "--action", "list")
        self.assertEqual(listed["count"], 1)
        _, found = self._ws("memory", "--action", "query", "--query", "port")
        self.assertEqual(found["count"], 1)

    def test_25_leases_compare_real_paths(self) -> None:
        (self.workspace / "src").mkdir()
        claim = ("lease", "--action", "claim")
        self._ws(*claim, "--task-id", "a", "--agent-id", "A", "--files", "src/x.py")
        for other in ("./src/x.py", "src/../src/x.py", str(self.workspace / "src" / "x.py"), "src"):
            rc, data = self._ws(*claim, "--task-id", "b", "--agent-id", "B", "--files", other)
            self.assertEqual(rc, 1, (other, data))
            rc, data = self._ws("verify", "--action", "arbitrate", "--agent-id", "B", "--files", other)
            self.assertEqual((rc, data["verdict"]), (1, "REFUSED"), other)
        # A dot folder is not the folder without the dot.
        self._ws(*claim, "--task-id", "c", "--agent-id", "A", "--files", ".github/ci.yml")
        rc, _ = self._ws("verify", "--action", "arbitrate", "--agent-id", "B", "--files", "github/ci.yml")
        self.assertEqual(rc, 0)
        rc, _ = self._ws("verify", "--action", "arbitrate", "--agent-id", "B")
        self.assertEqual(rc, 1)  # nothing requested is an error, not a grant

    def test_26_only_the_holder_can_release_a_lease(self) -> None:
        self._ws("lease", "--action", "claim", "--task-id", "a", "--agent-id", "A", "--files", "x.py")
        rc, _ = self._ws("lease", "--action", "release", "--task-id", "a", "--agent-id", "B")
        self.assertEqual(rc, 1)
        _, st = self._ws("lease", "--action", "status")
        self.assertEqual(st["active_count"], 1)
        rc, _ = self._ws("lease", "--action", "release", "--task-id", "a", "--agent-id", "A")
        self.assertEqual(rc, 0)

    def test_27_concurrent_claims_have_one_winner(self) -> None:
        env = {**os.environ, "HOME": str(self.home)}
        for round_no in range(3):
            procs = [
                subprocess.Popen(
                    [sys.executable, str(ENGINE_PATH), "lease", "--action", "claim", "--task-id", f"r{round_no}t{i}",
                     "--agent-id", f"w{i}", "--files", f"shared{round_no}.py", "--workspace", str(self.workspace), "--json"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
                for i in range(8)
            ]
            self.assertEqual(sorted(p.wait() for p in procs), [0] + [1] * 7)

    def test_28_exec_task_exit_code_timeout_and_bytes(self) -> None:
        self._plan([{"id": "t1", "title": "A"}])
        rc, data = self._ws("exec-task", "--task-id", "t1", "--cmd", "exit 7")
        self.assertEqual((rc, data["exit_code"], data["passed"]), (7, 7, False))
        rc, data = self._ws("exec-task", "--cmd", "printf '\\377\\376ok'")
        self.assertEqual(rc, 0, data)
        self.assertIn("ok", data["output"])
        start = time.monotonic()
        rc, data = self._ws("exec-task", "--task-id", "t1", "--timeout", "5", "--cmd", "echo begun; sleep 40 & sleep 40; echo no")
        self.assertLess(time.monotonic() - start, 20)
        self.assertEqual((rc, data["timed_out"], data["passed"]), (124, True, False))
        self.assertIn("begun", data["output"])
        state = json.loads((self.workspace / ".agent_state" / "schedule.json").read_text(encoding="utf-8"))
        self.assertTrue(state["execution_receipts"][-1]["timed_out"])

    def test_29_verify_handoff_checks_every_changed_file(self) -> None:
        self._git("init", "-b", "main")
        self._commit("init", a_DOT_py="x = 1\n", z_DOT_py="x = 1\n")
        (self.workspace / "a.py").write_text("def broken(:\n", encoding="utf-8")  # first line of git status
        (self.workspace / "new dir").mkdir()
        (self.workspace / "new dir" / "caf\u00e9.py").write_text("def broken(:\n", encoding="utf-8")
        rc, data = self._ws("verify-handoff")
        self.assertEqual(rc, 1)
        self.assertFalse(data["handoff_ready"])
        self.assertEqual(len(data["issues"]), 2, data["issues"])
        rc, data = self._ws("verify-handoff", "--files", "missing.py")
        self.assertEqual((rc, data["handoff_ready"]), (1, False))

    def test_30_heading_underline_is_not_a_conflict(self) -> None:
        (self.workspace / "doc.rst").write_text("Heading\n=======\n", encoding="utf-8")
        rc, data = self._ws("verify-handoff", "--files", "doc.rst")
        self.assertEqual((rc, data["issues"]), (0, []))
        (self.workspace / "doc.rst").write_text("<<<<<<< HEAD\na\n=======\nb\n>>>>>>> x\n", encoding="utf-8")
        rc, _ = self._ws("verify-handoff", "--files", "doc.rst")
        self.assertEqual(rc, 1)

    def test_31_save_worklog_does_not_invent_a_zero_usage(self) -> None:
        _, saved = self._ws("save-worklog", "--objective", "keep {{RESUME_POINTER}} literal", "--resume-pointer", "HERE")
        self.assertEqual(saved["session_metrics"]["status"], "UNKNOWN")
        text = Path(saved["worklog_path"]).read_text(encoding="utf-8")
        self.assertIn("not measured", text)
        self.assertIn("keep {{RESUME_POINTER}} literal", text)

    def test_32_no_drift_when_nothing_changed(self) -> None:
        self._git("init", "-b", "main")
        self._commit("init", a_DOT_py="x = 1\n")
        self._ws("save-worklog", "--objective", "o", "--used-tokens", "10")
        _, res = self._ws("resume-context")
        self.assertFalse(res["git_drift_detected"], res["drift_details"])

    def test_33_delegate_brief_is_usable_and_stays_inside_the_workspace(self) -> None:
        self._plan([{"id": "../../../escape", "title": "A"}])
        rc, data = self._ws("delegate", "--task-id", "../../../escape", "--harness", "claude")
        self.assertEqual(rc, 0, data)
        self.assertEqual(Path(data["brief_path"]).parent, self.workspace / ".agent_state" / "delegations")
        self.assertIn(str(ENGINE_PATH), data["brief_markdown"])
        self.assertIn("--workspace", data["brief_markdown"])
        spaced = self.workspace / "my $(touch owned) dir"
        spaced.mkdir()
        rc, _ = self._run_cli("plan-schedule", "--tasks-json", json.dumps([{"id": "t", "title": "A"}]), "--workspace", str(spaced))
        _, data = self._run_cli("delegate", "--task-id", "t", "--workspace", str(spaced))
        shown = subprocess.run(["sh", "-c", data["dispatch_command"].replace("claude -p", "printf %s", 1)],
                               cwd=str(self.workspace), capture_output=True, text=True, check=True).stdout
        self.assertTrue(shown.startswith("# Subagent Delegation Brief"), shown)
        self.assertFalse((self.workspace / "owned").exists())

    def test_34_compression_respects_max_lines_and_reports_dropped_errors(self) -> None:
        log = "\n".join(f"ERROR in module_{chr(97 + i % 26)}{chr(97 + i // 26)}" for i in range(300))
        for cap in (25, 40, 80):
            comp = budget_engine.compress_tool_output(log, max_lines=cap)
            self.assertLessEqual(comp["compressed_lines"], cap)
            self.assertGreater(comp["signal_lines_dropped"], 0)
            self.assertIn(f"{comp['signal_lines_dropped']} more error/warning", comp["compressed_text"])

    def test_35_shipped_rejects_reverts_and_uncommitted_files(self) -> None:
        self._git("init", "-b", "main")
        self._commit("PAY-1: add charge", pay_DOT_py="x = 1\n")
        shipped = ("verify", "--action", "shipped")
        (self.workspace / "extra.py").write_text("x = 1\n", encoding="utf-8")
        rc, data = self._ws(*shipped, "--claim", "PAY-1", "--files", "pay.py", "extra.py")
        self.assertEqual((rc, data["missing_files"]), (1, ["extra.py"]))
        rc, _ = self._ws(*shipped, "--claim", "PAY-1", "--files", "pay.py")
        self.assertEqual(rc, 0)
        for i in range(25):
            self._git("commit", "--allow-empty", "-m", f"chore {i}")
        rc, _ = self._ws(*shipped, "--claim", "PAY-1")
        self.assertEqual(rc, 0, "a claim older than 20 commits is still shipped")
        self._commit("Fixes #12 in cart", cart_DOT_py="x = 1\n")
        rc, _ = self._ws(*shipped, "--claim", "#12")
        self.assertEqual(rc, 0)
        sha = self._git("log", "--format=%H", "--grep=PAY-1").split()[0]
        self._git("revert", "--no-edit", sha)
        rc, data = self._ws(*shipped, "--claim", "PAY-1")
        self.assertEqual((rc, data["reason"]), (1, "REVERTED"))

    def test_36_commit_audit_accepts_honest_commits(self) -> None:
        self._git("init", "-b", "main")
        self._commit("init", old_DOT_py="x = 1\n", keep_DOT_py="y = 1\n")
        (self.workspace / "old.py").unlink()
        self._commit("remove dead module")
        self._commit("docs: add install guide", INSTALL_DOT_md="run it\n")
        self._commit("add tests for parser", tests__unit__parser_DOT_py="import pytest\ndef test_p():\n    with pytest.raises(ValueError):\n        int('x')\n")
        self._git("checkout", "-b", "side", "HEAD~1")
        self._commit("side work", side_DOT_py="z = 1\n")
        self._git("checkout", "main")
        self._git("merge", "--no-ff", "--no-edit", "side")
        self._git("config", "diff.noprefix", "true")
        rc, data = self._ws("verify", "--action", "commit-audit", "--strict")
        self.assertEqual(rc, 0, data)
        self.assertEqual(data["backed_count"], data["commits_audited"])
        self._commit("add login test", tests__test_login_DOT_py="def test_login():\n    pass\n")
        rc, data = self._ws("verify", "--action", "commit-audit", "--strict", "--max-commits", "1")
        self.assertEqual(rc, 1)
        rc, _ = self._ws("verify", "--action", "commit-audit", "--range=--output=owned")
        self.assertEqual(rc, 1)
        self.assertFalse((self.workspace / "owned").exists())

    def test_49_shipped_looks_past_an_empty_commit(self) -> None:
        self._git("init", "-b", "main")
        self._commit("AUTH-1: add login", auth_DOT_py="x = 1\n")
        self._git("commit", "--allow-empty", "-m", "AUTH-1: run CI again")
        self._git("commit", "--allow-empty", "-m", "AUTH-2: done")
        shipped = ("verify", "--action", "shipped", "--claim")
        rc, data = self._ws(*shipped, "AUTH-1")
        self.assertEqual((rc, data["witness_commit"]["subject"]), (0, "AUTH-1: add login"))
        rc, data = self._ws(*shipped, "AUTH-2")
        self.assertEqual((rc, data["reason"]), (1, "EMPTY_COMMIT_NO_DIFF"))

    def test_50_commit_audit_reads_the_whole_range(self) -> None:
        self._git("init", "-b", "main")
        self._commit("init", a_DOT_py="x = 0\n")
        self._commit("login", tests__test_login_DOT_py="def test_login():\n    assert True\n")
        for i in range(21):
            self._commit(f"step {i}", a_DOT_py=f"x = {i + 1}\n")
        audit = ("verify", "--action", "commit-audit", "--strict")
        rc, data = self._ws(*audit, "--range", "HEAD~22..HEAD")
        self.assertEqual((rc, data["commits_audited"], data["unbacked_count"]), (1, 22, 1))
        rc, data = self._ws(*audit, "--range", "HEAD~22..HEAD", "--max-commits", "3")
        self.assertEqual((rc, data["commits_audited"]), (0, 3))
        rc, data = self._ws(*audit)
        self.assertEqual((rc, data["commits_audited"]), (0, 20))

    def test_51_commit_audit_credits_lines_to_the_right_file(self) -> None:
        def codes() -> set:
            _, data = self._ws("verify", "--action", "commit-audit", "--max-commits", "1")
            return {f["code"] for f in data["results"][0]["flags"]}

        body = "def test_sum():\n    assert add(1, 1) == 2\n"
        self._git("init", "-b", "main")
        self._commit("init", tests__test_sum_DOT_py=body, zz_DOT_py="assert ready\n")
        (self.workspace / "tests" / "test_sum.py").unlink()
        self._commit("clean up")
        self.assertEqual(codes(), {"ASSERTIONS_DELETED"})
        self._commit("two", tests__test_sum_DOT_py=body)
        (self.workspace / "zz.py").unlink()
        self._commit("drop zz", tests__test_sum_DOT_py=body + "\n# sums\n")
        self.assertEqual(codes(), set(), "an assertion outside the tests is not a test")
        hollow = self.workspace / "tests" / 'say "hi".py'
        hollow.write_text("def test_hi():\n    assert True\n", encoding="utf-8")
        self._commit("greeting")
        self.assertEqual(codes(), {"HOLLOW_ASSERT_TRUE"})

    def test_37_liveness_sees_untracked_staged_and_non_git_work(self) -> None:
        live = ("verify", "--action", "liveness", "--stall-threshold", "2")
        note = self.workspace / "note.txt"
        for text in ("a", "b", "c"):  # no git repository at all
            note.write_text(text, encoding="utf-8")
            rc, data = self._ws(*live)
            self.assertEqual((rc, data["verdict"]), (0, "MOVING"), text)
        self._git("init", "-b", "main")
        for text in ("d", "e", "f"):
            note.write_text(text, encoding="utf-8")
            self.assertEqual(self._ws(*live)[0], 0, "untracked " + text)
        for text in ("g", "h"):
            note.write_text(text, encoding="utf-8")
            self._git("add", "note.txt")
            self.assertEqual(self._ws(*live)[0], 0, "staged " + text)
        self.assertEqual(self._ws(*live)[0], 1)
        (self.workspace / ".agent_state" / "liveness_journal.json").write_text("[1]", encoding="utf-8")
        rc, data = self._ws(*live)
        self.assertEqual((rc, data.get("verdict")), (0, "MOVING"), "a damaged journal is not a stall")

    def _scan(self, name: str, text: str) -> set:
        path = self.workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        rc, data = self._ws("audit", "--action", "scan", "--path", name)
        self.assertEqual(rc, 0, data)
        return {f["rule_id"] for f in data["findings"]}

    def test_38_audit_rules_hits_and_misses(self) -> None:
        self.assertNotIn("DESER-UNSAFE", self._scan("a.py", "yaml.load(f, Loader=yaml.SafeLoader)\n"))
        self.assertIn("DESER-UNSAFE", self._scan("a.py", "yaml.load(f)\n"))
        self.assertNotIn("EVAL-DYNAMIC", self._scan("a.js", "const m = pattern.exec(line);\n"))
        self.assertIn("EVAL-DYNAMIC", self._scan("a.js", "x = eval(userInput);\n"))
        key = "AKIA" + "1234567890ABCDEF"
        self.assertIn("SECRET-HARDCODED", self._scan("b.py", f"# old key {key}\n"))
        self.assertIn("SECRET-HARDCODED", self._scan(".env", f"AWS={key}\n"))
        self.assertIn("SECRET-HARDCODED", self._scan("c.py", "k = 'sk-ant-api03-" + "a1B2" * 8 + "'\n"))

    def test_39_a_secret_cut_by_the_snippet_limit_is_not_leaked(self) -> None:
        key = "ghp_" + "Zz9" * 12
        (self.workspace / "x.py").write_text("v = '" + "p" * 115 + " " + key + "'\n", encoding="utf-8")
        _, data = self._ws("audit", "--action", "scan")
        self.assertEqual(data["total_findings"], 1)
        self.assertNotIn("ghp_", json.dumps(data["findings"]))

    def test_52_redact_headers_written_as_json_or_code(self) -> None:
        raw = (
            '{"Authorization": "Bearer aaa111", "Cookie": "sid=bbb222; t=1", "page": 7}\n'
            "headers['Authorization'] = 'Bearer ccc333'\n"
            "curl -H 'Cookie: sid=ddd444' -H 'Authorization: Bearer eee555' https://x.test\n"
            "Cookie: sid=fff666; theme=\"dark\"; u=ggg777\n"
        )
        _, data = self._ws("audit", "--action", "redact", stdin_text=raw)
        for secret in ("aaa111", "bbb222", "ccc333", "ddd444", "eee555", "fff666", "ggg777"):
            self.assertNotIn(secret, data["redacted_text"])
        self.assertIn('"page": 7}', data["redacted_text"])

    def test_53_diff_refuses_a_file_that_is_not_a_scan(self) -> None:
        (self.workspace / "base.json").write_text('{"findings": []}', encoding="utf-8")
        (self.workspace / "failed.json").write_text('{"error": "Scan path does not exist"}', encoding="utf-8")
        base, failed = str(self.workspace / "base.json"), str(self.workspace / "failed.json")
        rc, data = self._ws("audit", "--action", "diff", "--baseline", base, "--current", failed, "--fail-on", "LOW")
        self.assertEqual(rc, 1)
        self.assertIn("failed.json", data["error"])
        rc, data = self._ws("audit", "--action", "scan", "--retest-new", failed)
        self.assertEqual(rc, 1)
        self.assertIn("failed.json", data["error"])

    def test_54_line_numbers_match_the_editor(self) -> None:
        (self.workspace / "ff.py").write_text("a = 1\n\x0cb = '\u2028'\nc = eval(a)\n", encoding="utf-8")
        _, data = self._ws("audit", "--action", "scan")
        self.assertEqual([f["line"] for f in data["findings"]], [3])

    def test_40_compliance_mapping_follows_owasp_and_does_not_guess(self) -> None:
        import security_audit as sa

        expected = {"CWE-295": "A07", "CWE-347": "A02", "CWE-614": "A05", "CWE-1004": "A05", "CWE-200": "A01",
                    "CWE-915": "A08", "CWE-1021": "A04", "CWE-598": "A04", "CWE-89": "A03", "CWE-918": "A10"}
        for cwe, cat in expected.items():
            self.assertTrue(sa._attach_compliance(cwe)["owasp"].startswith(cat), cwe)
        for cwe in ("CWE-477", "CWE-1333", "CWE-250"):
            self.assertEqual(sa._attach_compliance(cwe)["owasp"], "Unmapped", cwe)

    def test_41_audit_gate_formats_and_xml(self) -> None:
        (self.workspace / "a|b c.py").write_text("eval(x) # \x1b[0m\n", encoding="utf-8")
        rc, _ = self._ws("audit", "--action", "scan", "--fail-on", "CRITICAL")
        self.assertEqual(rc, 0)
        rc, data = self._ws("audit", "--action", "scan", "--fail-on", "HIGH", "--formats", "junit,sarif,md,json")
        self.assertEqual(rc, 1)
        import xml.etree.ElementTree as ET
        ET.parse(data["exported_reports"]["junit"])
        sarif = json.loads(Path(data["exported_reports"]["sarif"]).read_text(encoding="utf-8"))
        uri = sarif["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        self.assertEqual(uri, "a%7Cb%20c.py")
        self.assertEqual(sarif["runs"][0]["tool"]["driver"]["version"], budget_engine.ENGINE_VERSION)
        rc, data = self._ws("audit", "--action", "scan", "--formats", "pdf")
        self.assertEqual(rc, 1)
        self.assertIn("pdf", data["error"])

    def test_42_long_minified_line_is_scanned_quickly(self) -> None:
        (self.workspace / "min.js").write_text("key=token=secret(" * 60000 + ";el.innerHTML = x", encoding="utf-8")
        start = time.monotonic()
        _, data = self._ws("audit", "--action", "scan")
        self.assertLess(time.monotonic() - start, 15)
        self.assertIn("XSS-DOM-SINK", {f["rule_id"] for f in data["findings"]})

    def test_43_openapi_refs_optional_auth_and_swagger2(self) -> None:
        def audit(doc: dict) -> set:
            path = self.workspace / "api.json"
            path.write_text(json.dumps(doc), encoding="utf-8")
            rc, data = self._ws("audit", "--action", "openapi", "--spec", "api.json")
            self.assertEqual(rc, 0, data)
            return {f["rule_id"] for f in data["findings"]}

        body = {"content": {"multipart/form-data": {"schema": {"type": "object"}}}}
        doc = {"servers": [{"url": "https://a.example"}], "security": [{"key": []}],
               "components": {"requestBodies": {"B": body}, "parameters": {"T": {"in": "query", "name": "token"}}},
               "paths": {"/x": {"post": {"requestBody": {"$ref": "#/components/requestBodies/B"}}, "put": {"requestBody": body}}}}
        self.assertEqual(audit(doc), set())
        doc["paths"]["/x"]["parameters"] = [{"$ref": "#/components/parameters/T"}]
        self.assertEqual(audit(doc), {"OPENAPI-SECRET-IN-QUERY"})
        self.assertEqual(audit({"security": [{}, {"key": []}], "paths": {"/x": {"delete": {}}}}), {"OPENAPI-UNAUTH-ENDPOINT"})
        self.assertEqual(audit({"swagger": "2.0", "host": "a.example", "schemes": ["http"], "paths": {}}), {"OPENAPI-CLEARTEXT-SERVER"})
        self.assertEqual(audit({"servers": [{"url": "http://localhost.evil.example"}], "paths": {}}), {"OPENAPI-CLEARTEXT-SERVER"})

    def test_44_hook_never_crashes_the_host(self) -> None:
        env = {**os.environ, "HOME": str(self.home)}
        for payload in ('{"extra_tokens": "many"}', '{"transcript_path": 5}', "[1]", "{broken", '{"context_limit": "x"}'):
            proc = subprocess.run([sys.executable, str(HOOK_PATH)], input=payload, capture_output=True, text=True, env=env, check=False)
            self.assertEqual((proc.returncode, proc.stderr), (0, ""), payload)
            self.assertTrue(json.loads(proc.stdout)["continue"])

    def test_45_hook_takes_the_model_from_the_transcript(self) -> None:
        path = self._claude_transcript([{"type": "assistant", "message": {
            "role": "assistant", "model": "claude-opus-5-6", "content": [], "usage": {"input_tokens": 190000, "output_tokens": 10}}}])
        rc, data = self._run_cli("inspect-session", "--transcript", str(path))
        self.assertEqual((rc, data["context_limit"], data["status"]), (0, 1_000_000, "GREEN"))
        self.assertEqual(data["model"], "claude-opus-5-6")

    def test_48_reading_the_word_failed_is_not_a_failure(self) -> None:
        def result(is_error: bool) -> dict:
            return {"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "t", "content": "def f(): log('failed')", "is_error": is_error}]}}

        info = budget_engine.analyze_transcript(self._claude_transcript([result(False)] * 4))
        self.assertFalse(any("failure" in a for a in info["rot_alerts"]), info["rot_alerts"])
        info = budget_engine.analyze_transcript(self._claude_transcript([result(True)] * 4))
        self.assertTrue(any("failure" in a for a in info["rot_alerts"]))

    @unittest.skipIf(os.name == "nt", "needs a POSIX pseudo-terminal")
    def test_46_arrow_keys_work_in_a_real_terminal(self) -> None:
        import pty
        import select

        pid, fd = pty.fork()
        if pid == 0:
            os.environ["HOME"] = str(self.home)
            os.execv(sys.executable, [sys.executable, str(SCRIPT_DIR / "feature_selector.py"), "--workspace", str(self.workspace)])

        def drain(seconds: float) -> bytes:
            out = b""
            while select.select([fd], [], [], seconds)[0]:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
            return out

        seen = b""
        for _ in range(40):
            seen += drain(0.25)
            if b"Press Enter" in seen:
                break
        for key in (b"\x1b[B", b" ", b"\r"):
            os.write(fd, key)
            drain(0.4)
        os.waitpid(pid, 0)
        os.close(fd)
        saved = json.loads((self.workspace / ".agent_state" / "features.json").read_text(encoding="utf-8"))
        self.assertFalse(saved["features"]["auto_plan_waves"])
        self.assertTrue(saved["features"]["budget_gates"])

    @unittest.skipIf(os.name == "nt", "bash installer")
    def test_47_installer_survives_running_from_its_own_copy(self) -> None:
        env = {**os.environ, "HOME": str(self.home)}
        for key in ("XDG_DATA_HOME", "XDG_CONFIG_HOME"):
            env.pop(key, None)
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        installed = self.home / ".claude" / "skills" / "context-budget-orchestrator"
        source = SCRIPT_DIR.parent / "install.sh"
        for script, extra in ((source, []), (installed / "install.sh", []), (installed / "install.sh", ["--copy"])):
            proc = subprocess.run(["bash", str(script), "--no-prompt", *extra], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue((installed / "scripts" / "budget_engine.py").is_file(), script)


if __name__ == "__main__":
    unittest.main(verbosity=2)
