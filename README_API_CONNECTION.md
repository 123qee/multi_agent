# 行研 Agent 金融数据 API 接入指南

本文面向部署、测试和使用本项目的人员，说明 iTick、东方财富 Choice 量化接口、聚宽 JQData 和 Tushare Pro 的账号准备、凭证配置、服务器部署及验收方法。请勿把真实 Token、账号密码、短信验证码或 Choice 的 `userInfo` 文件提交到 Git 仓库。

更详细的适配器设计、统一字段、异常语义和维护要求见 [`API_HANDOVER.md`](API_HANDOVER.md)。

## 1. 接入状态总览

| 数据源 | 主要用途 | 鉴权方式 | 当前代码状态 | 账号/付费要求 |
|---|---|---|---|---|
| iTick | A股、港股、美股及其他市场行情，REST/WebSocket | Dashboard 生成的 API Token，请求头 `token` | 已有 REST 行情适配器 | 需要注册；免费版与付费版限频、权限不同 |
| Tushare Pro | A股行情、财务、公司与部分特色数据 | 个人中心 Token | 已有日线行情适配器；其他接口需逐项扩展 | 需要注册；多数接口受积分和权限控制 |
| 聚宽 JQData | 行情、财务、估值、因子等量化数据 | 注册手机号和网站登录密码，通过 SDK `auth` | 尚未接入运行时适配器 | 需要注册；历史区间、日配额与并发受套餐限制 |
| 东方财富 Choice | 行情、财务、宏观、专题报表、资讯等 | 本地 SDK + 账号/设备激活；通常生成 `userInfo` | 尚未接入运行时适配器 | 需要 Choice 权限；数据范围和流量取决于套餐 |

“尚未接入运行时适配器”表示本文已经给出部署和鉴权交接要求，但当前 Agent 不会自动调用该来源。不得仅通过增加环境变量就宣称已完成接入；仍需按照技术交接文档实现适配器、统一字段映射和测试。

## 2. 公共部署要求

项目要求 Python 3.12.x。建议为每台服务器建立独立虚拟环境，并通过服务器密钥管理系统注入凭证。开发机可以使用仓库根目录的 `.env`，该文件已被 `.gitignore` 排除；生产环境不要依赖明文 `.env`。

```powershell
cd C:\path\to\multi_agent
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Linux 示例：

```bash
cd /opt/multi_agent
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

服务器至少需要允许 HTTPS 出站访问相应供应商域名。若部署在银行内网、固定出口代理或域名白名单环境，应先由网络和数据合规人员确认供应商条款、商业使用权限、允许域名、代理设置、限频以及日志脱敏要求。

## 3. iTick 接入

### 3.1 注册和获取 Token

1. 登录 [iTick Dashboard](https://itick.org/dashboard)，按页面支持的方式注册或登录。
2. 在 Dashboard 创建或查看 API Token，并确认当前套餐允许访问的市场、实时/延时属性和调用频率。
3. 免费环境可按官方文档使用 `https://api-free.itick.org`，生产环境通常使用 `https://api.itick.org`；最终以账号 Dashboard 和官方文档为准。

官方资料：[快速开始](https://docs.itick.org/en/getting-started)、[API 地址](https://docs.itick.org/en/api-url)、[股票 Tick 接口](https://docs.itick.org/en/rest-api/stocks/stock-tick)。

### 3.2 配置

PowerShell 当前窗口：

```powershell
$env:SOURCE_ITICK_ENABLED = 'true'
$env:ITICK_TOKEN = '在本机填写，不要发到聊天或提交到Git'
$env:ITICK_BASE_URL = 'https://api-free.itick.org'
$env:ITICK_MARKET_PATH = '/stock/tick'
$env:ITICK_RPM = '5'
```

Linux：

```bash
export SOURCE_ITICK_ENABLED=true
export ITICK_TOKEN='在服务器密钥系统中注入'
export ITICK_BASE_URL='https://api-free.itick.org'
export ITICK_MARKET_PATH='/stock/tick'
export ITICK_RPM=5
```

免费套餐应从较低限频开始。不要把页面宣传值直接写成永久 SLA；上线前读取账号 Dashboard 的真实配额。

### 3.3 最小连通性测试

以下命令只验证供应商接口，不代表 Agent 字段映射已经全部正确：

```powershell
$headers = @{ token = $env:ITICK_TOKEN }
Invoke-RestMethod `
  -Method Get `
  -Uri 'https://api-free.itick.org/stock/tick?region=CN&code=688981' `
  -Headers $headers
```

如返回 401/403，先检查 Token、套餐市场权限和 API 域名；如返回 429，降低 `ITICK_RPM` 并增加退避重试。

## 4. Tushare Pro 接入

### 4.1 注册和获取 Token

1. 注册并登录 [Tushare Pro](https://tushare.pro/)。
2. 在个人中心的“账号与 TOKEN”页面复制 Token。
3. 在接口文档中逐项核对所需积分、频率、单次返回条数和历史权限。Token 刷新后旧 Token 会失效。

官方资料：[Token 获取说明](https://tushare.pro/document/1?doc_id=39)、[股票列表接口](https://tushare.pro/document/2?doc_id=25)、[日线行情接口](https://tushare.pro/document/2?doc_id=27)。

### 4.2 安装和配置

```powershell
pip install "tushare>=1.4"
$env:SOURCE_TUSHARE_ENABLED = 'true'
$env:TUSHARE_TOKEN = '在本机填写，不要提交到Git'
$env:TUSHARE_RPM = '30'
```

Linux 通过服务器密钥管理系统注入相同环境变量。`TUSHARE_RPM` 必须不高于账号对应接口的实际频率限制。

### 4.3 最小连通性测试

```powershell
python -c "import os,tushare as ts; p=ts.pro_api(os.environ['TUSHARE_TOKEN']); print(p.daily(ts_code='688981.SH', start_date='20260701', end_date='20260718').head())"
```

测试仅输出少量记录，避免把完整供应商响应或 Token 写入日志。

## 5. 聚宽 JQData 接入

### 5.1 鉴权特点

JQData 使用注册手机号和聚宽网站登录密码鉴权，不是独立 API Key。官方 SDK 为 `jqdatasdk`，通过 `auth(账号, 密码)` 建立会话，并可用 `get_account_info()`、`get_query_count()`检查权限和剩余配额。默认并发和不同套餐的历史权限应以账号实际返回为准。

官方资料：[JQData 认证与基础用法](https://www.joinquant.com/help/api/getContentById?moduleName=JQDatadoc&helpDocId=10748)、[查询账号权限](https://www.joinquant.com/help/api/getContentById?moduleName=logon&helpDocId=10492)。

### 5.2 安装和凭证准备

```powershell
pip install --upgrade jqdatasdk
$env:SOURCE_JOINQUANT_ENABLED = 'false'
$env:JOINQUANT_USERNAME = '注册手机号'
$env:JOINQUANT_PASSWORD = '通过本机或密钥系统填写'
```

当前代码尚无 JQData 适配器，因此 `SOURCE_JOINQUANT_ENABLED` 必须保持 `false`。完成适配器、字段映射和测试后才可改为 `true`。账号密码不得出现在命令历史、异常消息、HTTP 响应或研究证据中。

独立 SDK 验证示例：

```python
import os
from jqdatasdk import auth, get_account_info, get_query_count, logout

auth(os.environ["JOINQUANT_USERNAME"], os.environ["JOINQUANT_PASSWORD"])
print(get_account_info())
print(get_query_count())
logout()
```

## 6. 东方财富 Choice 服务器接入

### 6.1 服务器适用性

Choice 官方 Python 包支持 Windows、Linux 和 macOS；Linux 文档覆盖 CentOS、Ubuntu。Choice 不是普通 REST Token 接口，而是下载并注册本地 `EmQuantAPI` SDK，再完成账号/设备激活。官方说明 Python 支持 3.x，但没有逐版本承诺 Python 3.12，因此必须在目标服务器执行兼容性验证。

官方资料：[下载中心](https://quantapi.eastmoney.com/Download?from=web)、[Python 产品手册](https://quantapi.eastmoney.com/Upload/EMQuantAPI_Python.html)、[产品手册入口](https://quantapi.eastmoney.com/Manual?from=web)。

### 6.2 推荐部署步骤

1. 由有权限的使用者登录 Choice 官网，确认账号已开通量化接口和所需数据权限，并绑定手机号。
2. 从官网下载 Python SDK 压缩包，在目标 Python 3.12 环境中运行供应商提供的 `installEmQuantAPI.py`。保持 SDK 内部目录相对位置不变。
3. 有图形界面的服务器可运行对应激活工具；无图形界面的远程 Linux 使用官方“人工激活”流程，取得 `userInfo` 文件。
4. 将 `userInfo` 放在官方要求的 `ServerList.json.e` 同级目录。文件应存放在受限目录、持久卷或服务器密钥挂载中，不能进入镜像或代码仓库。
5. 固定服务器或固定容器节点优于频繁销毁的无状态实例。设备激活数量、并发、流量和数据权限以账号套餐及 Choice 客户经理确认结果为准。
6. 如服务器限制外网，向 Choice 获取准确的域名、IP、端口和代理要求，完成白名单审批后再测试。

配置占位：

```powershell
$env:SOURCE_CHOICE_ENABLED = 'false'
$env:CHOICE_SDK_ACTIVATED = 'false'
```

当前 Agent 尚无 Choice 运行时适配器，必须保持禁用。不要把 Choice 网站密码写入环境变量作为长期无人值守方案；生产环境优先使用供应商激活文件和受控密钥挂载。

SDK 独立自检：

```python
from EmQuantAPI import c

result = c.start()
print({"error_code": result.ErrorCode, "message": result.ErrorMsg})
if result.ErrorCode == 0:
    print("Choice SDK connected")
    c.stop()
```

### 6.3 容器化注意事项

若使用 Docker，应把 Choice SDK 原生库、配置文件和 `userInfo` 作为只读依赖或受控持久卷挂载，保证容器重启后路径不变。应先在与生产相同的 Linux 发行版、CPU 架构和 Python 3.12 小版本上验证动态库加载。自动扩容可能消耗设备激活名额，不应在未获得供应商许可时复制激活文件到任意节点。

## 7. Agent 验收顺序

每接入一个来源都按以下顺序验收：

1. 独立 SDK/HTTP 最小调用成功，确认账号权限、日期范围、市场和限频。
2. 适配器健康检查不得暴露凭证；缺少账号、权限、依赖或网络时返回明确的 `unauthorized`、`temporarily_unavailable` 或 `degraded`，不能拖垮整个 Agent。
3. 使用中芯国际 `688981.SH` 运行单来源测试，核对代码格式、币种、复权、时区、交易日和字段单位。
4. 运行多来源研究任务，确认原有“本地 → 内网 → 外网”检索顺序和父子 Agent 输入输出结构不变。
5. 重复执行至少三次，检查结果数量、证据 URL、抓取时间和文档哈希；动态行情允许变化，但来源状态和结构不能随机漂移。

## 8. 常见故障

| 现象 | 优先检查 |
|---|---|
| 401/403 | 凭证是否正确、是否过期、套餐是否覆盖该市场或接口 |
| 429/频率超限 | 降低 RPM、采用指数退避、减少重复请求、启用缓存 |
| 连接超时 | DNS、HTTPS 出站、代理、供应商域名白名单和证书链 |
| SDK 导入失败 | Python 版本、CPU 架构、虚拟环境、原生动态库和安装路径 |
| Choice `c.start()`失败 | `userInfo`/`ServerList.json.e`位置、设备激活、账号权限和网络白名单 |
| JQData 登录后无数据 | 历史区间、日配额、证券代码格式、账号套餐和并发会话 |
| 数据字段不一致 | 不直接输出原始 payload；先映射统一代码、单位、日期和来源元数据 |

## 9. 安全交接清单

- 仓库只保存变量名和空占位，不保存任何真实凭证。
- 接收人自行注册并在本地或服务器密钥系统中配置凭证。
- 日志只记录来源 ID、HTTP 状态、错误分类、耗时和请求 ID，不记录 Token、密码、手机号或激活文件内容。
- 离职、设备更换、凭证疑似泄露时立即刷新 Token、修改密码或撤销设备激活。
- 上生产前完成数据许可、商业用途、落库期限、审计日志和个人信息处理审批。
