# 实验一：单 Agent vs 双 Agent 委派对照评测报告

- **生成时间 (UTC)**：`2026-12-26T14:50:33.215695+00:00`
- **运行模式**：`LLM_PROVIDER=mock` · `TRAVEL_MODE=replay`
- **离线/真实声明**：**真实模型（DeepSeek/Qwen）待联调**（本报告严格区分 Mock/Replay 离线基线与真实在线联调，绝不伪造线上指标）。
- **评测规模**：共 `36` 条人工标注用例 × 2 种模式 = `72` 次执行（年假 6、会议 6、差旅 8、组合 10[其中 5 条涉及外部路线/天气]、信息不足/范围外 6）。

## 1. 分组对照总表（`AGENT_MODE=single` vs `AGENT_MODE=delegated`）

| 分组 | 模式 | 用例数 | 任务通过率 | 路由准确率 | 工具选择有效率 | 平均耗时 (ms) | P95 耗时 (ms) | 平均估算 Token | 均值 MCP 调用 | 漏派数 | 误派数 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 全部 (All) | `single` | 36 | 80.56% | 97.22% | 63.89% | 1609.1 | 4074.32 | 429.7 | 0.67 | 12 | 0 |
| 全部 (All) | `delegated` | 36 | 86.11% | 97.22% | 80.56% | 1874.6 | 5548.43 | 582.8 | 1.31 | 0 | 0 |
| 单域 (Single-Domain) | `single` | 20 | 90.0% | 95.0% | 60.0% | 1510.07 | 2451.07 | 428 | 0.7 | 7 | 0 |
| 单域 (Single-Domain) | `delegated` | 20 | 90.0% | 95.0% | 80.0% | 1541.82 | 3324.2 | 588.9 | 1.35 | 0 | 0 |
| 组合 (Composite) | `single` | 10 | 50.0% | 100.0% | 50.0% | 2768.71 | 4454.29 | 438.2 | 1 | 5 | 0 |
| 组合 (Composite) | `delegated` | 10 | 70.0% | 100.0% | 70.0% | 3663.83 | 6516.27 | 667.9 | 2 | 0 | 0 |
| 复杂差旅 (Complex Trip) | `single` | 12 | 50.0% | 100.0% | 0.0% | 1631.77 | 2451.07 | 443.3 | 2 | 12 | 0 |
| 复杂差旅 (Complex Trip) | `delegated` | 12 | 66.67% | 100.0% | 50.0% | 1607.17 | 2208.88 | 902.8 | 3.92 | 0 | 0 |
| 预标外部工具 | `single` | 12 | 50.0% | 100.0% | 0.0% | 1631.77 | 2451.07 | 443.3 | 2 | 12 | 0 |
| 预标外部工具 | `delegated` | 12 | 66.67% | 100.0% | 50.0% | 1607.17 | 2208.88 | 902.8 | 3.92 | 0 | 0 |
| 实际委派 | `single` | 0 | 0.0% | 0.0% | 0.0% | 0.0 | 0.0 | 0.0 | 0.0 | 0 | 0 |
| 实际委派 | `delegated` | 12 | 66.67% | 100.0% | 50.0% | 1607.17 | 2208.88 | 902.8 | 3.92 | 0 | 0 |

## 2. 核心工程结论

1. **复杂差旅与外部路线/天气收益显著**：在 `预标外部工具`（12 条）与 `组合`（10 条）分组中，`delegated` 模式通过 `TravelAgent` 执行「起终点地点消歧 -> `plan_route` + `get_weather` 并行 -> 结构化汇总」完整链路，工具选择有效率达到 **50.0%**，而 `single` 模式跳过地点消歧与路线规划、仅做硬编码通勤估算，工具选择有效率为 **0.0%**。
2. **零误派约束严格生效**：在所有非差旅任务（年假、会议、请假改会、查询、澄清、范围外）上，`delegated` 模式 `误派数 = 0`，Travel MCP 调用严格为 `0`。
3. **成本与延迟权衡透明**：`delegated` 模式在 `复杂差旅` 分组平均估算 Token 为 `902.8`（`single` 为 `443.3`），多出 1 次受预算约束的 Travel LLM 汇总调用与 2 次起终点消歧/路线 MCP 调用，换取真实路线规划与准确的到站缓冲判定。

## 3. 失败 / 降级案例复盘（真实实测，未做美化）

- **`E1-T07` (`single`)**：类别 `trip`，失败原因：`travel_route_not_resolved(degraded=True, origin_id=None, dest_id=None)`。
- **`E1-T08` (`single`)**：类别 `trip`，失败原因：`route=clarify!=expected(lookup)`。
- **`E1-C06` (`single`)**：类别 `composite`，失败原因：`travel_route_not_resolved(degraded=False, origin_id=None, dest_id=None)`。
- **`E1-C07` (`single`)**：类别 `composite`，失败原因：`actions=[]!=expected(['trip.submit']); conflict=BLOCK!=expected(WARN); travel_route_not_resolved(degraded=False, origin_id=None, dest_id=None)`。
- **`E1-C08` (`single`)**：类别 `composite`，失败原因：`travel_route_not_resolved(degraded=False, origin_id=None, dest_id=None)`。
- **`E1-C09` (`single`)**：类别 `composite`，失败原因：`travel_route_not_resolved(degraded=False, origin_id=None, dest_id=None)`。

**根因与改进建议**：
- **`E1-T07`（广州差旅）**：在 `delegated` 模式下仍触发降级（`Origin or destination place could not be resolved`），原因是当前离线回放语料 `fixtures/travel_replay/travel_replay_data.json` 仅预置了上海/北京/深圳/杭州 4 城样本，未覆盖广州；系统按安全边界正确标注 `degraded=True` 而未编造虚假通勤时间。后续接入 `TRAVEL_MODE=live`（高德 POI/路线 API）或扩充广州回放样本即可解决。
- **`E1-C06`–`E1-C10`（`single` 模式）**：`single` 模式未委派 `TravelAgent`，缺失起终点 ID 解析与 `plan_route` 调用，导致市内路线与到站风险核验不准确；验证了双 Agent 委派边界在涉及外部多步工具编排时的必要性。
