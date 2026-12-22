#!/usr/bin/env python3
"""Exhaustive unittest suite for context-budget-orchestrator v3.0 (all capabilities + multi-harness)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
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
        self.workspace = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_cli(
        self,
        *cli_args: str,
        env_override: dict | None = None,
        stdin_text: str | None = None,
    ) -> tuple[int, dict]:
        env = os.environ.copy()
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
        self.assertEqual(budget_engine.resolve_context_limit("anthropic/claude-sonnet-4-6"), 200_000)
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
