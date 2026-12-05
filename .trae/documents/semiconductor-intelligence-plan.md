# 半导体产业情报模块（for_a/semi）实施计划

## Context

现有 `for-a` 是一个 **纯 CLI 的 A 股行情/公告监控工具**：多源行情交叉校验 → 规则引擎 → 告警出口（控制台/飞书/钉钉/企微）。零 Web 代码、零产业数据。

用户希望在**不推翻现有架构**的前提下，增加一个「半导体产业情报」模块 + Web 看板，把研究方法从"看个股行情"扩展到"看整个产业链景气度传导"。

核心传导链（用户的方法论，实现时必须忠实体现）：

```
产业趋势 → 细分市场景气度 → 产品价格变化 → 供需关系 → 企业经营表现 → 股票估值与投资机会
```

关键纪律：**价格、销量、收入不能混为一谈**——必须分别追踪，否则会把涨价周期误判成需求爆发。

已确认的用户选择：
- 形态：复用 for-a，新增 `for_a/semi/` 子包 + Web 看板
- 数据边界：**尽可能多的免费公开数据源**，无付费订阅
- 研究范围：**全球**半导体产业链全景
- 看板视图：市场趋势看板 / 产品价格监控 / 产业链映射与公司档案 / 异常变化预警与日报生成（四项全要）

---

## 侦察结论：数据可行性（已实测，非推测）

这是本计划最重要的部分——**用户的原始假设需要修正**。

### 可用的免费源（已实测返回真实数据）

| 源 | 产出 | 价值 |
|---|---|---|
| `datacenter-web.eastmoney.com` `RPT_LICO_FN_CPD` | 48 季度 × 营收/净利/**毛利率**/ROE/同比环比 | 盈利周期核心 |
| `datacenter-web.eastmoney.com` `RPT_VALUEANALYSIS_DET` | **361 个交易日** × PE_TTM/PE_LAR/PB/PS/PEG/市值 | 免费估值日频序列 |
| `datacenter-web.eastmoney.com` `RPT_F10_FINANCE_G*` | 存货/在建工程/固定资产、**研发费用**、**购建固定资产(capex)** | capex/R&D/库存周期 |
| `push2test.eastmoney.com` `fs=m:90+t:2/t:3` | 496 行业板块 + 562 概念板块 | 板块全景 |
| `push2test` `fs=b:BK1036` | 188 只半导体成分股 × PE/PB/ROE/毛利率/净利率 | 截面估值 |
| `push2test` `secid=90.BK1036` kline | 板块指数日 K | 板块时间序列 |
| **`trendforce.com/price/dram/dram_spot`** | **DRAM 6 品种真实现货价**（高/低/均价/涨跌%） | ⭐ 价格监控 |
| **`trendforce.com/price/flash/flash_spot`** | **NAND 5 品种真实现货价** | ⭐ 价格监控 |
| **`trendforce.com/presscenter/news/*`** | 正文含真实数字（营收/QoQ%/市占率/合约价涨幅/CSP capex） | ⭐ 产业层最强源 |
| `wsts.org` 官方 PDF | 全球市场规模分产品分地区（US$M） | 宏观基线 |
| `d.10jqka.com.cn/v6/line/*/01/last.js` | **4885 根全历史日 K** | 最长价格历史 |
| `q.10jqka.com.cn/thshy/` | 板块**净流入(亿元)**+涨跌家数 | 唯一免费资金流 |
| `stats.gov.cn` | 月度**集成电路产量(亿块)**+电子行业增加值% | 官方景气 |
| `newsapi.eastmoney.com` / `news.10jqka.com.cn` / `search-api-web.eastmoney.com` | 快讯 + **关键词定向检索** | 新闻层（RSS 全挂） |

### 必须修正的三个假设

1. **全球半导体月度销售额拿不到。** SIA 403、SEMI 403、Omdia/Gartner/Counterpoint 全 403。WSTS 数据是**半年一次的预测**（Spring/August），不是月度实际值。→ 必须标注 `period_type='forecast'`，且**不能与实际值混在一条序列**。
2. **DRAM 合约价、HBM 报价、晶圆代工价格、先进封装报价 —— 免费根本拿不到。** TrendForce 历史价格 403（"Silver Membership: Only USD 4K/year"）。→ 记为 `tier='unavailable'` + 明确说明，**绝不估算或编造**。
3. **现货价没有历史。** 只能拿到"当前快照"。→ **系统必须自己每天快照累积**，看板必须显示"序列长度/覆盖率"，否则用户会误以为有长期数据。

另外：TrendForce 那个 "3Q26 DRAM 营收 US$192.6B" 与"$1.8T 全年总市场"量级矛盾（季度 DRAM 营收超过全年总市场）→ 采集器必须存 `raw_text` + 解析值 + **单位基准存疑标志**，而不是默默接受。

### 环境注意
- 本沙箱 `push2.eastmoney.com` / `push2his` 被代理切断，但 `push2test.eastmoney.com` 结构完全一致可用。→ 做成**配置里的镜像列表**，不是代码里写死。
- `akshare` 未安装。它是爬虫聚合层、脆弱，且直接调 JSON 端点更可靠 → **不作为依赖**（详见"明确不做"）。

---

## 架构

```
for_a/semi/
├── __init__.py
├── models.py          产业链实体 dataclass（slots=True）
├── taxonomy.py        产业链环节/指标定义/公司映射的**种子数据**
├── storage.py         SemiStorage（独立表，复用 for_a.storage 的连接与风格）
├── sources/           采集器（基类 + 各源实现）
│   ├── base.py        SemiSource 基类 + 结果信封 + 镜像降级
│   ├── trendforce_spot.py
│   ├── trendforce_news.py
│   ├── wsts.py
│   ├── eastmoney.py   财报/估值/板块三大件
│   ├── news.py        东财快讯 + 搜索 + 同花顺快讯
│   ├── ths_sector.py  同花顺行业板块（资金流）
│   └── stats_gov.py   统计局集成电路产量
├── rules/             产业级规则 → Alert
├── report.py          日报生成
└── web/
    ├── app.py         FastAPI 应用 + 路由
    ├── templates/     Jinja2
    └── static/        单文件 CSS/JS（无 CDN、无构建）
```

---

## 一、数据库 Schema

扩展而非替换现有 `alerts`/`quotes`/`announcements`。全部 `CREATE TABLE IF NOT EXISTS`。

```sql
-- 产业链环节（5 大段 + 子环节）
CREATE TABLE IF NOT EXISTS semi_segments (
    code        TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    level       INTEGER NOT NULL DEFAULT(1),
    parent_code TEXT,
    sort_order  INTEGER NOT NULL DEFAULT(0),
    description TEXT
);

-- 指标定义（tier = 数据来源可信度层级）
CREATE TABLE IF NOT EXISTS semi_indicators (
    code        TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    segment_code TEXT NOT NULL,
    product     TEXT,
    unit        TEXT NOT NULL DEFAULT(''),
    value_type  TEXT NOT NULL DEFAULT('level'),   -- level | pct | currency | count
    tier        TEXT NOT NULL DEFAULT('proxy'),
        -- official      官方统计/协会原文（WSTS PDF、统计局）
        -- industry_press 行业媒体正文（TrendForce 新闻）
        -- spot_quote    行情报价快照（TrendForce 现货页）
        -- proxy         代理/推导指标（A股板块盈利、估值分位）
        -- unavailable   付费墙内，明确标注不可得
    source_name TEXT NOT NULL DEFAULT(''),
    source_url  TEXT NOT NULL DEFAULT(''),
    freq        TEXT NOT NULL DEFAULT(''),
    enabled     INTEGER NOT NULL DEFAULT(1),
    notes       TEXT
);

-- 观测值（可复现的关键：每次采集写入都带完整溯源）
CREATE TABLE IF NOT EXISTS semi_observations (
    indicator_code TEXT NOT NULL,
    period         TEXT NOT NULL,          -- '2026-12' / '2026Q3' / '2026-12-04'
    period_type    TEXT NOT NULL,          -- actual | forecast
    value_num      REAL,
    value_text     TEXT NOT NULL DEFAULT(''),
    unit           TEXT NOT NULL DEFAULT(''),
    raw_text       TEXT NOT NULL DEFAULT(''),   -- 原始字符串，供复核
    source_name    TEXT NOT NULL DEFAULT(''),
    source_url     TEXT NOT NULL DEFAULT(''),
    tier           TEXT NOT NULL DEFAULT('proxy'),
    confidence     REAL NOT NULL DEFAULT(1.0),  -- 0~1
    flags          TEXT NOT NULL DEFAULT(''),   -- 逗号分隔，如 unit_basis_suspect, stale
    retrieved_at   TEXT NOT NULL,
    PRIMARY KEY (indicator_code, period, period_type)
);
CREATE INDEX IF NOT EXISTS idx_obs_period ON semi_observations(period);
CREATE INDEX IF NOT EXISTS idx_obs_tier   ON semi_observations(tier);
CREATE INDEX IF NOT EXISTS idx_obs_ind    ON semi_observations(indicator_code, period);

-- 公司（全球，含 A/港/美/日/韩）
CREATE TABLE IF NOT EXISTS semi_companies (
    code        TEXT PRIMARY KEY,          -- 600519.SH / TSM / NVDA / 000660.KS
    name        TEXT NOT NULL,
    market      TEXT NOT NULL,             -- A | HK | US | JP | KR | EU
    segment_code TEXT NOT NULL,
    chain_role  TEXT NOT NULL DEFAULT(''), -- e.g. '存储制造' / '设备刻蚀' / '封测'
    products    TEXT NOT NULL DEFAULT(''),
    competitors TEXT NOT NULL DEFAULT(''),
    board_codes TEXT NOT NULL DEFAULT(''),
    notes       TEXT
);

-- 公司 ↔ 指标关联（这是"如果DDR5涨3个月谁受益/谁受损"的数据基础）
CREATE TABLE IF NOT EXISTS semi_company_indicators (
    company_code   TEXT NOT NULL,
    indicator_code TEXT NOT NULL,
    linkage        TEXT NOT NULL,          -- beneficiary | cost_bearer | exposure | benchmark
    sensitivity    REAL NOT NULL DEFAULT(0.5),   -- 0~1
    rationale      TEXT NOT NULL DEFAULT(''),
    PRIMARY KEY (company_code, indicator_code)
);

-- 现货价格快照（TrendForce 现货价无历史，必须自己累积）
CREATE TABLE IF NOT EXISTS semi_prices (
    item        TEXT NOT NULL,             -- 'DDR5 16Gb (2Gx8) 4800/5600'
    category    TEXT NOT NULL,             -- dram | nand | module | gddr | lpddr
    high        REAL,
    low         REAL,
    avg         REAL,
    change_pct  REAL,
    currency    TEXT NOT NULL DEFAULT('USD'),
    quote_time  TEXT NOT NULL,             -- 页面自带的 Last Update
    source_url  TEXT NOT NULL DEFAULT(''),
    retrieved_at TEXT NOT NULL,
    PRIMARY KEY (item, quote_time)
);
CREATE INDEX IF NOT EXISTS idx_price_cat ON semi_prices(category, quote_time);

-- 新闻
CREATE TABLE IF NOT EXISTS semi_news (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL DEFAULT(''),
    url         TEXT NOT NULL DEFAULT(''),
    published_at TEXT NOT NULL,
    source_name TEXT NOT NULL DEFAULT(''),
    tier        TEXT NOT NULL DEFAULT('industry_press'),
    tags        TEXT NOT NULL DEFAULT(''),
    entities    TEXT NOT NULL DEFAULT(''),
    relevance   REAL NOT NULL DEFAULT(0.0)
);
CREATE INDEX IF NOT EXISTS idx_news_pub ON semi_news(published_at);

-- 源健康（每源独立降级，绝不因单源失败而中断整体）
CREATE TABLE IF NOT EXISTS semi_source_status (
    source_name         TEXT PRIMARY KEY,
    last_ok_at          TEXT,
    last_error          TEXT NOT NULL DEFAULT(''),
    consecutive_failures INTEGER NOT NULL DEFAULT(0),
    last_duration_ms    INTEGER NOT NULL DEFAULT(0),
    obs_count           INTEGER NOT NULL DEFAULT(0)
);

-- 日报
CREATE TABLE IF NOT EXISTS semi_reports (
    report_date TEXT PRIMARY KEY,
    markdown    TEXT NOT NULL DEFAULT(''),
    sections_json TEXT NOT NULL DEFAULT('[]'),
    generated_at TEXT NOT NULL
);

-- 采集批次
CREATE TABLE IF NOT EXISTS semi_collection_runs (
    run_id     TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status     TEXT NOT NULL DEFAULT('running'),
    summary_json TEXT NOT NULL DEFAULT('{}')
);
```

**幂等性**：`semi_observations` 与 `semi_prices` 用 `INSERT OR REPLACE`，主键含 period/quote_time → 重跑同一期不会产生重复行。

---

## 二、采集器层

### 基类 `for_a/semi/sources/base.py`

```python
@dataclass(slots=True)
class CollectResult:
    """单个采集器的产出信封。"""
    source_name: str
    tier: str
    ok: bool
    observations: List[SemiObservation] = field(default_factory=list)
    prices: List[SemiPrice] = field(default_factory=list)
    news: List[SemiNews] = field(default_factory=list)
    records: List[dict] = field(default_factory=list)   # 公司/板块等非时序实体
    error: str = ""
    duration_ms: int = 0


class SemiSource(abc.ABC):
    """产业数据采集器基类。

    约定：
    * 单源失败不得抛出到调度层 —— 失败包成 CollectResult(ok=False, error=...)
    * 每个方法只做「取数 + 归一化」，不做落库（落库由 collector 层统一做）
    * 主机/镜像从配置读，代码里不写死域名
    """
    name: str = "semi"
    tier: str = "proxy"

    @abc.abstractmethod
    def collect(self, ctx: CollectContext) -> CollectResult: ...

    def close(self) -> None: ...
```

### 镜像降级机制

`CollectContext` 持有 `http: HttpClient`（复用现有 `for_a/http.py`，自带重试/退避/按域限流）+ `host_map: Dict[str, List[str]]`。

例：`host_map["push2"] = ["push2test.eastmoney.com", "push2.eastmoney.com"]` → 依次尝试，首个成功即用；全失败则返回 `ok=False`，**不影响其它源**。

### 各采集器职责

| 采集器 | 端点 | 产出 | 关键坑 |
|---|---|---|---|
| `TrendForceSpot` | `/price/dram/dram_spot`、`/price/flash/flash_spot` | `semi_prices` | ⭐ 所有 `/price/*` 返回**同一个 SPA 页**含全部表格 → 必须**按表头关键词**（"Session Average" / "Weekly High"）定位表格，不能按 URL 猜；单位未在 HTML 声明 → 按表记录 currency 并标 `unit_basis_suspect` |
| `TrendForceNews` | `/presscenter/news?page=N` + 文章页 | `semi_news` + 可选 observations | 正文含真实数字（+24.5% QoQ / US$192.6B / 合约价 +10-15% / CSP capex $1.46T）；量级存疑 → 存 `raw_text` + `flags` |
| `WstsForecast` | 新闻页 → 官方 PDF (`pdftotext -layout`) | observations(`period_type='forecast'`) | 网页表格是 PNG，必须走 PDF；`pdftotext` 不存在则回退 `pypdf`；**预测绝不与实际混序列** |
| `EastmoneyFundamentals` | `datacenter-web` `RPT_LICO_FN_CPD` + `RPT_F10_FINANCE_G*` | observations | 已验证 `XSMLL`=毛利率、`WEIGHTAVG_ROE`、`CONSTRUCT_LONG_ASSET`=capex、`INVENTORY`=存货 |
| `EastmoneyValuation` | `RPT_VALUEANALYSIS_DET` | observations（PE/PB/PS 日频） | 361 个交易日，是估值分位的基础 |
| `EastmoneySector` | `push2` `clist` + `kline` | 板块行情 + 成分股截面 | **字段语义随端点变**（f104/f105 仅板块列表有效；f46/f48/f49 仅成分股有效）→ 映射表按端点分开 |
| `EastmoneyNews` | `newsapi` 快讯 + `search-api-web` 关键词 | `semi_news` | RSS 全不可用，只能走 JSON/JSONP；搜索 `param` 需 URL-encode |
| `ThsSector` | `q.10jqka.com.cn/thshy/` | 板块净流入亿元 + 涨跌家数 | 唯一免费资金流 |
| `StatsGovMonthly` | `stats.gov.cn/sj/zxfb/` 文章页 | observations（集成电路产量） | `data.stats.gov.cn/easyquery` 403，只能解析静态文章 |

复用现有：`TencentSource` / `SinaSource` / `CninfoSource`（公司快照与公告，不重写）。

### 原始报文留存

每个采集器的 `collect()` 可选 `capture_dir` 参数，把原始响应写成 `for_a/semi/fixtures/<源>_<时间戳>.txt`。**同时**在实现时把真实报文固化为测试常量（沿用现有 `tests/test_parsers.py` 的做法），保证离线可测。

---

## 三、产业链种子数据（`for_a/semi/taxonomy.py`）

按用户分段预置，用模块级常量而非数据库硬编码，方便 review：

**环节（`semi_segments`）**
- `material` 上游原材料与基础设施 → 子：`wafer` 硅片、`photoresist` 光刻胶、`gas` 电子特气、`target` 靶材、`mask` 掩膜版、`chemical` 化学品
- `equipment` 中游半导体设备 → `litho` 光刻、`etch` 刻蚀、`deposition` 薄膜沉积、`clean` 清洗、`metrology` 量测检测、`packaging_eq` 封装设备
- `foundry` 核心制造 → `logic_foundry` 晶圆代工、`memory_mfg` 存储制造、`idm` IDM
- `design` 下游设计与封测 → `cpu_gpu` CPU/GPU、`ai_asic` AI ASIC、`hbm` HBM、`dram` DRAM、`nand` NAND、`adv_package` 先进封装、`osat` 封测
- `demand` 终端需求 → `ai_dc` AI数据中心、`server` 服务器、`pc` PC、`mobile` 手机、`auto` 汽车、`industrial` 工业控制、`consumer` 消费电子

**指标（`semi_indicators`）**——每条都带 tier 与 source_url：

| 指标码 | 含义 | tier | 源 |
|---|---|---|---|
| `wsts.total.market` | 全球半导体市场规模 | official | WSTS PDF（forecast） |
| `wsts.memory.market` | 存储市场规模 | official | WSTS PDF（forecast） |
| `wsts.logic.market` | 逻辑市场规模 | official | WSTS PDF（forecast） |
| `wsts.analog.market` / `wsts.discrete.market` / `wsts.opto.market` | 其他品类 | official | WSTS PDF |
| `price.dram.ddr5_16gb_spot` | DDR5 16Gb 现货均价 | spot_quote | TrendForce |
| `price.dram.ddr4_16gb_spot` / `ddr4_8gb` / `ddr3_4gb` | DDR4/DDR3 现货 | spot_quote | TrendForce |
| `price.dram.module_ddr5_8gb` | DDR5 8GB SO-DIMM 现货 | spot_quote | TrendForce |
| `price.nand.slc_2gb` / `mlc_64gb` / `nand_128gb` / `nand_64gb` / `nand_32gb` | NAND 现货 | spot_quote | TrendForce |
| `price.gddr6_8gb` | GDDR6 现货 | spot_quote | TrendForce |
| `price.dram.contract` | **DRAM 合约价** | **unavailable** | 付费墙 |
| `price.hbm.quote` | **HBM 报价** | **unavailable** | 付费墙 |
| `price.foundry.wafer` | **晶圆代工价格** | **unavailable** | 付费墙 |
| `price.adv_package` | **先进封装报价** | **unavailable** | 付费墙 |
| `sector.semi.index` | 半导体板块指数 | proxy | push2 kline |
| `sector.semi.capital_flow` | 板块净流入 | proxy | 同花顺 |
| `sector.semi.revenue_yoy` | 板块营收同比 | proxy | 东财成分股截面 |
| `sector.semi.gross_margin` | 板块平均毛利率 | proxy | 东财成分股截面 |
| `sector.semi.pe_ttm` | 板块 PE_TTM | proxy | 东财估值 |
| `sector.semi.pe_percentile` | 板块 PE 历史分位 | proxy | 派生 |
| `stats.ic_output` | 月度集成电路产量(亿块) | official | 统计局 |
| `stats.elec_industry_growth` | 电子设备制造业增加值% | official | 统计局 |
| `equip.billings` | **半导体设备销售额** | **unavailable** | SEMI 403 |

**公司映射（`semi_companies` + `semi_company_indicators`）**——全球视角，但 `linkage` 只对有真实传导逻辑的配对：

| 环节 | 公司 | linkage 示例 |
|---|---|---|
| 存储制造 | SK海力士(KRX 000660)、美光(NASDAQ MU)、三星(005930.KS)、兆易创新(603986.SH) | `price.dram.ddr5_16gb_spot` → beneficiary, sensitivity 0.9 |
| 存储制造 | 长江存储(非上市)、长鑫存储(非上市) | notes 标注「未上市，仅作产能信号」 |
| AI 芯片 | 英伟达(NVDA)、AMD、博通(AVGO)、寒武纪(688256.SH) | `demand.ai_dc` → beneficiary 0.8 |
| 晶圆代工 | 台积电(TSM/2330.TW)、中芯国际(688981.SH)、华虹(1347.HK) | `wsts.logic.market` → exposure 0.6 |
| 设备 | ASML(ASML)、北方华创(002371.SH)、中微公司(688012.SH)、拓荆科技(688072.SH) | `stats.elec_industry_growth` → exposure 0.6 |
| 材料 | 沪硅产业(688126.SH)、立昂微(605358.SH)、安集科技(688019.SH)、江丰电子(300666.SH) | `wsts.total.market` → exposure 0.5 |
| 先进封装 | 日月光(3711.TW)、长电科技(600584.SH)、通富微电(002156.SH) | `demand.ai_dc` → beneficiary 0.6 |
| 硅片 | 沪硅产业、立昂微 | `price.silicon_wafer` → beneficiary（该指标 unavailable 则说明不可得） |

> `sensitivity` 是**声明式的主观评级**，不是计算结果。看板上必须标为「人工标注」，不能伪装成模型输出。

---

## 四、规则与告警（`for_a/semi/rules/`）

沿用 `for_a/rules/base.py` 的 `Rule`/`AnnouncementRule` 模式，但产业级规则没有单一 `Quote`，所以直接构造 `Alert`。

**规则清单**

| 规则名 | 触发条件 | level |
|---|---|---|
| `semi_price_trend` | 现货价代理指标连续 N 期同向变动（N 默认 3），阈值 ±2% | warning |
| `semi_price_spike` | 单期变动绝对值 > 8% | critical |
| `semi_valuation_extreme` | 板块 PE_TTM 处于自身 361 日分位 > 90% 或 < 10% | warning |
| `semi_profit_deterioration` | 板块营收同比或毛利率同比恶化 > 5pct | warning |
| `semi_capital_outflow` | 板块单日净流出 < -50 亿元 | warning |
| `semi_source_failure` | 某源 `consecutive_failures` ≥ 3 | warning |
| `semi_news_keyword` | 新闻命中半导体关键词 + 影响方向 | info |

**去重键**——复用 `watch.py` 的 `_alert_key` 模式，新增分支：

```python
if alert.rule == "semi_price_trend":
    return f"semi_price_trend:{alert.code}:{alert.payload.get('indicator')}:{alert.payload.get('streak')}"
if alert.rule == "semi_price_spike":
    return f"semi_price_spike:{alert.code}:{alert.payload.get('indicator')}:{alert.payload.get('period')}"
if alert.rule == "semi_valuation_extreme":
    return f"semi_valuation_extreme:{alert.code}:{alert.payload.get('percentile_side')}"
if alert.rule in ("semi_profit_deterioration", "semi_capital_outflow"):
    return f"{alert.rule}:{alert.code}:{alert.payload.get('period')}"
if alert.rule == "semi_source_failure":
    return f"semi_source_failure:{alert.code}:{alert.payload.get('source')}"
```

`code` 字段复用为「指标码/板块码」，`name` 为人类可读名。

**告警出口**：直接复用 `for_a/alerts/` 的 `build_alerters(config.alerts)`，产出的 `Alert` 直接送 `send()` → 控制台/飞书/钉钉/企微全部免费复用，零改动。

---

## 五、日报（`for_a/semi/report.py`）

`semi_reports.markdown` + `sections_json`。章节顺序：

1. **周期定位** —— 各环节景气度指标一览 + 方向判断
2. **价格监控** —— 现货价代理指标表（当前值、涨跌%、连续期数、**序列长度**）
3. **传导映射** —— 哪些指标变了 → 受益/受损公司对照
4. **估值与盈利** —— 板块估值分位、盈利同比、成分股异动
5. **产业新闻** —— 命中关键词且高相关度的条目（带原始来源链接）
6. **数据质量** —— 各源健康状况、本次覆盖的指标数、**不可得指标清单**（付费墙项）

第 6 节是刻意设计的：日报必须自己声明「DRAM 合约价、HBM 报价、晶圆代工价格本期不可得」，避免用户误以为数据完整。

---

## 六、Web 看板（`for_a/semi/web/`）

### 技术选型：**FastAPI + Jinja2 服务端渲染 + 单文件原生 JS**

理由：
- 无 npm/webpack（沙箱无构建链），不能上 SPA 框架
- 沙箱出网受限，**不能依赖 CDN** → 资产必须自包含
- 单用户本地工具，不需要 SPA 的路由/状态管理复杂度
- 服务端渲染让"数据质量徽章"这类信息直接落到 HTML，不需要前端二次拼装

### 路由表

| 方法 | 路径 | 类型 | 说明 |
|---|---|---|---|
| GET | `/` | HTML | 仪表盘首页（4 个 Tab 容器） |
| GET | `/price` | HTML | Tab：产品价格监控 |
| GET | `/chain` | HTML | Tab：产业链映射 |
| GET | `/alerts` | HTML | Tab：异常预警 |
| GET | `/report` | HTML | Tab：日报 |
| GET | `/company/{code}` | HTML | 公司档案详情 |
| GET | `/api/segments` | JSON | 产业链环节树 |
| GET | `/api/indicators` | JSON | 指标定义 + 最新值 + 覆盖度 |
| GET | `/api/observations/{code}` | JSON | 指标时间序列（含 tier/coverage） |
| GET | `/api/prices` | JSON | 现货价快照 + 自建序列 |
| GET | `/api/prices/linkage` | JSON | **受益/受损对照**（核心查询） |
| GET | `/api/sectors` | JSON | 板块行情 + 估值分位 |
| GET | `/api/companies` | JSON | 公司列表（可按 segment 过滤） |
| GET | `/api/companies/{code}` | JSON | 公司档案 |
| GET | `/api/news` | JSON | 新闻（可按 tag/时间过滤） |
| GET | `/api/alerts` | JSON | 近期告警 |
| GET | `/api/reports` / `/api/reports/{date}` | JSON | 日报 |
| GET | `/api/health` | JSON | 各源健康状况 |
| POST | `/api/refresh` | JSON | 触发一次采集（异步，立即返回 run_id） |

**数据来源**：看板**只读数据库快照**（不实时抓取）。刷新走 CLI `for-a semi refresh` 或 `POST /api/refresh`。理由：避免每次翻页都打一堆外部接口导致被限流，也让"序列长度/最后更新时间"有意义。

**绑定**：`127.0.0.1`，默认端口 8848，`--host/--port` 可覆盖。

### 关键查询：受益/受损对照

```sql
-- 某指标近期变动 → 哪些公司受益/受损
SELECT c.code, c.name, c.market, c.segment_code, ci.linkage,
       ci.sensitivity, ci.rationale,
       o.value_num AS current_value, o.period, o.tier,
       q.price, q.change_pct, q.pe, q.pb
FROM semi_company_indicators ci
JOIN semi_companies c ON c.code = ci.company_code
LEFT JOIN semi_observations o
       ON o.indicator_code = ci.indicator_code
      AND o.period_type = 'actual'
JOIN (
    SELECT indicator_code, MAX(period) AS period
    FROM semi_observations GROUP BY indicator_code
) latest ON latest.indicator_code = ci.indicator_code
LEFT JOIN semi_company_quotes q ON q.code = c.code
WHERE ci.indicator_code = ?
ORDER BY ci.linkage, ci.sensitivity DESC;
```

### 数据质量可视化（贯穿全站）

每个指标行固定显示：
- **tier 徽章**：`官方` / `行业媒体` / `现货报价` / `代理推导` / `不可得`
- **覆盖度**：`序列 12 期 · 覆盖 2026-01 至今`
- **来源链接** + **采集时间**
- `forecast` 标签单独样式（斜体/虚线边框），与实际值视觉区分
- 顶部固定一条**源健康条**：每个源 绿/黄/红 + 失败次数

配色用纯 CSS 变量，无外部字体；CJK 字体栈 `"PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif`。

---

## 七、CLI 集成

按现有 `build_parser()` 模式新增：

```python
    semi = sub.add_parser("semi", help="半导体产业情报")
    semi_sub = semi.add_subparsers(dest="semi_command", required=True)

    s_refresh = semi_sub.add_parser("refresh", help="采集一轮产业数据")
    s_refresh.add_argument("--config", help="配置文件路径（YAML）")
    s_refresh.add_argument("--sources", help="只跑指定源，逗号分隔")
    s_refresh.add_argument("--timeout", type=float, default=15.0)
    s_refresh.set_defaults(func=cmd_semi_refresh)

    s_chain = semi_sub.add_parser("chain", help="打印产业链全景与公司映射")
    s_chain.add_argument("--config")
    s_chain.add_argument("--segment", help="只看某个环节")
    s_chain.set_defaults(func=cmd_semi_chain)

    s_report = semi_sub.add_parser("report", help="生成/查看日报")
    s_report.add_argument("--config")
    s_report.add_argument("--date", help="YYYY-MM-DD，默认今天")
    s_report.add_argument("--no-save", action="store_true")
    s_report.set_defaults(func=cmd_semi_report)

    s_serve = semi_sub.add_parser("serve", help="启动 Web 看板")
    s_serve.add_argument("--config")
    s_serve.add_argument("--host", default="127.0.0.1")
    s_serve.add_argument("--port", type=int, default=8848)
    s_serve.set_defaults(func=cmd_semi_serve)
```

处理函数签名统一 `def cmd_semi_xxx(args: argparse.Namespace) -> int`，返回 0/1/2。顶部 docstring 追加：

```
    for-a semi refresh --config config.yaml     # 采集一轮产业数据
    for-a semi chain                            # 产业链全景
    for-a semi report                           # 生成日报
    for-a semi serve                            # 启动看板
```

`cmd_semi_refresh` 输出每个源的耗时/产出数/状态表格（沿用现有 `f"{x:<12}{y:>10}"` 风格）。

---

## 八、配置扩展

`for_a/config.py` 追加：

```python
@dataclass
class SemiHostsConfig:
    """产业数据源主机（支持镜像降级，第一个可用即用）。"""
    push2: List[str] = field(default_factory=lambda: [
        "push2test.eastmoney.com", "push2.eastmoney.com",
    ])
    datacenter: List[str] = field(default_factory=lambda: ["datacenter-web.eastmoney.com"])
    trendforce: List[str] = field(default_factory=lambda: ["www.trendforce.com"])
    wsts: List[str] = field(default_factory=lambda: ["www.wsts.org"])
    ths: List[str] = field(default_factory=lambda: ["d.10jqka.com.cn", "q.10jqka.com.cn"])
    stats_gov: List[str] = field(default_factory=lambda: ["www.stats.gov.cn"])


@dataclass
class SemiRuleConfig:
    enabled: bool = True
    price_trend_streak: int = 3      # 连续期数
    price_trend_threshold_pct: float = 2.0
    price_spike_threshold_pct: float = 8.0
    valuation_percentile: float = 90.0
    capital_outflow_yi: float = -50.0
    source_failure_count: int = 3
    level: str = "warning"


@dataclass
class SemiConfig:
    enabled: bool = True
    hosts: SemiHostsConfig = field(default_factory=SemiHostsConfig)
    rules: SemiRuleConfig = field(default_factory=SemiRuleConfig)
    refresh_interval_seconds: int = 3600
    store_prices: bool = True         # 是否累积现货价历史
    report_dir: str = ""              # 留空则只存数据库
    web_host: str = "127.0.0.1"
    web_port: int = 8848
```

`Config` 增加 `semi: SemiConfig = field(default_factory=SemiConfig)`，并在 `from_dict()` 里按白名单过滤模式解析（照现有 `RulesConfig` 写法）。`config.example.yaml` 追加 `semi:` 块。

---

## 九、实施顺序（每阶段可独立验证）

**Phase 1 — 骨架与 Schema**
`for_a/semi/{__init__,models,storage,taxonomy}.py` + `SemiStorage` 建表 + 种子数据导入
✅ 验证：`python -c "from for_a.semi.storage import SemiStorage; ..."` 建表成功；`for-a semi chain` 能打印出产业链树（数据来自种子，不联网）

**Phase 2 — 采集器**
`for_a/semi/sources/` 全部 + `for_a/semi/collector.py`（调度 + 落库 + 源健康）
✅ 验证：`for-a semi refresh` 打印每个源的状态表；SQLite 里 `semi_observations` / `semi_prices` / `semi_source_status` 有数据；单源失败不影响其它源（用 `push2` 主机名改成无效值验证）

**Phase 3 — 规则与日报**
`for_a/semi/rules/` + `for_a/semi/report.py` + `_alert_key` 分支
✅ 验证：`for-a semi report` 生成 markdown 并落库；构造连续 3 期上涨的假数据能触发 `semi_price_trend` 且**只推一次**

**Phase 4 — Web 看板**
`for_a/semi/web/` 全部 + `cmd_semi_serve`
✅ 验证：`for-a semi serve` 起服务，`curl` 各 API 返回 JSON；4 个 Tab 页面渲染正常；受益/受损表有数据

**Phase 5 — 测试与文档**
`tests/test_semi_*.py` + README 扩展段 + `requirements.txt`/`pyproject.toml` 依赖
✅ 验证：`python -m pytest -q` 全绿（含原有 33 个测试不回归）

---

## 十、测试策略（全程离线，沿用现有约定）

| 测试文件 | 覆盖 |
|---|---|
| `tests/test_semi_taxonomy.py` | 环节/指标/公司种子数据完整性、每个指标都有 tier 与 source_url、unavailable 指标有明确说明 |
| `tests/test_semi_storage.py` | 建表、UPSERT 幂等（重复写同一期不产生重复行）、分页查询 |
| `tests/test_semi_parsers.py` | **用真实报文常量**解析：TrendForce 现货表定位（多表同页）、东财 `RPT_*` JSON、WSTS PDF 文本、快讯 JSONP。含 TrendForce「按表头定位而非 URL」和「单位存疑标 flag」的断言 |
| `tests/test_semi_rules.py` | 连续 N 期触发、只推一次（去重键幂等）、阈值边界 |
| `tests/test_semi_linkage.py` | 受益/受损 SQL 正确性：构造 linkage 三种类型，断言排序与 sensitivity |
| `tests/test_semi_report.py` | 日报 6 个章节齐备、含「不可得指标清单」 |
| `tests/test_semi_web.py` | FastAPI `TestClient`：各 API 返回 200 + 关键字段；页面含 tier 徽章与覆盖度 |

离线测试的关键手法（沿用 `tests/test_parsers.py`）：把真实响应报文固化为模块级常量，用假的 `HttpClient` 注入。

---

## 十一、明确不做（及原因）

| 不做 | 原因 |
|---|---|
| 装 AkShare | 它是爬虫聚合层、源站改版即失效；本计划直接调 JSON 端点更可靠且可测。若以后需要，可作为**可选适配器**单独加进 `for_a/semi/sources/akshare_adapter.py`，只覆盖它独有的数据（如集成电路产量历史），不动主干 |
| 抓 SIA/SEMI/Omdia/Gartner | 全部 403 WAF |
| 抓 TrendForce 历史价格 | 403 付费墙 |
| 任何 RSS 聚合 | 沙箱内全部 SSL 失败，财联社 API 已下线 |
| 抓 xueqiu / 雪球 | 反爬 |
| 自动生成买卖建议 | 超出工具定位；系统只做研究依据 |
| 前端框架 / CDN 资源 | 无构建链、出网受限 |

---

## 十二、风险与诚实边界

1. **现货价历史从零开始。** 上线第一天的序列只有 1 期。看板必须显示 `序列 N 期`，否则用户会误判趋势。**这是本系统最需要时间积累的部分。**
2. **合约价、HBM 报价、晶圆代工价格永远不可得**（免费范围内）。页面上显示为「不可得」而非空。
3. **全球市场规模只有半年一次的预测**，没有月度实际值。想做月度趋势，需自己持续抓 TrendForce 新闻里的季度营收数字来近似。
4. **A股成分股盈利数据是"代理指标"**，代表不了台积电/SK海力士的真实经营情况。板块整体 PE/毛利率受样本构成影响很大。
5. **TrendForce 新闻里的量级需人工复核**（如 $192.6B 季度 DRAM 营收与 $1.8T 年度市场矛盾）。系统存原文 + flag，但**仍需人工判断**。
6. **无月度量价结合的自动结论**——用户强调的「价格与销量分开看」必须靠人读看板完成，系统不自动下判断。
7. 本沙箱内 `push2` 被阻断，真实部署环境正常。镜像列表已处理这一差异。

---

## 验证方式（端到端）

```bash
# 0) 依赖
pip install -r requirements.txt          # 含 fastapi/uvicorn/jinja2

# 1) 原有测试不回归
python -m pytest -q                      # 33 个原有测试 + 新增测试全绿

# 2) 采集一轮（真实网络）
python -m for_a semi refresh --config config.yaml
# 期望：每个源一行状态、耗时、产出数；失败源标红但不中断

# 3) 落库检查
sqlite3 for_a.db "select tier, count(*) from semi_observations group by tier;"
sqlite3 for_a.db "select category, count(*) from semi_prices group by category;"

# 4) 产业链与映射
python -m for_a semi chain --config config.yaml

# 5) 日报
python -m for_a semi report --config config.yaml

# 6) 看板
python -m for_a semi serve --config config.yaml --port 8848 &
curl -s localhost:8848/api/health | python -m json.tool
curl -s "localhost:8848/api/prices/linkage?indicator=price.dram.ddr5_16gb_spot" | python -m json.tool
# 浏览器打开 http://127.0.0.1:8848/ 走完 4 个 Tab
```

---

## 附：新增文件清单

```
for_a/semi/__init__.py
for_a/semi/models.py
for_a/semi/taxonomy.py
for_a/semi/storage.py
for_a/semi/collector.py
for_a/semi/report.py
for_a/semi/sources/__init__.py
for_a/semi/sources/base.py
for_a/semi/sources/trendforce_spot.py
for_a/semi/sources/trendforce_news.py
for_a/semi/sources/wsts.py
for_a/semi/sources/eastmoney.py
for_a/semi/sources/news.py
for_a/semi/sources/ths_sector.py
for_a/semi/sources/stats_gov.py
for_a/semi/rules/__init__.py
for_a/semi/rules/base.py
for_a/semi/rules/price.py
for_a/semi/rules/sector.py
for_a/semi/rules/source_health.py
for_a/semi/web/__init__.py
for_a/semi/web/app.py
for_a/semi/web/templates/base.html
for_a/semi/web/templates/dashboard.html
for_a/semi/web/templates/company.html
for_a/semi/web/static/style.css
for_a/semi/web/static/app.js
tests/test_semi_taxonomy.py
tests/test_semi_storage.py
tests/test_semi_parsers.py
tests/test_semi_rules.py
tests/test_semi_linkage.py
tests/test_semi_report.py
tests/test_semi_web.py
```

**需修改的现有文件**：`for_a/config.py`（加 SemiConfig）、`for_a/cli.py`（加 semi 子命令）、`for_a/watch.py`（`_alert_key` 加分支）、`config.example.yaml`（加 semi 块）、`requirements.txt` + `pyproject.toml`（加 fastapi/uvicorn/jinja2）、`README.md`（扩展章节）。
