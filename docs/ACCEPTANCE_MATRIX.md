# FlowPilot v3.1 验收矩阵（T01–T45）

> 功能编号和测试条数是不同统计口径。按模块查看[最新自动化回归结果](../evals/reports/regression.md)。
>
> 本文档逐条映射 FlowPilot v3.1 验收项 **T01–T45** 到实际自动化测试文件与测试函数。
> 所有数据库测试严格隔离于 `flowpilot_test` / `flowpilot_test_checkpoints`，由 `tests/conftest.py::assert_safe_test_db` 强制守护。

| 编号 | 验收场景描述 | 测试文件 | 测试函数 | 状态 |
|---|---|---|---|---|
| **T01** | 助手路由请假并处理冲突会议，生成独立确认卡且不写库直至确认 | `tests/contract/test_m3_runs_workflows_api.py` / `tests/e2e/test_m4_workbench_e2e.py` | `test_chat_runs_leave_with_meetings_and_action_confirm_t01_t13` / `test_e2e_login_leave_with_meetings_and_approval_isolation` | PASS |
| **T02** | 年假工作日计算（含法定假日、调休补班、跨月、缺失日历报错） | `tests/unit/test_m1_domain.py` / `tests/contract/test_m1_workflows_api.py` | `test_count_workdays_holidays_adjusted_cross_month_and_errors` / `test_leave_two_level_approval_jurisdiction_and_multi_role_t02_t06_t24` | PASS |
| **T03** | 年假两级审批流（员工提交预占 → 主管 L1 → HR L2 扣减已用） | `tests/contract/test_m1_workflows_api.py` | `test_leave_two_level_approval_jurisdiction_and_multi_role_t02_t06_t24` | PASS |
| **T04** | 跨部门权限隔离与多角色叠加（主管兼 HR 管辖校验） | `tests/contract/test_m1_workflows_api.py` / `tests/e2e/test_m4_workbench_e2e.py` | `test_leave_two_level_approval_jurisdiction_and_multi_role_t02_t06_t24` / `test_e2e_login_leave_with_meetings_and_approval_isolation` | PASS |
| **T05** | 年假余额不足与日期重叠冲突裁决（`BLOCK` 优先阻断） | `tests/unit/test_m1_domain.py` / `tests/contract/test_m1_workflows_api.py` | `test_conflict_service_matrix_and_block_precedence` / `test_leave_two_level_approval_jurisdiction_and_multi_role_t02_t06_t24` | PASS |
| **T06** | 审批驳回释放预占余额与撤回申请单状态机 | `tests/contract/test_m1_workflows_api.py` | `test_leave_two_level_approval_jurisdiction_and_multi_role_t02_t06_t24` | PASS |
| **T07** | 差旅费用复算（`Decimal(12,2)`）、一线/非一线住宿上限与硬预算阻断 | `tests/unit/test_m1_domain.py` / `tests/contract/test_m1_workflows_api.py` | `test_sum_costs_and_check_arrival` / `test_trip_preview_submit_meetings_reschedule_drafts_and_privacy_t07_t17` | PASS |
| **T08** | 差旅到站时间 + 市内通勤 + 缓冲时间晚点风险检查（`check_arrival`） | `tests/unit/test_m1_domain.py` / `tests/contract/test_m1_workflows_api.py` | `test_sum_costs_and_check_arrival` / `test_trip_preview_submit_meetings_reschedule_drafts_and_privacy_t07_t17` | PASS |
| **T09** | 差旅主管单级审批与提交后落库一致 | `tests/contract/test_m1_workflows_api.py` | `test_trip_preview_submit_meetings_reschedule_drafts_and_privacy_t07_t17` | PASS |
| **T10** | 多人共同空档计算（09:00–12:00 / 13:00–18:00、15 分钟步长、最多 3 方案） | `tests/unit/test_m1_domain.py` / `tests/e2e/test_m4_workbench_e2e.py` | `test_find_common_slots_windows_lunch_step_and_max_three` / `test_e2e_calendar_common_slots_meeting_and_privacy` | PASS |
| **T11** | 创建/改期/取消自有会议与非组织者改期请求（`reschedule.request/accept/reject`） | `tests/contract/test_m1_workflows_api.py` | `test_trip_preview_submit_meetings_reschedule_drafts_and_privacy_t07_t17` | PASS |
| **T12** | 他人日历仅暴露匿名忙闲块（`busy_only` 不泄露标题/地点/组织者） | `tests/contract/test_m1_workflows_api.py` / `tests/e2e/test_m4_workbench_e2e.py` | `test_trip_preview_submit_meetings_reschedule_drafts_and_privacy_t07_t17` / `test_e2e_calendar_common_slots_meeting_and_privacy` | PASS |
| **T13** | 组合请假与冲突会议：每项写入生成独立 `pending_actions` 逐项确认 | `tests/contract/test_m3_runs_workflows_api.py` | `test_chat_runs_leave_with_meetings_and_action_confirm_t01_t13` | PASS |
| **T14** | 可编辑草案 `POST/GET/PATCH /api/drafts` 与乐观锁版本冲突 409 | `tests/contract/test_m1_workflows_api.py` | `test_trip_preview_submit_meetings_reschedule_drafts_and_privacy_t07_t17` | PASS |
| **T15** | 并发请假防超卖与双扣（严格按 `calendar_locks → leave_balances` 行锁） | `tests/concurrency/test_m1_concurrency.py` | `test_concurrent_leave_submissions_prevent_double_booking` | PASS |
| **T16** | 并发建会反序参会人无死锁（`calendar_locks(user_id ASC)` 排序锁） | `tests/concurrency/test_m1_concurrency.py` | `test_concurrent_meetings_opposite_participant_order_deadlock_free` | PASS |
| **T17** | 10 并发同键 `Idempotency-Key` 幂等返回同一回执 & 同键异内容 409 | `tests/contract/test_m5_acceptance_gaps.py` | `test_t17_ten_concurrent_same_key_idempotency_and_diff_payload_409` | PASS |
| **T18** | 差旅委派模式（`delegated`）与单 Agent 模式（`single`）切换 | `tests/contract/test_m3_runs_workflows_api.py` | `test_chat_runs_trip_delegated_and_single_modes_t18` | PASS |
| **T19** | 独立 `travel_mcp` stdio Server 仅暴露 3 个带 `outputSchema` 只读工具 | `tests/contract/test_m2_mcp_and_cli.py` | `test_travel_mcp_stdio_gateway_tools_and_calls_t19` | PASS |
| **T20** | 独立 CLI（`tools/travel_cli/cli.py`）零 OA 数据库依赖复用 MCP Server | `tests/contract/test_m2_mcp_and_cli.py` | `test_independent_travel_cli_has_zero_oa_db_dependency_and_works_t20` | PASS |
| **T21** | `TRAVEL_MODE=live` 真实失败不静默切回 replay，5 日外天气返回 `PARTIAL` | `tests/contract/test_m2_mcp_and_cli.py` | `test_live_adapter_no_silent_replay_fallback_and_5day_partial_t21` | PASS |
| **T22** | 单次执行硬预算控制（Office≤2、Travel≤5、合计≤7、MCP≤8、批≤3、耗时≤60s） | `tests/unit/test_m3_gateway_tools_tracing.py` | `test_execution_budget_hard_caps_t22` | PASS |
| **T23** | `pending_actions` 10 分钟有效期超时返回 410 Gone | `tests/contract/test_m1_workflows_api.py` | `test_idempotency_expiry_and_blocked_recovery_termination_t23_t26_t33_t36` | PASS |
| **T24** | 主管兼任 HR 禁止自批（同人两级或本人申请自批阻断） | `tests/contract/test_m1_workflows_api.py` | `test_leave_two_level_approval_jurisdiction_and_multi_role_t02_t06_t24` | PASS |
| **T25** | 审批阻塞 6 类原因优先级判定（`blocked_reason`） | `tests/unit/test_m1_domain.py` | `test_blocking_reason_priority_order` | PASS |
| **T26** | 阻塞单据恢复（`/recover`）与维护终止（`/terminate`）释放预占余额 | `tests/contract/test_m1_workflows_api.py` | `test_idempotency_expiry_and_blocked_recovery_termination_t23_t26_t33_t36` | PASS |
| **T27** | `interrupt()` 补问/选时段暂停与 `POST /api/runs/{id}/resume` 校验恢复 | `tests/contract/test_m3_runs_workflows_api.py` | `test_interrupt_resume_dedup_sse_active_slot_cancel_and_threads_t27_t32` | PASS |
| **T28** | 年假审批通过后存在重叠会议时返回改会提醒（`meeting_reschedule_reminders`） | `tests/contract/test_m5_acceptance_gaps.py` | `test_t28_approval_emits_meeting_reschedule_reminders` | PASS |
| **T29** | 删除线程（`DELETE /api/threads/{id}`）撤销未决确认卡但保留已提交回执 | `tests/contract/test_m5_acceptance_gaps.py` | `test_t29_delete_thread_revokes_pending_actions_but_preserves_confirmed_receipts` | PASS |
| **T30** | 非差旅路由（年假/会议/请假改会/查询）零 Travel MCP 与零 Travel Agent 调用 | `tests/contract/test_m5_acceptance_gaps.py` | `test_t30_non_travel_routes_make_zero_mcp_and_zero_travel_agent_calls` | PASS |
| **T31** | `runs.active_slot` 生成列保证同线程最多一个活跃运行（并发 409） | `tests/unit/test_m0_db_and_constraints.py` / `tests/contract/test_m3_runs_workflows_api.py` | `test_runs_active_slot_unique_constraint` / `test_interrupt_resume_dedup_sse_active_slot_cancel_and_threads_t27_t32` | PASS |
| **T32** | `run_resumes` 去重防重放、SSE 事件流与运行取消（`/cancel`） | `tests/contract/test_m3_runs_workflows_api.py` | `test_interrupt_resume_dedup_sse_active_slot_cancel_and_threads_t27_t32` | PASS |
| **T33** | 确认卡执行不恢复图、不调模型，写操作强校验 `X-CSRF-Token` + `Idempotency-Key` | `tests/contract/test_m1_workflows_api.py` / `tests/contract/test_m0_auth_health.py` | `test_idempotency_expiry_and_blocked_recovery_termination_t23_t26_t33_t36` / `test_session_login_me_csrf_logout_and_expiry` | PASS |
| **T34** | 乐观锁版本变化（`expected_version` 不匹配）拒绝提交返回 409 | `tests/contract/test_m1_workflows_api.py` | `test_idempotency_expiry_and_blocked_recovery_termination_t23_t26_t33_t36` | PASS |
| **T35** | 业务库 `READ COMMITTED`、UTC `DATETIME(6)` 与 `CHECK`/唯一约束 | `tests/unit/test_m0_db_and_constraints.py` | `test_async_engine_isolation_and_utc_timezone` / `test_utc_datetime_round_trip_and_naive_rejection` / `test_check_and_unique_constraints` | PASS |
| **T36** | `AIOMySQLSaver` 检查点持久化和进程重启后恢复 | `tests/recovery/test_checkpoint_recovery.py` | `test_aiomysql_saver_persists_and_recovers_across_restart` | PASS |
| **T37** | `ModelGateway` Mock 故障/格式修复 1 次、真实 Provider 认证失败不静默切 Mock | `tests/unit/test_m3_gateway_tools_tracing.py` | `test_model_gateway_mock_modes_repair_and_live_auth_no_fallback_t37` | PASS |
| **T38** | 混合 RAG（Qdrant 512 维 + jieba BM25 + RRF + MySQL 核验 + 最多 1 次反思补搜） | `tests/unit/test_m2_hybrid_rag.py` | `test_rrf_formula_and_local_embedder_dim_512` / `test_hybrid_rag_publish_rollback_visibility_reflection_and_degradation_t38_t45` | PASS |
| **T39** | LangChain `@tool` 只读白名单、服务端注入身份、`extra="forbid"` 拒绝多余身份字段与写/SQL 工具 | `tests/unit/test_m3_gateway_tools_tracing.py` | `test_langchain_readonly_tools_whitelist_and_forbid_extra_identity_t39` | PASS |
| **T40** | Redis 仅缓存 `SUCCESS` 出行结果、键规范、最小 TTL 与失联绕过 | `tests/unit/test_m2_redis_cache_ratelimit.py` | `test_cache_key_format_and_min_ttl_calculation_t40` / `test_redis_cache_success_only_scope_verification_and_outage_bypass_t40` | PASS |
| **T41** | MCP 启动 `tools/list` schema 校验（未登记或缺少 `outputSchema` 拒绝注册） | `tests/contract/test_m2_mcp_and_cli.py` | `test_mcp_contract_schema_validation_rejects_unregistered_or_missing_schema_t41` | PASS |
| **T42** | MCP 断连自动最多重连 1 次并递增连接代次（`generation`） | `tests/contract/test_m2_mcp_and_cli.py` | `test_mcp_gateway_reconnects_after_drop_and_tracks_generation_t42` | PASS |
| **T43** | Redis 原子窗口限流超限 429 与 Redis 失联退回保守进程内限流 | `tests/unit/test_m2_redis_cache_ratelimit.py` | `test_atomic_rate_limiter_429_and_in_process_degradation_t43` | PASS |
| **T44** | Langfuse 脱敏异步导出、有界队列、故障标 `tracing_degraded` 且不阻塞业务 + `/api/health` 零凭据泄露 | `tests/unit/test_m3_gateway_tools_tracing.py` / `tests/contract/test_m0_auth_health.py` | `test_tracing_sanitizer_bounded_queue_and_degraded_flag_t44` / `test_health_endpoint_component_probes_and_no_secret_leak` | PASS |
| **T45** | `policy_index_versions` 原子发布/回滚及 Qdrant/BM25 单路不可用显式降级 | `tests/unit/test_m2_hybrid_rag.py` | `test_hybrid_rag_publish_rollback_visibility_reflection_and_degradation_t38_t45` | PASS |
