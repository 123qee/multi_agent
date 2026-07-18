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
│   ├── knowledge_base/      # 离线知识库子 Agent（产业链/企业兜底）
│   │   ├── agent.py         # 检索与丰富 EvidencePack
│   │   ├── store.py         # JSON 知识库读取
│   │   └── data/            # chain_ratings / skeleton / real_enterprises 等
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
python orchestrator.py --question "请研究半导体产业链，并分析中芯国际的企业信息、经营情况、新闻舆情、风险及产业链地位"
python orchestrator.py -q "新能源车产业链景气如何？" --no-llm
```

## 输出说明

每次运行会在 `output/<run_id>/` 写入标准产物，并同步到 `output/latest/`：

- `answer.md` — 问答回答（标准格式文档）
- `result.json` — 完整结果
- `plan.json` — 路由计划
- `evidence_pack.json` — 行研证据包（经知识库丰富后）
- `knowledge_context.json` — 离线知识库检索上下文
- `cleaned_features.json` — 数据清理特征包（建模用）
- `research_materials/industry_semiconductor.md|json` — 半导体产业信息与证据，不含业务评分
- `research_materials/company_smic.md|json` — 中芯国际企业信息与证据，不含业务评分
- `research_materials/manifest.json` — 材料范围、时效窗口、完备度和待补证项
- `risk_annotations.json` — 风险审计结论
- `prosperity_scores.json` — 景气度建模结果（含 AnalysisReport）

## 流水线

```text
question
  → 路由规划（router）
  → 行研检索（agents/research）
  → 离线知识库（agents/knowledge_base：六维评价/节点画像/真实企业兜底）
  → 数据清理（agents/data_cleaning：量化指标 → 0–1 特征）
  → 风险审计（risk_audit）
  → 景气建模（chain_evaluation，含金融因果告警）
  → 报告 → output/
```

行研失败或结果过稀时，自动回退为最小可运行证据包；知识库子 Agent 会继续用固化 JSON 丰富证据（覆盖半导体、新能源汽车、机器人、生物医药、低空经济）。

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

行研内核（`cmb-research-agent`）已升级为 **v2-retrieval**：保留原有检索顺序，并增加查询改写、同义词、后退搜索、HyDE、产业六维和企业穿透检索。搜索结果按查询策略均衡取样，再按一致性、时效性、权威性和相关性清洗；搜索摘要只算发现线索，结构化接口或成功抓取全文才算已验证材料。

仓库默认开启受控网页正文与政策文本抓取。抓取仅允许HTTPS白名单域名，遵守robots，默认政策抓取每分钟3次、每个研究任务最多抓取12篇正文；任一站点失败只降级该来源，不影响后续API和关键词检索。可通过`PUBLIC_WEB_CRAWLING_APPROVED=false`临时关闭。默认研究时间预算为600秒，并在预算耗尽后停止发起新来源或新关键词请求。

新能源汽车使用独立的锂镍钴/电池材料、动力电池、电驱电控、整车、充换电、终端需求与政策词表，不复用半导体的光刻机、EDA、晶圆等查询词。A股企业优先使用内置/环境身份映射，并可由Tushare股票列表补充证券代码，以便iTick和Tushare进入企业研究包。

企业新闻与风险事件默认使用最近 12 个月，企业财务、年报、研报及行业经营材料默认使用最近 24 个月；长期有效法规允许保留，但必须注明生效日期。没有行内结算权限时，只输出应收应付、周转天数、合同负债等公开代理指标，不推断真实结算流水。

正式全网检索建议配置百度 AI 搜索、Brave 或 Tavily。百度 AI 搜索使用官方 `POST /v2/ai_search/web_search` 接口，配置 `BAIDU_AI_SEARCH_API_KEY` 后即可参与外网层检索；Bing News RSS 只是无账号、无 SLA 的低优先级新闻发现源，不能替代正式网页搜索 API。
