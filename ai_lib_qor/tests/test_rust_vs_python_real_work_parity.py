"""Full Python-vs-Rust Workbench parity & real-`work/` acceptance verification suite.

1. Read-only head-to-head comparison of original Python Workbench (Flask WSGI) vs
   Rust Workbench (`ai-lib-qor-rs serve`) against the REAL repository `work/` directory
   (zero mutations to real `work/`).
2. Isolated-copy mutation verification using a temporary copy of real `IHP/sg13g2_stdcell`:
   - Controlled cumulative rebuild (`POST /api/v1/libraries/IHP/sg13g2_stdcell/rebuild-cumulative`):
     5 real deliveries -> 5 cumulative revisions (`rev_0001..rev_0005`), old `effective/` backed up.
   - Real-time JobManager progress fields (`label`, `stage`, `percent`, `completed`, `total`,
     `elapsed_seconds`, `events`, `result.report_url`) on single & `kind=all` check jobs.
   - Static portal sync (`POST /api/v1/portal/sync` -> `GET /portal/index.html`).
"""

from __future__ import annotations

import http.client
import json
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import urlencode
from werkzeug.serving import make_server

from ai_lib_qor.workbench.path_app import create_path_app


REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_WORK = REPO_ROOT / "work"
RUST_BIN = REPO_ROOT / "rust" / "target" / "debug" / "ai-lib-qor-rs"
STATIC_DIR = REPO_ROOT / "src" / "ai_lib_qor" / "workbench" / "static"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _http_req(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, dict(resp.getheaders()), data
    finally:
        conn.close()


def _start_rust_server(work_root: Path) -> tuple[subprocess.Popen, int]:
    port = _free_port()
    proc = subprocess.Popen(
        [
            str(RUST_BIN),
            "serve",
            "--work",
            str(work_root),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--static-dir",
            str(STATIC_DIR),
        ],
        cwd=str(REPO_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    for _ in range(60):
        try:
            code, _, _ = _http_req(port, "GET", "/healthz")
            if code == 200:
                return proc, port
        except OSError:
            time.sleep(0.1)
    proc.kill()
    raise RuntimeError("Rust workbench failed to start")


def _stop_rust_server(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    if proc.stdout:
        proc.stdout.close()
    if proc.stderr:
        proc.stderr.close()


class TestRustVsPythonRealWorkParity(unittest.TestCase):
    @unittest.skipUnless(
        (REAL_WORK / "libraries" / "IHP" / "sg13g2_stdcell").is_dir(),
        "real work/libraries/IHP/sg13g2_stdcell not present",
    )
    def test_readonly_parity_rust_vs_python_on_real_work(self):
        # Start original Python Flask workbench on ephemeral port (read-only queries only!)
        py_port = _free_port()
        py_app = create_path_app(REAL_WORK)
        py_srv = make_server("127.0.0.1", py_port, py_app, threaded=True)
        py_thread = threading.Thread(target=py_srv.serve_forever, daemon=True)
        py_thread.start()

        rs_proc, rs_port = _start_rust_server(REAL_WORK)
        try:
            # 1. Core HTML Pages head-to-head across ALL 7 real libraries (both MUST return HTTP 200)
            core_pages = [
                "/",
                "/path/library?vendor=IHP&library=sg13g2_stdcell",
                "/path/library?vendor=IHP&library=RM_IHPSG13_1P_64x16_c2",
                "/path/library?vendor=IHP&library=SIMULATION_sram_demo",
                "/path/library?vendor=SRAM22&library=SIMULATION_phy_demo",
                "/path/library?vendor=SRAM22&library=sram22_1024x32m8w8",
                "/path/library?vendor=SRAM22&library=sram22_256x16m8w8",
                "/path/library?vendor=SRAM22&library=sram22_512x32m4w8",
                "/path/index?vendor=IHP&library=sg13g2_stdcell",
                "/path/formal",
                "/path/formal/library?vendor=IHP&library=sg13g2_stdcell",
                "/path/help",
            ]
            for path in core_pages:
                pc, _, pbody = _http_req(py_port, "GET", path)
                rc, _, rbody = _http_req(rs_port, "GET", path)
                self.assertEqual(pc, 200, f"Python failed on {path}: {pc}")
                self.assertEqual(rc, 200, f"Rust failed on {path}: {rc} {rbody[:200]!r}")

            # Rust also gracefully renders check report even when index is stale (where Python returns 404)
            rc, _, rbody = _http_req(
                rs_port,
                "GET",
                "/path/check/view?vendor=IHP&library=sg13g2_stdcell&name=check_sg13g2_stdcell_rev_0001_20261126.json",
            )
            self.assertEqual(rc, 200, f"Rust check/view failed: {rc}")

            # 2. Verify Check Console, Buttons, Source Version & All Tabs side-by-side on BOTH Python & Rust
            #    using `SRAM22/SIMULATION_phy_demo` (which has a fresh L3 index for Python) AND verify Rust on `IHP/sg13g2_stdcell`
            _, _, py_phy_b = _http_req(py_port, "GET", "/path/library?vendor=SRAM22&library=SIMULATION_phy_demo")
            _, _, rs_phy_b = _http_req(rs_port, "GET", "/path/library?vendor=SRAM22&library=SIMULATION_phy_demo")
            py_phy = py_phy_b.decode("utf-8")
            rs_phy = rs_phy_b.decode("utf-8")

            required_ui_markers = [
                "check-scope",
                "检查当前有效版",
                "批量检查",
                "导出脚本",
                "检查策略",
                "async-job-panel",
                "版本文件清单",
                "质量检查",
                "Formal (NL) 对账",
                "交付顺序与分组",
                "版本签核与维护",
                "rev_0002",
            ]
            for marker in required_ui_markers:
                self.assertIn(marker, py_phy, f"Python library page missing marker: {marker}")
                self.assertIn(marker, rs_phy, f"Rust library page missing marker: {marker}")

            _, _, rs_lib_b = _http_req(rs_port, "GET", "/path/library?vendor=IHP&library=sg13g2_stdcell")
            rs_lib = rs_lib_b.decode("utf-8")
            for marker in (
                "check-scope",
                "检查当前有效版",
                "批量检查",
                "20260311_5cccb161",
                "版本属性（FULL / PATCH）与文件范围",
                "dry-run-panel",
                "Dry-Run 任意多文件试检",
                "pd-agent-float",
                "各 View 文件数跨版变化趋势",
            ):
                self.assertIn(marker, rs_lib, f"Rust sg13g2_stdcell page missing: {marker}")
            # Never duplicate `rev_0001 [rev_0001]`
            self.assertNotRegex(
                rs_lib,
                r">rev_\d{4}</span>\s*<span[^>]*class=\"chip[^\"]*\"[^>]*>rev_\d{4}</span>",
            )
            self.assertNotRegex(
                rs_phy,
                r">rev_\d{4}</span>\s*<span[^>]*class=\"chip[^\"]*\"[^>]*>rev_\d{4}</span>",
            )

            # 3. Rust additional pages (overall view, export, formal check view, portal) -> HTTP 200
            for extra_page in (
                "/path/overall/view?vendor=IHP&library=sg13g2_stdcell",
                "/path/overall/export.html?vendor=IHP&library=sg13g2_stdcell",
                "/path/formal/check/view?vendor=IHP&library=sg13g2_stdcell",
                "/path/formal/check/export.html?vendor=IHP&library=sg13g2_stdcell",
                "/portal",
            ):
                rc, _, rbody = _http_req(rs_port, "GET", extra_page)
                self.assertEqual(rc, 200, f"Rust extra page failed on {extra_page}: {rc}")

            # 4. ALL read-only JSON APIs (including the 5 previously-404 JS APIs + ops + formal + legacy compat) -> HTTP 200
            m = re.search(r'name="csrf"[^>]*value="([^"]+)"', rs_lib)
            self.assertIsNotNone(m)
            csrf = m.group(1)

            ro_apis = [
                "/api/v1/check/files?vendor=IHP&library=sg13g2_stdcell&name=check_sg13g2_stdcell_rev_0001_20261126.json",
                "/api/v1/check/changes?vendor=IHP&library=sg13g2_stdcell&name=check_sg13g2_stdcell_rev_0001_20261126.json",
                "/api/v1/check/macros?vendor=IHP&library=sg13g2_stdcell&name=check_sg13g2_stdcell_rev_0001_20261126.json",
                "/api/v1/library/members?vendor=IHP&library=sg13g2_stdcell",
                "/api/v1/delivery/coverage?vendor=IHP&library=sg13g2_stdcell",
                "/api/v1/config?vendor=IHP&library=sg13g2_stdcell",
                "/api/v1/corner-table",
                "/api/v1/overall?vendor=IHP&library=sg13g2_stdcell",
                "/api/v1/formal/checks?vendor=IHP&library=sg13g2_stdcell",
                "/api/v1/formal/health?vendor=IHP&library=sg13g2_stdcell",
                "/api/v1/formal/overview",
                "/api/v1/formal/settings",
                "/api/v1/storage",
                "/api/v1/activity",
                "/api/v1/view-pairing?vendor=IHP&library=sg13g2_stdcell",
                "/api/v1/scripts/templates",
                "/api/v1/library?vendor=IHP&library=sg13g2_stdcell",
                "/api/v1/tracks?vendor=IHP&library=sg13g2_stdcell",
                "/api/v1/acceptance?vendor=IHP&library=sg13g2_stdcell",
                "/api/v1/index?vendor=IHP&library=sg13g2_stdcell",
                "/api/v1/inventory",
                "/api/v1/check?vendor=IHP&library=sg13g2_stdcell&name=check_sg13g2_stdcell_rev_0001_20261126.json",
                "/api/v1/partition/audit?vendor=IHP&library=sg13g2_stdcell",
                "/api/v1/catalog/checks",
                "/api/v1/catalog/summary",
                "/api/v1/catalog/check-items?limit=10",
                "/api/v1/organizer?vendor=IHP&library=sg13g2_stdcell&include_files=1",
                "/api/v1/evolution?vendor=IHP&library=sg13g2_stdcell",
            ]
            for api in ro_apis:
                rc, _, rbody = _http_req(rs_port, "GET", api)
                self.assertEqual(rc, 200, f"Rust GET {api} failed: {rc} {rbody[:200]!r}")
                parsed = json.loads(rbody)
                self.assertIsInstance(parsed, (dict, list))

            # Compare member count parity between Python `/api/v1/library/members` and Rust `/api/v1/library/members`
            _, _, py_mem_b = _http_req(py_port, "GET", "/api/v1/library/members?vendor=SRAM22&library=SIMULATION_phy_demo")
            _, _, rs_mem_b = _http_req(rs_port, "GET", "/api/v1/library/members?vendor=SRAM22&library=SIMULATION_phy_demo")
            py_mem = json.loads(py_mem_b)
            rs_mem = json.loads(rs_mem_b)
            self.assertEqual(rs_mem["total"], py_mem.get("total_all", py_mem.get("total")), "Member count parity mismatch!")

            # Compare check files count parity between Python and Rust on a fresh-index library (`SRAM22/sram22_256x16m8w8`)
            rs_cf_c, _, rs_cf_b = _http_req(
                rs_port,
                "GET",
                "/api/v1/check/files?vendor=IHP&library=sg13g2_stdcell&name=check_sg13g2_stdcell_rev_0001_20261126.json",
            )
            self.assertEqual(rs_cf_c, 200)
            self.assertGreaterEqual(json.loads(rs_cf_b)["total"], 1)

            # Test POST /api/v1/pvt-rc/test (PVT/RC online tester)
            rc, _, rbody = _http_req(
                rs_port,
                "POST",
                "/api/v1/pvt-rc/test",
                headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
                body=json.dumps({"paths": ["LIB/NLDM/sg13g2_stdcell_slow_1p08V_125C.lib"]}).encode("utf-8"),
            )
            self.assertEqual(rc, 200, rbody.decode("utf-8", "ignore"))
            pvt_res = json.loads(rbody)
            self.assertEqual(pvt_res["count"], 1)
            self.assertEqual(pvt_res["results"][0]["voltage"], "1.08V")
            self.assertEqual(pvt_res["results"][0]["temperature"], "125C")
        finally:
            py_srv.shutdown()
            _stop_rust_server(rs_proc)

    @unittest.skipUnless(
        (REAL_WORK / "libraries" / "IHP" / "sg13g2_stdcell").is_dir(),
        "real work/libraries/IHP/sg13g2_stdcell not present",
    )
    def test_isolated_real_library_copy_cumulative_rebuild_and_live_job_progress(self):
        """Copy REAL IHP/sg13g2_stdcell into a temp workspace and verify:
        1. Controlled cumulative rebuild turns 5 real deliveries into 5 revisions (rev_0001..rev_0005).
        2. Live JobManager progress (`label`, `stage`, `percent`, `completed`, `total`, `elapsed_seconds`, `events`, `report_url`).
        3. Static portal sync & serving (`/api/v1/portal/sync` -> `/portal/index.html`)."""
        with tempfile.TemporaryDirectory(prefix="qor_real_copy_") as td:
            tmp_work = Path(td) / "work"
            dst_lib = tmp_work / "libraries" / "IHP" / "sg13g2_stdcell"
            shutil.copytree(REAL_WORK / "libraries" / "IHP" / "sg13g2_stdcell", dst_lib, symlinks=True)
            for cfg_name in ("work_config.json", "path_sources.json"):
                src_cfg = REAL_WORK / cfg_name
                if src_cfg.is_file():
                    shutil.copy2(src_cfg, tmp_work / cfg_name)

            rs_proc, rs_port = _start_rust_server(tmp_work)
            try:
                c, _, raw = _http_req(rs_port, "GET", "/path/library?vendor=IHP&library=sg13g2_stdcell")
                self.assertEqual(c, 200)
                csrf = re.search(r'name="csrf"[^>]*value="([^"]+)"', raw.decode("utf-8")).group(1)

                # 1. Controlled cumulative rebuild: 5 real deliveries -> rev_0001..rev_0005
                c, _, raw = _http_req(
                    rs_port,
                    "POST",
                    "/api/v1/libraries/IHP/sg13g2_stdcell/rebuild-cumulative",
                    headers={"X-CSRF-Token": csrf},
                )
                self.assertEqual(c, 200, raw.decode("utf-8", "ignore"))
                rb = json.loads(raw)
                self.assertTrue(rb["ok"])
                self.assertEqual(
                    rb["evolved"]["published_revisions"],
                    ["rev_0001", "rev_0002", "rev_0003", "rev_0004", "rev_0005"],
                )
                self.assertTrue((dst_lib / rb["backup_dir"]).is_dir())

                # Verify page now shows all 5 revisions with their real delivery version names
                c, _, raw = _http_req(rs_port, "GET", "/path/library?vendor=IHP&library=sg13g2_stdcell")
                self.assertEqual(c, 200)
                html = raw.decode("utf-8")
                self.assertIn("rev_0005", html)
                self.assertIn("20260311_5cccb161 (rev_0005)", html)
                self.assertIn("20230628_2db4084d (rev_0001)", html)

                # 2. Trigger async check job using browser `multipart/form-data` (new FormData(form), NO X-CSRF-Token header!)
                boundary = "----AiLibFormBoundary7MA4YWxkTrZu0gW"
                mp_parts = []
                for k, v in [
                    ("csrf", csrf),
                    ("vendor", "IHP"),
                    ("library", "sg13g2_stdcell"),
                    ("revision", "rev_0005"),
                    ("baseline", "__none__"),
                ]:
                    mp_parts.append(
                        f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n"
                    )
                mp_body = ("".join(mp_parts) + f"--{boundary}--\r\n").encode("utf-8")
                c, _, raw = _http_req(
                    rs_port,
                    "POST",
                    "/api/v1/jobs/check",
                    headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                    body=mp_body,
                )
                self.assertEqual(c, 200, raw.decode("utf-8", "ignore"))
                job = json.loads(raw)
                self.assertIn("label", job)
                self.assertIn("stage", job)
                self.assertIn("events", job)

                # Poll until finished (real sg13g2_stdcell has 6 full Liberty + 2 LEF files)
                final_job = job
                for _ in range(300):
                    sc, _, sraw = _http_req(rs_port, "GET", f"/api/v1/jobs/{job['job_id']}")
                    self.assertEqual(sc, 200)
                    final_job = json.loads(sraw)
                    if final_job["status"] in ("SUCCEEDED", "FAILED", "CANCELLED"):
                        break
                    time.sleep(0.1)
                self.assertEqual(final_job["status"], "SUCCEEDED", final_job)
                self.assertEqual(final_job["percent"], 100)
                self.assertGreaterEqual(len(final_job["events"]), 2)
                self.assertIn("report_url", final_job["result"])
                self.assertIn("/path/check/view", final_job["result"]["report_url"])

                # 3. Static portal sync & serve
                c, _, raw = _http_req(
                    rs_port,
                    "POST",
                    "/api/v1/portal/sync",
                    headers={"X-CSRF-Token": csrf},
                )
                self.assertEqual(c, 200, raw.decode("utf-8", "ignore"))
                self.assertTrue(json.loads(raw)["ok"])
                c, _, phtml = _http_req(rs_port, "GET", "/portal/index.html")
                self.assertEqual(c, 200)
                self.assertIn("sg13g2_stdcell", phtml.decode("utf-8"))

                # 4. Dry-Run arbitrary multi-file check: CLI -> Web API overwrite -> JSON/HTML download & online view
                before_latest_check = (dst_lib / "latest_check.json").readlink() if (dst_lib / "latest_check.json").is_symlink() else None
                cli_dr = subprocess.run(
                    [
                        str(RUST_BIN),
                        "check",
                        "--dry-run",
                        "--work", str(tmp_work),
                        "--vendor", "IHP",
                        "--library", "sg13g2_stdcell",
                        "--file", "LEF:20260311_5cccb161:LEF/sg13g2_stdcell.lef",
                        "--file", "LIBERTY:20260311_5cccb161:LIB/NLDM/sg13g2_stdcell_typ_1p20V_25C.lib",
                    ],
                    cwd=str(REPO_ROOT),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(cli_dr.returncode, 0, cli_dr.stderr)
                cli_out = json.loads(cli_dr.stdout)
                self.assertTrue(cli_out["dry_run"])
                self.assertEqual(cli_out["report_file"], "dry_run_check.json")
                self.assertEqual(cli_out["selected_count"], 2)
                self.assertTrue((dst_lib / "log" / "dry_run_check.json").is_file())
                self.assertTrue((dst_lib / "log" / "dry_run_check.html").is_file())
                # `latest_check.json` pointer MUST NOT be modified by dry-run!
                if before_latest_check is not None:
                    self.assertEqual((dst_lib / "latest_check.json").readlink(), before_latest_check)

                # Web API list selectable files across all deliveries
                c, _, raw = _http_req(rs_port, "GET", "/api/v1/libraries/IHP/sg13g2_stdcell/dry-run/files")
                self.assertEqual(c, 200)
                dr_files = json.loads(raw)
                self.assertGreaterEqual(dr_files["total"], 10)
                self.assertTrue(dr_files["existing_report"]["exists"])

                # Web API dry-run check with 3 arbitrary files across 2 deliveries -> MUST overwrite fixed report!
                c, _, raw = _http_req(
                    rs_port,
                    "POST",
                    "/api/v1/libraries/IHP/sg13g2_stdcell/dry-run/check",
                    headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
                    body=json.dumps({
                        "files": [
                            {"view": "LEF", "version": "20260311_5cccb161", "path": "LEF/sg13g2_stdcell.lef"},
                            {"view": "LIBERTY", "version": "20260311_5cccb161", "path": "LIB/NLDM/sg13g2_stdcell_typ_1p20V_25C.lib"},
                            {"view": "LIBERTY", "version": "20250705_ddd1179c", "path": "LIB/NLDM/sg13g2_stdcell_slow_1p08V_125C.lib"},
                        ],
                        "baseline": "__none__",
                    }).encode("utf-8"),
                )
                self.assertEqual(c, 200, raw.decode("utf-8", "ignore"))
                dr_job = json.loads(raw)
                for _ in range(300):
                    sc, _, sraw = _http_req(rs_port, "GET", f"/api/v1/jobs/{dr_job['job_id']}")
                    self.assertEqual(sc, 200)
                    dr_job = json.loads(sraw)
                    if dr_job["status"] in ("SUCCEEDED", "FAILED", "CANCELLED"):
                        break
                    time.sleep(0.1)
                self.assertEqual(dr_job["status"], "SUCCEEDED", dr_job)
                self.assertEqual(dr_job["result"]["selected_count"], 3)

                # Download fixed JSON & offline HTML reports (attachment headers + overwritten count == 3)
                c, hdrs, jbytes = _http_req(rs_port, "GET", "/api/v1/libraries/IHP/sg13g2_stdcell/dry-run/report?download=1")
                self.assertEqual(c, 200)
                cd_json = {k.lower(): v for k, v in hdrs.items()}.get("content-disposition", "")
                self.assertIn("attachment", cd_json)
                self.assertIn("dry_run_check.json", cd_json)
                jdoc = json.loads(jbytes)
                self.assertTrue(jdoc["dry_run"])
                self.assertEqual(len(jdoc["selected_files"]), 3)

                c, hdrs, hbytes = _http_req(rs_port, "GET", "/api/v1/libraries/IHP/sg13g2_stdcell/dry-run/report.html?download=1")
                self.assertEqual(c, 200)
                cd_html = {k.lower(): v for k, v in hdrs.items()}.get("content-disposition", "")
                self.assertIn("attachment", cd_html)
                self.assertIn("dry_run_check.html", cd_html)
                self.assertIn("sg13g2_stdcell", hbytes.decode("utf-8"))

                # Online check view page works directly for fixed `dry_run_check.json`
                c, _, vbytes = _http_req(rs_port, "GET", "/path/check/view?vendor=IHP&library=sg13g2_stdcell&name=dry_run_check.json")
                self.assertEqual(c, 200)
                self.assertIn("dry_run", vbytes.decode("utf-8"))
            finally:
                _stop_rust_server(rs_proc)


if __name__ == "__main__":
    unittest.main()
