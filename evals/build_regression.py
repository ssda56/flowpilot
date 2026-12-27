"""Publish counts from local pytest XML without paths, captures or exception bodies."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def render() -> str:
    lines = [
        "# FlowPilot 功能回归",
        "",
        "由两份 pytest JUnit 文件生成。LLM 与出行的评测分数单独见[项目复盘](../../docs/PORTFOLIO.md)。",
        "",
        "| 测试模块 | 通过 | 失败 | 错误 | 跳过 |",
        "|---|---:|---:|---:|---:|",
    ]
    runs = []
    for name, file in (("后端", "phase3-final"), ("浏览器", "phase3-web")):
        suite = ET.parse(ROOT / ".pytest_cache" / f"{file}.xml").find("testsuite")
        if suite is None or not len(suite.findall("testcase")):
            raise ValueError(f"No tests found in {file}")
        totals: Counter[str] = Counter()
        modules: dict[str, Counter[str]] = defaultdict(Counter)
        for case in suite.findall("testcase"):
            group = case.attrib["classname"].replace(".", "/") + ".py"
            if not group.startswith("tests/") or not (ROOT / group).is_file():
                raise ValueError("Unexpected test module")
            state = next(
                (key for key in ("failure", "error", "skipped") if case.find(key) is not None),
                "pass",
            )
            modules[group][state] += 1
            totals[state] += 1
        for path, counts in sorted(modules.items()):
            lines.append(
                f"| [{Path(path).stem}](../../{path}) | {counts['pass']} | {counts['failure']} | {counts['error']} | {counts['skipped']} |"
            )
        runs.append(
            f"- {name} · {suite.attrib['timestamp'][:10]} · {totals['pass']}/{totals.total()} 通过 · 耗时 {float(suite.attrib['time']):.1f} 秒"
        )
    return "\n".join(lines[:4] + runs + [""] + lines[4:]) + "\n"


if __name__ == "__main__":
    (ROOT / "evals/reports/regression.md").write_text(render(), encoding="utf-8")
