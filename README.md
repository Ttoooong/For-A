# For-A

A 股信息监控平台 —— 多源行情与公告采集、规则引擎驱动告警。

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

# 5) 量化模拟盘：20 万本金回放最近 7 个交易日
python -m for_a paper --days 7

# 6) 每天自动交易（定时任务）
python -m for_a schedule --config config.yaml
```

安装为命令行工具：

```bash
pip install -e .
for-a watch --config config.yaml
for-a paper --days 7
for-a schedule --config config.yaml
```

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

腾讯 newfqkline    ┐
（历史日线）        ┘→ 策略信号 → 撮合（涨跌停/整手/T+1）→ 账户记账 → 逐日净值 → 报告
```

| 模块 | 说明 |
|---|---|
| `for_a/sources/` | 各数据源适配器，输出统一到 `Quote` / `Announcement` / `Bar` |
| `for_a/aggregator.py` | 主源 + 校验源交叉比对，计算价格分歧度、识别卡住的源 |
| `for_a/rules/` | 规则实现，价格类规则基于行情、公告类规则基于标题关键词 |
| `for_a/alerts/` | 告警出口，控制台 / 飞书 / 钉钉 / 企业微信 |
| `for_a/trading/` | 量化模拟盘：策略 → 撮合 → 账户 → 逐日推进 → 报告 |
| `for_a/scheduler.py` | 定时任务：到点触发增量模拟盘，生成 crontab / systemd 配置 |
| `for_a/storage.py` | SQLite：告警去重、上次行情快照、已读公告、日线与模拟账户 |
| `for_a/watch.py` | 监控主循环，单轮失败不终止整体 |

---

## 已接入的数据渠道

### 实时行情（盘中，秒级）

| 渠道 | 成本 | 说明 |
|---|---|---|
| 腾讯 `qt.gtimg.cn` | ¥0 | 字段最全（A 股 80+，含涨跌停价、量比、换手、五档），免 Referer，一次可混查 A/港/美；**港美为延迟档** |
| 新浪 `hq.sinajs.cn` | ¥0 | **必须带 Referer**，否则 403；港股实时价需 `rt_` 前缀 |
| 东财 `push2` | ¥0 | 返回 JSON，最适合脚本化；**代号制**，价格字段 ÷100，时间戳在 `f86`；多镜像自动降级 |
| `pytdx`（可选依赖） | ¥0 | 通达信协议直连，**tick 级分笔与盘口**，无需注册，需 `pip install pytdx` |

### 历史行情与财务基本面

| 渠道 | 成本 | 说明 |
|---|---|---|
| 腾讯 `newfqkline` | ¥0 | **本项目已接入**（模拟盘用）。前/后复权日线；**不支持多代码拼接，必须逐只请求**；末根是当日盘中数据，需剔除 |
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

---

## 量化模拟盘（Paper Trading）

在项目里挂一个 20 万本金的模拟账户，用策略每天自动买卖，看清净值曲线和每一笔成交。

### 为什么今天就能看到"7 天后"的结果

模拟盘有三种模式，本项目实现的是**回放（replay）**：

| 模式 | 数据来源 | 何时可见结果 |
|---|---|---|
| **回放**（本项目） | 历史真实日线 | **立即**，跑一次就得到 N 个交易日的完整结果 |
| 实时模拟 | 每分钟拉实时行情累积 | 需要真实等待 N 天 |
| 纸上交易 | 实时行情 + 手动下单 | 需要真实等待 N 天 |

你要的是"看七天后会什么样"，所以默认走回放：拉 120 根日线做策略预热，然后从最近第 N 个交易日开始逐日推进策略，
每个交易日按 A 股规则撮合，输出净值曲线、总盈亏、最大回撤和逐笔成交明细。

### 快速使用

```bash
# 默认：配置里的 8 只标的、20 万本金、回放 7 个交易日
python -m for_a paper --days 7

# 指定标的与本金
python -m for_a paper --codes 600519,000858 --capital 200000 --days 7

# 换策略
python -m for_a paper --days 7 --strategy momentum --lookback 10 --ma-window 20

# 导出 Markdown 报告，不落库
python -m for_a paper --days 7 --report report.md --no-save
```

常用参数：

| 参数 | 说明 | 默认 |
|---|---|---|
| `--days` | 回放多少个交易日 | 7 |
| `--daily` | **增量模式**：恢复上次状态，只推进新交易日（定时任务用） | 关 |
| `--codes` | 模拟标的，逗号分隔 | 取配置里的 `trading.symbols` |
| `--capital` | 初始本金 | 200000 |
| `--strategy` | `double_ma` 或 `momentum` | 取配置 |
| `--fast` / `--slow` | 双均线快慢周期 | 5 / 20 |
| `--lookback` / `--ma-window` / `--stop-loss-pct` | 动量策略参数 | 10 / 20 / 8.0 |
| `--max-positions` | 最大同时持仓数 | 5 |
| `--slippage` | 滑点比例 | 0.0 |
| `--adjust` | `qfq` / `hfq` / `none` | qfq |
| `--history-days` | 拉多少根日线做预热 | 120 |
| `--report` | 写出 Markdown 报告 | 不写 |
| `--no-trades` | 不打印成交明细 | 打印 |
| `--no-save` | 不落库 | 落库 |

### 模拟了哪些 A 股规则

| 规则 | 实现 |
|---|---|
| 佣金 | 万 2.5，双边，**最低 5 元** |
| 印花税 | 千 1，**仅卖出收取** |
| 过户费 | 万 0.1，双边 |
| 整手 | 100 股一手，不足一手舍去 |
| 涨跌停 | 主板 ±10%、双创 ±20%、北交所 ±30%、ST ±5% |
| 一字板 | 开盘即封板时买不到 / 卖不掉 |
| T+1 | 当日买入当日不可卖，次日开盘解锁 |
| 滑点 | `--slippage` 按比例偏移成交价 |
| 资金校验 | 现金不足时**拒单，不做部分成交** |

### 三个容易算错、这里刻意处理过的点

1. **涨跌停按开盘价判定**，不是收盘价。因为信号在 T 日开盘成交：
   - *炸板日*（开在涨停价、收盘打开）—— 当天开盘买不到，判涨停、拒买；
   - *尾盘涨停日*（开盘正常、收盘封板）—— 当天开盘能买到，不判涨停。
   用收盘价判定会把这两个场景的成交价算反。
2. **今日未收盘的 bar 会被剔除**。腾讯日线接口的最后一根是当日盘中累计数据（成交量只有全天的一小部分），
   它不是结算价。引擎用行情自带的时间戳识别并丢弃它，否则净值和均线都会被盘中噪音污染。
3. **复权口径默认前复权（`qfq`）**。策略算均线必须用复权价，否则除权跳空会凭空制造假金叉。
   `Bar.adjust` 字段记录每根 bar 实际的口径（以数据源真实返回的序列为准，不按请求参数臆测）。

### 防未来函数

回测最容易出的错是"用了当时还不知道的数据"。引擎的硬约束：

- 第 T 日的策略只能看到 `date < T` 的 K 线（**T-1 收盘及之前**）；
- 信号在 T 日的**开盘价**成交；
- 净值按 T 日的**收盘价**计算。

策略实现方无需自己处理，引擎传入的 `history` 已经保证不含当日数据。

### 内置策略

| 策略 | 参数 | 逻辑 |
|---|---|---|
| `double_ma` | `fast` / `slow` | 快线上穿慢线买入，下穿卖出 |
| `momentum` | `lookback` / `ma_window` / `stop_loss_pct` | 突破 N 日新高且站上均线买入；跌破均线或触发止损卖出 |

### 落库

默认写入 `for_a.db`：

| 表 | 内容 |
|---|---|
| `bars` | 日线（含复权口径） |
| `paper_account` | 初始本金 / 当前现金 / 策略名 / 已处理到的日期 |
| `paper_positions` | 当前持仓（代码、股数、成本价） |
| `paper_trades` | 逐笔成交（日期、方向、价、量、费用、盈亏、信号原因） |
| `paper_equity` | 每个交易日的净值 / 现金 / 市值 |

---

## 每天自动交易（定时任务）

模拟盘支持**增量模式**：从库里恢复上次的账户状态（现金、持仓、成交、净值曲线），
只推进"上次处理之后"的新交易日。所以每天跑一次，净值曲线是**逐日累积**的，
而不是每天重跑同一段历史。

```bash
for-a paper --daily     # 增量推进一次
```

### 三种部署方式

**方式一：项目内置调度器**（前台常驻，适合容器 / 长期运行）

```bash
for-a schedule --config config.yaml     # 到点自动跑，Ctrl-C 退出
```

执行时刻在配置里改：

```yaml
schedule:
  enabled: true
  run_at: "15:30"        # 收盘后日线已是结算价
  weekdays_only: true     # 只在工作日尝试执行
  log_dir: logs
  report_path: ""         # 填目录则每天导出一份 Markdown 报告
```

先验证链路通不通（立刻跑一次就退出）：

```bash
for-a schedule --config config.yaml --once
```

**方式二：系统 crontab**（推荐给服务器）

```bash
# 打印等价配置，确认后安装
for-a schedule --config config.yaml --print-crontab
for-a schedule --config config.yaml --install-cron

# 卸载
for-a schedule --remove-cron
```

装上去的条目大致是：

```cron
15 30 * * 1-5 cd /opt/for-a && /usr/bin/python3 -m for_a paper --daily --config config.yaml >> logs/paper-cron.log 2>&1
```

也可以直接用仓库里的脚本（路径从脚本自身推导，从任何目录调用都对）：

```cron
15 30 * * 1-5 /opt/for-a/scripts/daily_trade.sh
```

**方式三：systemd timer**（机器关机错过的任务，开机会补跑）

```bash
sudo cp deploy/for-a-paper.service deploy/for-a-paper.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now for-a-paper.timer

systemctl list-timers for-a-paper.timer    # 看下次执行时间
journalctl -u for-a-paper.service -f       # 看日志
```

### 节假日怎么办

不判断节假日。判据是"**有没有新的日线**"——数据源知道哪天有行情，
没有新日线就什么都不做。所以法定节假日、周末都不会误交易，也不用维护
一份会过期的节假日表。

### 幂等性

同一天重复触发不会重复交易：

- 已处理的交易日不会被再次推进（`trading_days_since` 只取 `>` 之后的日期）；
- 成交流水按 `(日期, 代码, 方向)` 去重，重复运行会覆盖而不是追加；
- 没有新交易日时任务直接返回，不做任何改动。

### 调度器用的是子进程

定时任务实际执行的是 `python -m for_a paper --daily` 子进程，
和手动敲的命令是**同一条代码路径**——手动能跑通，定时就不会因为调用方式不同而出错。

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

trading:                     # 量化模拟盘
  enabled: true
  initial_capital: 200000.0
  symbols: ["600519", "000858", "601318"]
  strategy:
    name: double_ma         # double_ma | momentum
    fast: 5
    slow: 20
    lookback: 10
    ma_window: 20
    stop_loss_pct: 8.0
  commission_rate: 0.00025   # 佣金 万 2.5
  min_commission: 5.0        # 佣金最低 5 元
  stamp_tax_rate: 0.001      # 印花税 千 1，仅卖出
  transfer_fee_rate: 0.00001 # 过户费 万 0.1
  slippage: 0.0
  max_positions: 5
  adjust: qfq                # 复权口径：qfq | hfq | none
  history_days: 120

schedule:                    # 每天自动交易
  enabled: true
  run_at: "15:30"            # 执行时刻（收盘后日线已是结算价）
  weekdays_only: true         # 只在工作日尝试执行
  log_dir: logs
  report_path: ""             # 填目录则每天导出一份 Markdown 报告
```

> YAML 会把 `000001` 解析成整数并丢掉前导零，**自选股与模拟标的代码务必加引号**。

Webhook 密钥建议走环境变量（见 `.env.example`），不要写进仓库。

---

## 扩展

**加一个行情源**：继承 `for_a/sources/base.py` 的 `QuoteSource`，实现 `fetch(codes) -> dict[str, Quote]`，
在 `for_a/sources/__init__.py` 的注册表里登记。

**加一条规则**：继承 `Rule`（行情类）或 `AnnouncementRule`（公告类），实现 `evaluate`，
在 `for_a/rules/__init__.py` 的 `build_rules` 中加入。

**加一个告警出口**：继承 `Alerter`，实现 `send(alerts)`，在 `for_a/alerts/__init__.py` 登记。

**加一个交易策略**：继承 `for_a/trading/strategies.py` 的 `Strategy`，实现
`generate(history, position) -> Optional[Signal]`（`history` 是截至昨收的日线列表，引擎保证不含当日数据），
然后在 `build_strategy` 的注册表里登记名字。

---

## 测试

```bash
pip install pytest
python -m pytest -q
```

测试使用 2026-11-27 盘中实测报文，不依赖网络。

其中模拟盘相关测试覆盖：

- 账户记账、T+1 锁定与解锁、超额卖出按可卖数截断；
- 撮合费用（佣金/印花税/过户费）、滑点、整手取整、资金不足拒单、缺昨收时保守拒绝成交；
- 涨跌停判定：炸板日按开盘价判涨停买不到、尾盘涨停日能买到、ST 股 ±5%、创业板 ±20%、一字板；
- 策略金叉/死叉、数据不足保护、策略注册表；
- 引擎行为：信号在当日开盘成交、净值按收盘价计算、**策略看不到当日数据（防未来函数回归）**、
  空数据不崩溃且不显示负收益、最大持仓数限制、买入信号少于名额时资金被充分使用。

定时任务相关测试覆盖：

- 增量推进只取新交易日、同一天不重复处理、**增量结果与全量推进一致**；
- 账户状态恢复、旧版数据库自动补列、成交流水按日去重；
- 下次执行时刻计算（到点前 / 到点后 / 正好到点）、周末跳过；
- 调度器每天只触发一次、`--daily` 参数必须出现在命令里。

---

## 免责声明

本项目仅用于数据采集与技术研究，不构成任何投资建议。
行情数据来自第三方公开接口，版权归原提供方所有；商用前请自行确认数据授权与合规要求。
量化模拟盘的回放结果基于历史数据，**不代表未来收益**。
