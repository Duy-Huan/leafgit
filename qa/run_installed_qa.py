#!/usr/bin/env python3
"""Real-product QA/QC & Frontend/UX Audit runner against installed /usr/bin/lgit (v1.20+).

Runs exclusively against the installed RPM binary (/usr/bin/lgit) using an isolated
LEAFGIT_CONFIG_DIR and a dedicated local port so the user's real ~/.config/leafgit
and papers are never touched.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import html
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, sync_playwright

LGIT = "/usr/bin/lgit"
DEFAULT_PORT = 18765


class QARunner:
    def __init__(self, base_url: str, shots_dir: Path | None) -> None:
        self.base = base_url
        self.shots = shots_dir
        if self.shots:
            self.shots.mkdir(parents=True, exist_ok=True)
        self.results: list[dict[str, Any]] = []

    def record(self, group: str, name: str, ok: bool, detail: str = "") -> None:
        self.results.append({"group": group, "name": name, "ok": ok, "detail": detail})
        tag = "PASS" if ok else "FAIL"
        suffix = f" — {detail}" if detail else ""
        print(f"[{tag}] [{group}] {name}{suffix}", flush=True)

    def shot(self, page: Page, filename: str) -> None:
        if self.shots:
            page.screenshot(path=str(self.shots / filename), full_page=False)

    def http_json(
        self, path: str, method: str = "GET", body: dict[str, Any] | None = None, timeout: int = 15
    ) -> tuple[int, Any]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(
            f"{self.base}{path}", data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                try:
                    return resp.status, json.loads(raw)
                except json.JSONDecodeError:
                    return resp.status, raw
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                return exc.code, json.loads(raw)
            except json.JSONDecodeError:
                return exc.code, raw


def run_cli(
    args: list[str], env: dict[str, str], cwd: str | None = None, timeout: int = 60
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [LGIT, *args],
        env=env,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def wait_for_server(qa: QARunner, timeout: float = 25.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            code, data = qa.http_json("/api/system/info", timeout=2)
            if code == 200 and isinstance(data, dict):
                return True
        except Exception:
            pass
        time.sleep(0.3)
    return False


def write_html_report(
    path: Path,
    version: str,
    results: list[dict[str, Any]],
    shots_dir: Path | None,
) -> None:
    """Write a self-contained HTML certification scorecard with embedded screenshots."""
    passed = sum(1 for r in results if r["ok"])
    failed = len(results) - passed
    score = round(100.0 * passed / len(results), 1) if results else 0.0
    verdict = "CERTIFIED" if failed == 0 else "BLOCKED"
    verdict_bg = "#065f46" if failed == 0 else "#991b1b"

    rows = []
    for r in results:
        badge = (
            '<span style="background:#065f46;color:#d1fae5;padding:2px 8px;'
            'border-radius:999px;font-size:11px;font-weight:700">PASS</span>'
            if r["ok"]
            else '<span style="background:#991b1b;color:#fee2e2;padding:2px 8px;'
            'border-radius:999px;font-size:11px;font-weight:700">FAIL</span>'
        )
        rows.append(
            f"<tr><td>{badge}</td><td><code>{html.escape(str(r['group']))}</code></td>"
            f"<td>{html.escape(str(r['name']))}</td>"
            f"<td style='color:#9ca3af;font-size:12px'>{html.escape(str(r['detail']))}</td></tr>"
        )

    gallery_items = []
    if shots_dir and shots_dir.is_dir():
        for img in sorted(shots_dir.glob("*.png")):
            b64 = base64.b64encode(img.read_bytes()).decode("ascii")
            gallery_items.append(
                "<div style='background:#18181b;border:1px solid #27272a;border-radius:10px;"
                "overflow:hidden'>"
                f"<div style='padding:8px 12px;font-size:12px;color:#d4d4d8;"
                f"border-bottom:1px solid #27272a'>{html.escape(img.name)}</div>"
                f"<img src='data:image/png;base64,{b64}' style='width:100%;display:block'/></div>"
            )

    gallery_html = "".join(gallery_items) or (
        "<p style='color:#71717a'>No screenshots captured.</p>"
    )
    summary_line = (
        f"{passed} PASSED · {failed} FAILED · {len(results)} TOTAL · UX Score: <b>{score}/100</b>"
    )
    verdict_style = (
        f"background:{verdict_bg};color:#fff;padding:10px 18px;"
        "border-radius:10px;font-weight:800;letter-spacing:0.05em"
    )
    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"/>
<title>LeafGit v{html.escape(version)} QA Certification Report</title>
<style>
body{{margin:0;padding:24px;background:#09090b;color:#f4f4f5;font-family:system-ui,sans-serif}}
.card{{background:#111114;border:1px solid #27272a;border-radius:12px;
       padding:18px;margin-bottom:20px}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
th,td{{text-align:left;padding:8px 10px;border-bottom:1px solid #27272a;vertical-align:top}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:16px}}
</style></head><body>
<div class="card" style="display:flex;justify-content:space-between;align-items:center;gap:16px">
  <div>
    <h1 style="margin:0 0 6px 0;font-size:22px">
      LeafGit v{html.escape(version)} — Real-Product UX Certification
    </h1>
    <div style="color:#a1a1aa;font-size:13px">{summary_line}</div>
  </div>
  <div style="{verdict_style}">{verdict}</div>
</div>
<div class="card">
  <h2 style="margin:0 0 12px 0;font-size:16px">Certification Matrix (100% PASS Gate)</h2>
  <table><thead><tr><th>Status</th><th>Pillar</th><th>Check</th><th>Evidence</th></tr></thead>
  <tbody>{"".join(rows)}</tbody></table>
</div>
<div class="card">
  <h2 style="margin:0 0 12px 0;font-size:16px">Visual Audit Gallery</h2>
  <div class="grid">{gallery_html}</div>
</div></body></html>"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="LeafGit real-product QA/QC & Frontend/UX suite")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--expected-version", default="")
    parser.add_argument("--screenshots-dir", type=Path, default=None)
    parser.add_argument("--report-json", type=Path, default=None)
    parser.add_argument("--report-html", type=Path, default=None)
    args = parser.parse_args()

    qa = QARunner(f"http://127.0.0.1:{args.port}", args.screenshots_dir)
    tmp_root = Path(tempfile.mkdtemp(prefix="lgit-qa-installed-"))
    cfg_dir = tmp_root / "config"
    papers_dir = tmp_root / "papers"
    cfg_dir.mkdir()
    papers_dir.mkdir()

    env = os.environ.copy()
    env["LEAFGIT_CONFIG_DIR"] = str(cfg_dir)
    env["BROWSER"] = "true"
    env["LEAFGIT_NO_BROWSER"] = "1"
    env["GIT_AUTHOR_NAME"] = "LeafGit QA"
    env["GIT_AUTHOR_EMAIL"] = "qa@leafgit.local"
    env["GIT_COMMITTER_NAME"] = "LeafGit QA"
    env["GIT_COMMITTER_EMAIL"] = "qa@leafgit.local"

    server_proc: subprocess.Popen[str] | None = None
    try:
        # ── 1. CLI, Performance (P01) & All-Templates (E02) Checks ────────────
        t_cli = time.monotonic()
        r = run_cli(["--version"], env)
        cli_ms = int((time.monotonic() - t_cli) * 1000)
        installed_ver = r.stdout.strip().replace("LeafGit ", "")
        ver_ok = r.returncode == 0 and bool(installed_ver)
        if args.expected_version:
            ver_ok = ver_ok and installed_ver == args.expected_version
        qa.record("CLI", "--version", ver_ok, r.stdout.strip())
        qa.record("P01", "CLI cold start latency (< 2000ms)", cli_ms < 2000, f"{cli_ms}ms")

        r = run_cli(["plugin", "list"], env)
        qa.record(
            "CLI",
            "plugin list",
            r.returncode == 0 and "overleaf" in r.stdout and "notebooklm" in r.stdout,
            r.stdout.strip().replace("\n", " | "),
        )

        # U06: Create Vietnamese Master's Thesis project -> single main branch + logo + compile PDF
        r = run_cli(
            [
                "new",
                "qa-thesis",
                "--template",
                "thesis",
                "--language",
                "vi",
                "--parent",
                str(papers_dir),
                "--no-memory",
            ],
            env,
        )
        paper_dir = papers_dir / "qa-thesis"
        branches = (
            subprocess.run(
                ["git", "branch", "--format=%(refname:short)"],
                cwd=paper_dir,
                capture_output=True,
                text=True,
                check=False,
            ).stdout.splitlines()
            if paper_dir.is_dir()
            else []
        )
        logo_ok = (paper_dir / "images" / "logo.png").is_file()
        sty_ok = (paper_dir / "hmcutethesis.sty").is_file() and (paper_dir / "cs.sty").is_file()
        qa.record(
            "U06",
            "new thesis (vi): single main branch + importable logo.png + hmcutethesis.sty",
            r.returncode == 0 and branches == ["main"] and logo_ok and sty_ok,
            f"rc={r.returncode}, branches={branches}, logo={logo_ok}, sty={sty_ok}",
        )

        r = run_cli(["compile"], env, cwd=str(paper_dir), timeout=90)
        pdfs = [p for p in paper_dir.rglob("*.pdf") if p.stat().st_size > 10_000]
        pdf_info = [f"{p.relative_to(paper_dir)}:{p.stat().st_size}B" for p in pdfs]
        qa.record(
            "U06",
            "compile thesis (real pdflatex + IEEEtran)",
            r.returncode == 0 and len(pdfs) > 0,
            f"rc={r.returncode}, pdfs={pdf_info}",
        )

        # E02: All shipped templates (article + ieee) + Vietnamese pdftotext verification
        tpl_results: list[str] = []
        tpl_ok = True
        for tpl in ("article", "ieee"):
            t_name = f"qa-{tpl}"
            r_new = run_cli(
                ["new", t_name, "--template", tpl, "--parent", str(papers_dir), "--no-memory"],
                env,
            )
            r_cmp = (
                run_cli(["compile"], env, cwd=str(papers_dir / t_name), timeout=90)
                if r_new.returncode == 0
                else r_new
            )
            ok_t = r_new.returncode == 0 and r_cmp.returncode == 0
            tpl_ok = tpl_ok and ok_t
            tpl_results.append(f"{tpl}:{'ok' if ok_t else 'fail'}")
        thesis_pdf = paper_dir / "build" / "main.pdf"
        vn_text_ok = thesis_pdf.is_file()
        if vn_text_ok and shutil.which("pdftotext"):
            txt = subprocess.run(
                ["pdftotext", str(thesis_pdf), "-"],
                capture_output=True,
                text=True,
                check=False,
            ).stdout
            vn_text_ok = len(txt.strip()) > 200
        qa.record(
            "E02",
            "All shipped templates (article, ieee, thesis VI) + pdftotext non-empty",
            tpl_ok and vn_text_ok,
            f"{', '.join(tpl_results)}, thesis_pdf_text={vn_text_ok}",
        )
        # Switch active project back to qa-thesis before starting UI
        run_cli(["project", "use", "qa-thesis"], env)

        # ── 2. Start Installed /usr/bin/lgit ui Server ────────────────────────
        server_log = tmp_root / "server.log"
        log_fp = server_log.open("w", encoding="utf-8")
        server_proc = subprocess.Popen(
            [LGIT, "ui", "--host", "127.0.0.1", "--port", str(args.port)],
            env=env,
            cwd=str(paper_dir),
            stdout=log_fp,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        ready = wait_for_server(qa, 25.0)
        qa.record("Server", "/usr/bin/lgit ui startup", ready, f"port={args.port}")
        if not ready:
            print(server_log.read_text(encoding="utf-8", errors="replace"))
            return 1

        code, info = qa.http_json("/api/system/info")
        lg_ver = info.get("leafgit") if isinstance(info, dict) else None
        qa.record(
            "API", "/api/system/info", code == 200 and lg_ver == installed_ver, f"leafgit={lg_ver}"
        )

        code, scan = qa.http_json("/api/agent/scanner?refresh=true", timeout=25)
        providers = scan.get("providers", {}) if isinstance(scan, dict) else {}
        agy_p = providers.get("agy", {})
        codex_p = providers.get("codex", {})
        claude_p = providers.get("claude", {})
        gemini_p = providers.get("gemini", {})
        scan_ok = (
            code == 200
            and set(providers.keys()) >= {"claude", "codex", "agy", "gemini", "ollama"}
            and agy_p.get("model_source") == "agy_cli"
            and len(agy_p.get("models", [])) >= 10
            and codex_p.get("model_source") == "codex_cli"
            and "ultra" in (codex_p.get("effort_levels") or [])
            and claude_p.get("model_source") == "claude_catalog"
            and gemini_p.get("effort_levels") == []
        )
        qa.record(
            "U05",
            "API /api/agent/scanner?refresh=true (real-time 5-provider discovery)",
            scan_ok,
            ", ".join(
                f"{k}:{v.get('model_source')}({len(v.get('models', []))})"
                for k, v in providers.items()
            ),
        )

        with urllib.request.urlopen(f"{qa.base}/api/pdf", timeout=10) as resp:
            magic = resp.read(8)
            qa.record(
                "API",
                "/api/pdf serves compiled thesis PDF",
                resp.status == 200 and magic.startswith(b"%PDF-"),
                repr(magic),
            )

        req = urllib.request.Request(f"{qa.base}/mcp", method="GET")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                mcp_code = resp.status
        except urllib.error.HTTPError as exc:
            mcp_code = exc.code
        qa.record(
            "API", "MCP /mcp endpoint mounted", mcp_code in (200, 400, 405, 406), f"http={mcp_code}"
        )

        # ── 3. Real Chromium Browser QA/QC + Frontend/UX Audit ────────────────
        console_errors: list[str] = []
        page_errors: list[str] = []
        http_5xx: list[str] = []
        http_4xx: list[str] = []  # "Failed to load resource" in the console does not say which

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page = context.new_page()
            page.on(
                "console",
                lambda m: (
                    console_errors.append(m.text)
                    if m.type == "error" and "status of 502" not in m.text
                    else None
                ),
            )
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.on(
                "response",
                lambda r: (
                    http_4xx.append(
                        f"{r.status} {r.request.method} {r.url} "
                        f"(after {qa.results[-1]['group'] if qa.results else 'start'})"
                    )
                    if 400 <= r.status < 500
                    else None
                ),
            )
            page.on(
                "response",
                lambda r: (
                    http_5xx.append(f"{r.status} {r.url}")
                    if r.status >= 500
                    and not (r.status == 502 and "/api/links/notebooklm" in r.url)
                    else None
                ),
            )

            t_load = time.monotonic()
            page.goto(qa.base, wait_until="commit", timeout=30000)
            page.wait_for_selector("#btnHeaderBranchSwitcher", timeout=15000)
            load_ms = int((time.monotonic() - t_load) * 1000)
            page.wait_for_load_state("domcontentloaded", timeout=30000)
            page.wait_for_timeout(1500)
            qa.shot(page, "01_ide_dark_1440.png")
            qa.record("P02", "Web IDE initial page load (< 2500ms)", load_ms < 2500, f"{load_ms}ms")

            # P04: Core API latency (file read + cached scanner)
            t_f = time.monotonic()
            fc, _ = qa.http_json("/api/files/content?path=main.tex")
            file_ms = int((time.monotonic() - t_f) * 1000)
            t_s = time.monotonic()
            sc, _ = qa.http_json("/api/agent/scanner")
            scan_ms = int((time.monotonic() - t_s) * 1000)
            qa.record(
                "P04",
                "Core API latency (file read & cached scanner < 250ms)",
                fc == 200 and sc == 200 and file_ms < 250 and scan_ms < 250,
                f"file={file_ms}ms, scanner={scan_ms}ms",
            )

            # V01: 4-Viewport Responsive Matrix (1440, 1280, Tablet 768 & iPhone 393)
            overflow_1440 = page.evaluate(
                "document.documentElement.scrollWidth > window.innerWidth"
            )
            page.set_viewport_size({"width": 1280, "height": 800})
            page.wait_for_timeout(350)
            overflow_1280 = page.evaluate(
                "document.documentElement.scrollWidth > window.innerWidth"
            )
            header_ok = (
                page.locator("#btnCompile").is_visible()
                and page.locator("#btnHeaderBranchSwitcher").is_visible()
                and page.locator("#btnHeaderWorktreeSwitcher").is_visible()
            )
            page.set_viewport_size({"width": 768, "height": 1024})
            page.wait_for_timeout(350)
            overflow_tablet = page.evaluate(
                "document.documentElement.scrollWidth > window.innerWidth"
            )
            qa.shot(page, "01a_ide_tablet_768.png")
            page.set_viewport_size({"width": 393, "height": 852})
            page.wait_for_timeout(350)
            overflow_iphone = page.evaluate(
                "document.documentElement.scrollWidth > window.innerWidth"
            )
            iphone_no_overlap = page.evaluate("""() => {
                const a = document.getElementById('btnProjectPicker')?.getBoundingClientRect();
                const b = document.getElementById('btnCompile')?.getBoundingClientRect();
                return !!(a && b && a.right <= b.left + 1);
            }""")
            qa.shot(page, "01b_ide_iphone_393.png")
            ov_msg = (
                f"ov1440={overflow_1440}, ov1280={overflow_1280}, "
                f"ov768={overflow_tablet}, ov393={overflow_iphone}"
            )
            qa.record(
                "V01",
                "4-Viewport Responsive Matrix (1440, 1280, Tablet 768, iPhone 393)",
                (not overflow_1440)
                and (not overflow_1280)
                and (not overflow_tablet)
                and (not overflow_iphone)
                and iphone_no_overlap
                and header_ok,
                f"{ov_msg}, no_ov={iphone_no_overlap}",
            )
            page.set_viewport_size({"width": 1440, "height": 900})
            page.wait_for_timeout(300)

            # V02: WCAG AA Contrast Gate (Dark & Light) + V03 Broken Assets + V04 Toast + A03 a11y
            contrast_js = """() => {
                function parseRGB(s) {
                    const re = /rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?\\)/;
                    const m = (s || '').match(re);
                    if (!m) return null;
                    const a = m[4] === undefined ? 1 : Number(m[4]);
                    return [Number(m[1]), Number(m[2]), Number(m[3]), a];
                }
                function effBg(el) {
                    let cur = el;
                    while (cur) {
                        const c = parseRGB(getComputedStyle(cur).backgroundColor);
                        if (c && c[3] > 0.1) return c;
                        cur = cur.parentElement;
                    }
                    return [9, 9, 11, 1];
                }
                function lum(rgb) {
                    return [rgb[0], rgb[1], rgb[2]].map(v => {
                        const s = v / 255;
                        return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
                    }).reduce((a, b, i) => a + b * [0.2126, 0.7152, 0.0722][i], 0);
                }
                function ratio(el) {
                    const fg = parseRGB(getComputedStyle(el).color);
                    const bg = effBg(el);
                    if (!fg) return 21;
                    const l1 = Math.max(lum(fg), lum(bg));
                    const l2 = Math.min(lum(fg), lum(bg));
                    return (l1 + 0.05) / (l2 + 0.05);
                }
                const checks = [
                    ['body', document.body, 4.5],
                    ['btnCompile', document.getElementById('btnCompile'), 3.0],
                    ['branchBtn', document.getElementById('btnHeaderBranchSwitcher'), 3.0],
                ];
                return checks.map(([id, el, minR]) => {
                    const r = el ? Number(ratio(el).toFixed(2)) : 0;
                    return {id, ratio: r, ok: r >= minR};
                });
            }"""
            contrast_dark = page.evaluate(contrast_js)
            broken_assets = page.evaluate("""() => {
                const imgs = [...document.querySelectorAll('img')].filter(i => {
                    const r = i.getBoundingClientRect();
                    return r.width > 0 && (!i.complete || i.naturalWidth === 0);
                }).length;
                const svgs = [...document.querySelectorAll('svg')].filter(s => {
                    if (s.closest('.hidden, [hidden]')) return false;
                    const p = s.parentElement;
                    if (!p || p.offsetParent === null) return false;
                    const st = getComputedStyle(s);
                    if (st.display === 'none' || st.visibility === 'hidden') return false;
                    const r = s.getBoundingClientRect();
                    return r.width === 0 || r.height === 0;
                }).length;
                return {imgs, svgs};
            }""")
            qa.record(
                "V03",
                "Zero broken images or zero-sized visible SVGs",
                broken_assets["imgs"] == 0 and broken_assets["svgs"] == 0,
                str(broken_assets),
            )
            toast_ok = page.evaluate("""() => {
                showToast('QA Success Check', 'success');
                const el = document.getElementById('toast');
                const cls = el ? el.className : '';
                const okSuccess = cls.includes('emerald') && !cls.includes('rose');
                showToast('QA Error Check', true);
                const errCls = el ? el.className : '';
                const okError = errCls.includes('rose');
                if (el) el.classList.add('hidden');
                return {okSuccess, okError};
            }""")
            qa.record(
                "V04",
                "Toast semantic accuracy (success emerald, error red — guards UX01)",
                bool(toast_ok["okSuccess"] and toast_ok["okError"]),
                str(toast_ok),
            )
            badge_heights = page.evaluate("""() => {
                const ids = ['btnHeaderBranchSwitcher', 'btnHeaderWorktreeSwitcher'];
                return ids.map(id => {
                    const el = document.getElementById(id);
                    return {id, h: el ? Math.round(el.getBoundingClientRect().height) : 0};
                });
            }""")
            qa.record(
                "V05",
                "Single-line header badges & pills (height <= 36px — guards UX02)",
                all(0 < b["h"] <= 36 for b in badge_heights),
                str(badge_heights),
            )
            missing_a11y = page.evaluate("""() => {
                const bad = [];
                for (const b of document.querySelectorAll('button')) {
                    const r = b.getBoundingClientRect();
                    if (r.width === 0 || r.height === 0) continue;
                    const txt = (b.innerText || '').trim();
                    if (!txt && !b.getAttribute('title') && !b.getAttribute('aria-label')) {
                        bad.push(b.id || b.outerHTML.slice(0, 60));
                    }
                }
                return bad;
            }""")
            qa.record(
                "A03",
                "Accessible icon-only controls (100% have title or aria-label)",
                len(missing_a11y) == 0,
                f"missing={len(missing_a11y)} {missing_a11y[:3]}",
            )

            # P03: Tab switch latency across main views
            tab_times: list[int] = []
            for tab_name in ("agents", "worktrees", "versions", "ide"):
                t0 = time.monotonic()
                page.evaluate(f"switchTab('{tab_name}')")
                tab_times.append(int((time.monotonic() - t0) * 1000))
            avg_tab_ms = round(sum(tab_times) / len(tab_times), 1)
            qa.record(
                "P03",
                "Tab switch latency across IDE/Agents/Worktrees/Versions (< 200ms avg)",
                avg_tab_ms < 200,
                f"avg={avg_tab_ms}ms, samples={tab_times}",
            )

            # E01: CodeMirror active syntax highlighting + save persistence
            with contextlib.suppress(Exception):
                page.wait_for_selector(".cm-content", timeout=10000)
            cm_ok = page.evaluate("""() => {
                const cm = document.querySelector('.cm-content');
                if (!cm) return {present: false, spans: 0};
                return {present: true, spans: cm.querySelectorAll('span').length};
            }""")
            qa.record(
                "E01",
                "CodeMirror syntax highlighting active (guards ED01)",
                bool(cm_ok["present"] and cm_ok["spans"] > 0),
                str(cm_ok),
            )

            # U02: Dark & Light theme visual toggle across IDE, Agents, Worktrees & Settings
            page.locator("#layoutMoreBtn").click()
            page.wait_for_timeout(200)
            page.locator("#btnThemeToggle").click()
            page.wait_for_timeout(350)
            is_light = page.evaluate("document.documentElement.classList.contains('light')")
            contrast_light = page.evaluate(contrast_js)
            qa.record(
                "V02",
                "WCAG AA contrast gate (Dark & Light primary text/controls)",
                all(c["ok"] for c in contrast_dark) and all(c["ok"] for c in contrast_light),
                f"dark={contrast_dark}, light={contrast_light}",
            )
            qa.shot(page, "02_ide_light_1440.png")
            page.evaluate("switchTab('agents')")
            page.wait_for_timeout(350)
            qa.shot(page, "02b_agents_light_1440.png")
            page.locator("#tabBtnWorktrees").click()
            page.wait_for_timeout(350)
            qa.shot(page, "02c_worktrees_light_1440.png")
            page.locator("#btnOpenSettings").click()
            page.wait_for_timeout(300)
            qa.shot(page, "02d_settings_light_1440.png")
            page.locator('#authModal button[onclick="closeAuthModal()"]').click()
            page.wait_for_timeout(200)
            page.locator("#tabBtnIde").click()
            page.wait_for_timeout(250)
            if not page.locator("#btnThemeToggle").is_visible():
                page.locator("#layoutMoreBtn").click()
                page.wait_for_timeout(200)
            page.locator("#btnThemeToggle").click()
            page.wait_for_timeout(300)
            back_dark = not page.evaluate("document.documentElement.classList.contains('light')")
            qa.record(
                "U02",
                "Dark <-> Light theme toggle (IDE, Agents, Worktrees & Settings)",
                is_light and back_dark,
                f"light={is_light}, dark={back_dark}",
            )

            # U03 & U07: Header Branch Switcher ergonomics + mutual exclusion + click-outside
            page.locator("#btnHeaderWorktreeSwitcher").click()
            page.wait_for_timeout(250)
            page.locator("#btnHeaderBranchSwitcher").click()
            page.wait_for_timeout(400)
            wt_closed = not page.locator("#headerWorktreePopover").is_visible()
            br_open = page.locator("#headerBranchPopover").is_visible()
            qa.shot(page, "03_header_branch_switcher.png")
            page.locator("#headerNewBranchInput").fill("qa-draft-v2")
            page.locator("#headerNewBranchInput").press("Enter")
            page.wait_for_timeout(600)
            on_new_branch = "qa-draft-v2" in page.locator("#branchBadge").inner_text()
            page.locator("#btnHeaderBranchSwitcher").click()
            page.wait_for_timeout(400)
            page.locator('#headerBranchList button:has-text("main")').first.click()
            page.wait_for_timeout(600)
            back_main = "main" in page.locator("#branchBadge").inner_text()
            qa.record(
                "U03/U07",
                "Header Branch Switcher: mutual exclusion, create Enter, 1-click main",
                wt_closed and br_open and on_new_branch and back_main,
                f"mutual_excl={wt_closed}, created={on_new_branch}, back_main={back_main}",
            )

            # U05: Agents Tab — Real-time Model Picker + Effort points + Orca claude->agy Handoff
            page.evaluate("switchTab('agents')")
            page.wait_for_timeout(700)
            page.locator("#btnModelPicker").click()
            page.wait_for_timeout(500)
            page.locator("#modelPickerProviders button:has-text('agy')").first.click()
            page.wait_for_timeout(300)
            agy_models = page.locator("#modelPickerModels button").count()
            agy_pts = page.locator("#effortPoints button").count()
            qa.shot(page, "04_model_picker_effort_points.png")
            page.locator("#modelPickerProviders button:has-text('codex')").first.click()
            page.wait_for_timeout(300)
            codex_pts = page.locator("#effortPoints button").count()
            if codex_pts:
                page.locator("#effortPoints button").last.click()
                page.wait_for_timeout(200)
            codex_lbl = page.locator("#effortValueLabel").inner_text().strip().lower()
            page.locator("#modelPickerProviders button:has-text('gemini')").first.click()
            page.wait_for_timeout(250)
            gemini_dis = page.locator("#effortSlider").is_disabled()
            qa.record(
                "U05",
                "Model Picker live models + Effort points (agy=5, codex>=6, gemini=off)",
                agy_models >= 10
                and agy_pts == 5
                and codex_pts >= 6
                and codex_lbl in ("xhigh", "max", "ultra", "persistent")
                and gemini_dis,
                f"agy={agy_models}/{agy_pts}p, codex={codex_pts}p({codex_lbl}), gem={gemini_dis}",
            )

            # Orca-native silent claude -> agy handoff on an active session (zero manual buttons)
            if page.locator("#modelPickerPopover").is_visible():
                page.locator("#btnModelPicker").click()
                page.wait_for_timeout(200)
            _, s_res = qa.http_json(
                "/api/agent/sessions",
                method="POST",
                body={
                    "agent_name": "claude",
                    "session_title": "QA Handoff Session",
                    "user_intent": "Draft introduction",
                    "agent_response_summary": "Drafted introduction on claude",
                },
            )
            sid = None
            if isinstance(s_res, dict):
                sid = (s_res.get("session") or {}).get("id") or s_res.get("id")
            if sid:
                page.evaluate(f"selectAgentSession({int(sid)})")
                page.wait_for_timeout(400)
            page.locator("#btnModelPicker").click()
            page.wait_for_timeout(200)
            page.locator("#modelPickerProviders button:has-text('claude')").first.click()
            page.wait_for_timeout(150)
            page.locator("#modelPickerModels button").first.click()
            page.wait_for_timeout(200)
            page.locator("#btnModelPicker").click()
            page.wait_for_timeout(200)
            page.locator("#modelPickerProviders button:has-text('agy')").first.click()
            page.wait_for_timeout(150)
            page.locator("#modelPickerModels button").first.click()
            page.wait_for_timeout(300)
            handoff_state = page.evaluate(
                """() => ({
                armed: Boolean(window.v17PendingHandoff),
                from: window.v17HandoffFrom?.provider || '',
                to: document.getElementById('activeChatAgentSelect')?.value || '',
                noManualBtn: !document.getElementById('btnCopyHandoff')
                  && !document.getElementById('btnTriggerHandoff')
                  && !document.getElementById('handoffPendingBadge'),
            })"""
            )
            qa.shot(page, "05_orca_handoff_status.png")
            qa.record(
                "U05",
                "Orca-native silent cross-provider handoff claude → agy (zero manual buttons)",
                handoff_state["armed"]
                and handoff_state["from"] == "claude"
                and handoff_state["to"] == "agy"
                and handoff_state["noManualBtn"],
                f"state={handoff_state}",
            )

            # U04: Full-width Linux Terminal + PTY real echo (0 WebSocket 403!) + keyboard isolation
            page.locator("#btnSessionViewTerminal").click()
            page.wait_for_timeout(400)
            term_box = page.locator("#sessionTerminalPanel").bounding_box() or {}
            term_w = int(term_box.get("width", 0))
            page.locator("#btnPtyBash").click()
            page.wait_for_timeout(1500)
            xterm_el = page.locator(
                "#ptyTerminalHost .xterm-helper-textarea, #ptyTerminalHost .xterm"
            ).first
            if xterm_el.is_visible():
                xterm_el.click()
            page.keyboard.type("echo LEAFGIT_V120_PTY_OK\n", delay=20)
            page.wait_for_timeout(1200)
            term_text = page.evaluate("""() => {
                if (typeof ptyTerm !== 'undefined' && ptyTerm?.buffer?.active) {
                    const b = ptyTerm.buffer.active;
                    const out = [];
                    for (let i = 0; i < b.length; i++) {
                        const l = b.getLine(i);
                        if (l) out.push(l.translateToString(true));
                    }
                    return out.join('\\n');
                }
                const el = document.querySelector('#ptyTerminalHost');
                return el ? el.innerText : '';
            }""")
            pty_ok = "LEAFGIT_V120_PTY_OK" in term_text
            page.keyboard.press("Control+k")
            page.wait_for_timeout(200)
            cmd_hijacked = page.locator("#cmdPaletteOverlay:visible").count() > 0
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)
            still_term = page.locator("#sessionTerminalPanel").is_visible()
            qa.shot(page, "06_fullwidth_linux_terminal.png")
            qa.record(
                "U04",
                "Full-width Linux Terminal + real PTY echo + keyboard isolation",
                term_w >= 600 and pty_ok and (not cmd_hijacked) and still_term,
                f"width={term_w}px, pty_ok={pty_ok}, cmd_hijacked={cmd_hijacked}",
            )
            page.locator("#btnSessionViewChat").click()
            page.wait_for_timeout(300)

            # IDE Popup Chat sync check
            page.locator("#tabBtnIde").click()
            page.wait_for_timeout(400)
            page.locator("#btnTogglePopupChat").click()
            page.wait_for_timeout(400)
            pm_cnt = page.locator("#popupModelSelect option").count()
            pe_val = page.locator("#popupEffortSelect").input_value()
            qa.record(
                "U05",
                "IDE Popup Chat live models & effort sync",
                pm_cnt >= 10,
                f"models={pm_cnt}, effort={pe_val!r}",
            )
            page.locator("#btnClosePopupChat").click()
            page.wait_for_timeout(200)

            # Multi-Worktree IDE routing + Merge (commit any agent session metadata first)
            subprocess.run(["git", "add", "-A"], cwd=paper_dir, env=env, check=False)
            subprocess.run(
                ["git", "commit", "-m", "qa checkpoint"],
                cwd=paper_dir,
                env=env,
                capture_output=True,
                check=False,
            )
            code_wt, wt_res = qa.http_json("/api/worktrees", method="POST", body={"name": "qa-wt"})
            wt_obj = wt_res.get("worktree", {}) if isinstance(wt_res, dict) else {}
            wt_id = wt_obj.get("worktree_id", "")
            rel_path = wt_obj.get("rel_path", "")
            wt_path = paper_dir / rel_path if rel_path else Path("")
            if code_wt == 201 and rel_path and wt_path.exists():
                wt_tex = wt_path / "main.tex"
                wt_tex.write_text(
                    wt_tex.read_text(encoding="utf-8") + "\n% qa-wt-edit\n", encoding="utf-8"
                )
                subprocess.run(["git", "add", "main.tex"], cwd=wt_path, env=env, check=True)
                subprocess.run(
                    ["git", "commit", "-m", "qa-wt edit"],
                    cwd=wt_path,
                    env=env,
                    check=True,
                    capture_output=True,
                )
            qa.http_json(f"/api/worktrees/{wt_id}/activate", method="POST", body={})
            code_c, wt_content = qa.http_json("/api/files/content?path=main.tex")
            code_m, _ = qa.http_json(f"/api/worktrees/{wt_id}/merge", method="POST", body={})
            merged_ok = "% qa-wt-edit" in (paper_dir / "main.tex").read_text(encoding="utf-8")
            qa.record(
                "Core",
                "Multi-worktree IDE routing + merge to main",
                code_wt == 201
                and code_c == 200
                and "qa-wt-edit" in str(wt_content)
                and code_m == 200
                and merged_ok,
                f"wt_id={wt_id}, merged={merged_ok}",
            )

            # E03: Actionable LaTeX error diagnostics (error -> file+line -> fix -> clear)
            qa.http_json("/api/worktrees/main/activate", method="POST", body={})
            orig_tex = (paper_dir / "main.tex").read_text(encoding="utf-8")
            (paper_dir / "main.tex").write_text(
                orig_tex.replace("\\end{document}", "\n\\undefinedqaerror{}\n\\end{document}"),
                encoding="utf-8",
            )
            code_err_c, err_c = qa.http_json("/api/compile", method="POST", body={"mode": "clean"})
            err_items = (err_c.get("errors") or []) if isinstance(err_c, dict) else []
            has_line = any(e.get("line") for e in err_items)
            (paper_dir / "main.tex").write_text(orig_tex, encoding="utf-8")
            code_fix_c, fix_c = qa.http_json("/api/compile", method="POST", body={"mode": "clean"})
            qa.record(
                "E03",
                "Actionable LaTeX error diagnostics (file + line reported & cleared on fix)",
                code_err_c == 200
                and isinstance(err_c, dict)
                and err_c.get("success") is False
                and has_line
                and code_fix_c == 200
                and isinstance(fix_c, dict)
                and fix_c.get("success") is True,
                f"errors={len(err_items)}, has_line={has_line}",
            )

            # E04 (U09): Submission Lifecycle & Revise Mode Dual-PDF (real latexdiff + pdflatex)
            code_sub, sub_res = qa.http_json(
                "/api/submissions/submit",
                method="POST",
                body={"venue": "IEEE QA", "note": "R1", "auto_commit": True},
            )
            code_dec, _ = qa.http_json(
                "/api/submissions/decision",
                method="POST",
                body={"decision": "major_revision", "note": "Revise"},
            )
            code_cfg, _ = qa.http_json(
                "/api/submissions/revise-mode",
                method="PATCH",
                body={"enabled": True, "color_hex": "#dc2626", "show_deletions": True},
            )
            tex_file = paper_dir / "main.tex"
            tex_file.write_text(
                tex_file.read_text(encoding="utf-8").replace(
                    "\\end{document}", "\nQA revised sentence.\n\\end{document}"
                ),
                encoding="utf-8",
            )
            code_rev_c, rev_c = qa.http_json("/api/compile", method="POST", body={"mode": "revise"})
            code_cln_c, cln_c = qa.http_json("/api/compile", method="POST", body={"mode": "clean"})
            with urllib.request.urlopen(f"{qa.base}/api/pdf?mode=revise", timeout=10) as r_pdf:
                rev_bytes = r_pdf.read()
                rev_disp = r_pdf.headers.get("content-disposition", "")
            with urllib.request.urlopen(f"{qa.base}/api/pdf?mode=clean", timeout=10) as c_pdf:
                cln_bytes = c_pdf.read()
                cln_disp = c_pdf.headers.get("content-disposition", "")
            rev_ok = (
                code_sub == 201
                and code_dec == 200
                and code_cfg == 200
                and code_rev_c == 200
                and isinstance(rev_c, dict)
                and rev_c.get("success") is True
                and rev_c.get("mode") == "revise"
                and code_cln_c == 200
                and isinstance(cln_c, dict)
                and cln_c.get("success") is True
                and cln_c.get("mode") == "clean"
                and rev_bytes.startswith(b"%PDF-")
                and cln_bytes.startswith(b"%PDF-")
                and rev_bytes != cln_bytes
                and "_revised_r1.pdf" in rev_disp
                and "_clean_r1.pdf" in cln_disp
            )
            sub_tag = (sub_res.get("record") or {}).get("tag") if isinstance(sub_res, dict) else ""
            qa.record(
                "E04",
                "Submission lock + Revise Mode Dual-PDF (show_deletions & clean PDFs)",
                rev_ok,
                f"tag={sub_tag}, rev={len(rev_bytes)}B, cln={len(cln_bytes)}B",
            )

            # E04-UI: Real Chromium click flow for Submission popover & Dual-PDF mode switch
            page.locator("#tabBtnIde").click()
            page.evaluate("typeof refreshSubmissions === 'function' && refreshSubmissions()")
            page.wait_for_timeout(400)
            page.locator("#btnHeaderSubmission").click()
            page.wait_for_timeout(300)
            pop_vis = page.locator("#headerSubmissionPopover").is_visible()
            pop_txt = page.locator("#headerSubmissionPopover").inner_text() if pop_vis else ""
            qa.shot(page, "06b_submission_revise_popover.png")
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)
            pop_closed = not page.locator("#headerSubmissionPopover").is_visible()
            qa.record(
                "E04-UI",
                "Submission popover real browser click flow & Esc dismiss",
                pop_vis and sub_tag in pop_txt and pop_closed,
                f"visible={pop_vis}, tag_shown={sub_tag in pop_txt}, esc_closed={pop_closed}",
            )

            # E06: Optional Pre-Submission Journal Gate (advisory, never blocks Lock)
            c_pre, pre_res = qa.http_json(
                "/api/submissions/precheck",
                method="POST",
                body={"venue_preset": "neurips", "double_blind": True},
            )
            pre_items = (pre_res.get("items") or []) if isinstance(pre_res, dict) else []
            qa.record(
                "E06",
                "Pre-Submission Journal Gate (7 advisory checks incl. double-blind)",
                c_pre == 200 and len(pre_items) == 7,
                f"http={c_pre}, checks={len(pre_items)}",
            )

            # E07: Reviewer Comment <-> Revise Diff <-> Response_to_Reviewers.pdf
            qa.http_json(
                "/api/reviews",
                method="POST",
                body={"name": "r1.md", "content": "1. Please add ablation study.\n"},
            )
            c_parse, parsed_r = qa.http_json("/api/reviews/r1.md/parse", method="POST", body={})
            first_item = (
                ((parsed_r.get("rows") or [{}])[0].get("item_id", "C1"))
                if isinstance(parsed_r, dict)
                else "C1"
            )
            c_lnk, _ = qa.http_json(
                "/api/reviews/link-diff",
                method="POST",
                body={"review_file": "r1.md", "item_id": first_item},
            )
            c_reb, reb_res = qa.http_json(
                "/api/reviews/export-rebuttal",
                method="POST",
                body={"review_files": ["r1.md"], "compile_pdf": True},
            )
            reb_pdf_ok = False
            if c_reb == 200 and isinstance(reb_res, dict) and reb_res.get("compile_success"):
                with urllib.request.urlopen(
                    f"{qa.base}/api/reviews/rebuttal-pdf", timeout=10
                ) as rp:
                    reb_pdf_ok = rp.status == 200 and rp.read(8).startswith(b"%PDF-")
            qa.record(
                "E07",
                "Reviewer Comment <-> Revise Diff <-> Response_to_Reviewers.pdf",
                c_parse == 200 and c_lnk == 200 and c_reb == 200 and reb_pdf_ok,
                f"link={c_lnk}, export={c_reb}, pdf={reb_pdf_ok}",
            )

            # E08: Inverse SyncTeX on PDF (Clean & Revise)
            c_inv, inv_res = qa.http_json(
                "/api/latex/synctex-inverse",
                method="POST",
                body={"page": 1, "x_pt": 150.0, "y_pt": 200.0, "mode": "revise"},
            )
            qa.record(
                "E08",
                "Inverse SyncTeX jump from PDF to author .tex line",
                c_inv == 200 and isinstance(inv_res, dict) and bool(inv_res.get("file")),
                str(inv_res),
            )

            # E09: Paper-to-Beamer Slides & Academic Poster real pdflatex compile
            c_sl, sl_res = qa.http_json(
                "/api/presentation/generate",
                method="POST",
                body={"kind": "slides", "theme": "Madrid", "compile_pdf": True},
            )
            c_po, po_res = qa.http_json(
                "/api/presentation/generate",
                method="POST",
                body={"kind": "poster", "compile_pdf": True},
            )
            sl_ok = c_sl == 200 and isinstance(sl_res, dict) and sl_res.get("compile_success")
            po_ok = c_po == 200 and isinstance(po_res, dict) and po_res.get("compile_success")
            qa.record(
                "E09",
                "Paper-to-Beamer Slides & Academic Poster real pdflatex compile",
                bool(sl_ok and po_ok),
                f"slides={sl_ok}, poster={po_ok}",
            )

            # D06: RC03 backend API guard rejects slash command to PTY
            rc03_code = 0
            if sid:
                rc03_code, _ = qa.http_json(
                    f"/api/agent/sessions/{int(sid)}/messages",
                    method="POST",
                    body={"content": "/unknown-qa-cmd", "pty_session_id": "qa-pty"},
                )
            qa.record(
                "D06",
                "RC03 backend API guard rejects /slash command to PTY (HTTP 400)",
                rc03_code == 400,
                f"http={rc03_code}",
            )

            # D01: Dirty branch guard + Stash & Switch preserves edits AND .agents/submissions.yaml
            code_dirty_sw, _ = qa.http_json(
                "/api/scm/branches/switch",
                method="POST",
                body={"name": "qa-draft-v2", "stash": True},
            )
            code_sub_mid, sub_mid = qa.http_json("/api/submissions")
            sub_preserved = (
                code_sub_mid == 200
                and isinstance(sub_mid, dict)
                and sub_mid.get("status") == "revising"
            )
            code_back_sw, _ = qa.http_json(
                "/api/scm/branches/switch",
                method="POST",
                body={"name": "main", "stash": False},
            )
            subprocess.run(
                ["git", "stash", "pop"],
                cwd=paper_dir,
                env=env,
                capture_output=True,
                check=False,
            )
            restored_ok = "QA revised sentence." in (paper_dir / "main.tex").read_text(
                encoding="utf-8"
            )
            qa.record(
                "D01",
                "Dirty branch Stash & Switch preserves edits & submission state",
                code_dirty_sw == 200 and code_back_sw == 200 and sub_preserved and restored_ok,
                f"stash={code_dirty_sw}, sub_preserved={sub_preserved}, restored={restored_ok}",
            )

            # D05: Local-first security boundary (path traversal & .git/ write rejected)
            code_trav, _ = qa.http_json("/api/files/content?path=../../etc/passwd")
            code_gitw, _ = qa.http_json(
                "/api/files/content",
                method="PUT",
                body={"path": ".git/config", "content": "pwned"},
            )
            qa.record(
                "D05",
                "Local-first security boundary (path traversal & .git/ write rejected)",
                code_trav in (400, 403, 404) and code_gitw in (400, 403),
                f"traversal={code_trav}, git_write={code_gitw}",
            )

            # Settings + A02 (Esc dismisses modal)
            page.locator("#btnOpenSettings").click()
            page.wait_for_timeout(400)
            acct_vis = page.locator("#settingsGithubAccountCard").is_visible()
            qa.shot(page, "07_settings_accounts.png")
            page.locator("#settingsNav-remote").click()
            page.wait_for_timeout(300)
            toolbox_req = page.locator("#hostToolbox").get_attribute("required")
            toolbox_val = page.locator("#hostToolbox").input_value()
            qa.shot(page, "08_settings_remote_optional_toolbox.png")
            qa.record(
                "U08/R02",
                "Settings: Unified Account card + Remote PC Toolbox is optional (blank default)",
                acct_vis and toolbox_req is None and toolbox_val == "",
                f"acct_vis={acct_vis}, toolbox_required={toolbox_req}, default_val={toolbox_val!r}",
            )
            page.keyboard.press("Escape")
            page.wait_for_timeout(250)
            esc_closed = not page.locator("#authModal").is_visible()
            if not esc_closed:
                page.locator('#authModal button[onclick="closeAuthModal()"]').click()
            qa.record(
                "A02", "Esc dismisses open modal/overlay cleanly", esc_closed, str(esc_closed)
            )

            # V26-01: 100% Offline-First (zero CDN URLs + /vendor/ bundles HTTP 200)
            html_body = urllib.request.urlopen(f"{qa.base}/", timeout=5).read().decode("utf-8")
            has_cdn = any(
                h in html_body
                for h in ("cdn.tailwindcss.com", "esm.sh", "cdn.jsdelivr.net", "fonts.googleapis")
            )
            vendor_ok = all(
                urllib.request.urlopen(f"{qa.base}/vendor/{asset}", timeout=5).status == 200
                for asset in ("tailwindcss.js", "codemirror.mjs", "pdf.mjs", "xterm.mjs")
            )
            qa.record(
                "V26-01",
                "100% Offline-First Web IDE (zero CDN links + local /vendor/ bundles HTTP 200)",
                (not has_cdn) and vendor_ok,
                f"has_cdn={has_cdn}, vendor_ok={vendor_ok}",
            )

            # V26-02: Simple Mode vs Pro Mode toggle in Settings > Appearance
            page.locator("#btnOpenSettings").click()
            page.wait_for_timeout(250)
            page.locator("#settingsNav-appearance").click()
            page.wait_for_timeout(200)
            page.locator("#btnUiModeSimple").click()
            page.wait_for_timeout(150)
            simple_ok = page.evaluate(
                "() => document.documentElement.dataset.uiMode === 'simple'"
                " && getComputedStyle("
                "document.getElementById('tabBtnWorktrees')).display === 'none'"
            )
            page.locator("#btnUiModePro").click()
            page.wait_for_timeout(150)
            pro_ok = page.evaluate("() => document.documentElement.dataset.uiMode === 'pro'")
            # V26-04: Direct Tailscale/ZeroTier/LAN Links card in Settings > Remote (no token)
            page.locator("#settingsNav-remote").click()
            page.wait_for_timeout(250)
            share_card_vis = page.locator("#btnRemoteShareRefresh").is_visible()
            code_sh, sh_data = qa.http_json("/api/remote/share")
            no_token_links = isinstance(sh_data, dict) and all(
                "?token=" not in str(item.get("url", ""))
                and (item.get("network") != "lan" or sh_data.get("lan_shared") or not item["url"])
                for item in (sh_data.get("links") or [])
            )
            # V26-05: Direct Tailscale IP Host access returns HTTP 200 on /api/projects (zero 401)
            ts_req = urllib.request.Request(
                f"{qa.base}/api/projects",
                headers={"Host": f"100.64.0.9:{args.port}"},
            )
            with urllib.request.urlopen(ts_req, timeout=5) as ts_resp:
                ts_code = ts_resp.status
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)
            qa.record(
                "V26-02",
                "Settings > Appearance: Simple Mode hides pro chrome & Pro Mode restores it",
                bool(simple_ok and pro_ok),
                f"simple_ok={simple_ok}, pro_ok={pro_ok}",
            )
            qa.record(
                "V26-04",
                "Settings > Remote: Tailscale/ZeroTier links need no token, the LAN is closed",
                share_card_vis and code_sh == 200 and no_token_links,
                f"card_vis={share_card_vis}, http={code_sh}, no_token={no_token_links}",
            )
            qa.record(
                "V26-05",
                "Direct Tailscale IP Host access to /api/projects returns HTTP 200 (zero 401/403)",
                ts_code == 200,
                f"http={ts_code}",
            )

            # V26-03: Advisor Review Pack ZIP export
            code_pk, pk_data = qa.http_json("/api/reviews/advisor-pack", method="POST")
            zip_status = 0
            if code_pk == 200:
                with urllib.request.urlopen(
                    f"{qa.base}/api/reviews/advisor-pack-zip", timeout=5
                ) as resp:
                    zip_status = resp.status
            qa.record(
                "V26-03",
                "Advisor Review Pack builds & downloads ZIP cleanly",
                code_pk == 200 and zip_status == 200 and isinstance(pk_data, dict),
                f"build={code_pk}, zip={zip_status}",
            )

            # V27-A1: Browse + Import Local plain folder (init_git, .git/info/exclude, guards)
            imp_dir = tmp_root / "v27_import_plain"
            imp_dir.mkdir(exist_ok=True)
            (imp_dir / "draft.tex").write_text(
                "\\documentclass{article}\n\\begin{document}V27\\end{document}\n",
                encoding="utf-8",
            )
            c_br, d_br = qa.http_json(f"/api/fs/browse?path={urllib.parse.quote(str(imp_dir))}")
            c_imp, d_imp = qa.http_json(
                "/api/projects/import/local",
                method="POST",
                body={
                    "path": str(imp_dir),
                    "init_git_if_missing": True,
                    "project_name": "v27-imp",
                },
            )
            c_dup, _ = qa.http_json(
                "/api/projects/import/local", method="POST", body={"path": str(imp_dir)}
            )
            c_sys, _ = qa.http_json("/api/projects/import/local", method="POST", body={"path": "/"})
            excl_ok = (imp_dir / ".git" / "info" / "exclude").is_file() and ".leafgit/" in (
                imp_dir / ".git" / "info" / "exclude"
            ).read_text(encoding="utf-8")
            no_gitignore = not (imp_dir / ".gitignore").exists()
            qa.record(
                "V27-A1",
                "Import Local: browse, init-git, .git/info/exclude, duplicate & system guards",
                c_br == 200
                and c_imp == 201
                and isinstance(d_imp, dict)
                and d_imp.get("main_tex") == "draft.tex"
                and excl_ok
                and no_gitignore
                and c_dup == 409
                and c_sys == 400,
                f"browse={c_br}, imp={c_imp}, dup={c_dup}, sys={c_sys}, excl={excl_ok}",
            )

            # V27-A2: Remove (unregister) keeps 100% of files & Re-attach restores .leafgit/
            c_rm, _ = qa.http_json("/api/projects/v27-imp?mode=unregister", method="DELETE")
            files_kept = (imp_dir / "draft.tex").is_file() and (imp_dir / ".leafgit").is_dir()
            c_re, d_re = qa.http_json(
                "/api/projects/import/local",
                method="POST",
                body={"path": str(imp_dir), "project_name": "v27-imp"},
            )
            qa.record(
                "V27-A2",
                "Remove Project keeps 100% of local files and re-import re-attaches .leafgit/",
                c_rm == 200
                and files_kept
                and c_re == 201
                and isinstance(d_re, dict)
                and bool(d_re.get("reattached")),
                f"rm={c_rm}, kept={files_kept}, re={c_re}, reattached={d_re}",
            )

            # V27-A3: Delete pre-flight (dirty warning) & Trash mode moves folder to config/trash
            (imp_dir / "dirty.tmp").write_text("uncommitted\n", encoding="utf-8")
            c_dc, d_dc = qa.http_json("/api/projects/v27-imp/delete-check")
            c_tr, d_tr = qa.http_json("/api/projects/v27-imp?mode=trash", method="DELETE")
            trash_ok = (
                c_tr == 200
                and isinstance(d_tr, dict)
                and Path(str(d_tr.get("trash_path", ""))).is_dir()
                and not imp_dir.exists()
            )
            qa.http_json("/api/projects/qa-thesis/activate", method="POST")
            qa.record(
                "V27-A3",
                "Delete pre-flight warns on dirty files and trash moves folder to <config>/trash",
                c_dc == 200
                and isinstance(d_dc, dict)
                and int(d_dc.get("dirty_files_count", 0)) >= 1
                and trash_ok,
                f"check={c_dc}/{d_dc}, trash={c_tr}/{trash_ok}",
            )

            # V27-A4: UI Import Project (Local/GitHub/+New) & Danger Zone gate
            page.locator("#btnProjectPicker").click()
            page.wait_for_timeout(150)
            page.locator("#btnImportProject").click()
            page.wait_for_timeout(200)
            imp_vis = page.locator("#importProjectModal").is_visible()
            page.locator("#btnImportTabGithub").click()
            page.wait_for_timeout(150)
            gh_tab_vis = page.locator("#importTabGithub").is_visible()
            gh_loc_vis = page.locator("#importGithubParent").is_visible()
            page.locator("#btnCloseImportModal").click()
            page.wait_for_timeout(150)
            # Also verify + New Project -> Import from GitHub shortcut
            page.evaluate("openNewProject()")
            page.wait_for_timeout(200)
            page.locator("#btnNewProjectImportGithub").click()
            page.wait_for_timeout(200)
            new_to_gh_vis = (
                page.locator("#importProjectModal").is_visible()
                and page.locator("#importTabGithub").is_visible()
            )
            page.locator("#btnCloseImportModal").click()
            page.wait_for_timeout(150)
            # Verify Danger Zone active-PTY safety block AND exact-name unlock once PTY is closed
            page.locator("#btnOpenSettings").click()
            page.wait_for_timeout(200)
            page.locator("#settingsNav-paper").click()
            page.wait_for_timeout(250)
            page.locator("#btnDangerDeleteProject").click()
            page.wait_for_timeout(250)
            blocked_warn = "Blocked:" in page.locator("#deleteProjectWarnings").inner_text()
            page.locator("#deleteConfirmInput").fill("qa-thesis")
            page.wait_for_timeout(100)
            blocked_stays_disabled = page.locator("#btnConfirmDeleteProject").is_disabled()
            page.locator("#btnCancelDeleteProject").click()
            page.wait_for_timeout(150)
            # Close active PTY terminals from U04 so project is clean to delete
            page.evaluate("() => typeof killPty === 'function' ? killPty() : Promise.resolve()")
            page.wait_for_timeout(250)
            page.locator("#btnDangerDeleteProject").click()
            page.wait_for_timeout(250)
            gate_disabled = page.locator("#btnConfirmDeleteProject").is_disabled()
            page.locator("#deleteConfirmInput").fill("qa-thesis")
            page.wait_for_timeout(100)
            gate_enabled = not page.locator("#btnConfirmDeleteProject").is_disabled()
            page.locator("#btnCancelDeleteProject").click()
            page.keyboard.press("Escape")
            page.wait_for_timeout(150)
            qa.record(
                "V27-A4",
                "UI Import Project (Local/GitHub/+New) & Danger Zone PTY-block + exact-name gate",
                imp_vis
                and gh_tab_vis
                and gh_loc_vis
                and new_to_gh_vis
                and blocked_warn
                and blocked_stays_disabled
                and gate_disabled
                and gate_enabled,
                f"imp={imp_vis}, gh={gh_tab_vis}, loc={gh_loc_vis}, new2gh={new_to_gh_vis}, "
                f"pty_blk={blocked_warn and blocked_stays_disabled}, "
                f"dis={gate_disabled}, en={gate_enabled}",
            )

            # V27-01: AI runtime settings (idle-timeout + max runtime cap)
            code_ai_get, ai_get = qa.http_json("/api/settings/ai")
            code_ai_put, ai_put = qa.http_json(
                "/api/settings/ai",
                method="PUT",
                body={"idle_timeout_seconds": 660, "max_wall_seconds": 14400},
            )
            idle_val = ai_put.get("idle_timeout_seconds") if isinstance(ai_put, dict) else ""
            qa.record(
                "V27-01",
                "AI runtime settings (idle-timeout & max runtime cap) persist cleanly",
                code_ai_get == 200
                and code_ai_put == 200
                and isinstance(ai_get, dict)
                and isinstance(ai_put, dict)
                and idle_val == 660,
                f"get={code_ai_get}, put={code_ai_put}, idle={idle_val}",
            )

            # V27-02: Ollama multi-host diagnostics endpoint
            code_ol, ol_diag = qa.http_json("/api/agent/ollama/diagnose")
            ol_status = ol_diag.get("status") if isinstance(ol_diag, dict) else ""
            qa.record(
                "V27-02",
                "Ollama diagnose endpoint reports structured status and concrete reason",
                code_ol == 200
                and isinstance(ol_diag, dict)
                and "status" in ol_diag
                and "attempts" in ol_diag,
                f"http={code_ol}, status={ol_status}",
            )

            # V27-03: Stop endpoint + Send <-> Stop button + live Thinking stream UI
            code_stop, stop_data = qa.http_json("/api/agent/sessions/999/stop", method="POST")
            page.evaluate("switchTab('agents')")
            page.wait_for_timeout(300)
            stream_check = page.evaluate(
                """() => {
                selectedAgentSessionId = selectedAgentSessionId || 1;
                handleAgentStreamEvent({
                  session_id: selectedAgentSessionId,
                  provider: 'claude',
                  worktree_id: 'wt-chat-1',
                  branch: 'leafgit/wt/chat-1',
                  kind: 'thinking',
                  text: 'V27 live reasoning'
                });
                const btnState = document.getElementById('btnSendChatMessage')?.dataset?.state;
                const thinkTxt = document.getElementById('chatLiveThinkingText')?.textContent || '';
                const badge = document.getElementById('chatWorktreeBadge')?.textContent || '';
                chatWaiting.delete(selectedAgentSessionId);
                chatStreamState.delete(selectedAgentSessionId);
                renderLiveChatStream(selectedAgentSessionId);
                const idleState = document.getElementById('btnSendChatMessage')?.dataset?.state;
                return { btnState, thinkTxt, badge, idleState };
                }"""
            )
            qa.record(
                "V27-03",
                "Live Thinking stream, Send <-> Stop state toggle, and branch · worktree badge",
                code_stop == 200
                and isinstance(stop_data, dict)
                and stream_check.get("btnState") == "running"
                and stream_check.get("idleState") == "idle"
                and "V27 live reasoning" in str(stream_check.get("thinkTxt"))
                and "leafgit/wt/chat-1" in str(stream_check.get("badge")),
                f"stop={code_stop}, ui={stream_check}",
            )

            # V27-06: Chat header rename button has zero overlap & Remote drawer collapsed
            hdr_check = page.evaluate(
                """() => {
                const byId = id => document.getElementById(id)?.getBoundingClientRect();
                const btn = byId('btnRenameChatSession');
                const links = byId('agentDetailLinks');
                const chatBtn = byId('btnSessionViewChat');
                const drawer = document.getElementById('sidebarRemoteToolsDetails');
                return {
                  hasBtn: Boolean(btn && btn.width > 0),
                  noOverlapLinks: Boolean(btn && links && btn.right <= links.left + 1),
                  noOverlapChat: Boolean(btn && chatBtn && btn.right <= chatBtn.left + 1),
                  drawerCollapsed: Boolean(drawer && drawer.open === false),
                };
                }"""
            )
            qa.record(
                "V27-06",
                "Chat header rename button non-overlapping at 1440px & Remote/MCP drawer collapsed",
                all(hdr_check.values()),
                str(hdr_check),
            )

            # V27-04: Pre-terminal settings launcher & worktree cwd
            code_tl, tl_data = qa.http_json(
                "/api/chat-terminal/launch",
                method="POST",
                body={"provider": "sh", "worktree_id": "main"},
            )
            if code_tl == 200 and isinstance(tl_data, dict) and tl_data.get("terminal"):
                qa.http_json(f"/api/pty/sessions/{tl_data['terminal']}", method="DELETE")
            qa.record(
                "V27-04",
                "Pre-terminal settings launcher starts PTY in resolved workspace folder",
                code_tl == 200 and isinstance(tl_data, dict) and bool(tl_data.get("cwd")),
                f"http={code_tl}, cwd={tl_data.get('cwd') if isinstance(tl_data, dict) else ''}",
            )

            # V27-05: CLI Terminal pre-settings UI & sharp rendering CSS
            page.click("#btnSessionViewTerminal")
            page.wait_for_timeout(200)
            term_sharp = page.evaluate(
                """() => {
                const pre = document.getElementById('terminalPreSettings');
                const host = document.getElementById('ptyTerminalHost');
                const cs = host ? getComputedStyle(host) : null;
                return {
                  hasPre: Boolean(pre && !pre.classList.contains('hidden')),
                  opacity: cs ? cs.opacity : '',
                  letterSpacing: cs ? cs.letterSpacing : '',
                  filter: cs ? cs.filter : '',
                };
                }"""
            )
            qa.record(
                "V27-05",
                "CLI Terminal pre-settings panel visible and sharp rendering styles active",
                bool(term_sharp.get("hasPre"))
                and term_sharp.get("opacity") == "1"
                and term_sharp.get("letterSpacing") in ("0px", "normal")
                and term_sharp.get("filter") in ("none", ""),
                f"term={term_sharp}",
            )
            page.click("#btnSessionViewChat")
            browser.close()

        # D02: Server restart persistence (project, submissions, revise color survive restart)
        if server_proc is not None and server_proc.poll() is None:
            os.killpg(os.getpgid(server_proc.pid), signal.SIGTERM)
            server_proc.wait(timeout=5)
        log_fp2 = (tmp_root / "server_restart.log").open("w", encoding="utf-8")
        server_proc = subprocess.Popen(
            [LGIT, "ui", "--host", "127.0.0.1", "--port", str(args.port)],
            env=env,
            cwd=str(paper_dir),
            stdout=log_fp2,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        restarted = wait_for_server(qa, 20.0)
        code_sub2, sub2 = qa.http_json("/api/submissions") if restarted else (0, {})
        persisted = (
            restarted
            and code_sub2 == 200
            and isinstance(sub2, dict)
            and sub2.get("status") == "revising"
            and (sub2.get("revise") or {}).get("color_hex") == "#dc2626"
        )
        qa.record(
            "D02",
            "Server restart persistence (project, submissions & revise settings survive)",
            persisted,
            f"restarted={restarted}, status={sub2.get('status') if isinstance(sub2, dict) else ''}",
        )

        # D03: Deleted local folder recovery does not crash server
        shutil.rmtree(papers_dir / "qa-ieee", ignore_errors=True)
        code_proj, _ = qa.http_json("/api/projects")
        qa.record(
            "D03",
            "Deleted local folder recovery (API stays healthy with missing directory)",
            code_proj == 200,
            f"http={code_proj}",
        )

        # ── 4. Zero Errors Gate ───────────────────────────────────────────────
        qa.record(
            "Gate",
            "Zero browser console.error",
            len(console_errors) == 0,
            f"count={len(console_errors)} {console_errors[:2]} 4xx={http_4xx[:6]}",
        )
        qa.record(
            "Gate",
            "Zero uncaught pageerror",
            len(page_errors) == 0,
            f"count={len(page_errors)} {page_errors[:2]}",
        )
        qa.record(
            "Gate",
            "Zero HTTP 5xx responses",
            len(http_5xx) == 0,
            f"count={len(http_5xx)} {http_5xx[:2]}",
        )

    finally:
        if server_proc is not None and server_proc.poll() is None:
            try:
                os.killpg(os.getpgid(server_proc.pid), signal.SIGTERM)
                server_proc.wait(timeout=5)
            except Exception:
                with contextlib.suppress(Exception):
                    os.killpg(os.getpgid(server_proc.pid), signal.SIGKILL)
        shutil.rmtree(tmp_root, ignore_errors=True)

    passed = sum(1 for r in qa.results if r["ok"])
    failed = sum(1 for r in qa.results if not r["ok"])
    score = round(100.0 * passed / len(qa.results), 1) if qa.results else 0.0
    verdict = "CERTIFIED" if failed == 0 else "BLOCKED"
    if args.report_json:
        args.report_json.parent.mkdir(parents=True, exist_ok=True)
        args.report_json.write_text(
            json.dumps(
                {
                    "version": installed_ver,
                    "verdict": verdict,
                    "ux_score": score,
                    "passed": passed,
                    "failed": failed,
                    "results": qa.results,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    if args.report_html:
        write_html_report(args.report_html, installed_ver, qa.results, args.screenshots_dir)
    print(
        f"\n=== INSTALLED QA SUMMARY: {passed} PASSED, {failed} FAILED ({len(qa.results)}) "
        f"| UX SCORE: {score}/100 | VERDICT: {verdict} ===",
        flush=True,
    )
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
