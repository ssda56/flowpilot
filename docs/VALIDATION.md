# FlowPilot 回归与评测复现

[项目复盘](PORTFOLIO.md) · [验收矩阵](ACCEPTANCE_MATRIX.md) · [回归记录](../evals/reports/regression.md) · [交互报告](evaluation.html)

## 环境与隔离

使用仓库的 Python 3.12 虚拟环境、前端锁文件和 [环境配置](ENV_SETUP.md)。本轮模型设为 `mock`，出行设为 `replay`，未发送真实模型请求。完整回归依赖隔离测试 MySQL、Redis、Qdrant、本地缓存的 BGE 中文模型和 Chromium 或 Edge。

测试与实验一会重置测试库的运行数据，实验三会发布临时测试索引。数据库用例、浏览器回归和实验应串行运行。只在配置好专用的 `flowpilot_test` 与 `flowpilot_test_checkpoints` 后执行。不要把生产连接填入测试配置。

## 本地回归

在仓库根目录运行 PowerShell。首次安装依赖可用 `uv sync --frozen` 和 `npm --prefix web ci`。首次测试前按环境文档准备空测试库。

```powershell
.\scripts\start-local-services.ps1
$env:PYTHONIOENCODING = "utf-8"
$env:HF_HUB_OFFLINE = "1"
$env:OMP_NUM_THREADS = "2"
uv run ruff check .
npm --prefix web run build
uv run pytest tests --ignore=tests/e2e -q --junitxml=.pytest_cache/phase3-final.xml
uv run pytest tests/e2e -q --junitxml=.pytest_cache/phase3-web.xml
uv run python evals/build_regression.py
```

可选设置 `$env:FLOWPILOT_CAPTURE = "1"` 后执行浏览器回归，会更新 `docs/assets/05-independent-actions.png` 和 `06-interrupt-restored.png`。截图来自测试服务、模拟身份与冻结的业务时钟。回归记录仅汇总 JUnit 计数、测试模块路径和时长，原始 XML 可能含本机信息，留在本地。

GitHub Actions 离线任务不连接个人云数据库。本轮在本地按离线任务范围执行，24 条通过。T39 的身份与真实余额检查依赖 MySQL，纳入上面的完整后端回归。离线任务还会检查仪表板与三份 JSON 报告是否同步。

### 本次回归观察

首轮遇到两个问题。Windows 下独立 CLI 的中文输出与读取端编码不一致，现已在契约测试和基准脚本中统一为 UTF-8。一次检索集成测试的综合健康状态为 degraded，当次日志没有记录具体组件，无法确定原因。补充组件级断言信息后，在本地模型离线、两条 OpenMP 线程的配置下重跑完整后端套件通过。测试仍要求综合状态为 ok。最终后端回归有 13 个警告，涉及已存在的检查点迁移表和模拟不可用的 Qdrant 端点的版本探测。

浏览器时间与测试服务共用固定时刻，年假确认卡初始有效期断言为 10 分钟。真实环境的时钟和业务超时规则保持不变。

## 重新生成评测

```powershell
uv run python evals/exp1_agent_mode_eval.py --provider mock --travel-mode replay
uv run python evals/exp2_mcp_benchmark.py
uv run python evals/exp3_rag_ablation.py
uv run python evals/build_dashboard.py
```

每项实验输出 Markdown 与 JSON 两种文件。[交互报告](evaluation.html)不依赖外部资源，下载后可直接打开。重新跑实验会改变耗时，如需更新作品集，需一并复核 README、演示脚本和项目复盘中的数字。

## 真实模型联调入口

**本轮没有 API 密钥，未做在线验证。** 在本地未跟踪的 `.env` 中设置 `LLM_PROVIDER`、`LLM_MODEL`、`LLM_API_KEY`，模型名须属于同一提供方。选择下面一条命令执行。外部模型会收到测试任务与相关工具上下文，可能产生费用。出行仍使用本地回放。

```powershell
uv run python evals/exp1_agent_mode_eval.py --provider deepseek --travel-mode replay --smoke
uv run python evals/exp1_agent_mode_eval.py --provider qwen --travel-mode replay --smoke
```

每条命令运行年假、会议选时和上海差旅各一例，分别走单 Agent 与委派路径，共 6 次工作流执行。一次执行可能包含多次模型请求。脚本通过内存检查点运行，评估候选操作，不确认写入。缺少密钥或提供方不匹配会在重置测试库前退出，认证失败不会回退到 Mock。联调报告按提供方和模式独立命名，双 Agent 冒烟用例未全部通过时返回非零退出码。需查看本次的时间戳及每条结果，尤其关注路由、工具调用、降级与候选操作。完整对照去掉 `--smoke` 即可，共 72 次工作流执行。
