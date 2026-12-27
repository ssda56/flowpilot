# FlowPilot 功能回归

由两份 pytest JUnit 文件生成。LLM 与出行的评测分数单独见[项目复盘](../../docs/PORTFOLIO.md)。

- 后端 · 2026-12-27 · 51/51 通过 · 耗时 328.1 秒
- 浏览器 · 2026-12-27 · 12/12 通过 · 耗时 126.5 秒

| 测试模块 | 通过 | 失败 | 错误 | 跳过 |
|---|---:|---:|---:|---:|
| [test_m1_concurrency](../../tests/concurrency/test_m1_concurrency.py) | 2 | 0 | 0 | 0 |
| [test_m0_auth_health](../../tests/contract/test_m0_auth_health.py) | 3 | 0 | 0 | 0 |
| [test_m1_workflows_api](../../tests/contract/test_m1_workflows_api.py) | 3 | 0 | 0 | 0 |
| [test_m2_mcp_and_cli](../../tests/contract/test_m2_mcp_and_cli.py) | 5 | 0 | 0 | 0 |
| [test_m3_runs_workflows_api](../../tests/contract/test_m3_runs_workflows_api.py) | 3 | 0 | 0 | 0 |
| [test_m5_acceptance_gaps](../../tests/contract/test_m5_acceptance_gaps.py) | 4 | 0 | 0 | 0 |
| [test_checkpoint_recovery](../../tests/recovery/test_checkpoint_recovery.py) | 1 | 0 | 0 | 0 |
| [test_eval_integrity](../../tests/unit/test_eval_integrity.py) | 6 | 0 | 0 | 0 |
| [test_m0_db_and_constraints](../../tests/unit/test_m0_db_and_constraints.py) | 4 | 0 | 0 | 0 |
| [test_m0_seed](../../tests/unit/test_m0_seed.py) | 1 | 0 | 0 | 0 |
| [test_m1_domain](../../tests/unit/test_m1_domain.py) | 5 | 0 | 0 | 0 |
| [test_m2_hybrid_rag](../../tests/unit/test_m2_hybrid_rag.py) | 2 | 0 | 0 | 0 |
| [test_m2_redis_cache_ratelimit](../../tests/unit/test_m2_redis_cache_ratelimit.py) | 3 | 0 | 0 | 0 |
| [test_m3_gateway_tools_tracing](../../tests/unit/test_m3_gateway_tools_tracing.py) | 6 | 0 | 0 | 0 |
| [test_skeleton](../../tests/unit/test_skeleton.py) | 3 | 0 | 0 | 0 |
| [test_m4_workbench_e2e](../../tests/e2e/test_m4_workbench_e2e.py) | 12 | 0 | 0 | 0 |
