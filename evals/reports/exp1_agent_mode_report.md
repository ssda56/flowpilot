# 实验一：单 Agent vs 双 Agent 委派对照评测报告

- **生成时间 (UTC)**：`2026-12-27T01:52:40.678503+00:00`
- **运行模式**：`LLM_PROVIDER=mock` · `TRAVEL_MODE=replay`
- 真实模型（DeepSeek/Qwen）待联调。模型配置为 `mock`。
- **评测规模**：共 `36` 条人工标注用例 × 2 种模式 = `72` 次执行（年假 6、会议 6、差旅 8、组合 10[其中 5 条涉及外部路线/天气]、信息不足/范围外 6）。

## 1. 分组对照总表（`AGENT_MODE=single` vs `AGENT_MODE=delegated`）

| 分组 | 模式 | 用例数 | 任务通过率 | 路由准确率 | 工具选择有效率 | 平均耗时 (ms) | P95 耗时 (ms) | 平均估算 Token | 均值 MCP 调用 | 漏派数 | 误派数 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 全部 (All) | `single` | 36 | 72.22% | 97.22% | 63.89% | 683.69 | 1412.08 | 429.7 | 0.67 | 12 | 0 |
| 全部 (All) | `delegated` | 36 | 77.78% | 97.22% | 80.56% | 581.92 | 1372.52 | 582.8 | 1.31 | 0 | 0 |
| 单域 (Single-Domain) | `single` | 20 | 90.0% | 95.0% | 60.0% | 716.72 | 1270.94 | 428 | 0.7 | 7 | 0 |
| 单域 (Single-Domain) | `delegated` | 20 | 90.0% | 95.0% | 80.0% | 570.29 | 800.14 | 588.9 | 1.35 | 0 | 0 |
| 组合 (Composite) | `single` | 10 | 20.0% | 100.0% | 50.0% | 1026.67 | 1620.32 | 438.2 | 1 | 5 | 0 |
| 组合 (Composite) | `delegated` | 10 | 40.0% | 100.0% | 70.0% | 950.58 | 1390.08 | 667.9 | 2 | 0 | 0 |
| 复杂差旅 (Complex Trip) | `single` | 12 | 50.0% | 100.0% | 0.0% | 698.81 | 1121.53 | 443.3 | 2 | 12 | 0 |
| 复杂差旅 (Complex Trip) | `delegated` | 12 | 66.67% | 100.0% | 50.0% | 560.2 | 613.03 | 902.8 | 3.92 | 0 | 0 |
| 预标外部工具 | `single` | 12 | 50.0% | 100.0% | 0.0% | 698.81 | 1121.53 | 443.3 | 2 | 12 | 0 |
| 预标外部工具 | `delegated` | 12 | 66.67% | 100.0% | 50.0% | 560.2 | 613.03 | 902.8 | 3.92 | 0 | 0 |
| 实际委派 | `single` | 0 | 0.0% | 0.0% | 0.0% | 0.0 | 0.0 | 0.0 | 0.0 | 0 | 0 |
| 实际委派 | `delegated` | 12 | 66.67% | 100.0% | 50.0% | 560.2 | 613.03 | 902.8 | 3.92 | 0 | 0 |

## 2. 如何解读结果

通过需要路由、操作类型及数量、中断类型全部正确，还需满足用例指定的冲突裁决和路线要求。
外部任务的工具有效性要求实际调用 MCP 并解析起终点且未降级。其余任务要求路由正确且未调用 MCP。
单 Agent 与委派模式具有不同工具路径，因此差距包含工具可用性的影响。Mock 路由使用规则，不能据此推断真实模型准确率。
P95 取排序后的第 ⌈0.95 × n⌉ 个观测值。Token 为启发式估算，不用于费用结算。空分组不参与比较。

## 3. 逐例复盘

| 用例 | 模式 | 未通过原因 |
|---|---|---|
| E1-T07 | single | travel_route_not_resolved(degraded=True, origin_id=None, dest_id=None) |
| E1-T08 | single | route=clarify!=expected(lookup); interrupt=clarify!=expected(None) |
| E1-C01 | single | actions=['leave.submit', 'meeting.move']!=expected(['leave.submit']) |
| E1-C02 | single | actions=['leave.submit', 'meeting.move']!=expected(['leave.submit']) |
| E1-C03 | single | actions=['leave.submit', 'reschedule.request']!=expected(['leave.submit']) |
| E1-C06 | single | travel_route_not_resolved(degraded=False, origin_id=None, dest_id=None) |
| E1-C07 | single | actions=[]!=expected(['trip.submit']); conflict=BLOCK!=expected(WARN); travel_route_not_resolved(degraded=False, origin_id=None, dest_id=None) |
| E1-C08 | single | travel_route_not_resolved(degraded=False, origin_id=None, dest_id=None) |
| E1-C09 | single | travel_route_not_resolved(degraded=False, origin_id=None, dest_id=None) |
| E1-C10 | single | travel_route_not_resolved(degraded=False, origin_id=None, dest_id=None) |
| E1-T07 | delegated | travel_route_not_resolved(degraded=True, origin_id=None, dest_id=None) |
| E1-T08 | delegated | route=clarify!=expected(lookup); interrupt=clarify!=expected(None) |
| E1-C01 | delegated | actions=['leave.submit', 'meeting.move']!=expected(['leave.submit']) |
| E1-C02 | delegated | actions=['leave.submit', 'meeting.move']!=expected(['leave.submit']) |
| E1-C03 | delegated | actions=['leave.submit', 'reschedule.request']!=expected(['leave.submit']) |
| E1-C07 | delegated | conflict=ALLOW!=expected(WARN); travel_route_not_resolved(degraded=True, origin_id=BJ_SOUTH_STN, dest_id=BJ_ZGC_TOWER) |
| E1-C08 | delegated | travel_route_not_resolved(degraded=True, origin_id=SZ_NORTH_STN, dest_id=SZ_NANSHAN_TECH) |
| E1-C09 | delegated | travel_route_not_resolved(degraded=True, origin_id=HZ_EAST_STN, dest_id=HZ_BINJIANG_HUB) |

完整记录见同名 JSON 文件，按 case_id 对齐两种模式。
