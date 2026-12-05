"""产业链全景、指标定义与公司映射的种子数据。

这些常量是「人工整理的产业事实」，不是采集结果：
环节划分、指标口径、谁受益谁受损的传导关系都由人定义，
采集器只负责给指标填上观测值。放在代码里而不是数据库里，便于 review 与 diff。

关键约定：
* 每个指标都必须写明 ``tier`` 与 ``source_url``，否则使用者无法判断可信度；
* 免费数据拿不到的（DRAM 合约价、HBM 报价、晶圆代工价格等）显式标成
  ``unavailable`` 并写明原因，绝不编造估算值；
* ``sensitivity`` 是主观评级，界面上必须标为人工标注。
"""

from __future__ import annotations

from typing import Dict, List, Tuple

from .models import (
    LINKAGE_BENCHMARK,
    LINKAGE_BENEFICIARY,
    LINKAGE_COST_BEARER,
    LINKAGE_EXPOSURE,
    TIER_INDUSTRY_PRESS,
    TIER_OFFICIAL,
    TIER_PROXY,
    TIER_SPOT_QUOTE,
    TIER_UNAVAILABLE,
    Company,
    CompanyIndicatorLink,
    Indicator,
    Segment,
)

# ---------------------------------------------------------------- 产业链环节

#: 五个一级环节及其子环节。code 用点号表示层级。
SEGMENTS: List[Segment] = [
    Segment("material", "上游原材料与基础设施", 1, None, 1, "晶圆制造的基础材料国产替代逻辑所在"),
    Segment("wafer", "硅片", 2, "material", 1, "12 英寸硅片是先进制程的底座"),
    Segment("photoresist", "光刻胶", 2, "material", 2, "KrF/ArF 光刻胶"),
    Segment("gas", "电子特气", 2, "material", 3, ""),
    Segment("target", "靶材", 2, "material", 4, ""),
    Segment("mask", "掩膜版", 2, "material", 5, ""),
    Segment("chemical", "湿电子化学品", 2, "material", 6, ""),
    Segment("equipment", "中游半导体设备", 1, None, 2, "资本开支最直接的承接环节"),
    Segment("litho", "光刻设备", 2, "equipment", 1, "ASML 为全球标杆"),
    Segment("etch", "刻蚀设备", 2, "equipment", 2, "3D NAND 堆叠层数上升带动需求"),
    Segment("deposition", "薄膜沉积设备", 2, "equipment", 3, ""),
    Segment("clean", "清洗设备", 2, "equipment", 4, ""),
    Segment("metrology", "量测与检测设备", 2, "equipment", 5, ""),
    Segment("packaging_eq", "封装设备", 2, "equipment", 6, ""),
    Segment("foundry", "核心制造", 1, None, 3, "资本开支与技术升级的主战场"),
    Segment("logic_foundry", "晶圆代工", 2, "foundry", 1, "先进制程产能是瓶颈"),
    Segment("memory_mfg", "存储芯片制造", 2, "foundry", 2, "强周期，HBM/DRAM/NAND 分化"),
    Segment("idm", "IDM 整合制造", 2, "foundry", 3, "自建产线自有产品"),
    Segment("design", "下游芯片设计与封测", 1, None, 4, ""),
    Segment("cpu_gpu", "CPU / GPU", 2, "design", 1, ""),
    Segment("ai_asic", "AI ASIC", 2, "design", 2, "云厂商自研芯片是英伟达之外的重要增量"),
    Segment("hbm", "HBM 高带宽内存", 2, "design", 3, "AI 算力的核心瓶颈"),
    Segment("dram", "DRAM", 2, "design", 4, ""),
    Segment("nand", "NAND Flash", 2, "design", 5, ""),
    Segment("adv_package", "先进封装", 2, "design", 6, "CoWoS 等产能是 AI 链最紧的一环"),
    Segment("osat", "封装测试", 2, "design", 7, ""),
    Segment("demand", "终端需求", 1, None, 5, "需求源头"),
    Segment("ai_dc", "AI 数据中心", 2, "demand", 1, "当前最强的需求拉动"),
    Segment("server", "服务器", 2, "demand", 2, ""),
    Segment("pc", "PC", 2, "demand", 3, ""),
    Segment("mobile", "智能手机", 2, "demand", 4, ""),
    Segment("auto", "汽车", 2, "demand", 5, "车规芯片认证周期长、粘性强"),
    Segment("industrial", "工业控制", 2, "demand", 6, ""),
    Segment("consumer", "消费电子", 2, "demand", 7, ""),
]

# ---------------------------------------------------------------- 指标定义

_WSTS_PDF = (
    "https://www.wsts.org/esraCMS/extension/media/f/WST/7884/"
    "WSTS-Autumn-FC-Release-2026-12-01-draft.pdf"
)
_TF_SPOT_DRAM = "https://www.trendforce.com/price/dram/dram_spot"
_TF_SPOT_FLASH = "https://www.trendforce.com/price/flash/flash_spot"
_TF_NEWS = "https://www.trendforce.com/presscenter/news"
_DC_MAIN = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_PUSH2 = "https://push2test.eastmoney.com/api/qt"
_THS_SECTOR = "https://q.10jqka.com.cn/thshy/"
_STATS = "https://www.stats.gov.cn/sj/zxfb/"

#: 指标定义。``tier`` 决定权威等级，``source_url`` 是使用者能自己去核的入口。
INDICATORS: List[Indicator] = [
    # ---- WSTS 全球市场规模（半年一次预测，不是月度实际值）----
    Indicator("wsts.total.market", "全球半导体市场规模", "foundry", "全部品类",
              "US$M", "currency", TIER_OFFICIAL, "WSTS", _WSTS_PDF, "半年",
              notes="WSTS 春秋两次预测。属预测值，不能当作已实现收入"),
    Indicator("wsts.memory.market", "全球存储市场规模", "memory_mfg", "Memory",
              "US$M", "currency", TIER_OFFICIAL, "WSTS", _WSTS_PDF, "半年",
              notes="预测值；记忆中含 DRAM+NAND+HBM 等，口径以 PDF 为准"),
    Indicator("wsts.logic.market", "全球逻辑芯片市场规模", "logic_foundry", "Logic",
              "US$M", "currency", TIER_OFFICIAL, "WSTS", _WSTS_PDF, "半年", notes="预测值"),
    Indicator("wsts.micro.market", "全球微处理器市场规模", "cpu_gpu", "Micro",
              "US$M", "currency", TIER_OFFICIAL, "WSTS", _WSTS_PDF, "半年", notes="预测值"),
    Indicator("wsts.analog.market", "全球模拟芯片市场规模", "design", "Analog",
              "US$M", "currency", TIER_OFFICIAL, "WSTS", _WSTS_PDF, "半年", notes="预测值"),
    Indicator("wsts.discrete.market", "全球分立器件市场规模", "design", "Discrete",
              "US$M", "currency", TIER_OFFICIAL, "WSTS", _WSTS_PDF, "半年", notes="预测值"),
    Indicator("wsts.opto.market", "全球光电子市场规模", "design", "Optoelectronics",
              "US$M", "currency", TIER_OFFICIAL, "WSTS", _WSTS_PDF, "半年", notes="预测值"),
    Indicator("wsts.sensor.market", "全球传感器市场规模", "design", "Sensors",
              "US$M", "currency", TIER_OFFICIAL, "WSTS", _WSTS_PDF, "半年", notes="预测值"),

    # ---- TrendForce 现货价（只有当前值，历史需自己累积）----
    Indicator("price.dram.ddr5_16gb_spot", "DDR5 16Gb 现货均价", "dram", "DDR5 16Gb (2Gx8)",
              "USD", "currency", TIER_SPOT_QUOTE, "TrendForce", _TF_SPOT_DRAM, "日",
              notes="现货价，灵敏但易受短期供需扰动；历史序列由本系统自行累积"),
    Indicator("price.dram.ddr5_ett_spot", "DDR5 16Gb eTT 现货均价", "dram", "DDR5 16Gb (2Gx8) eTT",
              "USD", "currency", TIER_SPOT_QUOTE, "TrendForce", _TF_SPOT_DRAM, "日"),
    Indicator("price.dram.ddr4_16gb_spot", "DDR4 16Gb 现货均价", "dram", "DDR4 16Gb (2Gx8) 3200",
              "USD", "currency", TIER_SPOT_QUOTE, "TrendForce", _TF_SPOT_DRAM, "日",
              notes="DDR4 处于停产退坡期，价格波动往往来自供给收缩而非需求"),
    Indicator("price.dram.ddr4_8gb_spot", "DDR4 8Gb 现货均价", "dram", "DDR4 8Gb (1Gx8) 3200",
              "USD", "currency", TIER_SPOT_QUOTE, "TrendForce", _TF_SPOT_DRAM, "日"),
    Indicator("price.dram.ddr3_4gb_spot", "DDR3 4Gb 现货均价", "dram", "DDR3 4Gb 512Mx8",
              "USD", "currency", TIER_SPOT_QUOTE, "TrendForce", _TF_SPOT_DRAM, "日",
              notes="老旧世代价格，波动主要反映清库存节奏"),
    Indicator("price.dram.module_ddr5_8gb_spot", "DDR5 8GB SO-DIMM 现货均价", "dram",
              "DDR5 8GB SO-DIMM", "USD", "currency", TIER_SPOT_QUOTE, "TrendForce",
              _TF_SPOT_DRAM, "日", notes="模组现货价，与颗粒价口径不同"),
    Indicator("price.gddr6_8gb_spot", "GDDR6 8Gb 现货均价", "design", "GDDR6 8Gb",
              "USD", "currency", TIER_SPOT_QUOTE, "TrendForce", _TF_SPOT_DRAM, "日",
              notes="图形内存，与 AI 显卡景气度相关"),
    Indicator("price.nand.slc_2gb_spot", "SLC 2Gb 现货均价", "nand", "SLC 2Gb 256MBx8",
              "USD", "currency", TIER_SPOT_QUOTE, "TrendForce", _TF_SPOT_FLASH, "日"),
    Indicator("price.nand.mlc_64gb_spot", "MLC 64Gb 现货均价", "nand", "MLC 64Gb 8GBx8",
              "USD", "currency", TIER_SPOT_QUOTE, "TrendForce", _TF_SPOT_FLASH, "日"),
    Indicator("price.nand.128gb_spot", "NAND 128Gb MLC 现货均价", "nand", "NAND 128Gb 16Gx8 MLC",
              "USD", "currency", TIER_SPOT_QUOTE, "TrendForce", _TF_SPOT_FLASH, "日"),
    Indicator("price.nand.64gb_spot", "NAND 64Gb MLC 现货均价", "nand", "NAND 64Gb 8Gx8 MLC",
              "USD", "currency", TIER_SPOT_QUOTE, "TrendForce", _TF_SPOT_FLASH, "日"),
    Indicator("price.nand.32gb_spot", "NAND 32Gb MLC 现货均价", "nand", "NAND 32Gb 4Gx8 MLC",
              "USD", "currency", TIER_SPOT_QUOTE, "TrendForce", _TF_SPOT_FLASH, "日"),

    # ---- 免费拿不到的：显式标注，不估算 ----
    Indicator("price.dram.contract", "DRAM 合约价", "dram", "DDR4/DDR5 合约价",
              "USD", "currency", TIER_UNAVAILABLE, "TrendForce（付费墙）", _TF_SPOT_DRAM, "周/月",
              notes="TrendForce 合约价明细在会员墙内（Silver Membership 约 USD 4K/年），免费不可得"),
    Indicator("price.hbm.quote", "HBM 报价与供需", "hbm", "HBM3E / HBM4",
              "USD", "currency", TIER_UNAVAILABLE, "TrendForce（付费墙）", _TF_NEWS, "月/季",
              notes="HBM 报价在付费墙内；免费只能通过新闻稿的定性描述间接了解"),
    Indicator("price.foundry.wafer", "晶圆代工价格", "logic_foundry", "8/12 英寸晶圆",
              "USD", "currency", TIER_UNAVAILABLE, "TrendForce（付费墙）", _TF_NEWS, "月/季",
              notes="代工报价在付费墙内，免费不可得"),
    Indicator("price.adv_package.quote", "先进封装报价", "adv_package", "CoWoS / SoIC 等",
              "USD", "currency", TIER_UNAVAILABLE, "行业研究机构（付费墙）", "", "月/季",
              notes="先进封装报价无免费公开源"),
    Indicator("price.silicon_wafer.12inch", "12 英寸硅片价格", "wafer", "12 英寸硅片",
              "USD", "currency", TIER_UNAVAILABLE, "行业研究机构（付费墙）", "", "月/季",
              notes="硅片价格无免费公开源，只能从上市公司定期报告的文字表述间接了解"),
    Indicator("equip.billings", "全球半导体设备销售额", "equipment", "设备出货额",
              "USD", "currency", TIER_UNAVAILABLE, "SEMI", "https://www.semi.org/", "月/季",
              notes="SEMI 站点对程序访问返回 403，且完整数据需订阅"),

    # ---- 行业新闻里披露的产业数字 ----
    Indicator("industry.dram.quarterly_revenue", "全球 DRAM 季度产业营收", "memory_mfg",
              "DRAM 产业营收", "USD", "currency", TIER_INDUSTRY_PRESS, "TrendForce",
              _TF_NEWS, "季", notes="取自新闻正文。量级需人工复核，见 flags"),
    Indicator("industry.nand.quarterly_revenue", "全球 NAND 季度产业营收", "memory_mfg",
              "NAND 产业营收", "USD", "currency", TIER_INDUSTRY_PRESS, "TrendForce",
              _TF_NEWS, "季", notes="取自新闻正文。量级需人工复核，见 flags"),
    Indicator("industry.csp.capex", "全球头部云厂商资本开支", "ai_dc", "CSP capex",
              "USD", "currency", TIER_INDUSTRY_PRESS, "TrendForce", _TF_NEWS, "季",
              notes="AI 需求的最直接前瞻指标"),
    Indicator("industry.ai_server.shipment_growth", "AI 服务器出货增速", "ai_dc", "AI 服务器",
              "%", "pct", TIER_INDUSTRY_PRESS, "TrendForce", _TF_NEWS, "季", notes="常被下修，需盯修订方向"),

    # ---- A 股板块代理指标 ----
    Indicator("sector.semi.index", "半导体板块指数", "foundry", "东财半导体板块",
              "点", "level", TIER_PROXY, "东方财富", f"{_PUSH2}/stock/kline/get", "日",
              notes="A股口径，无法代表全球半导体景气"),
    Indicator("sector.semi.capital_flow", "半导体板块资金净流入", "foundry", "A股半导体板块",
              "亿元", "currency", TIER_PROXY, "同花顺", _THS_SECTOR, "日",
              notes="唯一免费可得的板块级资金流数据"),
    Indicator("sector.semi.pe_ttm", "半导体板块 PE_TTM", "foundry", "A股半导体板块",
              "倍", "level", TIER_PROXY, "东方财富", _DC_MAIN, "日", notes="按成分股加权的近似口径"),
    Indicator("sector.semi.pb_mrq", "半导体板块 PB_MRQ", "foundry", "A股半导体板块",
              "倍", "level", TIER_PROXY, "东方财富", _DC_MAIN, "日"),
    Indicator("sector.semi.revenue_yoy", "半导体板块营收同比", "foundry", "A股半导体板块",
              "%", "pct", TIER_PROXY, "东方财富", _DC_MAIN, "季",
              notes="由成分股财报汇总，是全球存储周期的代理信号"),
    Indicator("sector.semi.gross_margin", "半导体板块平均毛利率", "foundry", "A股半导体板块",
              "%", "pct", TIER_PROXY, "东方财富", _DC_MAIN, "季", notes="价格传导是否兑现到利润的关键验证点"),
    Indicator("sector.semi.pe_percentile", "半导体板块 PE 历史分位", "foundry", "A股半导体板块",
              "%", "pct", TIER_PROXY, "派生", "", "日",
              notes="由本系统基于近一年日频估值序列计算"),
    Indicator("sector.equipment.revenue_yoy", "半导体设备板块营收同比", "equipment", "A股半导体设备板块",
              "%", "pct", TIER_PROXY, "东方财富", _DC_MAIN, "季", notes="资本开支景气度的代理信号"),
    Indicator("sector.material.revenue_yoy", "半导体材料板块营收同比", "material", "A股半导体材料板块",
              "%", "pct", TIER_PROXY, "东方财富", _DC_MAIN, "季"),
    Indicator("sector.package.revenue_yoy", "先进封装板块营收同比", "adv_package", "A股先进封装概念",
              "%", "pct", TIER_PROXY, "东方财富", _DC_MAIN, "季"),

    # ---- 官方统计 ----
    Indicator("stats.ic_output", "月度集成电路产量", "foundry", "集成电路",
              "亿块", "count", TIER_OFFICIAL, "国家统计局", _STATS, "月",
              notes="中国口径，是全球景气的侧面印证"),
    Indicator("stats.elec_industry_growth", "电子设备制造业增加值同比", "demand", "计算机通信电子设备制造业",
              "%", "pct", TIER_OFFICIAL, "国家统计局", _STATS, "月"),
]

# ---------------------------------------------------------------- 公司档案

COMPANIES: List[Company] = [
    # 存储制造
    Company("000660.KS", "SK海力士", "KR", "hbm", "HBM / 存储制造",
            "HBM3E/HBM4, DDR5, LPDDR5X", "三星, 美光", "",
            "HBM 份额领先，是 AI 存储周期的直接受益标的"),
    Company("MU", "美光科技", "US", "memory_mfg", "存储制造",
            "HBM3E, DDR5, NAND", "三星, SK海力士", "",
            "唯一同时覆盖 HBM/DRAM/NAND 的美股标的"),
    Company("005930.KS", "三星电子", "KR", "dram", "DRAM / NAND 制造",
            "DRAM, NAND, HBM, 晶圆代工", "SK海力士, 美光", "",
            "存储份额第一，但代工业务受先进制程拖累"),
    Company("603986.SH", "兆易创新", "A", "dram", "存储 + MCU 设计",
            "NOR Flash, MCU, 利基型 DRAM", "华邦, 旺宏", "BK0917,BK1137",
            "A 股存储设计代表，弹性大但产品结构偏利基"),
    Company("688041.SH", "海光信息", "A", "cpu_gpu", "CPU 设计",
            "CPU, DCU", "英伟达, 摩尔线程", "BK0917,BK1127"),
    Company("688256.SH", "寒武纪", "A", "ai_asic", "AI 芯片设计",
            "云端 AI 加速卡", "英伟达, 华为海思", "BK0917,BK1127"),
    Company("688981.SH", "中芯国际", "A", "logic_foundry", "晶圆代工",
            "成熟制程代工, 特色工艺", "台积电, 华虹", "BK0917",
            "A 股晶圆代工龙头，成熟制程稼动率是核心变量"),
    Company("605358.SH", "立昂微", "A", "wafer", "硅片 + 功率器件",
            "300mm 硅片, 功率半导体", "沪硅产业, 信越", "BK1036,BK1325"),
    Company("688072.SH", "拓荆科技", "A", "deposition", "薄膜沉积设备",
            "PECVD, ALD, SACVD", "AMAT, ASM", "BK1326",
            "国产薄膜设备龙头，订单是资本开支的先行指标"),
    Company("688012.SH", "中微公司", "A", "etch", "刻蚀设备",
            "CCP/ICP 刻蚀设备, MOCVD", "AMAT, 东京电子, 拉姆达", "BK1326",
            "刻蚀设备国产化核心标的"),
    Company("688200.SH", "华峰测控", "A", "metrology", "测试设备",
            "分立器件测试机", "爱德万, 泰瑞达", "BK1326"),
    Company("300661.SZ", "圣邦股份", "A", "design", "模拟芯片设计",
            "运算放大器, 信号链", "TI, ADI", "BK1036",
            "A 股模拟龙头，景气与消费/工业周期相关"),
    Company("688385.SH", "复旦微电", "A", "cpu_gpu", "特种集成电路",
            "FPGA, 安全芯片", "AMD, 赛灵思", "BK0917"),
    Company("600584.SH", "长电科技", "A", "adv_package", "先进封装",
            "先进封装, 通用封测", "日月光, 通富微电", "BK1101",
            "国内先进封装主要承接方"),
    Company("002156.SZ", "通富微电", "A", "osat", "封装测试",
            "CPU/GPU 封测, 通用封测", "长电科技, 日月光", "BK0917,BK1101",
            "AMD 是其大客户，AI 封装订单直接相关"),
    Company("002049.SZ", "紫光国微", "A", "cpu_gpu", "特种芯片设计",
            "智能安全芯片, FPGA, 晶体管", "复旦微电, 兆易创新", "BK0917",
            "A 股特种芯片设计龙头"),
    Company("300782.SZ", "卓胜微", "A", "design", "射频前端设计",
            "射频前端模组, 滤波器", "Skyworks, Qorvo", "BK0917",
            "消费电子射频，需求与手机周期挂钩；样例：亏损状态下毛利率仍在恶化"),
    Company("000100.SZ", "TCL科技", "A", "nand", "面板 + 显示驱动",
            "显示面板, 半导体显示", "京东方, 三星显示", "BK1036",
            "面板厂，半导体显示是产能与价格周期的观察样本"),
    Company("NVDA", "英伟达", "US", "cpu_gpu", "GPU 设计",
            "GPU, CUDA 生态, NVLink", "AMD, 博通", "",
            "AI 算力核心，订单与出货是全链条的起点"),
    Company("AMD", "超威半导体", "US", "cpu_gpu", "CPU / GPU 设计",
            "EPYC, Instinct", "英伟达, 英特尔", ""),
    Company("AVGO", "博通", "US", "ai_asic", "ASIC 设计 + 网络",
            "定制 ASIC, 以太网交换芯片", "英伟达, 迈威尔", "",
            "定制 ASIC 与 AI 网络的主要受益者"),
    Company("TSM", "台积电", "US", "logic_foundry", "晶圆代工",
            "先进制程代工, CoWoS 先进封装", "三星, 中芯国际", "",
            "先进制程与 CoWoS 产能是 AI 链最紧的瓶颈"),
    Company("ASML", "ASML", "EU", "litho", "光刻设备",
            "EUV/DUV 光刻机", "尼康, 佳能", "",
            "光刻设备全球唯一供应商，订单领先晶圆厂资本开支"),
    Company("AMAT", "应用材料", "US", "equipment", "平台型设备",
            "沉积, 刻蚀, 离子注入, 检测", "拉姆达, 东京电子", ""),
    Company("TER", "泛林集团", "US", "etch", "刻蚀与沉积设备",
            "刻蚀, 薄膜沉积", "AMAT, 东京电子", ""),
    Company("3711.TW", "日月光投控", "TW", "adv_package", "先进封装",
            "CoWoS, 扇出封装, 通用封测", "长电科技, 通富微电", "",
            "先进封装产能是 AI 链最紧的一环"),
    Company("1347.HK", "华虹半导体", "HK", "logic_foundry", "晶圆代工",
            "特色工艺代工, 功率器件", "中芯国际, 台积电", ""),
    Company("2330.TW", "台积电 ADR 台湾", "TW", "logic_foundry", "晶圆代工",
            "先进制程代工", "三星, 中芯国际", ""),
    Company("002371.SZ", "北方华创", "A", "clean", "平台型设备",
            "刻蚀, 薄膜沉积, 清洗, 炉管", "AMAT, 东京电子", "BK1326",
            "国产设备平台型龙头，产品线最宽"),
    Company("688126.SH", "沪硅产业", "A", "wafer", "硅片",
            "300mm 硅片, 200mm 硅片", "信越, SUMCO, 立昂微", "BK1036,BK1325",
            "国产硅片代表，价格下行期盈利承压"),
    Company("300666.SZ", "江丰电子", "A", "target", "靶材",
            "高纯溅射靶材", "日矿, 东曹", "BK1325",
            "靶材国产替代，需求跟随晶圆厂开工率"),
    Company("688019.SH", "安集科技", "A", "chemical", "CMP 抛光液",
            "CMP 抛光液, 功能性湿电子化学品", "卡博特, 富士胶片", "BK1036,BK1325"),
    Company("300054.SZ", "鼎龙股份", "A", "chemical", "CMP 抛光垫",
            "CMP 抛光垫, 半导体材料", "陶氏, 杜邦", "BK1325",
            "抛光垫国产替代，与晶圆产出同比例消耗"),
]

# ---------------------------------------------------------------- 公司 ↔ 指标

#: (公司码, 指标码, 关联类型, 敏感度, 传导逻辑说明)
_LINKS: List[Tuple[str, str, str, float, str]] = [
    # 存储：价格上行直接改善毛利，受益最直接
    ("000660.KS", "price.dram.ddr5_16gb_spot", LINKAGE_BENEFICIARY, 0.9,
     "DRAM 售价上行直接抬升 ASP 与毛利率，HBM 占比高进一步放大弹性"),
    ("000660.KS", "price.dram.ddr4_16gb_spot", LINKAGE_BENEFICIARY, 0.5,
     "DDR4 供给收缩带来的涨价部分被 HBM 产能挤占抵消"),
    ("MU", "price.dram.ddr5_16gb_spot", LINKAGE_BENEFICIARY, 0.9,
     "DRAM 价格是美光最核心的盈利驱动"),
    ("MU", "price.nand.128gb_spot", LINKAGE_BENEFICIARY, 0.7,
     "NAND 价格上行改善闪存业务毛利"),
    ("005930.KS", "price.dram.ddr5_16gb_spot", LINKAGE_BENEFICIARY, 0.8,
     "存储份额第一，价格弹性最大，但代工业务会拖累净利"),
    ("005930.KS", "price.nand.128gb_spot", LINKAGE_BENEFICIARY, 0.7,
     "NAND 供给主导者之一"),
    ("603986.SH", "price.dram.ddr5_16gb_spot", LINKAGE_EXPOSURE, 0.4,
     "利基型 DRAM 占比高，与标准 DDR5 价格相关性弱于原厂"),
    ("603986.SH", "price.nand.32gb_spot", LINKAGE_EXPOSURE, 0.4, "NOR/SLC 价格周期相关"),
    # 存储厂是设备与材料的需求来源
    ("000660.KS", "wsts.memory.market", LINKAGE_EXPOSURE, 0.7, "存储市场规模决定扩产意愿"),
    ("MU", "wsts.memory.market", LINKAGE_EXPOSURE, 0.7, "存储市场规模决定扩产意愿"),
    # 代工
    ("TSM", "wsts.logic.market", LINKAGE_EXPOSURE, 0.7, "先进制程需求映射到代工产能利用率"),
    ("2330.TW", "wsts.logic.market", LINKAGE_EXPOSURE, 0.7, "先进制程需求映射到代工产能利用率"),
    ("688981.SH", "wsts.logic.market", LINKAGE_EXPOSURE, 0.6, "成熟制程景气与全球逻辑周期部分相关"),
    ("1347.HK", "wsts.logic.market", LINKAGE_EXPOSURE, 0.5, "特色工艺与消费/工业周期相关"),
    # AI 芯片与算力需求
    ("NVDA", "industry.csp.capex", LINKAGE_BENEFICIARY, 0.85,
     "云厂商 capex 是 GPU 订单的直接来源"),
    ("AVGO", "industry.csp.capex", LINKAGE_BENEFICIARY, 0.8,
     "定制 ASIC 与 AI 网络芯片需求来自同一批 capex 预算"),
    ("AMD", "industry.csp.capex", LINKAGE_BENEFICIARY, 0.7, "Instinct 加速卡与服务器 CPU 均受益于 AI 投资"),
    ("688256.SH", "industry.csp.capex", LINKAGE_EXPOSURE, 0.7,
     "国产算力需求与国内云厂商投资节奏相关，节奏与美国不同步"),
    ("688041.SH", "industry.csp.capex", LINKAGE_EXPOSURE, 0.6, "国内 AI 服务器带动 CPU/DCU 需求"),
    ("3711.TW", "industry.csp.capex", LINKAGE_BENEFICIARY, 0.7,
     "CoWoS 封装产能紧张，日月光承接先进封装外溢订单"),
    ("600584.SH", "industry.csp.capex", LINKAGE_BENEFICIARY, 0.6, "先进封装产能扩张的国内承接方"),
    ("002156.SZ", "industry.csp.capex", LINKAGE_BENEFICIARY, 0.6, "AMD 是其大客户，AI 封装订单直接相关"),
    ("002156.SZ", "price.dram.ddr4_16gb_spot", LINKAGE_COST_BEARER, 0.3,
     "封装测试环节成本以人工与基板为主，存储涨价影响有限"),
    # 设备：资本开支的接收端
    ("ASML", "wsts.total.market", LINKAGE_EXPOSURE, 0.7, "整体资本开支规模决定光刻机订单"),
    ("ASML", "stats.elec_industry_growth", LINKAGE_EXPOSURE, 0.5, "行业景气上行带动晶圆厂扩产"),
    ("AMAT", "wsts.total.market", LINKAGE_EXPOSURE, 0.7, "平台型设备覆盖多环节，受益更分散"),
    ("TER", "wsts.total.market", LINKAGE_EXPOSURE, 0.7, "刻蚀沉积设备随存储与逻辑扩产同步增长"),
    ("002371.SZ", "stats.elec_industry_growth", LINKAGE_EXPOSURE, 0.6, "国产设备受益国内晶圆厂扩产"),
    ("002371.SZ", "wsts.total.market", LINKAGE_EXPOSURE, 0.55, "全球资本开支是国产设备的外部参照"),
    ("688012.SH", "stats.elec_industry_growth", LINKAGE_EXPOSURE, 0.6, "刻蚀设备国产化受益国内扩产"),
    ("688072.SH", "stats.elec_industry_growth", LINKAGE_EXPOSURE, 0.6, "薄膜沉积设备受益国内扩产"),
    ("688200.SH", "wsts.total.market", LINKAGE_EXPOSURE, 0.5, "测试机需求跟随产能扩张"),
    # 材料：耗材属性，滞后但稳定
    ("688126.SH", "wsts.total.market", LINKAGE_EXPOSURE, 0.5, "硅片需求跟随晶圆产出"),
    ("605358.SH", "wsts.total.market", LINKAGE_EXPOSURE, 0.5, "硅片与功率器件需求跟随下游"),
    ("688019.SH", "wsts.total.market", LINKAGE_EXPOSURE, 0.5, "CMP 抛光液随晶圆产出同比例消耗"),
    ("688126.SH", "price.silicon_wafer.12inch", LINKAGE_BENEFICIARY, 0.8,
     "硅片价格直接决定单片毛利；该指标付费墙内，当前不可得"),
    # 官方统计：行业口径
    ("002371.SZ", "stats.ic_output", LINKAGE_EXPOSURE, 0.55, "国内产量反映国产设备实际装机需求"),
    ("688012.SH", "stats.ic_output", LINKAGE_EXPOSURE, 0.55, "国内产量反映国产刻蚀设备实际装机需求"),
    ("688072.SH", "stats.ic_output", LINKAGE_EXPOSURE, 0.55, "国内产量反映国产薄膜设备实际装机需求"),
    # A 股板块基准
    ("002049.SZ", "sector.semi.gross_margin", LINKAGE_BENCHMARK, 0.5, "板块毛利率是公司盈利的对照基准"),
    ("300782.SZ", "sector.semi.gross_margin", LINKAGE_BENCHMARK, 0.5, "板块毛利率是公司盈利的对照基准"),
    ("300782.SZ", "sector.semi.revenue_yoy", LINKAGE_BENCHMARK, 0.5, "板块营收同比是公司景气的对照基准"),
]

COMPANY_INDICATORS: List[CompanyIndicatorLink] = [
    CompanyIndicatorLink(code, indicator, linkage, sensitivity, rationale)
    for code, indicator, linkage, sensitivity, rationale in _LINKS
]

#: 半导体相关板块代码（东财板块体系），用于批量拉取成分股。
SEMI_BOARD_CODES = {
    "BK1036": "半导体",
    "BK1326": "半导体设备",
    "BK1325": "半导体材料",
    "BK0917": "半导体概念",
    "BK1137": "存储芯片",
    "BK1101": "先进封装",
    "BK1127": "AI芯片",
    "BK1753": "光刻胶",
    "BK0952": "第三代半导体",
    "BK0884": "光刻机",
    "BK0946": "EDA概念",
    "BK0969": "汽车芯片",
    "BK1777": "MCU芯片",
}

#: 新闻关键词。命中即视为半导体相关内容。
SEMI_KEYWORDS = [
    "半导体", "存储", "DRAM", "NAND", "HBM", "晶圆", "代工", "光刻", "刻蚀",
    "封装", "芯片", "英伟达", "台积电", "中芯国际", "兆易创新", "北方华创",
    "中微公司", "光刻胶", "硅片", "内存", "涨价", "扩产", "流片",
]

#: 指标码 -> 现货价条目名。用于把 ``semi_prices`` 快照挂到指标上。
PRICE_ITEM_TO_INDICATOR: Dict[str, str] = {
    "DDR5 16Gb (2Gx8) 4800/5600": "price.dram.ddr5_16gb_spot",
    "DDR5 16Gb (2Gx8) eTT": "price.dram.ddr5_ett_spot",
    "DDR4 16Gb (2Gx8) 3200": "price.dram.ddr4_16gb_spot",
    "DDR4 8Gb (1Gx8) 3200": "price.dram.ddr4_8gb_spot",
    "DDR3 4Gb 512Mx8 1600/1866": "price.dram.ddr3_4gb_spot",
    "DDR5 8GB SO-DIMM": "price.dram.module_ddr5_8gb_spot",
    "GDDR6 8Gb": "price.gddr6_8gb_spot",
    "SLC 2Gb 256MBx8": "price.nand.slc_2gb_spot",
    "MLC 64Gb 8GBx8": "price.nand.mlc_64gb_spot",
    "NAND 128Gb 16Gx8 MLC": "price.nand.128gb_spot",
    "NAND 64Gb 8Gx8 MLC": "price.nand.64gb_spot",
    "NAND 32Gb 4Gx8 MLC": "price.nand.32gb_spot",
}
