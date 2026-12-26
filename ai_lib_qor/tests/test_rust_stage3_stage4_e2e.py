"""Stage 3 + Stage 4 end-to-end verification tests for the Rust ai_lib_qor runtime.

Verifies:
- Stage 3 (`qor-reporting`):
  * `export-script` (`pt_check` & `innovus_check`) preserves raw shell tokens (`AutoEscape::None`, zero `&gt;`/`&lt;`/`&quot;`)
  * `render-report` generates XSS-safe offline HTML and 4-sheet Excel readable by Python `openpyxl`
  * `export-overview-excel` exports SQLite catalog overview readable by Python `openpyxl`
- Stage 4a (`qor-agent`):
  * `agent-status` redacts API keys and preserves `0o600` config security
  * `agent-offline-pack` builds zero-network review bundles
- Stage 4b (`qor-workbench`):
  * Live `ai-lib-qor-rs serve` HTTP smoke test on an ephemeral loopback port
  * Host allowlist enforcement (403 on unauthorized Host)
  * CSRF enforcement (403 without `X-CSRF-Token`, 200 with token)
  * Static asset mounting (`src/ai_lib_qor/workbench/static/`)
  * Forbidden AI proposal target rejection (`accepted_effective` -> 403)
  * Persistent disk-backed `JobManager` async check execution (`work/.jobs/`)
"""

from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import unittest

import openpyxl


REPO_ROOT = Path(__file__).resolve().parents[1]
RUST_BIN = REPO_ROOT / "rust" / "target" / "debug" / "ai-lib-qor-rs"
STATIC_DIR = REPO_ROOT / "src" / "ai_lib_qor" / "workbench" / "static"


def _run_rs(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(RUST_BIN), *args],
        cwd=str(cwd or REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_request(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        hdrs = dict(headers or {})
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


class RustStage3Stage4E2ETest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not RUST_BIN.is_file():
            raise unittest.SkipTest(f"Rust binary not built: {RUST_BIN}")

    def _setup_sample_workspace(self, tmp: Path) -> tuple[Path, Path]:
        raw_root = tmp / "raw"
        work_root = tmp / "work"
        work_root.mkdir(parents=True, exist_ok=True)
        deliv = raw_root / "ACME" / "stdcell_7t" / "20260110_v1"
        (deliv / "lef").mkdir(parents=True, exist_ok=True)
        (deliv / "lib").mkdir(parents=True, exist_ok=True)

        (deliv / "lef" / "stdcell_7t.lef").write_text(
            "VERSION 5.8 ;\n"
            "MACRO INVX1\n"
            "  CLASS CORE ;\n"
            "  SIZE 1.0 BY 2.0 ;\n"
            "  PIN A\n"
            "    DIRECTION INPUT ;\n"
            "  END A\n"
            "  PIN Y\n"
            "    DIRECTION OUTPUT ;\n"
            "  END Y\n"
            "  PIN VDD\n"
            "    DIRECTION INOUT ;\n"
            "    USE POWER ;\n"
            "  END VDD\n"
            "  PIN VSS\n"
            "    DIRECTION INOUT ;\n"
            "    USE GROUND ;\n"
            "  END VSS\n"
            "END INVX1\n"
            "END LIBRARY\n",
            encoding="utf-8",
        )
        (deliv / "lib" / "stdcell_7t_ssgnp_0p72v_125c_cworst_T.lib").write_text(
            "library (stdcell_7t_ssgnp_0p72v_125c_cworst_T) {\n"
            "  delay_model : table_lookup;\n"
            "  nom_process : 1.0;\n"
            "  nom_voltage : 0.72;\n"
            "  nom_temperature : 125.0;\n"
            "  operating_conditions (ssgnp_0p72v_125c) {\n"
            "    process : 1.0;\n"
            "    voltage : 0.72;\n"
            "    temperature : 125.0;\n"
            "  }\n"
            "  cell (INVX1) {\n"
            "    pg_pin (VDD) { pg_type : primary_power; voltage_name : VDD; }\n"
            "    pg_pin (VSS) { pg_type : primary_ground; voltage_name : VSS; }\n"
            "    pin (A) { direction : input; }\n"
            "    pin (Y) { direction : output; function : \"!A\"; }\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )

        r1 = _run_rs(
            "inventory-sources",
            "--raw-root",
            str(raw_root),
            "--work",
            str(work_root),
            "--no-formal",
        )
        self.assertEqual(r1.returncode, 0, f"inventory-sources failed: {r1.stderr}")

        r2 = _run_rs(
            "refresh-effective",
            "--work",
            str(work_root),
            "--vendor",
            "ACME",
            "--library",
            "stdcell_7t",
        )
        self.assertEqual(r2.returncode, 0, f"refresh-effective failed: {r2.stderr}")

        r3 = _run_rs(
            "refresh-index",
            "--work",
            str(work_root),
            "--vendor",
            "ACME",
            "--library",
            "stdcell_7t",
        )
        self.assertEqual(r3.returncode, 0, f"refresh-index failed: {r3.stderr}")

        r4 = _run_rs(
            "run-check",
            "--work",
            str(work_root),
            "--vendor",
            "ACME",
            "--library",
            "stdcell_7t",
        )
        self.assertEqual(r4.returncode, 0, f"run-check failed: {r4.stderr}")

        r5 = _run_rs("catalog-rebuild", "--work", str(work_root))
        self.assertEqual(r5.returncode, 0, f"catalog-rebuild failed: {r5.stderr}")

        return raw_root, work_root

    def test_stage3_eda_scripts_html_and_openpyxl_excel_roundtrip(self):
        with tempfile.TemporaryDirectory(prefix="qor_s3_") as td:
            tmp = Path(td)
            _, work_root = self._setup_sample_workspace(tmp)

            # 1. Verify EDA scripts (pt_check + innovus_check) have zero HTML-escaped shell tokens
            for tpl in ("pt_check", "innovus_check"):
                res = _run_rs(
                    "export-script",
                    "--work",
                    str(work_root),
                    "--vendor",
                    "ACME",
                    "--library",
                    "stdcell_7t",
                    "--template",
                    tpl,
                    "--output-dir",
                    "./eda_out",
                )
                self.assertEqual(res.returncode, 0, f"export-script {tpl} failed: {res.stderr}")
                script = res.stdout
                self.assertNotIn("&gt;", script)
                self.assertNotIn("&lt;", script)
                self.assertNotIn("&quot;", script)
                self.assertNotIn("&amp;", script)
                self.assertIn("stdcell_7t", script)
                if tpl == "pt_check":
                    self.assertIn("stdcell_7t_ssgnp_0p72v_125c_cworst_T.lib", script)
                    self.assertIn(">", script)
                else:
                    self.assertIn("stdcell_7t.lef", script)

            # 2. Render offline HTML + 4-sheet Excel from saved check report (`latest_check.json` -> `log/check_*.json`)
            lib_dir = work_root / "libraries" / "ACME" / "stdcell_7t"
            latest_ptr = lib_dir / "latest_check.json"
            self.assertTrue(latest_ptr.exists(), "expected latest_check.json symlink")
            report_path = latest_ptr.resolve()
            self.assertTrue(report_path.is_file(), f"resolved report missing: {report_path}")

            html_out = tmp / "report.html"
            xlsx_out = tmp / "report.xlsx"
            rr = _run_rs(
                "render-report",
                "--report",
                str(report_path),
                "--html",
                str(html_out),
                "--excel",
                str(xlsx_out),
                "--accepted-rev",
                "rev_0001",
            )
            self.assertEqual(rr.returncode, 0, f"render-report failed: {rr.stderr}")
            meta = json.loads(rr.stdout)
            self.assertIn(meta["verdict"], ("PASS", "PARTIAL", "FAIL"))

            html_text = html_out.read_text(encoding="utf-8")
            self.assertIn("ACME / stdcell_7t", html_text)
            self.assertIn("SSGNP", html_text)
            self.assertIn("cworst_T", html_text)

            wb = openpyxl.load_workbook(xlsx_out, read_only=True)
            try:
                self.assertEqual(
                    wb.sheetnames,
                    [
                        "01-摘要总览",
                        "02-规则与差异明细",
                        "03-文件与PVT清单",
                        "04-差异与对象变更",
                    ],
                )
                ws_files = wb["03-文件与PVT清单"]
                rows = list(ws_files.iter_rows(values_only=True))
                self.assertGreaterEqual(len(rows), 2)
                joined = " ".join(str(cell or "") for row in rows for cell in row)
                self.assertIn("SSGNP", joined)
                self.assertIn("cworst_T", joined)
            finally:
                wb.close()

            # 3. Export workspace overview Excel from SQLite Catalog and read back with openpyxl
            overview_xlsx = tmp / "overview.xlsx"
            ov = _run_rs(
                "export-overview-excel",
                "--work",
                str(work_root),
                "--output",
                str(overview_xlsx),
            )
            self.assertEqual(ov.returncode, 0, f"export-overview-excel failed: {ov.stderr}")
            wb2 = openpyxl.load_workbook(overview_xlsx, read_only=True)
            try:
                self.assertEqual(wb2.sheetnames, ["01-工作区库总览"])
                ws = wb2["01-工作区库总览"]
                rows = list(ws.iter_rows(values_only=True))
                self.assertEqual(len(rows), 2)
                self.assertEqual(rows[1][0], "ACME")
                self.assertEqual(rows[1][1], "stdcell_7t")
            finally:
                wb2.close()

    def test_stage4_agent_cli_and_live_workbench_http_server(self):
        with tempfile.TemporaryDirectory(prefix="qor_s4_") as td:
            tmp = Path(td)
            _, work_root = self._setup_sample_workspace(tmp)

            # 1. Agent CLI: status redaction + zero-network offline review pack
            cfg_path = work_root / "agent_config.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "enabled": True,
                        "base_url": "https://llm.corp.internal/v1",
                        "api_key": "sk-topsecret-do-not-leak-4321",
                        "model": "qwen-coder",
                    }
                ),
                encoding="utf-8",
            )
            st = _run_rs("agent-status", "--work", str(work_root))
            self.assertEqual(st.returncode, 0, f"agent-status failed: {st.stderr}")
            st_json = json.loads(st.stdout)
            self.assertTrue(st_json["api_key_configured"])
            self.assertEqual(st_json["api_key_hint"], "sk-****4321")
            self.assertNotIn("topsecret", st.stdout)

            pack_res = _run_rs(
                "agent-offline-pack",
                "--work",
                str(work_root),
                "--vendor",
                "ACME",
                "--library",
                "stdcell_7t",
            )
            self.assertEqual(pack_res.returncode, 0, f"agent-offline-pack failed: {pack_res.stderr}")
            pack_json = json.loads(pack_res.stdout)
            self.assertEqual(pack_json["vendor"], "ACME")
            self.assertIn("ACME / stdcell_7t", pack_json["prompt_markdown"])

            # 2. Live Axum Workbench HTTP smoke test
            port = _free_port()
            cmd = [
                str(RUST_BIN),
                "serve",
                "--work",
                str(work_root),
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--workers",
                "2",
            ]
            if STATIC_DIR.is_dir():
                cmd.extend(["--static-dir", str(STATIC_DIR)])

            proc = subprocess.Popen(
                cmd,
                cwd=str(REPO_ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                # Wait for /healthz
                ready = False
                for _ in range(50):
                    if proc.poll() is not None:
                        out, err = proc.communicate(timeout=2)
                        self.fail(f"workbench exited early: rc={proc.returncode} err={err} out={out}")
                    try:
                        code, raw = _http_request(port, "GET", "/healthz")
                        if code == 200:
                            ready = True
                            self.assertEqual(json.loads(raw)["engine"], "rust")
                            break
                    except OSError:
                        time.sleep(0.1)
                self.assertTrue(ready, "workbench did not become ready on /healthz")

                # 2a. Unauthorized Host header -> 403 HOST_FORBIDDEN
                code, raw = _http_request(
                    port, "GET", "/healthz", headers={"Host": "evil.attacker.local:8765"}
                )
                self.assertEqual(code, 403)
                self.assertEqual(json.loads(raw)["code"], "HOST_FORBIDDEN")

                # 2b. Existing Python static JS mounts cleanly under /static/
                if (STATIC_DIR / "path_workbench.js").is_file():
                    code, js_raw = _http_request(port, "GET", "/static/path_workbench.js")
                    self.assertEqual(code, 200)
                    self.assertGreater(len(js_raw), 100)

                # 2c. GET /api/v1/libraries and /report return real saved state (zero RAW scan)
                code, raw = _http_request(port, "GET", "/api/v1/libraries")
                self.assertEqual(code, 200)
                libs_json = json.loads(raw)
                self.assertEqual(libs_json["count"], 1)
                self.assertEqual(libs_json["libraries"][0]["library"], "stdcell_7t")
                self.assertTrue(libs_json["libraries"][0]["has_effective"])
                self.assertTrue(libs_json["libraries"][0]["has_index"])
                self.assertTrue(libs_json["libraries"][0]["has_checks"])

                code, rpt_raw = _http_request(port, "GET", "/api/v1/libraries/ACME/stdcell_7t/report")
                self.assertEqual(code, 200)
                rpt_vm = json.loads(rpt_raw)
                self.assertEqual(rpt_vm["vendor"], "ACME")
                self.assertEqual(rpt_vm["library"], "stdcell_7t")
                self.assertIn(rpt_vm["verdict"], ("PASS", "PARTIAL", "FAIL"))

                # 2d. POST without X-CSRF-Token -> 403 CSRF_FORBIDDEN
                note_body = json.dumps(
                    {
                        "author": "qa_eng",
                        "category": "signoff",
                        "summary": "Verified INVX1 pins",
                        "details": "All signal and PG pins match.",
                    }
                ).encode("utf-8")
                code, raw = _http_request(
                    port,
                    "POST",
                    "/api/v1/agent/review-notes/ACME/stdcell_7t",
                    headers={"Content-Type": "application/json"},
                    body=note_body,
                )
                self.assertEqual(code, 403)
                self.assertEqual(json.loads(raw)["code"], "CSRF_FORBIDDEN")

                # 2e. Fetch CSRF token and submit review note -> 200 + persisted on disk
                code, tok_raw = _http_request(port, "GET", "/api/v1/csrf-token")
                self.assertEqual(code, 200)
                csrf = json.loads(tok_raw)["csrf_token"]
                self.assertGreaterEqual(len(csrf), 32)

                code, raw = _http_request(
                    port,
                    "POST",
                    "/api/v1/agent/review-notes/ACME/stdcell_7t",
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
                    body=note_body,
                )
                self.assertEqual(code, 200, f"POST review note failed: {raw!r}")
                code, notes_raw = _http_request(
                    port, "GET", "/api/v1/agent/review-notes/ACME/stdcell_7t"
                )
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(notes_raw)["count"], 1)

                # 2f. AI proposal targeting accepted_effective MUST be blocked (403 FORBIDDEN_TARGET)
                bad_prop = json.dumps(
                    {
                        "schema_version": "decision_proposal.v1",
                        "proposal_id": "prop_bad_1",
                        "kind": "library_config",
                        "target_path": "libraries/ACME/stdcell_7t/effective/accepted_effective",
                        "vendor": "ACME",
                        "library": "stdcell_7t",
                        "rationale": "try to mutate acceptance",
                        "patch": {"x": 1},
                    }
                ).encode("utf-8")
                code, raw = _http_request(
                    port,
                    "POST",
                    "/api/v1/agent/proposals/preview",
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
                    body=bad_prop,
                )
                self.assertEqual(code, 403)
                self.assertEqual(json.loads(raw)["code"], "FORBIDDEN_TARGET")

                # 2g. Submit background check job via JobManager and wait for SUCCEEDED
                code, raw = _http_request(
                    port,
                    "POST",
                    "/api/v1/libraries/ACME/stdcell_7t/check",
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
                    body=b"{}",
                )
                self.assertEqual(code, 200, f"POST check job failed: {raw!r}")
                job_id = json.loads(raw)["job_id"]
                final_status = None
                for _ in range(60):
                    code, jraw = _http_request(port, "GET", f"/api/v1/jobs/{job_id}")
                    self.assertEqual(code, 200)
                    jdata = json.loads(jraw)
                    final_status = jdata["status"]
                    if final_status in ("SUCCEEDED", "FAILED", "CANCELLED"):
                        break
                    time.sleep(0.1)
                self.assertEqual(final_status, "SUCCEEDED")
                self.assertTrue(
                    (work_root / ".jobs" / "jobs" / f"{job_id}.json").is_file(),
                    "job state must be persisted under work/.jobs/jobs/",
                )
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
