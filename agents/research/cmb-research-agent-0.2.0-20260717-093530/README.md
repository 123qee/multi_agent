# 对公行业与企业研究子 Agent

这是依据[系统架构文档](docs/industry-enterprise-research-subagent-architecture.md)实现的服务器端 MVP。项目运行时统一为 **Python 3.12.x**；其他Python次版本会在导入时被拒绝，避免不同解释器和依赖版本造成回归漂移。当前版本包含父Agent统一调用门面、确定性工作流、统一信源路由、外部访问tools层、证据与原子声明、交叉验证、可信度评分、研究快照、结算权限隔离以及Qwen3.7-Plus模型网关。

完整测试流程、在线联调、验收标准和常见问题见[测试说明文档](docs/testing-guide.md)。

当前代码不会尝试绕过登录、验证码、付费墙、IP 限制或站点反爬机制。无行内权限时，结算交易指标返回 `unauthorized`，不会使用爬虫或模型估算补齐。

## 1. 当前能力

- 通过 `POST /v1/research` 接收企业或行业研究任务；
- 父Agent也可以只导入`ResearchAgent`或调用`run_research()`，不需要了解内部适配器；
- 生成企业工商、财务、资质、风险、专利、政策和研报覆盖结构；
- 所有事实绑定证据 ID，并计算声明级可信度；
- 同一主体、截止日、问题、模型和工作流版本复用SQLite研究快照；
- 提供AKShare、Tushare Pro、efinance、OpenBB、iTick、XTick、QuantDash、国家统计局、SMM和官方政策文本适配器；
- 所有实时/结构化API统一经`tools/api_client.py`访问，公开政策页面统一经`tools/crawler.py`访问；
- 无任何第三方依赖时即可运行离线样本、HTTP服务和单元测试；
- 配置`QWEN_API_KEY`后，通过分配的OpenAI兼容网关调用`qwen3.7-plus`生成受证据约束的摘要；同时保留原生百炼Responses API模式。

## 2. 数据源策略

| 来源 | 默认状态 | 当前定位 |
|---|---|---|
| Tushare Pro | 已注册启用 | 无Token时为`unauthorized`；有Token后作为A股标准化优先来源 |
| iTick | 已注册启用 | 无Token时为`unauthorized`；有授权时用于跨市场实时行情 |
| OpenBB | 已注册启用 | 未配置具体路由时为`degraded`；实际质量取决于底层provider |
| 国家统计局 | 已注册启用 | 官方发布库；任务必须显式提供指标参数，系统不猜测未公开接口参数 |
| SMM | 已注册启用 | 商业API；无Token或订阅路径时为`unauthorized/degraded` |
| AKShare | 已注册启用 | 抓取审批关闭时为`policy_blocked`，批准后才允许低频访问 |
| efinance | 已注册启用 | 抓取审批关闭时为`policy_blocked`，不进入默认生产链路 |
| 官方政策文本 | 已注册启用 | 仅在抓取审批、域名白名单和robots均通过时访问显式URL |
| XTick | 已注册启用 | 实验性；缺少审核后的HTTPS端点、Token时被拦截 |
| QuantDash | 已注册启用 | 实验性；缺少审核后的HTTPS端点、Token时被拦截 |
| 离线黄金样本 | 开启 | CI、回归和故障测试使用，不代表真实企业数据 |

AKShare、efinance等库只是访问工具，不自动赋予底层数据的存储、商用或再分发权利。生产启用前应在`SourceRegistry`登记授权依据、限速和保留规则。

## 3. 快速运行

项目核心只使用Python标准库，运行时固定为Python 3.12.x。

```powershell
$env:PYTHONPATH='src'
py -3.12 -m unittest discover -s tests -v
py -3.12 examples\parent_agent_call.py
py -3.12 -m research_agent.cli --fixture fixtures\sample_research.json sources
py -3.12 -m research_agent.cli --fixture fixtures\sample_research.json research examples\company_task.json
```

启动HTTP服务：

```powershell
$env:PYTHONPATH='src'
$env:RESEARCH_AGENT_API_TOKEN='replace-with-a-long-random-token'
py -3.12 -m research_agent.cli --fixture fixtures\sample_research.json serve --host 127.0.0.1 --port 8080
```

健康检查：

```powershell
$headers = @{ Authorization = 'Bearer replace-with-a-long-random-token' }
Invoke-RestMethod -Uri http://127.0.0.1:8080/health -Headers $headers
```

研究请求：

```powershell
$headers = @{ Authorization = 'Bearer replace-with-a-long-random-token' }
$body = Get-Content examples\company_task.json -Raw
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8080/v1/research `
  -Headers $headers -ContentType 'application/json' -Body $body
```

如果不设置`RESEARCH_AGENT_API_TOKEN`，服务仅适合本机离线测试，不应绑定公网或局域网地址。

## 4. 启用Qwen3.7-Plus

```powershell
$env:QWEN_API_KEY='your-api-key'
$env:QWEN_API_STYLE='chat_completions'
$env:QWEN_BASE_URL='https://one-api-other.nowcoder.com'
$env:QWEN_API_PATH='/v1/chat/completions'
$env:QWEN_MODEL='qwen3.7-plus'
$env:QWEN_TEMPERATURE='0.1'
```

模型只负责综合已经检索和验证的声明，不直接访问互联网，不负责关键数值计算，也不能填充缺失的工商、财务或结算指标。没有API Key时系统仍可运行，并返回确定性摘要。若改用阿里云百炼原生Responses API，将`QWEN_API_STYLE`设为`responses`，并配置对应Base URL、`/responses`路径和模型快照。

## 5. 启用真实数据源

复制`.env.example`中的配置到服务器密钥和环境变量系统，不要把`.env`或Token提交到代码仓库。示例：

```powershell
$env:SOURCE_TUSHARE_ENABLED='true'
$env:TUSHARE_TOKEN='your-token'

$env:SOURCE_ITICK_ENABLED='true'
$env:ITICK_TOKEN='your-token'
```

所有适配器默认注册启用，但AKShare和efinance仍需要第二个合规开关，避免仅安装SDK后被系统意外调用：

```powershell
$env:SOURCE_AKSHARE_ENABLED='true'
$env:AKSHARE_SCRAPING_APPROVED='true'
```

只有在完成站点条款、robots、调用频率和商业用途审核后，才应打开`*_SCRAPING_APPROVED`。

OpenBB、XTick和QuantDash不猜测业务端点。必须明确配置`BASE_URL`和`MARKET_PATH`，其中实验性来源强制要求HTTPS。不同供应商的响应字段仍需在对应适配器内完成映射，不能把原始payload直接当作统一事实。

本仓库由项目协作者明确批准受控正文与政策抓取，因此默认配置为开启；HTTPS、域名白名单、robots、低频率和文档上限仍不可绕过。设置`PUBLIC_WEB_CRAWLING_APPROVED=false`或`POLICY_CRAWLING_APPROVED=false`可以随时关闭。`RESEARCH_TIME_BUDGET_SECONDS`默认600秒，预算耗尽后不再发起新来源或新关键词请求。

国家统计局来源通过任务中的`source_parameters.nbs`传递指标参数。由于没有检索到官方面向开发者的稳定API契约，系统只访问配置的官方域名和路径，不内置或猜测隐藏参数。SMM需要在开通产品后配置`SMM_API_TOKEN`和供应商提供的`SMM_API_PATH`。

## 6. 统一目录和父Agent调用

核心Agent全部位于`src/research_agent/`，外部访问工具位于`src/research_agent/tools/`：

- `agent.py`：父Agent唯一调用门面；
- `workflow.py`：研究编排、快照和结果组装；
- `sources/`：各类数据源适配器；
- `tools/api_client.py`：实时行情、结构化数据和商业API的统一客户端；
- `tools/crawler.py`：域名白名单、robots检查、限速和正文提取；
- `schemas.py`：父子Agent输入输出契约。

父Agent最简调用方式：

```python
from research_agent import ResearchAgent

agent = ResearchAgent.from_env()
result = agent.research_dict(task_payload)
```

## 7. 服务器部署

可以使用项目中的Dockerfile构建离线MVP。真实部署应把数据目录挂载为持久卷，并通过密钥服务注入API Token：

```powershell
docker build -t cmb-research-agent:0.1 .
docker run --rm -p 127.0.0.1:8080:8080 `
  -e RESEARCH_AGENT_API_TOKEN='replace-with-a-long-random-token' `
  -v research-agent-data:/app/data cmb-research-agent:0.1
```

当前标准库HTTP服务用于MVP和服务器联调。正式生产建议在反向代理/API网关后运行，并补充企业统一认证、mTLS、请求配额、集中审计和密钥轮换。

## 8. 下一步实现范围

当前版本尚未实现真实工商、官方政策、券商研报目录、专利和论文适配器，也没有行内结算聚合接口。建议下一阶段依次实现：

1. 正式工商/公告/政策适配器及字段标准化；
2. Tushare和iTick真实账号的契约测试与字段映射；
3. 合法研报目录和用户上传研报的解析、机构覆盖及观点聚类；
4. 专利申请人、论文机构和企业主体消歧；
5. 经审批的行内结算聚合接口，保持账户明细不进入模型；
6. 生产级任务队列、分布式限流、指标监控和人工复核界面。
