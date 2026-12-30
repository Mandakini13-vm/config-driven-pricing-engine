"""Generate a clean HTML test report from real pytest JUnit XML and screenshot it."""

from __future__ import annotations

import html
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JUNIT_XML = ROOT / "test_results.xml"
HTML_OUT = ROOT / "test_report.html"
PNG_OUT = ROOT / "docs" / "test_report.png"


def run_pytest() -> None:
    res = subprocess.run(
        [sys.executable, "-m", "pytest", "-v", f"--junitxml={JUNIT_XML}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        print(res.stdout)
        print(res.stderr, file=sys.stderr)
        raise SystemExit(res.returncode)


def parse_junit(xml_path: Path) -> tuple[dict[str, str], list[dict[str, str]]]:
    tree = ET.parse(xml_path)
    root = tree.getroot()
    suite = root.find("testsuite") if root.tag == "testsuites" else root
    assert suite is not None
    summary = {
        "tests": suite.attrib.get("tests", "0"),
        "failures": suite.attrib.get("failures", "0"),
        "errors": suite.attrib.get("errors", "0"),
        "skipped": suite.attrib.get("skipped", "0"),
        "time": suite.attrib.get("time", "0.000"),
        "timestamp": suite.attrib.get("timestamp", datetime.now(timezone.utc).isoformat()),
    }
    cases: list[dict[str, str]] = []
    for tc in suite.findall("testcase"):
        status = "PASSED"
        if tc.find("failure") is not None:
            status = "FAILED"
        elif tc.find("error") is not None:
            status = "ERROR"
        elif tc.find("skipped") is not None:
            status = "SKIPPED"
        cases.append(
            {
                "module": tc.attrib.get("classname", ""),
                "name": tc.attrib.get("name", ""),
                "time_ms": f"{float(tc.attrib.get('time', '0')) * 1000:.2f}",
                "status": status,
            }
        )
    return summary, cases


def render_html(summary: dict[str, str], cases: list[dict[str, str]]) -> str:
    passed = int(summary["tests"]) - int(summary["failures"]) - int(summary["errors"]) - int(summary["skipped"])
    grouped: dict[str, list[dict[str, str]]] = {}
    for c in cases:
        grouped.setdefault(c["module"], []).append(c)

    sections = []
    for module, mod_cases in grouped.items():
        rows = "\n".join(
            f"""
            <tr>
              <td class="status-cell"><span class="badge badge-{c['status'].lower()}">{c['status']}</span></td>
              <td class="test-name">{html.escape(c['name'])}</td>
              <td class="dur-cell">{c['time_ms']} ms</td>
            </tr>"""
            for c in mod_cases
        )
        sections.append(
            f"""
            <div class="group-card">
              <div class="group-header">
                <span class="group-title">{html.escape(module)}</span>
                <span class="group-count">{len(mod_cases)} passed</span>
              </div>
              <table>
                <tbody>
                  {rows}
                </tbody>
              </table>
            </div>"""
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>EdTech Pricing Engine — Pytest Report</title>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
    background: #0f172a;
    color: #e2e8f0;
    padding: 28px 36px;
    width: 1440px;
  }}
  .header {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding-bottom: 18px;
    border-bottom: 1px solid #334155;
    margin-bottom: 20px;
  }}
  .title {{ font-size: 24px; font-weight: 700; color: #f8fafc; }}
  .subtitle {{ font-size: 13px; color: #94a3b8; margin-top: 4px; }}
  .overall-pill {{
    background: #065f46;
    color: #6ee7b7;
    border: 1px solid #10b981;
    border-radius: 999px;
    padding: 8px 18px;
    font-weight: 700;
    font-size: 14px;
    letter-spacing: 0.4px;
  }}
  .stats {{
    display: grid;
    grid-template-columns: repeat(5, 1fr);
    gap: 12px;
    margin-bottom: 20px;
  }}
  .stat-card {{
    background: #1e293b;
    border: 1px solid #334155;
    border-radius: 10px;
    padding: 12px 16px;
  }}
  .stat-label {{ font-size: 11px; text-transform: uppercase; letter-spacing: 0.8px; color: #94a3b8; }}
  .stat-value {{ font-size: 24px; font-weight: 700; margin-top: 4px; color: #f8fafc; }}
  .stat-value.green {{ color: #34d399; }}
  .grid {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 14px;
  }}
  .group-card {{
    background: #1e293b;
    border: 1px solid #334155;
    border-radius: 10px;
    overflow: hidden;
  }}
  .group-header {{
    background: #273449;
    padding: 9px 14px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    border-bottom: 1px solid #334155;
  }}
  .group-title {{ font-family: "JetBrains Mono", Menlo, monospace; font-size: 12px; font-weight: 600; color: #cbd5e1; }}
  .group-count {{ font-size: 11px; font-weight: 600; color: #6ee7b7; }}
  table {{ width: 100%; border-collapse: collapse; table-layout: fixed; }}
  tr + tr {{ border-top: 1px solid #283548; }}
  td {{ padding: 6px 12px; font-size: 11px; vertical-align: middle; }}
  .status-cell {{ width: 76px; }}
  .test-name {{ font-family: "JetBrains Mono", Menlo, monospace; color: #e2e8f0; word-break: break-word; }}
  .dur-cell {{ width: 82px; text-align: right; color: #94a3b8; font-variant-numeric: tabular-nums; white-space: nowrap; }}
  .badge {{
    display: inline-block;
    padding: 2px 7px;
    border-radius: 4px;
    font-size: 10px;
    font-weight: 700;
  }}
  .badge-passed {{ background: #064e3b; color: #6ee7b7; border: 1px solid #059669; }}
  .badge-failed {{ background: #7f1d1d; color: #fca5a5; border: 1px solid #dc2626; }}
  .footer {{
    margin-top: 16px;
    font-size: 11px;
    color: #64748b;
    display: flex;
    justify-content: space-between;
  }}
</style>
</head>
<body>
  <div class="header">
    <div>
      <div class="title">EdTech Pricing Engine — Automated Test Report</div>
      <div class="subtitle">pytest 9.2.0 · Python 3.12.16 · Config-driven YAML/JSON Rules · Decimal Math · 7-Year Soft-Delete Retention</div>
    </div>
    <div class="overall-pill">ALL {passed} TESTS PASSED</div>
  </div>
  <div class="stats">
    <div class="stat-card"><div class="stat-label">Total Tests</div><div class="stat-value">{summary['tests']}</div></div>
    <div class="stat-card"><div class="stat-label">Passed</div><div class="stat-value green">{passed}</div></div>
    <div class="stat-card"><div class="stat-label">Failed</div><div class="stat-value">{summary['failures']}</div></div>
    <div class="stat-card"><div class="stat-label">Errors</div><div class="stat-value">{summary['errors']}</div></div>
    <div class="stat-card"><div class="stat-label">Duration</div><div class="stat-value">{summary['time']}s</div></div>
  </div>
  <div class="grid">
    {''.join(sections)}
  </div>
  <div class="footer">
    <span>Source: test_results.xml (generated by pytest --junitxml)</span>
    <span>Run timestamp: {html.escape(summary['timestamp'])}</span>
  </div>
</body>
</html>
"""


def main() -> None:
    run_pytest()
    summary, cases = parse_junit(JUNIT_XML)
    HTML_OUT.write_text(render_html(summary, cases), encoding="utf-8")
    PNG_OUT.parent.mkdir(parents=True, exist_ok=True)
    # Use headless Chrome to capture the real rendered HTML report.
    subprocess.run(
        [
            "google-chrome",
            "--headless=new",
            "--no-sandbox",
            "--disable-gpu",
            "--hide-scrollbars",
            f"--screenshot={PNG_OUT}",
            "--window-size=1440,1260",
            f"file://{HTML_OUT}",
        ],
        check=True,
    )
    print(f"Generated {PNG_OUT} ({summary['tests']} tests, {summary['failures']} failures, {summary['time']}s)")


if __name__ == "__main__":
    main()
