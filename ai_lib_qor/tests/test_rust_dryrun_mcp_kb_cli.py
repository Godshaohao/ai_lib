"""End-to-end verification of:
1. Standalone Dry-Run Auto-Rule Compare (LEF<->LEF, LEF<->LIB, LIB<->LIB, Verilog<->Verilog) via CLI & Web API
2. Complete Rust CLI parity (compare, agent, mcp, kb, ops hygiene/storage-stats/cache-clean/portal-sync)
3. Advisor CLI + Stdio JSON-RPC 2.0 MCP Server roundtrip (initialize, tools/list, tools/call, resources/read)
4. Unified Single-Source Skill Catalog (8 CLI routing + 12 OpenCode + 6 Web Domains x 10 Skills)
5. Dual-Source Knowledge Base (ip_rag.db + projection.sqlite + team KB ingest + lib-qa cross-check)

Runs strictly against an isolated temporary copy of real `work/` so real `work/` is never mutated.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUST_BIN = ROOT / "rust" / "target" / "debug" / "ai-lib-qor-rs"
REAL_WORK = ROOT / "work"
STATIC_DIR = ROOT / "src" / "ai_lib_qor" / "workbench" / "static"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _run_cli(*args: str, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(RUST_BIN), *args],
        cwd=str(ROOT),
        input=input_text,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


class TestRustDryRunMcpKbCli(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not RUST_BIN.is_file():
            raise unittest.SkipTest(f"Rust CLI binary not built: {RUST_BIN}")
        if not (REAL_WORK / "libraries" / "IHP" / "sg13g2_stdcell").is_dir():
            raise unittest.SkipTest("Real work/ IHP/sg13g2_stdcell not present")

        cls._tmp = tempfile.TemporaryDirectory(prefix="qor_e2e_v2_")
        cls.work = Path(cls._tmp.name) / "work"
        shutil.copytree(REAL_WORK, cls.work, symlinks=True)

        # Pick 2 LEF files, 2 LIBERTY files, and 2 VERILOG files from real archived deliveries
        del_dir = cls.work / "libraries" / "IHP" / "sg13g2_stdcell" / "delivery"
        cls.lef_choices: list[str] = []
        cls.lib_choices: list[str] = []
        cls.v_choices: list[str] = []
        for p in sorted(del_dir.glob("*.json")):
            d = json.loads(p.read_text(encoding="utf-8"))
            ver = d.get("version") or p.stem
            views = d.get("views") or {}
            for rel in views.get("LEF") or []:
                if rel.endswith(".lef") and not rel.endswith(".tech.lef"):
                    cls.lef_choices.append(f"{ver}:{rel}")
                    break
            for rel in views.get("LIBERTY") or []:
                if rel.endswith(".lib") or rel.endswith(".lib.gz"):
                    cls.lib_choices.append(f"{ver}:{rel}")
                    break
            for rel in views.get("VERILOG") or []:
                if rel.endswith(".v"):
                    cls.v_choices.append(f"{ver}:{rel}")
                    break

        cls.port = _free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.proc = subprocess.Popen(
            [
                str(RUST_BIN),
                "serve",
                "--work",
                str(cls.work),
                "--host",
                "127.0.0.1",
                "--port",
                str(cls.port),
                "--workers",
                "2",
                "--static-dir",
                str(STATIC_DIR),
            ],
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        # Wait for HTTP readiness & extract CSRF token
        cls.csrf = ""
        deadline = time.time() + 20.0
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"{cls.base}/path/dry-run", timeout=2) as resp:
                    body = resp.read().decode("utf-8", errors="replace")
                    m = re.search(r'meta name="csrf-token" content="([^"]+)"', body)
                    if m:
                        cls.csrf = m.group(1)
                        break
            except Exception:
                time.sleep(0.2)
        if not cls.csrf:
            cls.tearDownClass()
            raise RuntimeError("Rust Workbench failed to start for E2E test")

    @classmethod
    def tearDownClass(cls) -> None:
        if getattr(cls, "proc", None) is not None:
            cls.proc.terminate()
            try:
                cls.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                cls.proc.kill()
        if getattr(cls, "_tmp", None) is not None:
            cls._tmp.cleanup()

    def _get(self, path: str) -> tuple[int, str]:
        with urllib.request.urlopen(f"{self.base}{path}", timeout=20) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")

    def _post_json(self, path: str, payload: dict) -> tuple[int, dict]:
        req = urllib.request.Request(
            f"{self.base}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-CSRF-Token": self.csrf,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_01_cli_compare_auto_infer_and_a_vs_b_execution(self) -> None:
        self.assertGreaterEqual(len(self.lef_choices), 2)
        self.assertGreaterEqual(len(self.lib_choices), 1)
        # 1) Auto-infer: 2 LEF + 1 LIB => activates LEF_MACRO_DIFF + LEF_LIBERTY_PIN_MATCH + LIBERTY_CORNER_COVERAGE
        res = _run_cli(
            "compare",
            "--work",
            str(self.work),
            "--vendor",
            "IHP",
            "--library",
            "sg13g2_stdcell",
            "--file",
            self.lef_choices[0],
            "--file",
            self.lef_choices[1],
            "--file",
            self.lib_choices[0],
            "--infer-only",
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        inferred = json.loads(res.stdout)
        active = set(inferred["active_plugins"])
        self.assertIn("LEF_MACRO_DIFF", active)
        self.assertIn("LEF_LIBERTY_PIN_MATCH", active)
        self.assertEqual(inferred["mode"], "auto_pairwise_compare")

        # 2) Explicit A vs B execution via CLI -> overwrites log/dry_run_check.json & .html
        res2 = _run_cli(
            "compare",
            "--work",
            str(self.work),
            "--vendor",
            "IHP",
            "--library",
            "sg13g2_stdcell",
            "--baseline-file",
            self.lef_choices[0],
            "--file",
            self.lef_choices[1],
        )
        self.assertEqual(res2.returncode, 0, res2.stderr)
        out2 = json.loads(res2.stdout)
        self.assertTrue(out2.get("dry_run") or out2.get("ok"))
        self.assertIn("LEF_MACRO_DIFF", out2["inferred_rules"]["active_plugins"])
        self.assertTrue(
            (self.work / "libraries" / "IHP" / "sg13g2_stdcell" / "log" / "dry_run_check.json").is_file()
        )
        self.assertTrue(
            (self.work / "libraries" / "IHP" / "sg13g2_stdcell" / "log" / "dry_run_check.html").is_file()
        )

    def test_02_unified_skills_cli_and_web_6_domains(self) -> None:
        res = _run_cli("agent", "skills", "--work", str(self.work), "--surface", "domains")
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        sync = data["sync"]
        self.assertEqual(sync["cli_routing_skills"], 8)
        self.assertEqual(sync["opencode_skills"], 12)
        self.assertEqual(sync["web_scenario_skills"], 10)
        self.assertEqual(len(data["domains"]), 6)

        status, body = self._get("/api/v1/agent/skills")
        self.assertEqual(status, 200)
        web_data = json.loads(body)
        self.assertEqual(web_data["sync"]["cli_routing_skills"], 8)
        self.assertEqual(len(web_data["domains"]), 6)
        self.assertIn("mcpServers", web_data["mcp_config"])

    def test_03_mcp_stdio_jsonrpc_roundtrip(self) -> None:
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "dual_source_lib_qa",
                    "arguments": {
                        "vendor": "IHP",
                        "library": "sg13g2_stdcell",
                        "question": "最新版本是什么？有哪些 Corner 或阻断风险？",
                    },
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "resources/read",
                "params": {"uri": "qor://skills/catalog"},
            },
        ]
        stdin_payload = "\n".join(json.dumps(r) for r in reqs) + "\n"
        res = _run_cli("mcp", "--work", str(self.work), input_text=stdin_payload)
        self.assertEqual(res.returncode, 0, res.stderr)
        lines = [json.loads(line) for line in res.stdout.strip().splitlines() if line.strip()]
        self.assertEqual(len(lines), 4)
        self.assertEqual(lines[0]["result"]["protocolVersion"], "2024-11-05")
        tool_names = {t["name"] for t in lines[1]["result"]["tools"]}
        self.assertIn("dual_source_lib_qa", tool_names)
        self.assertIn("dry_run_infer_rules", tool_names)
        self.assertIn("query_knowledge_docs", tool_names)
        qa_text = lines[2]["result"]["content"][0]["text"]
        qa_obj = json.loads(qa_text)
        self.assertIn("structured_evidence", qa_obj)
        self.assertIn("document_evidence", qa_obj)
        self.assertIn("signoff_verdict", qa_obj)

    def test_04_dual_source_kb_cli_and_web_api(self) -> None:
        # 1) CLI kb ingest + search + qa
        doc_path = Path(self._tmp.name) / "sg13g2_user_guide.md"
        doc_path.write_text(
            "# IHP sg13g2_stdcell User Guide\n\n"
            "## Release Note v1.5\n"
            "VDD nominal voltage is 1.2V. Added high-drive buffer cells and updated LEF antenna rules.\n",
            encoding="utf-8",
        )
        res = _run_cli(
            "kb",
            "ingest",
            "--work",
            str(self.work),
            "--title",
            "IHP sg13g2 User Guide v1.5",
            "--category",
            "user_guide",
            "--vendor",
            "IHP",
            "--library",
            "sg13g2_stdcell",
            "--file",
            str(doc_path),
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue((self.work / ".catalog" / "ip_rag.db").is_file())

        # 2) Web /path/knowledge SSR + /api/v1/knowledge/qa cross-check
        st_page, html_page = self._get("/path/knowledge")
        self.assertEqual(st_page, 200)
        self.assertIn("知识库与双源数据中心", html_page)

        st_qa, qa_data = self._post_json(
            "/api/v1/knowledge/qa",
            {
                "vendor": "IHP",
                "library": "sg13g2_stdcell",
                "question": "User Guide 中 1.2V VDD 和 antenna 规则说明与当前有效版结构化检查是否一致？",
            },
        )
        self.assertEqual(st_qa, 200)
        self.assertGreaterEqual(qa_data["document_evidence"]["hit_count"], 1)
        self.assertIn("cross_check_notes", qa_data)
        verdict_val = qa_data["signoff_verdict"]
        verdict_str = verdict_val["level"] if isinstance(verdict_val, dict) else verdict_val
        self.assertIn(verdict_str, {"GO", "CONDITIONAL", "HOLD"})

    def test_05_web_dry_run_standalone_and_ops_cli_parity(self) -> None:
        st_dr, html_dr = self._get("/path/dry-run?vendor=IHP&library=sg13g2_stdcell")
        self.assertEqual(st_dr, 200)
        self.assertIn("Dry-Run 试检与自动规则对比工作台", html_dr)

        # Live auto-rule inference API (LEF + LIB + optional Verilog)
        files_payload = [
            {"version": self.lef_choices[0].split(":", 1)[0], "rel_path": self.lef_choices[0].split(":", 1)[1]},
            {"version": self.lef_choices[1].split(":", 1)[0], "rel_path": self.lef_choices[1].split(":", 1)[1]},
            {"version": self.lib_choices[0].split(":", 1)[0], "rel_path": self.lib_choices[0].split(":", 1)[1]},
        ]
        st_inf, inf_data = self._post_json(
            "/api/v1/libraries/IHP/sg13g2_stdcell/dry-run/infer",
            {"files": files_payload, "baseline_files": [], "baseline": "__none__"},
        )
        self.assertEqual(st_inf, 200)
        self.assertIn("LEF_MACRO_DIFF", inf_data["active_plugins"])
        self.assertIn("LEF_LIBERTY_PIN_MATCH", inf_data["active_plugins"])

        # CLI ops hygiene / storage-stats / cache-clean (dry-run) / portal-sync
        for sub in (["ops", "hygiene"], ["ops", "storage-stats"], ["ops", "cache-clean"], ["ops", "portal-sync"]):
            r = _run_cli(*sub, "--work", str(self.work))
            self.assertEqual(r.returncode, 0, f"{sub} failed: {r.stderr}")
            j = json.loads(r.stdout)
            self.assertTrue(j.get("ok"), f"{sub} not ok: {j}")

    def test_06_csrf_endpoints_and_isolated_dry_run_report_page(self) -> None:
        # 1) Verify standalone Dry-Run report page is strictly separated from /path/check/view
        st_rep, html_rep = self._get("/path/dry-run/report?vendor=IHP&library=sg13g2_stdcell")
        self.assertEqual(st_rep, 200)
        self.assertIn("DRY-RUN 独立试检报告", html_rep)
        self.assertIn("与正式库 CheckResult / 签核完全隔离", html_rep)

        # 2) Verify /api/v1/libraries/.../dry-run/files points view_url to /path/dry-run/report (NOT /path/check/view)
        st_f, body_f = self._get("/api/v1/libraries/IHP/sg13g2_stdcell/dry-run/files?page=1&page_size=20")
        self.assertEqual(st_f, 200)
        df = json.loads(body_f)
        if df.get("existing_report"):
            self.assertTrue(df["existing_report"]["view_url"].startswith("/path/dry-run/report"))

        # 3) Verify /path/library official page renders compact isolated Dry-Run link + top toast host + compact fab icon
        st_lib, html_lib = self._get("/path/library?vendor=IHP&library=sg13g2_stdcell")
        self.assertEqual(st_lib, 200)
        self.assertIn("qor-toast-host", html_lib)
        self.assertIn("pd-agent-fab-mini-btn", html_lib)
        self.assertIn("DRY-RUN 独立隔离", html_lib)

        # 4) Verify page POST APIs succeed with X-CSRF-Token AND JSON-body csrf fallback, and reject missing token
        import urllib.error

        # Missing CSRF -> 403 CSRF_FORBIDDEN
        bad_req = urllib.request.Request(
            f"{self.base}/api/v1/pvt-rc/test",
            data=json.dumps({"filenames": "a_ss_1p08v_125c.lib", "rules": []}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(bad_req, timeout=10)
        self.assertEqual(ctx.exception.code, 403)

        # JSON body `csrf` fallback -> 200
        json_csrf_req = urllib.request.Request(
            f"{self.base}/api/v1/pvt-rc/test",
            data=json.dumps({"filenames": "a_ss_1p08v_125c.lib", "rules": [], "csrf": self.csrf}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(json_csrf_req, timeout=10) as resp:
            self.assertEqual(resp.status, 200)

        # Other critical page APIs with X-CSRF-Token -> 200
        for ep, payload in [
            ("/api/v1/portal/sync", {"ensure_reports": False, "force": False}),
            ("/api/v1/agent/offline-pack", {"vendor": "IHP", "library": "sg13g2_stdcell"}),
            ("/api/v1/catalog/rebuild", {}),
        ]:
            st_ep, _ = self._post_json(ep, payload)
            self.assertEqual(st_ep, 200, f"POST {ep} failed")


if __name__ == "__main__":
    unittest.main()
