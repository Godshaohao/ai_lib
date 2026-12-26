"""Comprehensive CLI + Web E2E verification suite for the clean IA Rust runtime.

Tests:
1. Rust CLI 3-tier semantic architecture:
   - Top-level `--help` shows only 6 daily verbs + 5 groups, zero internal pipeline jargon
   - Full daily loop: `sync` -> `status` -> `check` -> `accept` (and `--rollback`) -> `export`
   - Governance/ops/plumbing/debug groups (`formal`, `track`, `ops`, `plumbing`, `debug`)
   - Hidden legacy aliases still work with zero breaking changes
2. Rust Web Workbench Clean IA + Deep Features:
   - Triage dashboard (`/`) severity sorting (FAIL above PASS), zero L1/L2/L3 jargon
   - Cross-library search (`/?tab=search` & `/api/v1/search`)
   - Single-library 4-tab view (`/path/library`), separate latest vs accepted slots
   - Real 2-revision Evolution Matrix (`/api/v1/evolution`: added/updated/inherited, missing != deleted)
   - Delivery Sequence Organizer (`GET /api/v1/organizer` & CSRF-protected `POST /api/v1/organizer/apply`)
   - FileFacts viewer (`/path/facts/view` & `/api/v1/facts`)
   - Formal portal, Formal filelist, Formal Excel (read back via `openpyxl`), System Ops (`/system`)
   - Form-based CSRF acceptance (`POST /path/acceptance`: 403 without csrf, 303 with csrf)
"""

from __future__ import annotations

import re

import http.client
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import unittest
from urllib.parse import urlencode

import openpyxl


REPO_ROOT = Path(__file__).resolve().parents[1]
RUST_BIN = REPO_ROOT / "rust" / "target" / "debug" / "ai-lib-qor-rs"
STATIC_DIR = REPO_ROOT / "src" / "ai_lib_qor" / "workbench" / "static"


def _run_rs(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(RUST_BIN), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_req(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=dict(headers or {}))
        resp = conn.getresponse()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, hdrs, resp.read()
    finally:
        conn.close()


def _write_initial_raw(raw_root: Path) -> None:
    """Create 2 libraries (initial drop v1):
    - ACME/stdcell_ok: v1 has LEF + LIB
    - ACME/stdcell_fail: v1 has intentional LEF/LIB pin mismatch -> FAIL verdict
    """
    d1 = raw_root / "ACME" / "stdcell_ok" / "20260110_v1"
    (d1 / "lef").mkdir(parents=True, exist_ok=True)
    (d1 / "lib").mkdir(parents=True, exist_ok=True)
    (d1 / "lef" / "stdcell_ok.lef").write_text(
        "VERSION 5.8 ;\n"
        "MACRO INVX1\n"
        "  CLASS CORE ;\n"
        "  SIZE 1.0 BY 2.0 ;\n"
        "  PIN A\n    DIRECTION INPUT ;\n  END A\n"
        "  PIN Y\n    DIRECTION OUTPUT ;\n  END Y\n"
        "  PIN VDD\n    DIRECTION INOUT ;\n    USE POWER ;\n  END VDD\n"
        "  PIN VSS\n    DIRECTION INOUT ;\n    USE GROUND ;\n  END VSS\n"
        "END INVX1\nEND LIBRARY\n",
        encoding="utf-8",
    )
    (d1 / "lib" / "stdcell_ok_ssgnp_0p72v_125c_cworst_T.lib").write_text(
        "library (stdcell_ok_ssgnp_0p72v_125c_cworst_T) {\n"
        "  delay_model : table_lookup;\n"
        "  nom_process : 1.0; nom_voltage : 0.72; nom_temperature : 125.0;\n"
        "  operating_conditions (ssgnp_0p72v_125c) { process : 1.0; voltage : 0.72; temperature : 125.0; }\n"
        "  cell (INVX1) {\n"
        "    pg_pin (VDD) { pg_type : primary_power; voltage_name : VDD; }\n"
        "    pg_pin (VSS) { pg_type : primary_ground; voltage_name : VSS; }\n"
        "    pin (A) { direction : input; }\n"
        "    pin (Y) { direction : output; function : \"!A\"; }\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )

    df = raw_root / "ACME" / "stdcell_fail" / "20260115_v1"
    (df / "lef").mkdir(parents=True, exist_ok=True)
    (df / "lib").mkdir(parents=True, exist_ok=True)
    (df / "lef" / "stdcell_fail.lef").write_text(
        "VERSION 5.8 ;\n"
        "MACRO BUFX1\n"
        "  CLASS CORE ;\n"
        "  SIZE 1.0 BY 2.0 ;\n"
        "  PIN A\n    DIRECTION INPUT ;\n  END A\n"
        "  PIN ZN\n    DIRECTION OUTPUT ;\n  END ZN\n"
        "  PIN VDD\n    DIRECTION INOUT ;\n    USE POWER ;\n  END VDD\n"
        "  PIN VSS\n    DIRECTION INOUT ;\n    USE GROUND ;\n  END VSS\n"
        "END BUFX1\nEND LIBRARY\n",
        encoding="utf-8",
    )
    (df / "lib" / "stdcell_fail_tt_0p85v_25c.lib").write_text(
        "library (stdcell_fail_tt_0p85v_25c) {\n"
        "  delay_model : table_lookup;\n"
        "  nom_process : 1.0; nom_voltage : 0.85; nom_temperature : 25.0;\n"
        "  operating_conditions (tt_0p85v_25c) { process : 1.0; voltage : 0.85; temperature : 25.0; }\n"
        "  cell (BUFX1) {\n"
        "    pg_pin (VDD) { pg_type : primary_power; voltage_name : VDD; }\n"
        "    pg_pin (VSS) { pg_type : primary_ground; voltage_name : VSS; }\n"
        "    pin (A) { direction : input; }\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )


def _add_patch_v2(raw_root: Path) -> None:
    """Add incremental patch v2 for ACME/stdcell_ok containing ONLY updated LIB (LEF inherited!)."""
    d2 = raw_root / "ACME" / "stdcell_ok" / "20260120_v2"
    (d2 / "lib").mkdir(parents=True, exist_ok=True)
    (d2 / "lib" / "stdcell_ok_ssgnp_0p72v_125c_cworst_T.lib").write_text(
        "library (stdcell_ok_ssgnp_0p72v_125c_cworst_T) {\n"
        "  delay_model : table_lookup;\n"
        "  nom_process : 1.0; nom_voltage : 0.72; nom_temperature : 125.0;\n"
        "  operating_conditions (ssgnp_0p72v_125c) { process : 1.0; voltage : 0.72; temperature : 125.0; }\n"
        "  cell (INVX1) {\n"
        "    pg_pin (VDD) { pg_type : primary_power; voltage_name : VDD; }\n"
        "    pg_pin (VSS) { pg_type : primary_ground; voltage_name : VSS; }\n"
        "    pin (A) { direction : input; }\n"
        "    pin (Y) { direction : output; function : \"!A\"; }\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )


class RustCliAndWebFullTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not RUST_BIN.is_file():
            raise unittest.SkipTest(f"Rust binary not built: {RUST_BIN}")

    def test_cli_three_tier_ux_and_full_daily_workflow(self):
        # 1. Verify top-level `--help` is clean and free of engineering pipeline jargon
        hp = _run_rs("--help")
        self.assertEqual(hp.returncode, 0)
        for cmd in ("sync", "status", "check", "accept", "export", "serve", "formal", "track", "ops", "plumbing", "debug"):
            self.assertIn(cmd, hp.stdout)
        for hidden in ("inventory-sources", "canonical-digest", "analyze-identities", "Path Trie", "12-table SQLite", "Stage 1 L0-L2"):
            self.assertNotIn(hidden, hp.stdout)

        with tempfile.TemporaryDirectory(prefix="qor_cli_full_") as td:
            tmp = Path(td)
            raw_root = tmp / "raw"
            work_root = tmp / "work"
            work_root.mkdir()
            _write_initial_raw(raw_root)

            # 2. One-shot `sync` for v1 -> rev_0001, then drop patch v2 & sync -> rev_0002
            r_sync = _run_rs("sync", "--work", str(work_root), "--raw-root", str(raw_root), "--no-formal")
            self.assertEqual(r_sync.returncode, 0, r_sync.stderr)
            sync_data = json.loads(r_sync.stdout)
            self.assertEqual(sync_data["libraries_synced"], 2)
            self.assertTrue(sync_data["catalog_rebuilt"])

            _add_patch_v2(raw_root)
            r_sync2 = _run_rs("sync", "--work", str(work_root), "--raw-root", str(raw_root), "--no-formal")
            self.assertEqual(r_sync2.returncode, 0, r_sync2.stderr)

            # 3. `status` before check -> unchecked count == 2
            r_st = _run_rs("status", "--work", str(work_root))
            self.assertEqual(r_st.returncode, 0, r_st.stderr)
            st_data = json.loads(r_st.stdout)
            self.assertEqual(st_data["summary"]["total"], 2)
            self.assertEqual(st_data["summary"]["unchecked"], 2)

            # 4. `check` both libraries
            r_c1 = _run_rs("check", "--work", str(work_root), "--vendor", "ACME", "--library", "stdcell_ok")
            self.assertEqual(r_c1.returncode, 0, r_c1.stderr)
            r_c2 = _run_rs("check", "--work", str(work_root), "--vendor", "ACME", "--library", "stdcell_fail")
            self.assertEqual(r_c2.returncode, 0, r_c2.stderr)
            self.assertEqual(json.loads(r_c2.stdout)["summary"]["verdict"], "FAIL")

            # 5. `accept` and `--rollback`
            r_acc1 = _run_rs(
                "accept",
                "--work", str(work_root),
                "--vendor", "ACME", "--library", "stdcell_ok",
                "--revision", "rev_0001", "--reason", "first signoff",
            )
            self.assertEqual(r_acc1.returncode, 0, r_acc1.stderr)
            r_acc2 = _run_rs(
                "accept",
                "--work", str(work_root),
                "--vendor", "ACME", "--library", "stdcell_ok",
                "--revision", "rev_0002", "--reason", "promote v2",
            )
            self.assertEqual(r_acc2.returncode, 0, r_acc2.stderr)
            r_rb = _run_rs(
                "accept", "--rollback",
                "--work", str(work_root),
                "--vendor", "ACME", "--library", "stdcell_ok",
                "--revision", "rev_0001", "--reason", "rollback test",
            )
            self.assertEqual(r_rb.returncode, 0, r_rb.stderr)

            # 6. `export` subcommands (overview, script, offline-pack, formal-filelist)
            ov_xlsx = tmp / "ov.xlsx"
            r_ov = _run_rs("export", "overview", "--work", str(work_root), "--output", str(ov_xlsx))
            self.assertEqual(r_ov.returncode, 0, r_ov.stderr)
            self.assertTrue(ov_xlsx.is_file())

            r_sc = _run_rs("export", "script", "--work", str(work_root), "--vendor", "ACME", "--library", "stdcell_ok", "--template", "pt_check")
            self.assertEqual(r_sc.returncode, 0, r_sc.stderr)
            self.assertNotIn("&gt;", r_sc.stdout)

            r_op = _run_rs("export", "offline-pack", "--work", str(work_root), "--vendor", "ACME", "--library", "stdcell_ok", "--markdown-only")
            self.assertEqual(r_op.returncode, 0, r_op.stderr)
            self.assertIn("ACME / stdcell_ok", r_op.stdout)

            # 7. Tier 2/3 groups + hidden legacy aliases
            self.assertEqual(_run_rs("track", "order", "--work", str(work_root), "--vendor", "ACME", "--library", "stdcell_ok").returncode, 0)
            self.assertEqual(_run_rs("ops", "agent-status", "--work", str(work_root)).returncode, 0)
            self.assertEqual(_run_rs("debug", "list-plugins").returncode, 0)
            self.assertEqual(_run_rs("list-plugins").returncode, 0)

    def test_web_clean_ia_deep_views_and_csrf_forms(self):
        with tempfile.TemporaryDirectory(prefix="qor_web_full_") as td:
            tmp = Path(td)
            raw_root = tmp / "raw"
            work_root = tmp / "work"
            work_root.mkdir()
            _write_initial_raw(raw_root)
            self.assertEqual(
                _run_rs("sync", "--work", str(work_root), "--raw-root", str(raw_root), "--no-formal").returncode,
                0,
            )
            _add_patch_v2(raw_root)
            self.assertEqual(
                _run_rs("sync", "--work", str(work_root), "--raw-root", str(raw_root), "--no-formal").returncode,
                0,
            )
            self.assertEqual(
                _run_rs("check", "--work", str(work_root), "--vendor", "ACME", "--library", "stdcell_ok").returncode,
                0,
            )
            self.assertEqual(
                _run_rs("check", "--work", str(work_root), "--vendor", "ACME", "--library", "stdcell_fail").returncode,
                0,
            )

            port = _free_port()
            proc = subprocess.Popen(
                [
                    str(RUST_BIN),
                    "serve",
                    "--work", str(work_root),
                    "--host", "127.0.0.1",
                    "--port", str(port),
                    "--static-dir", str(STATIC_DIR),
                ],
                cwd=str(REPO_ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                ready = False
                for _ in range(50):
                    try:
                        code, _, _ = _http_req(port, "GET", "/healthz")
                        if code == 200:
                            ready = True
                            break
                    except OSError:
                        time.sleep(0.1)
                self.assertTrue(ready, "server failed to start")

                # 1. Full Route-A Overview (`/` -> `path_overview.html`): FAIL sorted ahead of ok
                code, _, raw = _http_req(port, "GET", "/")
                self.assertEqual(code, 200)
                html = raw.decode("utf-8")
                self.assertIn("工作台总览", html)
                self.assertIn("catalog-section", html)
                self.assertIn("cat-group-toggle", html)
                self.assertIn("pd-agent-float", html)
                self.assertIn("af-drag-handle", html)
                self.assertLess(
                    html.index("stdcell_fail"),
                    html.index("stdcell_ok"),
                    "FAIL library must appear before non-FAIL library",
                )

                # 2. Cross-library search, 4-dim Catalog API & Python-compat paginated Catalog APIs
                code, _, raw = _http_req(port, "GET", "/api/v1/search?q=ssgnp")
                self.assertEqual(code, 200)
                sdata = json.loads(raw)
                self.assertGreaterEqual(sdata["count"], 1)

                code, _, raw = _http_req(port, "GET", "/api/v1/catalog/4dim")
                self.assertEqual(code, 200)
                cat4 = json.loads(raw)
                for key in ("check_items", "rule_groups", "changes", "objects", "corners"):
                    self.assertIn(key, cat4)
                self.assertGreaterEqual(len(cat4["check_items"]), 1)
                self.assertGreaterEqual(len(cat4["rule_groups"]), 1)
                self.assertGreaterEqual(len(cat4["objects"]), 1)
                self.assertGreaterEqual(len(cat4["corners"]), 1)

                code, _, raw = _http_req(port, "GET", "/api/v1/catalog/check-items?limit=25")
                self.assertEqual(code, 200)
                ci_data = json.loads(raw)
                self.assertGreaterEqual(ci_data["total"], 1)
                self.assertIn("rule_groups", ci_data)

                # 3. Full Route-A Single Library page (`path_library.html`) + Sequence Organizer + ADR-0007 + Narrative + Floating Agent
                code, _, raw = _http_req(port, "GET", "/path/library?vendor=ACME&library=stdcell_ok")
                self.assertEqual(code, 200)
                lhtml = raw.decode("utf-8")
                for marker in (
                    "版本文件清单",
                    "质量检查",
                    "交付顺序与分组",
                    "sequence_organizer.js",
                    "adr0007-composition-card",
                    "有效版组建",
                    "最新 RAW 交付",
                    "pd-agent-float",
                ):
                    self.assertIn(marker, lhtml)

                code, _, raw = _http_req(port, "GET", "/path/library?vendor=ACME&library=stdcell_fail")
                self.assertEqual(code, 200)
                fhtml = raw.decode("utf-8")
                self.assertIn("质检失败", fhtml)

                code, _, raw = _http_req(port, "GET", "/api/v1/evolution?vendor=ACME&library=stdcell_ok")
                self.assertEqual(code, 200)
                evo = json.loads(raw)
                self.assertEqual(evo["revision_count"], 2)
                rev2 = evo["revisions"][1]
                self.assertEqual(rev2["revision"], "rev_0002")
                self.assertEqual(rev2["removed"], 0, "LEF omitted from patch v2 must NOT be counted as removed")
                self.assertEqual(rev2["inherited"], 1, "LEF from v1 must be inherited")
                self.assertEqual(rev2["updated"], 1, "LIB updated in v2")

                # 4. Delivery Sequence Organizer (GET + CSRF-protected POST apply)
                code, _, raw = _http_req(port, "GET", "/api/v1/organizer?vendor=ACME&library=stdcell_ok")
                self.assertEqual(code, 200)
                org = json.loads(raw)
                self.assertEqual(org["delivery_count"], 2)

                _, _, tok_raw = _http_req(port, "GET", "/api/v1/csrf-token")
                csrf = json.loads(tok_raw)["csrf_token"]

                code, _, raw = _http_req(
                    port,
                    "POST",
                    "/api/v1/organizer/apply",
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
                    body=json.dumps({
                        "vendor": "ACME",
                        "library": "stdcell_ok",
                        "custom_order": ["20260120_v2", "20260110_v1"],
                        "excluded_versions": [],
                        "ip_list": ["CORE_STDCELL", "AUX_IO"],
                        "ip_assignments": {
                            "20260110_v1": ["CORE_STDCELL"],
                            "20260120_v2": ["CORE_STDCELL", "AUX_IO"],
                        },
                        "reason": "verified order & business IP split",
                    }).encode("utf-8"),
                )
                self.assertEqual(code, 200, raw.decode("utf-8", "ignore"))
                self.assertTrue(
                    (work_root / "libraries/ACME/stdcell_ok/config/delivery_organizer.json").is_file()
                )
                self.assertTrue(
                    (work_root / "libraries/ACME/stdcell_ok/ip_partition.json").is_file()
                )
                # Verify Business IP switcher & All-IP overview appear on library page & overview
                code, _, raw = _http_req(port, "GET", "/path/library?vendor=ACME&library=stdcell_ok&ip=CORE_STDCELL")
                self.assertEqual(code, 200)
                ip_html = raw.decode("utf-8")
                self.assertIn("业务 IP 轨道", ip_html)
                self.assertIn("CORE_STDCELL", ip_html)
                self.assertIn("AUX_IO", ip_html)
                self.assertIn("全部业务 IP 总览", ip_html)

                code, _, raw = _http_req(port, "GET", "/path/index?vendor=ACME&library=stdcell_ok")
                self.assertEqual(code, 200)
                idx_html = raw.decode("utf-8")
                self.assertIn("文件索引", idx_html)
                self.assertIn("file-index-table", idx_html)

                # Verify pd_lib_agent Skills API
                code, _, raw = _http_req(port, "GET", "/api/v1/agent/skills")
                self.assertEqual(code, 200)
                sk_data = json.loads(raw)
                self.assertEqual(sk_data["agent"], "pd_lib_agent")
                sk_names = [s["name"] for s in sk_data["skills"]]
                for req_sk in ("ai-lib-qor-reviewer", "ai-lib-l-curator", "ai-lib-ops-publisher", "ai-lib-check-extender"):
                    self.assertIn(req_sk, sk_names)

                code, _, raw = _http_req(port, "GET", "/api/v1/agent/skills/ai-lib-qor-reviewer")
                self.assertEqual(code, 200)
                self.assertIn("body", json.loads(raw))

                # 5. FileFacts inspection via `/api/v1/facts` & `/path/facts/view`
                latest_rpt = json.loads(
                    (work_root / "libraries/ACME/stdcell_ok/latest_check.json").read_text(encoding="utf-8")
                )
                fact_id = next(iter(latest_rpt["facts_evidence"].keys()))
                check_fname = (work_root / "libraries/ACME/stdcell_ok/latest_check.json").resolve().name
                code, _, raw = _http_req(
                    port,
                    "GET",
                    f"/api/v1/facts?vendor=ACME&library=stdcell_ok&check={check_fname}&ref={fact_id}",
                )
                self.assertEqual(code, 200, raw.decode("utf-8", "ignore"))
                fdata = json.loads(raw)
                self.assertGreaterEqual(fdata["object_count"], 1)

                code, _, _ = _http_req(
                    port,
                    "GET",
                    f"/path/facts/view?vendor=ACME&library=stdcell_ok&check={check_fname}&ref={fact_id}",
                )
                self.assertEqual(code, 200)

                # 6. Formal portal, assets API, filelist, catalog Excel, System Ops, Help, Agent page
                for uri in ("/path/formal", "/api/v1/formal/assets", "/path/formal/filelist.txt", "/system", "/path/help", "/agent"):
                    c, _, _ = _http_req(port, "GET", uri)
                    self.assertEqual(c, 200, f"{uri} returned {c}")

                # 6b. Agent LLM Config (0600 atomic write, key preservation, redaction, clear) & Offline Chat fallback
                c, _, raw = _http_req(
                    port,
                    "POST",
                    "/api/v1/agent/config",
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
                    body=json.dumps({
                        "enabled": False,
                        "base_url": "https://llm.corp.internal/v1",
                        "model": "qwen2.5-coder-32b",
                        "api_key": "sk-secret-9988776655",
                        "timeout_secs": 45,
                        "max_tool_rounds": 8,
                    }).encode("utf-8"),
                )
                self.assertEqual(c, 200, raw.decode("utf-8", "ignore"))
                cfg_st = json.loads(raw)
                self.assertTrue(cfg_st["api_key_configured"])
                self.assertNotIn("sk-secret-9988776655", raw.decode("utf-8"))
                cfg_path = work_root / "agent_config.json"
                self.assertTrue(cfg_path.is_file())
                self.assertEqual(cfg_path.stat().st_mode & 0o777, 0o600)

                # Blank api_key preserves existing key
                c, _, raw = _http_req(
                    port,
                    "POST",
                    "/api/v1/agent/config",
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
                    body=json.dumps({
                        "enabled": False,
                        "base_url": "https://llm.corp.internal/v1",
                        "model": "qwen2.5-coder-32b",
                        "api_key": "",
                    }).encode("utf-8"),
                )
                self.assertEqual(c, 200)
                self.assertTrue(json.loads(raw)["api_key_configured"])

                # Offline chat fallback when enabled=False
                c, _, raw = _http_req(
                    port,
                    "POST",
                    "/api/v1/agent/chat",
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
                    body=json.dumps({
                        "vendor": "ACME",
                        "library": "stdcell_fail",
                        "message": "为什么失败？",
                    }).encode("utf-8"),
                )
                self.assertEqual(c, 200, raw.decode("utf-8", "ignore"))
                chat_res = json.loads(raw)
                self.assertEqual(chat_res["agent"], "pd_lib_agent")
                self.assertEqual(chat_res["mode"], "offline_fallback")
                self.assertIn("ai-lib-qor-reviewer", chat_res["activated_skills"])
                self.assertEqual(chat_res["gate"]["level"], "L0")
                self.assertIn("stdcell_fail", chat_res["reply"])

                # Clear api_key
                c, _, raw = _http_req(
                    port,
                    "POST",
                    "/api/v1/agent/config",
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
                    body=json.dumps({
                        "enabled": False,
                        "base_url": "",
                        "model": "gpt-4o-mini",
                        "clear_api_key": True,
                    }).encode("utf-8"),
                )
                self.assertEqual(c, 200)
                self.assertFalse(json.loads(raw)["api_key_configured"])

                c, _, xlsx_bytes = _http_req(port, "GET", "/path/formal/catalog.xlsx")
                self.assertEqual(c, 200)
                f_xlsx = tmp / "formal_cat.xlsx"
                f_xlsx.write_bytes(xlsx_bytes)
                wb = openpyxl.load_workbook(f_xlsx, read_only=True)
                try:
                    self.assertEqual(wb.sheetnames, ["01-工作区库总览"])
                finally:
                    wb.close()

                # 7. Form-based CSRF acceptance (`POST /path/acceptance`): 403 without csrf, 303 with csrf
                bad_form = urlencode({
                    "vendor": "ACME", "library": "stdcell_ok", "revision": "rev_0002", "reason": "no csrf"
                }).encode("utf-8")
                c, _, _ = _http_req(
                    port, "POST", "/path/acceptance",
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                    body=bad_form,
                )
                self.assertEqual(c, 403)

                good_form = urlencode({
                    "csrf": csrf, "vendor": "ACME", "library": "stdcell_ok", "revision": "rev_0002", "reason": "human signoff"
                }).encode("utf-8")
                c, _, _ = _http_req(
                    port, "POST", "/path/acceptance",
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                    body=good_form,
                )
                self.assertEqual(c, 303)

                # Verify acceptance pointer persisted
                c, _, acc_raw = _http_req(port, "GET", "/api/v1/libraries/ACME/stdcell_ok/acceptance")
                self.assertEqual(c, 200)
                self.assertEqual(json.loads(acc_raw)["accepted_revision"], "rev_0002")
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                if proc.stdout is not None:
                    proc.stdout.close()
                if proc.stderr is not None:
                    proc.stderr.close()

    def test_multi_delivery_multi_business_ip_simulation_and_web_apis(self):
        """End-to-end simulation: 3 RAW deliveries x 2 Business IPs (no Formal/NL),
        verifying 1-delivery=1-cumulative-rev, real source_version display (no rev_0001 rev_0001),
        unified FULL/PATCH + Business IP organizer, config/partition/check APIs (JSON & Form)."""
        with tempfile.TemporaryDirectory(prefix="qor_multi_ip_sim_") as td:
            tmp = Path(td)
            raw_root = tmp / "raw"
            work_root = tmp / "work"
            work_root.mkdir()

            def _lef(macro: str, pins: list[str]) -> str:
                pin_blocks = "\n".join(
                    f"  PIN {p}\n    DIRECTION INPUT ;\n  END {p}" for p in pins
                )
                return f"VERSION 5.8 ;\nMACRO {macro}\n  CLASS BLOCK ;\n  SIZE 10.0 BY 10.0 ;\n{pin_blocks}\nEND {macro}\nEND LIBRARY\n"

            def _lib(cell: str, pins: list[str]) -> str:
                pin_blocks = "\n".join(
                    f"    pin({p}) {{ direction : input; }}" for p in pins
                )
                return f'library({cell}_tt_0p80v_25c) {{\n  nom_voltage : 0.80;\n  cell({cell}) {{\n{pin_blocks}\n  }}\n}}\n'

            # 3 chronological RAW deliveries with mixed files for 2 Business IPs: cm_serdes_top & txrx_top
            for ver, cm_pins, tx_pins, extra_cm in [
                ("20260703_dwc_phy_v1", ["CLK", "RST"], ["TXP", "TXN"], False),
                ("20261016_dwc_phy_v2", ["CLK", "RST", "EN"], ["TXP", "TXN"], True),
                ("20261204_dwc_phy_v3", ["CLK", "RST", "EN", "DBG"], ["TXP", "TXN", "RXP"], False),
            ]:
                d = raw_root / "Vendor_A" / "PCIE" / ver
                (d / "lef").mkdir(parents=True, exist_ok=True)
                (d / "lib").mkdir(parents=True, exist_ok=True)
                (d / "lef" / "cm_serdes_top.lef").write_text(_lef("cm_serdes_top", cm_pins), encoding="utf-8")
                (d / "lib" / "cm_serdes_top_tt_0p80v_25c.lib").write_text(_lib("cm_serdes_top", cm_pins), encoding="utf-8")
                (d / "lef" / "txrx_top.lef").write_text(_lef("txrx_top", tx_pins), encoding="utf-8")
                (d / "lib" / "txrx_top_tt_0p80v_25c.lib").write_text(_lib("txrx_top", tx_pins), encoding="utf-8")
                if extra_cm:
                    (d / "lef" / "cm_serdes_top_aux.lef").write_text(_lef("cm_serdes_top_aux", ["A"]), encoding="utf-8")

            # 1. Sync with NO Formal/NL at all -> 3 deliveries MUST emit 3 cumulative effective revisions!
            r_sync = _run_rs("sync", "--work", str(work_root), "--raw-root", str(raw_root), "--no-formal")
            self.assertEqual(r_sync.returncode, 0, r_sync.stderr)
            eff_dir = work_root / "libraries" / "Vendor_A" / "PCIE" / "effective"
            eff_files = sorted(eff_dir.glob("effective_PCIE_*.json"))
            self.assertEqual(
                [p.name for p in eff_files],
                ["effective_PCIE_001.json", "effective_PCIE_002.json", "effective_PCIE_003.json"],
                "3 RAW deliveries must produce 3 cumulative effective revisions (rev_0001..rev_0003)",
            )
            e1 = json.loads(eff_files[0].read_text(encoding="utf-8"))
            e2 = json.loads(eff_files[1].read_text(encoding="utf-8"))
            e3 = json.loads(eff_files[2].read_text(encoding="utf-8"))
            self.assertEqual(e1["applied_deliveries"], ["20260703_dwc_phy_v1"])
            self.assertEqual(e2["applied_deliveries"], ["20260703_dwc_phy_v1", "20261016_dwc_phy_v2"])
            self.assertEqual(e3["applied_deliveries"], ["20260703_dwc_phy_v1", "20261016_dwc_phy_v2", "20261204_dwc_phy_v3"])
            # Cumulative replacement: cm_serdes_top_aux.lef from v2 must still be inherited into rev_0003!
            self.assertIn("20261016_dwc_phy_v2", e3["views"]["LEF"])

            # 2. Boot Rust Workbench and exercise ALL Business IP + Organizer + FULL/PATCH + Check + Config APIs
            port = _free_port()
            proc = subprocess.Popen(
                [
                    str(RUST_BIN),
                    "serve",
                    "--work", str(work_root),
                    "--host", "127.0.0.1",
                    "--port", str(port),
                    "--static-dir", str(STATIC_DIR),
                ],
                cwd=str(REPO_ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                ready = False
                for _ in range(50):
                    try:
                        code, _, _ = _http_req(port, "GET", "/healthz")
                        if code == 200:
                            ready = True
                            break
                    except OSError:
                        time.sleep(0.1)
                self.assertTrue(ready, "server failed to start")

                code, _, raw = _http_req(port, "GET", "/path/library?vendor=Vendor_A&library=PCIE")
                self.assertEqual(code, 200)
                m = re.search(r'name="csrf"[^>]*value="([^"]+)"', raw.decode("utf-8"))
                self.assertIsNotNone(m)
                csrf = m.group(1)

                # 2a. GET/POST /api/v1/config (库属性与分轨 drawer) + /api/v1/corner-table
                c, _, raw = _http_req(port, "GET", "/api/v1/config?vendor=Vendor_A&library=PCIE")
                self.assertEqual(c, 200)
                self.assertTrue(json.loads(raw)["ok"])

                c, _, raw = _http_req(port, "GET", "/api/v1/corner-table")
                self.assertEqual(c, 200)
                self.assertTrue(json.loads(raw)["ok"])

                c, _, raw = _http_req(
                    port,
                    "POST",
                    "/api/v1/config",
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
                    body=json.dumps({
                        "vendor": "Vendor_A",
                        "library": "PCIE",
                        "updates": {
                            "ip_type": "PHY",
                            "ip_list": ["cm_serdes_top", "txrx_top"],
                        },
                    }).encode("utf-8"),
                )
                self.assertEqual(c, 200, raw.decode("utf-8", "ignore"))
                cfg_res = json.loads(raw)
                self.assertTrue(cfg_res["ok"])

                # Both Business IP tracks must now have 3 cumulative revisions each!
                cm_effs = sorted(eff_dir.glob("effective_PCIE__cm_serdes_top_*.json"))
                tx_effs = sorted(eff_dir.glob("effective_PCIE__txrx_top_*.json"))
                self.assertEqual(len(cm_effs), 3, f"expected 3 revs for cm_serdes_top, got {cm_effs}")
                self.assertEqual(len(tx_effs), 3, f"expected 3 revs for txrx_top, got {tx_effs}")

                # 2b. GET /api/v1/organizer?include_files=1 & POST /api/v1/organizer/apply (sequence_organizer.js payload + FULL/PATCH)
                c, _, raw = _http_req(port, "GET", "/api/v1/organizer?vendor=Vendor_A&library=PCIE&include_files=1")
                self.assertEqual(c, 200)
                org_state = json.loads(raw)
                self.assertEqual(org_state["mode"], "multi_track")
                self.assertEqual(sorted(org_state["ip_list"]), ["cm_serdes_top", "txrx_top"])
                self.assertIn("20261204_dwc_phy_v3", org_state["files_by_version"])

                c, _, raw = _http_req(
                    port,
                    "POST",
                    "/api/v1/organizer/apply",
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
                    body=json.dumps({
                        "vendor": "Vendor_A",
                        "library": "PCIE",
                        "order": ["20260703_dwc_phy_v1", "20261016_dwc_phy_v2", "20261204_dwc_phy_v3"],
                        "excluded": [],
                        "ip_list": ["cm_serdes_top", "txrx_top"],
                        "tracks": {
                            "cm_serdes_top": ["20260703_dwc_phy_v1", "20261016_dwc_phy_v2", "20261204_dwc_phy_v3"],
                            "txrx_top": ["20260703_dwc_phy_v1", "20261016_dwc_phy_v2", "20261204_dwc_phy_v3"],
                        },
                        "package_kinds": {
                            "20260703_dwc_phy_v1": "FULL",
                            "20261016_dwc_phy_v2": "PATCH",
                            "20261204_dwc_phy_v3": "FULL",
                        },
                        "refresh": True,
                    }).encode("utf-8"),
                )
                self.assertEqual(c, 200, raw.decode("utf-8", "ignore"))
                apply_res = json.loads(raw)
                self.assertTrue(apply_res["ok"])
                # FULL on v3 resets inheritance chain -> rev_0004 only has v3
                self.assertEqual(apply_res["evolved"]["base_full"], "20261204_dwc_phy_v3")
                self.assertEqual(apply_res["evolved"]["applied_deliveries"], ["20261204_dwc_phy_v3"])

                def _wait_job(job_rec: dict) -> dict:
                    jid = job_rec["job_id"]
                    for _ in range(80):
                        sc, _, sraw = _http_req(port, "GET", f"/api/v1/jobs/{jid}")
                        self.assertEqual(sc, 200)
                        st = json.loads(sraw)
                        if st["status"] in ("SUCCEEDED", "FAILED", "CANCELLED"):
                            return st
                        time.sleep(0.05)
                    return job_rec

                # 2c. POST /api/v1/jobs/check with BOTH JSON (business_ip) and Form-urlencoded (ip)
                c, _, raw = _http_req(
                    port,
                    "POST",
                    "/api/v1/jobs/check",
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
                    body=json.dumps({
                        "vendor": "Vendor_A",
                        "library": "PCIE",
                        "business_ip": "cm_serdes_top",
                        "baseline": "__none__",
                    }).encode("utf-8"),
                )
                self.assertEqual(c, 200, raw.decode("utf-8", "ignore"))
                self.assertEqual(_wait_job(json.loads(raw))["status"], "SUCCEEDED")

                form_body = urlencode({
                    "vendor": "Vendor_A",
                    "library": "PCIE",
                    "ip": "txrx_top",
                    "baseline": "__none__",
                }).encode("utf-8")
                c, _, raw = _http_req(
                    port,
                    "POST",
                    "/api/v1/jobs/check",
                    headers={"Content-Type": "application/x-www-form-urlencoded", "X-CSRF-Token": csrf},
                    body=form_body,
                )
                self.assertEqual(c, 200, raw.decode("utf-8", "ignore"))
                self.assertEqual(_wait_job(json.loads(raw))["status"], "SUCCEEDED")

                # 2d. Inspect rendered HTML for Business IP track: real source_version shown, NO rev_XXXX rev_XXXX duplicate, Business IP sidebar present!
                c, _, raw = _http_req(port, "GET", "/path/library?vendor=Vendor_A&library=PCIE&ip=cm_serdes_top")
                self.assertEqual(c, 200)
                ip_html = raw.decode("utf-8")
                self.assertIn("20261204_dwc_phy_v3", ip_html)
                self.assertIn("cm_serdes_top", ip_html)
                self.assertIn("txrx_top", ip_html)
                self.assertIn("业务 IP (2)", ip_html)
                self.assertIn("全部业务 IP 总览", ip_html)
                self.assertIn("版本属性（FULL / PATCH）与文件范围", ip_html)
                # Ensure no duplicate `<span ...>rev_0004</span> <span class="chip ...">rev_0004</span>`
                self.assertNotRegex(ip_html, r">rev_\d{4}</span>\s*<span[^>]*class=\"chip[^\"]*\"[^>]*>rev_\d{4}</span>")
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                if proc.stdout is not None:
                    proc.stdout.close()
                if proc.stderr is not None:
                    proc.stderr.close()


if __name__ == "__main__":
    unittest.main()
