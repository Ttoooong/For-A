# For-A

A 股信息监控平台 —— 多源行情与公告采集、规则引擎驱动告警，并提供 Web 实时看板。

零成本起步：免费公开接口即可覆盖盘中秒级行情、历史行情、上市公司公告三类数据；
多源交叉校验保证拿到的数字可信；规则引擎把异动、涨跌停、放量、公告事件变成可推送的告警。

---

## 快速开始

```bash
pip install -r requirements.txt

# 1) 自检各数据源连通性
python -m for_a check

# 2) 拉一次行情快照
python -m for_a quote --codes 600519,000001,300750,688981

# 3) 查某只股票的公告
python -m for_a announcements --code 600519 --limit 10

# 4) 常驻监控
cp config.example.yaml config.yaml   # 按需修改 watchlist / 规则阈值 / 告警通道
python -m for_a watch --config config.yaml

# 5) Web 实时看板（自选股 + 秒级推送 + 参考资料）
python -m for_a serve --config config.yaml --host 127.0.0.1 --port 8770
```

浏览器打开 <http://127.0.0.1:8770> 即可。

安装为命令行工具：

```bash
pip install -e .
for-a serve --config config.yaml
```

---

## Web 实时看板

`for-a serve` 启动一个本地 Web 服务，把自选股行情以 WebSocket 推给浏览器，
并允许在页面上随时增删自选、查看个股参考资料。

```bash
python -m for_a serve --config config.yaml --host 127.0.0.1 --port 8770
```

| 参数 | 说明 |
|---|---|
| `--host` | 监听地址，默认 `127.0.0.1`（仅本机）。改成 `0.0.0.0` 即开放到内网 |
| `--port` | 监听端口，默认 `8770` |
| `--interval` | 后端拉取间隔（秒），默认取配置里的 `poll.interval_seconds` |
| `--storage` | 数据库路径，覆盖配置文件里的 `storage.path` |

### 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/` | 看板页面 |
| `WS` | `/ws` | 实时行情推送，连上即收到一份当前快照 |
| `GET` | `/api/quotes` | 当前行情快照 |
| `GET` | `/api/watchlist` | 自选股列表 |
| `POST` | `/api/watchlist` | 加入自选，body `{"code": "600519"}` |
| `DELETE` | `/api/watchlist/{code}` | 移出自选 |
| `GET` | `/api/search?q=` | 选股搜索，支持代码 / 中文名 / 拼音首字母 |
| `GET` | `/api/stock/{code}` | 个股详情：基本面 + 所属板块 + 公告 |
| `GET` | `/api/boards` | 行业板块涨跌幅排行 |
| `GET` | `/api/board/{code}` | 板块详情与成分股排名 |

### 加自选后自动收集什么

| 信息 | 来源 | 请求成本 |
|---|---|---|
| 行业 / 地域 / 概念标签 | 批量行情 `f100` / `f102` / `f103` | **0**，跟随行情一起返回 |
| 主力净流入 | 批量行情 `f62` | **0** |
| 公司概况、三级行业分类、经营范围、员工数、注册地 | 东财 F10 `CompanySurvey` | 1 次/股，按天缓存 |
| 同业对比、杜邦分解、相对沪深300 表现 | 东财 F10 `IndustryAnalysis` | 随上一条一起取 |
| 主营构成、经营评述 | 东财 F10 `BusinessAnalysis` | 随上一条一起取 |
| 所属板块（35 个量级）及其涨跌、成分股排名 | 东财 `slist` + `clist` + `stock/get` | 2~3 次/股 |
| 最新公告 | 巨潮 cninfo | 1 次/股 |

基本面数据按报告期更新，变动极慢，因此**按天缓存**而不是每轮重拉。
行业板块代码（`BK1277`）与行情里的行业名（`白酒Ⅱ`）是两套标识，
必须经 `slist` 转换，不能靠名字匹配。

---

## 关于"每秒更新"

免费公开源的**快照粒度是 3 秒**——实测腾讯接口的时间戳每 3 秒才跳一次：

```
11:19:47  ts=111947  vol=25168
11:19:50  ts=111950  vol=25173   ← 时间戳 3 秒一跳
11:19:56  ts=111956  vol=25187
```

所以每秒去拉源站，拿到的仍是同一份数据。真正的秒级体验靠**推送层**实现：

```
源端(3秒粒度)  →  后台轮询(批量接口, 100只/次, 20ms)  →  内存缓存  →  WebSocket 秒级推送
```

引擎每轮只发一次请求，100 只自选股也是 1 次；前端收到推送就刷新。
实测批量接口 `push2/ulist.np/get` 单次 100 只、耗时 20ms，1 次/秒连打 30 次 30/30 成功。

要突破 3 秒这个天花板只有两条路：`pytdx` 拿 tick 级分笔，或 Level-2 授权。

---

## 架构

```
数据源                聚合               规则引擎              告警出口
─────────────      ────────────      ──────────────      ─────────────
腾讯 qt.gtimg.cn  ┐                 涨跌幅超阈值   ┐
新浪 hq.sinajs.cn ┤→ 多源交叉校验  → 触及涨跌停    ├→ 告警去重  →  控制台
东财 push2        ┘  （分歧告警）    换手率/放量    │   （SQLite）   飞书
巨潮 cninfo         主源 + 校验源    公告关键词命中 ┘                钉钉 / 企业微信
                                                                   通用 Webhook

                     ┌──────────── Web 看板 ────────────┐
                     │  后台轮询 → 内存缓存 → WebSocket  │
                     │        ↑                  ↓      │
                     │   自选股 CRUD        浏览器实时刷新 │
                     └───────────────────────────────────┘
```

| 模块 | 说明 |
|---|---|
| `for_a/sources/` | 各数据源适配器，输出统一到 `Quote` / `Announcement` |
| `for_a/sources/eastmoney_batch.py` | **批量行情源**，100 只/次，自带行业概念标签 |
| `for_a/sources/profile.py` | 个股基本面（F10 三条链路） |
| `for_a/sources/boards.py` | 股票↔板块归属、板块行情、成分股排名 |
| `for_a/sources/search.py` | 选股搜索，代码 / 中文名 / 拼音 |
| `for_a/aggregator.py` | 主源 + 校验源交叉比对，计算价格分歧度、识别卡住的源 |
| `for_a/engine.py` | 行情引擎：后台轮询 + 内存缓存 + 订阅广播 |
| `for_a/server.py` | FastAPI 服务，WebSocket 推送与 REST 接口 |
| `for_a/rules/` | 规则实现，价格类规则基于行情、公告类规则基于标题关键词 |
| `for_a/alerts/` | 告警出口，控制台 / 飞书 / 钉钉 / 企业微信 |
| `for_a/storage.py` | SQLite：告警去重、自选股、基本面缓存、上次行情快照 |
| `for_a/watch.py` | 监控主循环，单轮失败不终止整体 |

---

## 已接入的数据渠道

### 实时行情（盘中，秒级）

| 渠道 | 成本 | 说明 |
|---|---|---|
| 腾讯 `qt.gtimg.cn` | ¥0 | 字段最全（A 股 80+，含涨跌停价、量比、换手、五档），免 Referer，一次可混查 A/港/美；**港美为延迟档** |
| 新浪 `hq.sinajs.cn` | ¥0 | **必须带 Referer**，否则 403；港股实时价需 `rt_` 前缀 |
| 东财 `push2` | ¥0 | 返回 JSON，最适合脚本化；**代号制**，价格字段 ÷100，时间戳在 `f86`；多镜像自动降级 |
| 东财 `push2/ulist` | ¥0 | **批量接口**，单次 100 只、约 20ms；`fltt=2` 后价格已是终值无需 ÷100；时间戳在 `f124`；自带行业/概念标签 |
| `pytdx`（可选依赖） | ¥0 | 通达信协议直连，**tick 级分笔与盘口**，无需注册，需 `pip install pytdx` |

### 历史行情与财务基本面

| 渠道 | 成本 | 说明 |
|---|---|---|
| AKShare | ¥0 | 覆盖最广，但本质是爬虫聚合，源站改版即失效 |
| aktools | ¥0 | 把 AKShare 打成 HTTP API + MCP Server，适合作为对外接入层 |
| BaoStock | ¥0 | 匿名登录，日线 17:30 齐、分钟线次日 11:00 |
| Tushare Pro | ≈¥200–500/年 | A 股财务面最全，有官方 MCP（258 工具） |

### 公告与信息披露

| 渠道 | 成本 | 说明 |
|---|---|---|
| 巨潮资讯网 cninfo | ¥0 | 证监会指定披露平台，公告全文 PDF；本项目已接入 |
| 深证信数据服务平台 | 付费 | 正式商业 API |
| 上交所 / 深交所官网 | ¥0 | 停复牌、问询函、监管措施 |

### 尚未接入（扩展点）

资讯快讯（财联社电报、东财 7×24）、研报（Tushare `report_rc`）、舆情（雪球、股吧、微博、RSSHub）、
宏观（统计局、人民银行、海关总署）、券商网关（富途 OpenD / 长桥 terminal，可提供 tick 级授权行情）。

---

## 数据可靠性：六道闸门

免费公开接口没有 SLA，这六条是本项目在工程上做的硬约束：

1. **复权口径必须显式声明** —— 东财 `push2his` 的 `fqt=1`（前复权）在远端会算出负价，长周期回测用 `fqt=2` 后复权。
2. **多源交叉校验** —— 主源与校验源价格分歧超阈值（默认 0.5%）即触发 `divergence` 告警，分歧时以有授权的源为准。
3. **限流与退避** —— 同域名最小请求间隔默认 0.5s；东财 push2his 连续重试会被限流，超限常返回空值而非报错，因此每层都做重试与镜像降级。
4. **不要假设"刚拿到就是新的"** —— 用行情自带的时间戳字段自检新鲜度；聚合器会比对各源时间戳，识别卡住的源。
5. **免费源不能当唯一源** —— 主源失败时聚合器自动回退到校验源，单源故障不会让整条链路挂掉。
6. **盘口深度是授权不是功能** —— 免费公开接口只到五档，十档/逐笔需 Level-2。
7. **轮询要批量，不要逐只** —— 单股接口 100 只自选股要 100 次请求，必然被限流；批量接口一次拿完。
8. **拉取失败要保留旧数据** —— 引擎只覆盖成功取回的标的，失败时前端继续看到最后一次有效快照，
   并用 `age_seconds` 标出哪些行是陈旧的。

---

## 数据口径备忘

| 事项 | 结论 |
|---|---|
| 免费源快照粒度 | **3 秒**。每 3 秒才产生一个新快照，1 秒去拉是同一份数据 |
| 批量接口单次上限 | **100 只**，超出需分批 |
| 成交量单位 | 东财 `f5` 是**手**，本项目统一换算成**股** |
| 主力净流入 | `f62`，单位**元**；板块接口该字段可能返回 `-`，按 0 处理 |
| 主营构成占比 | F10 返回的是**小数**（0.86 表示 86%），本项目统一转成百分数 |
| F10 覆盖范围 | 沪 / 深 / 创 / 科创有数据，**北交所无** |
| 板块代码 vs 行业名 | `BK1277`（板块代码）与 `白酒Ⅱ`（行业名）是两套标识，须经 `slist` 转换 |

---

## 配置

`config.example.yaml` 是完整示例，常见字段：

```yaml
watchlist: ["600519", "000001"]

sources:
  primary: eastmoney        # 主源
  verify: [tencent, sina]   # 校验源
  min_interval: 0.5         # 同域名最小请求间隔（秒）
  divergence_tolerance: 0.005

rules:
  price_change: { enabled: true, threshold_pct: 5.0 }
  limit:       { enabled: true }
  turnover:    { enabled: true, threshold_pct: 10.0 }
  volume_surge:{ enabled: true, ratio: 3.0 }
  announcement:
    enabled: true
    keywords: [重组, 停牌, 立案, 问询函, 减持, 质押]

poll:
  interval_seconds: 15
  announcement_interval_seconds: 300

alerts:
  - type: console
  - type: webhook
    webhook:
      type: lark              # lark | dingtalk | wecom | generic
      env_url: FORA_LARK_WEBHOOK_URL
      env_secret: FORA_LARK_SIGN_SECRET
```

> YAML 会把 `000001` 解析成整数并丢掉前导零，**自选股代码务必加引号**。

Webhook 密钥建议走环境变量（见 `.env.example`），不要写进仓库。

### Web 看板专用配置

`serve` 命令复用同一份配置文件，多用两项：

```yaml
poll:
  interval_seconds: 5        # 看板建议 5 秒：源端粒度是 3 秒，再快没有新数据

sources:
  min_interval: 1.0          # 代理/网络抖动时适当放大，避免被判为压测
  retries: 4

storage:
  path: for_a_serve.db       # 看板与告警监控建议分开存库
```

自选股有两个来源，优先级如下：

1. 数据库里的 `watchlist` 表（页面上增删的）
2. 配置文件里的 `watchlist` 列表（**仅首次启动时灌入**）

因此改了配置文件里的 `watchlist` 后，需要清空数据库或手动在页面上增删才会生效。

---

## 扩展

**加一个行情源**：继承 `for_a/sources/base.py` 的 `QuoteSource`，实现 `fetch(codes) -> dict[str, Quote]`，
在 `for_a/sources/__init__.py` 的注册表里登记。

**加一条规则**：继承 `Rule`（行情类）或 `AnnouncementRule`（公告类），实现 `evaluate`，
在 `for_a/rules/__init__.py` 的 `build_rules` 中加入。

**加一个告警出口**：继承 `Alerter`，实现 `send(alerts)`，在 `for_a/alerts/__init__.py` 登记。

---

## 测试

```bash
pip install pytest
python -m pytest -q
```

测试使用 2026-11-27 盘中实测报文，不依赖网络。

---

## 免责声明

本项目仅用于数据采集与技术研究，不构成任何投资建议。
行情数据来自第三方公开接口，版权归原提供方所有；商用前请自行确认数据授权与合规要求。
