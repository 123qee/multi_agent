# 金融数据 API 技术交接文档

## 1. 文档目的

本文供后续开发、测试和运维人员接手行研子 Agent 的金融数据接口。目标是在不改变现有多 Agent 架构、父子 Agent 输入输出契约和检索优先级的前提下，逐步接入 iTick、Tushare Pro、聚宽 JQData 和东方财富 Choice，并把供应商返回转为可追溯、可降级、可交叉验证的统一证据。

用户配置步骤见 [`README_API_CONNECTION.md`](README_API_CONNECTION.md)。

## 2. 不可破坏的现有约束

项目主流程保持：`orchestrator → research → risk_audit → chain_evaluation → output`。金融 API 只能作为 `agents/research` 内核的来源适配器加入，不能绕过 `EvidencePack` 直接向后续 Agent 注入供应商原始响应。

来源优先级保持为：服务器本地数据 `network_tier=0`、内网数据 `network_tier=1`、外网数据 `network_tier=2`。iTick、Tushare、JQData 和 Choice 默认属于外网来源；若 Choice 在内网部署了经审批的统一代理服务，可通过配置将代理作为内网来源，但不得直接修改全局顺序。

新增数据必须包含来源 ID、原始证券代码、统一证券代码、数据日期、抓取时间、字段单位、接口名、请求参数摘要和响应哈希。凭证、手机号、账号密码及激活文件内容不得进入证据、缓存键、日志或最终报告。

## 3. 当前代码位置与状态

行研内核位于：

```text
agents/research/cmb-research-agent-0.2.0-20260717-093530/
└── src/research_agent/
    ├── config.py
    ├── sources/
    │   ├── base.py
    │   ├── registry.py
    │   ├── rest.py
    │   └── python_libs.py
    └── tools/api_client.py
```

当前实现情况：

- iTick：`sources/rest.py` 已有 `ItickSource`，使用请求头 `token`，基础地址与 `/stock/tick` 路径由环境变量配置。
- Tushare：`sources/python_libs.py` 已有 `TushareSource`，目前主要调用 `pro.daily` 获取日线行情。
- 聚宽 JQData：尚无运行时来源类和注册项。
- Choice：尚无运行时来源类和注册项。

因此，现阶段可以配置并测试 iTick、Tushare；JQData、Choice 只能先完成账号、SDK和服务器准备，不能仅设置开关就投入 Agent 使用。

## 4. 统一适配器要求

每个新来源应实现现有 `DataSource` 抽象，并通过 `sources/registry.py` 注册。适配器必须具备以下行为：

1. `health()`只判断开关、依赖、凭证是否存在及必要的轻量连通性，不执行昂贵数据请求。
2. `fetch()`设置连接/读取超时、限频、有限重试和指数退避；429、5xx、鉴权失败与字段异常必须分类。
3. 缺少依赖返回 `temporarily_unavailable`，缺少或失效凭证返回 `unauthorized`，部分字段不可用返回 `degraded`；单一来源失败不能使整个研究任务失败。
4. 供应商响应必须在来源适配器内规范化，不允许后续 Agent 直接理解各供应商私有字段。
5. 动态行情应设置短缓存；财务和公司基本面可设置较长缓存。缓存键只能含规范化请求参数，不得含凭证。

建议统一的最小行情记录：

```json
{
  "source_id": "itick",
  "instrument_id": "CN.SH.688981",
  "vendor_symbol": "688981",
  "market": "SH",
  "timestamp": "2026-07-18T07:00:00Z",
  "open": null,
  "high": null,
  "low": null,
  "close": 0.0,
  "volume": 0.0,
  "amount": 0.0,
  "currency": "CNY",
  "adjustment": "none",
  "retrieved_at": "2026-07-18T07:00:02Z",
  "request_id": "...",
  "document_hash": "..."
}
```

数值字段不得用 `0` 表示缺失，应使用 `null`。成交量单位、成交额币种、价格复权方式和时间戳时区必须显式标注。

## 5. 供应商鉴权和代码映射

| 来源 | 鉴权载体 | 建议环境变量 | 证券代码示例 | 关键限制 |
|---|---|---|---|---|
| iTick | HTTP 请求头 `token` | `ITICK_TOKEN` | `region=CN&code=688981` | 免费/生产域名和配额不同 |
| Tushare | SDK Token | `TUSHARE_TOKEN` | `688981.SH` | 积分、接口权限、频率和行数限制 |
| JQData | SDK 账号密码 | `JOINQUANT_USERNAME`、`JOINQUANT_PASSWORD` | `688981.XSHG` | 历史权限、日配额、并发连接 |
| Choice | 本地激活文件/SDK 会话 | `CHOICE_SDK_ACTIVATED`仅作状态开关 | `688981.SH` | 原生库、设备激活、流量和套餐权限 |

统一证券代码转换至少覆盖：

```text
CN.SH.688981 → iTick: region=CN, code=688981
CN.SH.688981 → Tushare: 688981.SH
CN.SH.688981 → JQData: 688981.XSHG
CN.SH.688981 → Choice: 688981.SH
```

转换逻辑应放在单独可测试函数中，禁止在多个适配器内散落字符串拼接。北交所、港股、美股和指数代码必须按供应商官方约定分别测试，不可猜测。

## 6. 各来源实现建议

### 6.1 iTick

保留现有 REST 实现，补充免费域名配置说明、429 指数退避和响应 schema 测试。实时任务如未来需要 WebSocket，应另建长连接服务或连接池，不要在每次 Agent 调用中临时建立大量 WebSocket。Token 只放在请求头，不写入 URL、错误消息和缓存。

### 6.2 Tushare

现有 `TushareSource` 应先修正统一代码映射，再按能力拆分调用：行情、财务报表、公司基本信息等不应由一个模糊的 `fetch`混合返回。每个接口记录接口名、字段列表和权限错误。Tushare 的积分和配额随账号与接口变化，不能把文档示例值硬编码为全局 SLA。

### 6.3 聚宽 JQData

建议新增 `JoinQuantSource`，依赖作为可选安装项，例如 `jqdatasdk>=1.9`。`health()`依次检查来源开关、模块存在性、用户名和密码是否配置；不得在健康检查中打印或返回账号信息。

`fetch()`调用前执行 `auth`，任务结束在 `finally` 中执行 `logout()`。第一阶段仅接入日线行情并完成 `688981.XSHG`映射，验证稳定后再扩展财务、估值和因子。需要控制默认单并发，避免账号会话冲突。

### 6.4 东方财富 Choice

建议新增 `ChoiceSource`，但不把 Choice SDK加入公共 `pip requirements`，因为它由供应商压缩包和原生库安装。`health()`检查 `EmQuantAPI`是否可导入、`CHOICE_SDK_ACTIVATED=true`以及 `c.start()`结果；不得自动触发短信、人工激活或账号密码登录。

第一阶段可用 `c.csd`获取历史序列，用 `c.css`获取截面数据，后续根据权限接入财务、宏观、专题和资讯函数。所有调用必须检查供应商 `ErrorCode`和错误信息，并在 `finally` 中调用 `c.stop()`。是否允许多个请求共享会话需根据 Choice 官方并发规则及实际压力测试决定，不能自行假设线程安全。

无图形界面的 Linux 应使用官方人工激活流程，将 `userInfo`挂载到 SDK 指定目录。Docker/Kubernetes 环境必须固定挂载路径，并评估节点扩容对设备激活名额的影响。Python 3.12 只可在实际 SDK 包、目标 Linux 发行版和 CPU 架构上通过测试后标记为支持。

## 7. 环境变量约定

仓库 `.env.example`只保留空值：

```dotenv
SOURCE_ITICK_ENABLED=true
ITICK_TOKEN=
ITICK_BASE_URL=https://api.itick.org
ITICK_MARKET_PATH=/stock/tick
ITICK_RPM=30

SOURCE_TUSHARE_ENABLED=true
TUSHARE_TOKEN=
TUSHARE_RPM=30

# 适配器完成前保持 false
SOURCE_JOINQUANT_ENABLED=false
JOINQUANT_USERNAME=
JOINQUANT_PASSWORD=
JOINQUANT_RPM=6

# 适配器与服务器激活完成前保持 false
SOURCE_CHOICE_ENABLED=false
CHOICE_SDK_ACTIVATED=false
CHOICE_RPM=6
```

生产环境应使用 Vault、Kubernetes Secret、云密钥管理或服务器服务账号的安全变量注入。不要把凭证作为 CLI 参数，因为它可能进入进程列表和命令历史。

## 8. 测试矩阵

每个适配器至少覆盖以下自动化测试：

| 测试类型 | 必测内容 |
|---|---|
| 配置测试 | 默认关闭策略、空凭证、环境变量解析，不泄露秘密 |
| 依赖测试 | SDK 未安装时能降级，其他来源继续工作 |
| 鉴权测试 | 401/403、供应商错误码或登录失败映射为 `unauthorized` |
| 代码映射 | 上交所、深交所、北交所至少各一例；不能混淆市场后缀 |
| 字段映射 | 时间、币种、复权、成交量和成交额单位明确，缺失值为 `null` |
| 限频重试 | 429、5xx、超时仅有限重试，并尊重 Retry-After |
| 集成测试 | 中芯国际 `688981.SH`在线召回，证据含来源、时间和哈希 |
| 稳定性测试 | 同一请求重复三次，结构和来源状态稳定；动态值差异可解释 |

在线测试必须由显式环境变量开启，默认测试套件使用 mock，避免 CI 消耗配额或因供应商故障随机失败。在线测试报告只记录账号权限摘要，不记录账号、Token 或返回中的个人信息。

## 9. 数据交叉验证策略

同一关键事实尽量由两个独立来源确认。行情可用交易所公告/授权行情源与第二行情源核对；财务数字优先以交易所年报、定期报告为主证据，商业 API 为结构化辅助；公司名称、证券代码和上市状态以交易所或公司公告为准。供应商之间出现差异时，不采用简单多数表决，应比较报告期、复权方式、币种、会计口径、更新时间和数据许可。

证据可信度继续按权威性、时效性、一致性和相关性评分。搜索摘要只能作为发现线索，供应商结构化数据或成功抓取的原文才可作为已验证材料。最终报告必须保留数据日期和抓取时间，不能把实时行情与上期财务数据混写成同一时点事实。

## 10. 上线门槛与责任边界

上线前必须完成：供应商账号及商业用途授权、目标字段和市场权限确认、服务器网络白名单、密钥托管、Python 3.12兼容性测试、限频与缓存测试、故障降级测试、数据落库期限确认和审计日志脱敏。

账号注册、付费购买、短信验证码、设备激活和服务条款接受必须由用户或授权管理员完成。开发人员可以提供接入代码和验证脚本，但不得代替账号主体提交认证、短信或购买操作。

## 11. 官方资料

- iTick：[Dashboard](https://itick.org/dashboard)、[快速开始](https://docs.itick.org/en/getting-started)、[API 地址](https://docs.itick.org/en/api-url)
- Choice：[下载中心](https://quantapi.eastmoney.com/Download?from=web)、[Python 手册](https://quantapi.eastmoney.com/Upload/EMQuantAPI_Python.html)
- 聚宽：[认证与基础用法](https://www.joinquant.com/help/api/getContentById?moduleName=JQDatadoc&helpDocId=10748)、[账号权限查询](https://www.joinquant.com/help/api/getContentById?moduleName=logon&helpDocId=10492)
- Tushare：[Token 说明](https://tushare.pro/document/1?doc_id=39)、[日线行情](https://tushare.pro/document/2?doc_id=27)
