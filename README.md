# multi_Agent — 产业链景气度与风险评价多智能体系统

提交路径：`/submit/task2/multi_Agent`

## 目录结构

```text
multi_Agent/
├── orchestrator.py          # 主控 CLI（必须用 --question 调用）
├── agents/                  # 子 Agent
│   ├── research/            # 行研子 Agent
│   │   ├── agent.py         # 门面（对接主控 EvidencePack）
│   │   ├── cmb-research-agent-0.2.0-.../  # 行研内核包
│   │   └── fixtures/        # 离线 fixture
│   ├── data_cleaning/       # 数据清理（建模特征工程）
│   ├── router/              # 路由规划
│   ├── risk_audit/          # 风险审计
│   ├── chain_evaluation/    # 景气度建模（含金融因果 AnalysisReport）
│   └── orchestrator/        # 主控编排逻辑（由根目录 CLI 调用）
├── tools/                   # 外部数据工具（api_client.py / crawler.py）
├── prompts/                 # Agent 提示词 + 金融指标/因果参考（financial_causality.py）
├── schemas/                 # 结构化契约
├── llm/                     # 大模型客户端
├── output/                  # 运行产物（标准文档输出目录）
├── data_sources.json        # 行外数据源清单（含 realtime 标注）
├── requirements.txt
└── README.md
```

## 环境准备

```bash
pip install -r requirements.txt
```

要求 **Python 3.12.x**（行研子 Agent 依赖）。

在项目根目录配置 `.env`（勿提交到仓库）：

```text
LLM_API_KEY=你的赛题大模型Key
LLM_API_URL=https://one-api-other.nowcoder.com/v1/chat/completions
LLM_MODEL=qwen3.7-plus
```

## 调用方式（赛题规范）

```bash
python orchestrator.py --question "新能源汽车产业链分析"
```

常用参数：

| 参数 | 说明 |
|------|------|
| `--question` / `-q` | 自然语言问题（必填） |
| `--output` / `-o` | 输出目录，默认 `./output` |
| `--no-llm` | 禁用大模型；行研走 fixture/本地样例兜底 |
| `--json` | 向 stdout 打印完整 `result.json` |

示例：

```bash
python orchestrator.py --question "请评估半导体产业链景气度，并对中芯国际、北方华创做企业分层"
python orchestrator.py -q "新能源车产业链景气如何？" --no-llm
```

## 输出说明

每次运行会在 `output/<run_id>/` 写入标准产物，并同步到 `output/latest/`：

- `answer.md` — 问答回答（标准格式文档）
- `result.json` — 完整结果
- `plan.json` — 路由计划
- `evidence_pack.json` — 行研证据包
- `cleaned_features.json` — 数据清理特征包（建模用）
- `risk_annotations.json` — 风险审计结论
- `prosperity_scores.json` — 景气度建模结果（含 AnalysisReport）

## 流水线

```text
question
  → 路由规划（router）
  → 行研检索（agents/research）
  → 数据清理（agents/data_cleaning：量化指标 → 0–1 特征）
  → 风险审计（risk_audit）
  → 景气建模（chain_evaluation，含金融因果告警）
  → 报告 → output/
```

行研失败或结果过稀时，自动回退为最小可运行证据包，保证流水线可继续。

## 数据源

见根目录 [`data_sources.json`](data_sources.json)。

检索优先级（内网、外网都可开启，但严格按序）：

1. **赛题服务器本地 `/data`**（`network_tier=0`，`local_server`）
2. **内网**（`network_tier=1`：如 OpenBB `127.0.0.1`、`8.161.*` 等）
3. **外网**（`network_tier=2`：统计局/SMM/AKShare/政策爬虫等）

开关：

- `RESEARCH_INTRANET=1` / `RESEARCH_EXTERNAL=1`：分别启用内网、外网
- `RESEARCH_TIER_SHORT_CIRCUIT=1`：上一档已有结果时跳过后续档（默认 `0`，三档都查）

其中 `realtime: true` 为实时动态数据源（如国家统计局实时 API、上海有色网价格接口）。

行研内核（`cmb-research-agent`）已升级为 **v2-retrieval**：检索规划/清洗、Brave/Tavily 搜索发现、产业链指标审计与多 Agent 评分；仍保留本地 `/data` 优先与 `network_tier` 分层路由。
