"""Render the committed offline evaluation reports to one self-contained HTML page."""

from __future__ import annotations

import json
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPORTS = ROOT / "reports"


def load(name: str) -> dict:
    return json.loads((REPORTS / name).read_text(encoding="utf-8"))


def build() -> str:
    agents = load("exp1_agent_mode_report.json")
    mcp = load("exp2_mcp_report.json")
    rag = load("exp3_rag_ablation_report.json")
    if not agents["run_mode"]["is_offline_baseline"] or mcp["mode"] != "replay":
        raise ValueError("Only mock/replay baseline reports belong on this page")
    cases = json.loads((ROOT / "cases/exp1_36_cases.json").read_text(encoding="utf-8"))
    modes = ["single", "delegated"]
    results = {mode: {r["case_id"]: r for r in agents["results"][mode]} for mode in modes}
    ids = {case["id"] for case in cases}
    if any(set(results[m]) != ids or len(agents["results"][m]) != len(cases) for m in modes):
        raise ValueError("Case IDs differ between the dataset and reports")
    sections = []
    for key, label in [
        ("pass_rate", "任务通过率"),
        ("route_accuracy", "路由准确率"),
        ("tool_effectiveness", "工具选择有效率"),
    ]:
        rows = []
        for mode, title in zip(modes, ["单 Agent", "双 Agent"], strict=True):
            pct = agents["groups"][mode]["all"][key]
            rows.append(
                f'<div class="bar {mode}">{title}<span><i style="width:{pct}%"></i></span><b>{pct}%</b></div>'
            )
        sections.append(f"<article><h3>{label}</h3>{''.join(rows)}</article>")
    entries = []
    for case in cases:
        key = case["id"]
        a, b = [results[m][key] for m in modes]
        group = "different" if a["passed"] != b["passed"] else "pass" if a["passed"] else "miss"
        badges = []
        details = []
        for title, row in [("单", a), ("双", b)]:
            state = "通过" if row["passed"] else "未通过"
            badges.append(f'<b class="s{int(row["passed"])}">{title} · {state}</b>')
            reason = escape(row["failure_reason"] or "全部检查通过")
            actions = escape(", ".join(row["emitted_actions"]) or "无")
            details.append(
                f"<p>{title} Agent · {row['latency_ms']} ms · {row['mcp_calls']} 次 MCP · 候选操作 {actions}<br>{reason}</p>"
            )
        entries.append(
            f'<details class="{group}"><summary><code>{escape(key)}</code><span>{escape(case["input_text"])}</span>{"".join(badges)}</summary>{"".join(details)}</details>'
        )
    groups = []
    for g in rag["groups"]:
        misses = [x["id"] for x in g["details"] if x["missing"] or x["forbidden_hits"]]
        groups.append(
            f"<tr><td>{escape(g['group'])}</td><td>{g['recall_at_3']:.2%}</td><td>{g['full_hit_rate']:.2%}</td><td>{g['policy_violation_count']}</td><td>{g['reflection_triggers']}</td><td>{escape(', '.join(misses) or '—')}</td></tr>"
        )
    lat = mcp["latency_ms"]
    return (
        PAGE.replace("@DATE", agents["generated_at_utc"][:10])
        .replace("@BARS", "".join(sections))
        .replace("@WARM", str(lat["mcp_stdio_warm_p50"]))
        .replace("@CACHE", str(lat["mcp_redis_cached_p50"]))
        .replace("@CHECKS", f"{sum(mcp['checks'].values())}/{len(mcp['checks'])}")
        .replace("@RAG", "".join(groups))
        .replace("@ROWS", "".join(entries))
    )


PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>FlowPilot · 评测工作台</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f5f7fc;color:#172744;font:15px/1.65 system-ui,"Microsoft YaHei",sans-serif}
main{width:min(1120px,93%);margin:32px auto}header{background:#102955;color:white;padding:28px 32px;border-radius:20px}
header small{color:#afceff;letter-spacing:2px}h1{font-size:clamp(25px,4vw,38px);margin:9px 0}h2{font-size:21px;margin:30px 0 12px}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}article,section{background:white;border:1px solid #dfe6f1;border-radius:14px;padding:18px}
h3{margin:0 0 16px}.bar{display:grid;grid-template-columns:68px auto 62px;align-items:center;gap:8px;margin:10px 0;font-size:13px}
.bar b{text-align:right}.bar span,i{display:block;height:9px;background:#edf2fa;border-radius:9px}i{background:#92a5c3}.delegated i{background:#295deb}
nav{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:14px}
button,input{font:inherit;background:white;color:#344c74;border:1px solid #ced8eb;padding:6px 12px;border-radius:9px;max-width:100%}
button,summary{cursor:pointer}button[aria-pressed=true]{background:#2456dc;color:white}
summary{display:grid;grid-template-columns:68px 1fr 84px 84px;gap:12px;align-items:center;padding:14px 0;border-top:1px solid #edf0f6}
summary:hover,details[open] summary{color:#2456dc}summary b{text-align:center;font-size:13px;border-radius:6px;padding:4px}
.s0{background:#fff1e3;color:#9d4115}.s1{background:#e1f7ee;color:#076445}
p,footer,output{color:#4e6282;font-size:14px;overflow-wrap:anywhere}details p{margin:0 0 12px;padding:10px;background:#f6f9fe}
table{width:100%;white-space:nowrap;text-align:left;border-collapse:collapse}td,th{padding:10px;border-bottom:1px solid #e7edf7}
footer{margin:22px 0}.scroll{overflow:auto}strong{font-size:25px;color:#2255d6}code{color:#506895}
@media(max-width:800px){.grid{grid-template-columns:1fr}header,article,section{padding:15px}summary{grid-template-columns:1fr 1fr;gap:6px}summary span,code{grid-column:1/-1}}
</style><main><header><small>FLOWPILOT　/　@DATE　·　MOCK + REPLAY</small>
<h1>办公助手如何处理同一项任务？</h1>36 个场景 × 两种编排方式。展开任一场景，检查候选操作、工具调用和未通过原因。</header>
<h2>01　单 Agent 与双 Agent</h2><div class="grid">@BARS</div>
<p>两种模式的工具路径不同。路由来自 Mock 规则，实验结果仅用于比较当前实现。候选操作须与标注逐项匹配。</p>
<section><nav><button data-kind="all" aria-pressed="true">全部</button><button data-kind="different">结果不同</button>
<button data-kind="miss">均未通过</button><button data-kind="pass">均通过</button>
<input type="search" aria-label="搜索场景" placeholder="搜索编号或问题"><output aria-live="polite"></output></nav>@ROWS</section>
<h2>02　出行工具调用</h2><div class="grid"><article>stdio 热调用 P50<br><strong>@WARM ms</strong></article>
<article>Redis 命中 P50<br><strong>@CACHE ms</strong></article><article>复用、重连及契约检查<br><strong>@CHECKS</strong></article></div>
<p>两组各测 10 次。回放数据不包含在线地图服务的网络延迟。</p>
<h2>03　制度检索消融</h2><section class="scroll"><table><thead><tr><th>检索方式</th><th>Recall@3</th><th>完整命中率</th><th>违规数</th><th>补搜次数</th><th>待复盘用例</th></tr></thead><tbody>@RAG</tbody></table></section>
<footer>30 条制度用例。Recall@3 仅统计含目标条款的正例。完整命中率包含负例，违规数按命中禁用条款的用例统计。数据来自仓库 evals/reports 目录的三份 JSON 文件。</footer></main>
<script>
const buttons=document.querySelectorAll('button'),field=document.querySelector('input');
let kind='all';
function update(){
 let count=0;
 for(const row of document.querySelectorAll('details')){
  row.hidden=(kind!=='all'&&!row.classList.contains(kind))||!row.querySelector('summary').textContent.toLowerCase().includes(field.value.trim().toLowerCase());
  if(!row.hidden) count++;
 }
 document.querySelector('output').textContent=count+' 条';
 for(const b of buttons)b.setAttribute('aria-pressed',String(b.dataset.kind===kind));
}
for(const b of buttons)b.onclick=()=>{kind=b.dataset.kind;update()};
field.oninput=update;update();
</script></html>
"""


if __name__ == "__main__":
    (ROOT.parent / "docs" / "evaluation.html").write_text(build(), encoding="utf-8")
