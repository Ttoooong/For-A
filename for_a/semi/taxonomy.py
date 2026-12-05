"""半导体产业链种子数据。

- SEGMENTS：34 个环节（设计/制造/封测/设备/材料/终端 6 大类）
- INDICATORS：42 个基础指标（含 6 个 unavailable）+ 34 个环节新闻热度指标
- COMPANIES：34 家公司（A 股 + 台股 + 美股）
- COMPANY_INDICATORS：~60 条传导映射
"""

from __future__ import annotations

import re
from typing import Dict, List

from .models import (
    LINKAGE_BENCHMARK,
    LINKAGE_BENEFICIARY,
    LINKAGE_COST_BEARER,
    LINKAGE_EXPOSURE,
    PERIOD_ACTUAL,
    PERIOD_FORECAST,
    TIER_INDUSTRY_PRESS,
    TIER_MARKET,
    TIER_OFFICIAL,
    TIER_PROXY,
    TIER_SPOT_QUOTE,
    TIER_UNAVAILABLE,
)

# ---- 产业链环节 ----

SEGMENTS: Dict[str, dict] = {
    # 设计
    "design_logic": {"name": "逻辑芯片设计", "category": "设计", "parent": "design", "description": "CPU/GPU/AI芯片等数字逻辑芯片设计"},
    "design_analog": {"name": "模拟芯片设计", "category": "设计", "parent": "design", "description": "电源管理、信号链等模拟芯片设计"},
    "design_memory": {"name": "存储芯片设计", "category": "设计", "parent": "design", "description": "DRAM/NAND/NOR Flash 等存储芯片设计"},
    "design_rf": {"name": "射频芯片设计", "category": "设计", "parent": "design", "description": "射频前端、连接芯片设计"},
    "design_power": {"name": "功率器件设计", "category": "设计", "parent": "design", "description": "IGBT/SiC/GaN 等功率器件设计"},
    # 制造
    "foundry_logic": {"name": "逻辑代工", "category": "制造", "parent": "foundry", "description": "先进/成熟节点逻辑晶圆代工"},
    "foundry_memory": {"name": "存储制造", "category": "制造", "parent": "foundry", "description": "DRAM/NAND 晶圆制造"},
    "foundry_mems": {"name": "MEMS代工", "category": "制造", "parent": "foundry", "description": "MEMS/传感器晶圆代工"},
    # 封测
    "osat_traditional": {"name": "传统封装测试", "category": "封测", "parent": "osat", "description": "引线键合、引脚封装及测试"},
    "osat_advanced": {"name": "先进封装", "category": "封测", "parent": "osat", "description": "倒装、2.5D/3D、Chiplet 封装"},
    # 设备
    "equipment_litho": {"name": "光刻设备", "category": "设备", "parent": "equipment", "description": "光刻机及配套光学部件"},
    "equipment_etch": {"name": "刻蚀设备", "category": "设备", "parent": "equipment", "description": "干法刻蚀设备"},
    "equipment_deposition": {"name": "薄膜沉积设备", "category": "设备", "parent": "equipment", "description": "CVD/PVD/ALD 薄膜沉积设备"},
    "equipment_clean": {"name": "清洗设备", "category": "设备", "parent": "equipment", "description": "单片/槽式清洗设备"},
    "equipment_process": {"name": "工艺检测设备", "category": "设备", "parent": "equipment", "description": "量测、缺陷检测设备"},
    "equipment_test": {"name": "测试设备", "category": "设备", "parent": "equipment", "description": "ATE 测试机、分选机、探针台"},
    "equipment_cmp": {"name": "CMP设备", "category": "设备", "parent": "equipment", "description": "化学机械抛光设备"},
    "equipment_ion": {"name": "离子注入设备", "category": "设备", "parent": "equipment", "description": "离子注入机"},
    # 材料
    "material_silicon": {"name": "硅片", "category": "材料", "parent": "material", "description": "12/8 英寸抛光硅片及外延片"},
    "material_photoresist": {"name": "光刻胶", "category": "材料", "parent": "material", "description": "ArF/KrF/EUV 光刻胶及配套材料"},
    "material_gas": {"name": "电子特气", "category": "材料", "parent": "material", "description": "高纯电子特种气体"},
    "material_target": {"name": "靶材", "category": "材料", "parent": "material", "description": "高纯金属溅射靶材"},
    "material_polishing": {"name": "CMP抛光材料", "category": "材料", "parent": "material", "description": "抛光液、抛光垫"},
    "material_wet": {"name": "湿电子化学品", "category": "材料", "parent": "material", "description": "高纯试剂、电子级酸碱"},
    "material_mask": {"name": "掩膜版", "category": "材料", "parent": "material", "description": "半导体光掩膜版"},
    "material_substrate": {"name": "封装基板", "category": "材料", "parent": "material", "description": "IC 载板、封装基板"},
    "material_leadframe": {"name": "引线框架", "category": "材料", "parent": "material", "description": "铜合金引线框架"},
    # 终端
    "terminal_pc": {"name": "PC/服务器", "category": "终端", "parent": "terminal", "description": "桌面 PC、服务器芯片需求"},
    "terminal_mobile": {"name": "手机", "category": "终端", "parent": "terminal", "description": "智能手机芯片需求"},
    "terminal_auto": {"name": "汽车电子", "category": "终端", "parent": "terminal", "description": "车规芯片需求"},
    "terminal_iot": {"name": "物联网", "category": "终端", "parent": "terminal", "description": "IoT/可穿戴芯片需求"},
    "terminal_consumer": {"name": "消费电子", "category": "终端", "parent": "terminal", "description": "家电、音频等消费类芯片需求"},
    "terminal_ai": {"name": "AI/HPC", "category": "终端", "parent": "terminal", "description": "AI 训练/推理、高性能计算芯片需求"},
    "terminal_comm": {"name": "通信", "category": "终端", "parent": "terminal", "description": "基站、网络通信芯片需求"},
}

# ---- 指标定义 ----

INDICATORS: Dict[str, dict] = {
    # WSTS 官方统计 (tier=official)
    "wsts_global_sales": {"name": "全球半导体销售额", "unit": "B USD", "tier": TIER_OFFICIAL, "segment_code": None, "source": "WSTS", "description": "WSTS 发布的全球半导体月度销售额"},
    "wsts_global_growth": {"name": "全球半导体增长率", "unit": "%", "tier": TIER_OFFICIAL, "segment_code": None, "source": "WSTS", "description": "全球半导体销售额同比增速"},
    "wsts_logic_sales": {"name": "逻辑电路销售额", "unit": "B USD", "tier": TIER_OFFICIAL, "segment_code": "foundry_logic", "source": "WSTS", "description": "逻辑集成电路销售额"},
    "wsts_memory_sales": {"name": "存储器销售额", "unit": "B USD", "tier": TIER_OFFICIAL, "segment_code": "foundry_memory", "source": "WSTS", "description": "存储器销售额"},
    "wsts_analog_sales": {"name": "模拟电路销售额", "unit": "B USD", "tier": TIER_OFFICIAL, "segment_code": "design_analog", "source": "WSTS", "description": "模拟集成电路销售额"},
    "wsts_mos_micro_sales": {"name": "MOS微器件销售额", "unit": "B USD", "tier": TIER_OFFICIAL, "segment_code": "design_logic", "source": "WSTS", "description": "MOS 微处理器/微控制器销售额"},
    "wsts_mos_logic_sales": {"name": "MOS逻辑销售额", "unit": "B USD", "tier": TIER_OFFICIAL, "segment_code": "design_logic", "source": "WSTS", "description": "MOS 逻辑器件销售额"},
    "wsts_discrete_sales": {"name": "分立器件销售额", "unit": "B USD", "tier": TIER_OFFICIAL, "segment_code": "design_power", "source": "WSTS", "description": "半导体分立器件销售额"},
    "wsts_opto_sales": {"name": "光电子销售额", "unit": "B USD", "tier": TIER_OFFICIAL, "segment_code": "design_rf", "source": "WSTS", "description": "光电子器件及传感器销售额"},
    "wsts_forecast_global": {"name": "全球半导体预测", "unit": "B USD", "tier": TIER_OFFICIAL, "segment_code": None, "source": "WSTS", "description": "WSTS 对下年度全球半导体市场预测", "period_type": PERIOD_FORECAST},
    "wsts_forecast_growth": {"name": "全球增长率预测", "unit": "%", "tier": TIER_OFFICIAL, "segment_code": None, "source": "WSTS", "description": "WSTS 对下年度全球增长率预测", "period_type": PERIOD_FORECAST},
    # 现货价格 (tier=spot_quote / unavailable)
    "dram_contract_price": {"name": "DRAM合约价", "unit": "USD", "tier": TIER_UNAVAILABLE, "segment_code": "foundry_memory", "source": "TrendForce", "description": "DRAM 合约价（数据不可得，仅供应商合约）"},
    "dram_spot_price": {"name": "DRAM现货价", "unit": "USD", "tier": TIER_SPOT_QUOTE, "segment_code": "foundry_memory", "source": "TrendForce", "description": "DDR5/DDR4/DDR3 现货价"},
    "nand_spot_price": {"name": "NAND现货价", "unit": "USD", "tier": TIER_SPOT_QUOTE, "segment_code": "foundry_memory", "source": "TrendForce", "description": "NAND Flash 现货价"},
    "hbm_price": {"name": "HBM报价", "unit": "USD", "tier": TIER_UNAVAILABLE, "segment_code": "foundry_memory", "source": "TrendForce", "description": "HBM 报价（数据不可得，长协价不公开）"},
    "foundry_price": {"name": "晶圆代工价格", "unit": "USD/wafer", "tier": TIER_UNAVAILABLE, "segment_code": "foundry_logic", "source": "TSMC", "description": "晶圆代工报价（数据不可得，商务谈判价）"},
    "advanced_packaging_price": {"name": "先进封装报价", "unit": "USD", "tier": TIER_UNAVAILABLE, "segment_code": "osat_advanced", "source": "TrendForce", "description": "先进封装报价（数据不可得）"},
    "silicon_wafer_12inch_price": {"name": "12英寸硅片价格", "unit": "USD/wafer", "tier": TIER_UNAVAILABLE, "segment_code": "material_silicon", "source": "SUMCO", "description": "12 英寸硅片均价（数据不可得，长协价不公开）"},
    "equipment_sales_global": {"name": "全球半导体设备销售额", "unit": "B USD", "tier": TIER_UNAVAILABLE, "segment_code": "equipment_litho", "source": "SEMI", "description": "SEMI 设备出货报告（季度数据，非实时）"},
    # A 股板块代理指标 (tier=proxy)
    "sector_pe": {"name": "板块PE", "unit": "", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "半导体板块整体市盈率"},
    "sector_pb": {"name": "板块PB", "unit": "", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "半导体板块整体市净率"},
    "sector_gross_margin": {"name": "板块毛利率", "unit": "%", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "半导体板块平均毛利率"},
    "sector_debt_ratio": {"name": "板块资产负债率", "unit": "%", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "半导体板块平均资产负债率"},
    "sector_net_inflow": {"name": "板块主力资金净流入", "unit": "亿", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "半导体板块主力资金净流入"},
    "sector_revenue_growth": {"name": "板块营收增长率", "unit": "%", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "半导体板块营收同比增速"},
    "sector_net_profit_growth": {"name": "板块净利润增长率", "unit": "%", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "半导体板块净利润同比增速"},
    "sector_turnover_rate": {"name": "板块换手率", "unit": "%", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "半导体板块整体换手率"},
    "sector_rise_count": {"name": "板块上涨家数", "unit": "家", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "半导体板块上涨家数"},
    "sector_fall_count": {"name": "板块下跌家数", "unit": "家", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "半导体板块下跌家数"},
    "sector_market_cap": {"name": "板块总市值", "unit": "亿", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "半导体板块总市值"},
    # 个股代理指标 (tier=proxy)
    "company_revenue": {"name": "营业收入", "unit": "亿", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "公司营业收入"},
    "company_net_profit": {"name": "净利润", "unit": "亿", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "公司归母净利润"},
    "company_gross_margin": {"name": "毛利率", "unit": "%", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "公司毛利率"},
    "company_pe": {"name": "公司PE", "unit": "", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "公司市盈率"},
    "company_pb": {"name": "公司PB", "unit": "", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "公司市净率"},
    "company_roe": {"name": "公司ROE", "unit": "%", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "公司净资产收益率"},
    "company_revenue_growth": {"name": "公司营收增长率", "unit": "%", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "公司营收同比增速"},
    "company_net_profit_growth": {"name": "公司净利润增长率", "unit": "%", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "公司净利润同比增速"},
    "company_debt_ratio": {"name": "公司资产负债率", "unit": "%", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "公司资产负债率"},
    "company_inventory": {"name": "公司存货", "unit": "亿", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "公司存货余额"},
    "company_receivable": {"name": "公司应收账款", "unit": "亿", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "公司应收账款余额"},
    "company_rnd_ratio": {"name": "公司研发费用率", "unit": "%", "tier": TIER_PROXY, "segment_code": None, "source": "东方财富", "description": "公司研发费用占营收比"},
}

# 环节新闻热度指标（tier=industry_press）：由 TrendForce 新闻源按标题关键词统计，
# 指标代码形如 news_heat_<segment>，与 sources/trendforce_news.py 的产出保持一致。
for _seg_code, _seg_info in SEGMENTS.items():
    INDICATORS[f"news_heat_{_seg_code}"] = {
        "name": f"{_seg_info['name']}新闻热度",
        "unit": "条",
        "tier": TIER_INDUSTRY_PRESS,
        "segment_code": _seg_code,
        "source": "TrendForce",
        "description": f"{_seg_info['name']} 环节新闻提及热度（按标题关键词统计）",
    }

# ---- 市场行情指标（tier=market）----
# 指数点位与板块涨跌幅来自东财 push2，个股股价来自腾讯行情；均属市场估值，不是产业价格。

_MARKET_INDICES = {
    "market_index_ndx": ("纳斯达克指数", "100.NDX"),
    "market_index_spx": ("标普500指数", "100.SPX"),
    "market_index_djia": ("道琼斯指数", "100.DJIA"),
    "market_index_twii": ("台湾加权指数", "100.TWII"),
    "market_index_hsi": ("恒生指数", "100.HSI"),
    "market_index_sse": ("上证指数", "1.000001"),
    "market_index_cyb": ("创业板指", "0.399006"),
    "market_index_kc50": ("科创50指数", "1.000688"),
    "market_index_semi": ("半导体板块指数", "90.BK1036"),
}
for _idx_code, (_idx_name, _idx_secid) in _MARKET_INDICES.items():
    INDICATORS[_idx_code] = {
        "name": _idx_name,
        "unit": "点",
        "tier": TIER_MARKET,
        "segment_code": None,
        "source": "东方财富",
        "description": f"{_idx_name}实时点位（secid={_idx_secid}）",
    }

INDICATORS["market_semi_change"] = {
    "name": "半导体板块涨跌幅",
    "unit": "%",
    "tier": TIER_MARKET,
    "segment_code": None,
    "source": "东方财富",
    "description": "半导体板块（BK1036）当日涨跌幅",
}

# ---- 业绩预告指标（period_type=forecast，绝不与实际值混列）----
INDICATORS["company_forecast_profit"] = {
    "name": "公司预测净利润",
    "unit": "亿",
    "tier": TIER_PROXY,
    "segment_code": None,
    "source": "东方财富",
    "description": "公司业绩预告净利润区间中值（预测值）",
    "period_type": PERIOD_FORECAST,
}
INDICATORS["company_forecast_profit_growth"] = {
    "name": "公司预测净利润同比",
    "unit": "%",
    "tier": TIER_PROXY,
    "segment_code": None,
    "source": "东方财富",
    "description": "公司业绩预告净利润同比增速区间中值（预测值）",
    "period_type": PERIOD_FORECAST,
}

# ---- 公司 ----

COMPANIES: Dict[str, dict] = {
    # A 股
    "688981": {"name": "中芯国际", "market": "A", "segment_codes": ["foundry_logic", "foundry_memory"]},
    "688012": {"name": "中微公司", "market": "A", "segment_codes": ["equipment_etch"]},
    "002049": {"name": "紫光国微", "market": "A", "segment_codes": ["design_logic"]},
    "600584": {"name": "长电科技", "market": "A", "segment_codes": ["osat_traditional", "osat_advanced"]},
    "002156": {"name": "通富微电", "market": "A", "segment_codes": ["osat_traditional", "osat_advanced"]},
    "002185": {"name": "华天科技", "market": "A", "segment_codes": ["osat_traditional"]},
    "603501": {"name": "韦尔股份", "market": "A", "segment_codes": ["design_analog"]},
    "603986": {"name": "兆易创新", "market": "A", "segment_codes": ["design_memory"]},
    "600745": {"name": "闻泰科技", "market": "A", "segment_codes": ["design_power", "terminal_mobile"]},
    "603290": {"name": "斯达半导", "market": "A", "segment_codes": ["design_power"]},
    "002129": {"name": "TCL中环", "market": "A", "segment_codes": ["material_silicon"]},
    "688072": {"name": "拓荆科技", "market": "A", "segment_codes": ["equipment_deposition"]},
    "688200": {"name": "华峰测控", "market": "A", "segment_codes": ["equipment_test"]},
    "688256": {"name": "寒武纪", "market": "A", "segment_codes": ["design_logic", "terminal_ai"]},
    "688041": {"name": "海光信息", "market": "A", "segment_codes": ["design_logic", "terminal_ai"]},
    "300661": {"name": "圣邦股份", "market": "A", "segment_codes": ["design_analog"]},
    "300223": {"name": "北京君正", "market": "A", "segment_codes": ["design_memory"]},
    "688107": {"name": "安路科技", "market": "A", "segment_codes": ["design_logic"]},
    "688728": {"name": "格科微", "market": "A", "segment_codes": ["design_analog"]},
    "002384": {"name": "东山精密", "market": "A", "segment_codes": ["osat_advanced"]},
    "688082": {"name": "盛美上海", "market": "A", "segment_codes": ["equipment_clean"]},
    "603160": {"name": "汇顶科技", "market": "A", "segment_codes": ["design_rf"]},
    "688599": {"name": "芯原股份", "market": "A", "segment_codes": ["design_logic"]},
    "688726": {"name": "南亚新材", "market": "A", "segment_codes": ["material_substrate"]},
    "300842": {"name": "帝科股份", "market": "A", "segment_codes": ["material_wet"]},
    # 台股
    "2330": {"name": "台积电", "market": "TW", "segment_codes": ["foundry_logic", "foundry_memory"]},
    "2454": {"name": "联发科", "market": "TW", "segment_codes": ["design_logic", "terminal_mobile"]},
    "2337": {"name": "旺宏", "market": "TW", "segment_codes": ["design_memory"]},
    "3037": {"name": "欣兴电子", "market": "TW", "segment_codes": ["osat_traditional", "osat_advanced"]},
    # 美股
    "NVDA": {"name": "英伟达", "market": "US", "segment_codes": ["design_logic", "terminal_ai"]},
    "AMD": {"name": "超威半导体", "market": "US", "segment_codes": ["design_logic"]},
    "INTC": {"name": "英特尔", "market": "US", "segment_codes": ["design_logic", "foundry_logic"]},
    "MU": {"name": "美光", "market": "US", "segment_codes": ["design_memory", "foundry_memory"]},
    "ASML": {"name": "阿斯麦", "market": "US", "segment_codes": ["equipment_litho"]},
    "AVGO": {"name": "博通", "market": "US", "segment_codes": ["design_logic", "design_rf"]},
}

# 个股股价指标（tier=market）：由腾讯行情批量接口产出，代码形如 stock_price_<code>。
# 腾讯行情仅覆盖 A 股与美股，台股无公开接口，故不为台股生成股价指标。
for _comp_code, _comp_info in COMPANIES.items():
    if _comp_info.get("market") not in ("A", "US"):
        continue
    INDICATORS[f"stock_price_{_comp_code}"] = {
        "name": f"{_comp_info['name']}股价",
        "unit": "本币",
        "tier": TIER_MARKET,
        "segment_code": None,
        "source": "腾讯财经",
        "description": f"{_comp_info['name']}最新成交价（A股/港股/美股本币计价）",
    }

# ---- 公司-指标传导映射 ----

COMPANY_INDICATORS: List[dict] = [
    # 中芯国际
    {"company_code": "688981", "indicator_code": "wsts_logic_sales", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.85, "rationale": "逻辑代工收入直接受益于全球逻辑芯片需求"},
    {"company_code": "688981", "indicator_code": "sector_pe", "linkage": LINKAGE_BENCHMARK, "sensitivity": 0.60, "rationale": "板块估值变动反映市场对代工企业盈利预期"},
    {"company_code": "688981", "indicator_code": "foundry_price", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.90, "rationale": "代工报价上行直接提升毛利率"},
    # 台积电
    {"company_code": "2330", "indicator_code": "wsts_logic_sales", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.90, "rationale": "全球逻辑代工龙头，收入高度绑定逻辑芯片需求"},
    {"company_code": "2330", "indicator_code": "terminal_ai", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.80, "rationale": "AI芯片代工是核心增长驱动"},
    {"company_code": "2330", "indicator_code": "foundry_price", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.95, "rationale": "先进节点代工报价直接决定毛利率"},
    # 中微公司
    {"company_code": "688012", "indicator_code": "equipment_sales_global", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.80, "rationale": "刻蚀设备订单随全球设备支出增长"},
    {"company_code": "688012", "indicator_code": "sector_pe", "linkage": LINKAGE_BENCHMARK, "sensitivity": 0.60, "rationale": "板块估值锚定设备企业"},
    {"company_code": "688012", "indicator_code": "wsts_global_growth", "linkage": LINKAGE_EXPOSURE, "sensitivity": 0.55, "rationale": "半导体景气度上行驱动设备资本开支"},
    # 拓荆科技
    {"company_code": "688072", "indicator_code": "equipment_sales_global", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.75, "rationale": "薄膜沉积设备需求随晶圆厂扩产增长"},
    {"company_code": "688072", "indicator_code": "sector_pe", "linkage": LINKAGE_BENCHMARK, "sensitivity": 0.60, "rationale": "板块估值锚定设备企业"},
    # 紫光国微
    {"company_code": "002049", "indicator_code": "wsts_mos_micro_sales", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.70, "rationale": "FPGA/智能安全芯片需求与MOS微器件市场相关"},
    {"company_code": "002049", "indicator_code": "sector_pe", "linkage": LINKAGE_BENCHMARK, "sensitivity": 0.60, "rationale": "板块估值变动锚定"},
    # 韦尔股份
    {"company_code": "603501", "indicator_code": "wsts_analog_sales", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.70, "rationale": "CIS芯片属模拟/混合信号，受益于模拟市场增长"},
    {"company_code": "603501", "indicator_code": "terminal_mobile", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.65, "rationale": "手机CIS是核心收入来源"},
    {"company_code": "603501", "indicator_code": "sector_pe", "linkage": LINKAGE_BENCHMARK, "sensitivity": 0.60, "rationale": "板块估值锚定"},
    # 兆易创新
    {"company_code": "603986", "indicator_code": "wsts_memory_sales", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.75, "rationale": "NOR Flash/DRAM业务受益于存储市场增长"},
    {"company_code": "603986", "indicator_code": "dram_spot_price", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.65, "rationale": "DRAM现货价上行利好自研DRAM产品定价"},
    {"company_code": "603986", "indicator_code": "nand_spot_price", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.55, "rationale": "NAND现货价影响Flash产品定价"},
    # 北京君正
    {"company_code": "300223", "indicator_code": "wsts_memory_sales", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.70, "rationale": "存储芯片业务受益于存储市场增长"},
    {"company_code": "300223", "indicator_code": "dram_spot_price", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.75, "rationale": "利基DRAM现货价直接影响收入"},
    # 美光
    {"company_code": "MU", "indicator_code": "wsts_memory_sales", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.90, "rationale": "全球存储巨头，收入高度绑定存储市场"},
    {"company_code": "MU", "indicator_code": "dram_spot_price", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.85, "rationale": "DRAM现货价是收入和毛利率核心驱动"},
    {"company_code": "MU", "indicator_code": "nand_spot_price", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.65, "rationale": "NAND现货价影响NAND业务收入"},
    {"company_code": "MU", "indicator_code": "hbm_price", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.70, "rationale": "HBM是AI驱动的高增长业务"},
    # 长电科技
    {"company_code": "600584", "indicator_code": "wsts_global_sales", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.75, "rationale": "封测收入随全球半导体出货量增长"},
    {"company_code": "600584", "indicator_code": "advanced_packaging_price", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.70, "rationale": "先进封装报价上行直接提升毛利率"},
    {"company_code": "600584", "indicator_code": "sector_pe", "linkage": LINKAGE_BENCHMARK, "sensitivity": 0.60, "rationale": "板块估值锚定"},
    # 通富微电
    {"company_code": "002156", "indicator_code": "wsts_global_sales", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.75, "rationale": "封测收入随全球半导体出货量增长"},
    {"company_code": "002156", "indicator_code": "terminal_ai", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.65, "rationale": "AI芯片先进封装需求旺盛"},
    {"company_code": "002156", "indicator_code": "sector_pe", "linkage": LINKAGE_BENCHMARK, "sensitivity": 0.60, "rationale": "板块估值锚定"},
    # 华天科技
    {"company_code": "002185", "indicator_code": "wsts_global_sales", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.70, "rationale": "封测收入随全球半导体出货量增长"},
    {"company_code": "002185", "indicator_code": "sector_pe", "linkage": LINKAGE_BENCHMARK, "sensitivity": 0.60, "rationale": "板块估值锚定"},
    # 寒武纪
    {"company_code": "688256", "indicator_code": "terminal_ai", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.90, "rationale": "AI芯片设计企业，收入高度绑定AI算力需求"},
    {"company_code": "688256", "indicator_code": "wsts_mos_micro_sales", "linkage": LINKAGE_EXPOSURE, "sensitivity": 0.50, "rationale": "通用芯片市场景气度间接影响"},
    # 海光信息
    {"company_code": "688041", "indicator_code": "terminal_ai", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.85, "rationale": "DCU/CPU受益于AI算力和信创需求"},
    {"company_code": "688041", "indicator_code": "terminal_pc", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.55, "rationale": "CPU业务受益于服务器/PC市场"},
    # 闻泰科技
    {"company_code": "600745", "indicator_code": "wsts_discrete_sales", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.65, "rationale": "功率器件业务受益于分立器件市场"},
    {"company_code": "600745", "indicator_code": "terminal_mobile", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.60, "rationale": "手机ODM业务绑定手机出货量"},
    # 斯达半导
    {"company_code": "603290", "indicator_code": "wsts_discrete_sales", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.75, "rationale": "IGBT模块需求与分立器件市场高度相关"},
    {"company_code": "603290", "indicator_code": "terminal_auto", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.70, "rationale": "车规IGBT是核心增长驱动"},
    # TCL中环
    {"company_code": "002129", "indicator_code": "silicon_wafer_12inch_price", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.80, "rationale": "硅片价格上行直接提升收入"},
    {"company_code": "002129", "indicator_code": "wsts_global_growth", "linkage": LINKAGE_EXPOSURE, "sensitivity": 0.60, "rationale": "半导体景气度驱动硅片需求"},
    # 英伟达
    {"company_code": "NVDA", "indicator_code": "terminal_ai", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.95, "rationale": "AI GPU龙头，收入高度绑定AI算力需求"},
    {"company_code": "NVDA", "indicator_code": "wsts_global_sales", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.70, "rationale": "全球半导体增长核心驱动之一"},
    {"company_code": "NVDA", "indicator_code": "hbm_price", "linkage": LINKAGE_COST_BEARER, "sensitivity": 0.60, "rationale": "HBM是GPU核心成本项"},
    # AMD
    {"company_code": "AMD", "indicator_code": "terminal_ai", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.80, "rationale": "AI加速器和服务器CPU受益于AI需求"},
    {"company_code": "AMD", "indicator_code": "terminal_pc", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.60, "rationale": "桌面CPU业务绑定PC市场"},
    # 英特尔
    {"company_code": "INTC", "indicator_code": "terminal_pc", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.75, "rationale": "CPU收入高度绑定PC/服务器市场"},
    {"company_code": "INTC", "indicator_code": "foundry_price", "linkage": LINKAGE_COST_BEARER, "sensitivity": 0.55, "rationale": "IDM模式代工成本影响利润"},
    # ASML
    {"company_code": "ASML", "indicator_code": "equipment_sales_global", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.90, "rationale": "光刻机订单随全球设备支出增长"},
    {"company_code": "ASML", "indicator_code": "wsts_global_growth", "linkage": LINKAGE_EXPOSURE, "sensitivity": 0.60, "rationale": "半导体景气度驱动晶圆厂资本开支"},
    # 盛美上海
    {"company_code": "688082", "indicator_code": "equipment_sales_global", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.75, "rationale": "清洗设备订单随晶圆厂扩产增长"},
    {"company_code": "688082", "indicator_code": "sector_pe", "linkage": LINKAGE_BENCHMARK, "sensitivity": 0.60, "rationale": "板块估值锚定"},
    # 华峰测控
    {"company_code": "688200", "indicator_code": "equipment_sales_global", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.70, "rationale": "测试设备订单随晶圆产能扩张"},
    {"company_code": "688200", "indicator_code": "wsts_global_sales", "linkage": LINKAGE_EXPOSURE, "sensitivity": 0.55, "rationale": "芯片出货量增长拉动测试设备需求"},
    # 圣邦股份
    {"company_code": "300661", "indicator_code": "wsts_analog_sales", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.80, "rationale": "模拟芯片龙头，收入高度绑定模拟市场"},
    {"company_code": "300661", "indicator_code": "sector_pe", "linkage": LINKAGE_BENCHMARK, "sensitivity": 0.60, "rationale": "板块估值锚定"},
    # 格科微
    {"company_code": "688728", "indicator_code": "wsts_analog_sales", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.65, "rationale": "CIS芯片属模拟/混合信号"},
    {"company_code": "688728", "indicator_code": "terminal_mobile", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.60, "rationale": "手机CIS是核心收入来源"},
    # 南亚新材
    {"company_code": "688726", "indicator_code": "wsts_global_growth", "linkage": LINKAGE_EXPOSURE, "sensitivity": 0.55, "rationale": "半导体景气度驱动IC载板需求"},
    {"company_code": "688726", "indicator_code": "sector_pe", "linkage": LINKAGE_BENCHMARK, "sensitivity": 0.60, "rationale": "板块估值锚定"},
    # 联发科
    {"company_code": "2454", "indicator_code": "terminal_mobile", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.85, "rationale": "手机芯片龙头，收入高度绑定手机出货量"},
    {"company_code": "2454", "indicator_code": "wsts_mos_micro_sales", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.65, "rationale": "SoC需求与MOS微器件市场相关"},
    # 旺宏
    {"company_code": "2337", "indicator_code": "wsts_memory_sales", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.75, "rationale": "ROM/Flash受益于存储市场增长"},
    {"company_code": "2337", "indicator_code": "nand_spot_price", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.60, "rationale": "NAND现货价影响Flash产品定价"},
    # 欣兴电子
    {"company_code": "3037", "indicator_code": "wsts_global_sales", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.75, "rationale": "封测收入随全球半导体出货量增长"},
    {"company_code": "3037", "indicator_code": "advanced_packaging_price", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.70, "rationale": "先进封装报价上行提升毛利率"},
    # 芯原股份
    {"company_code": "688599", "indicator_code": "wsts_mos_logic_sales", "linkage": LINKAGE_EXPOSURE, "sensitivity": 0.55, "rationale": "IP授权随芯片设计活动波动"},
    {"company_code": "688599", "indicator_code": "terminal_ai", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.60, "rationale": "AI芯片设计拉动IP需求"},
    # 汇顶科技
    {"company_code": "603160", "indicator_code": "terminal_mobile", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.70, "rationale": "触控/指纹芯片绑定手机出货量"},
    {"company_code": "603160", "indicator_code": "wsts_opto_sales", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.55, "rationale": "射频/光电子产品需求随连接市场增长"},
    # 博通
    {"company_code": "AVGO", "indicator_code": "terminal_ai", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.75, "rationale": "AI网络芯片（以太网交换机）需求旺盛"},
    {"company_code": "AVGO", "indicator_code": "terminal_comm", "linkage": LINKAGE_BENEFICIARY, "sensitivity": 0.65, "rationale": "网络通信芯片是核心业务"},
    # 东山精密
    {"company_code": "002384", "indicator_code": "wsts_global_sales", "linkage": LINKAGE_EXPOSURE, "sensitivity": 0.60, "rationale": "精密制造业务间接绑定半导体景气"},
    # 帝科股份
    {"company_code": "300842", "indicator_code": "wsts_global_growth", "linkage": LINKAGE_EXPOSURE, "sensitivity": 0.50, "rationale": "导电银浆需求间接随半导体景气波动"},
]

# ---- 东财板块代码 ----
SEMI_BOARD_CODES: Dict[str, str] = {
    "BK1036": "半导体",          # 东财半导体板块
    "BK1037": "半导体设备",       # 设备
    "BK1038": "半导体材料",       # 材料
    "BK1039": "芯片设计",         # 设计
    "BK1040": "晶圆制造",         # 制造
    "BK1041": "封装测试",         # 封测
}

# ---- 半导体关键词 ----
SEMI_KEYWORDS: List[str] = [
    "半导体", "芯片", "晶圆", "代工", "封装", "封测", "光刻",
    "刻蚀", "DRAM", "NAND", "HBM", "存储", "功率", "IGBT",
    "SiC", "GaN", "AI芯片", "GPU", "数据中心", "算力",
    "EDA", "IP", "MPU", "MCU", "SoC", "CIS", "射频",
    "硅片", "光刻胶", "靶材", "电子特气", "CMP", "载板",
    "产能", "扩产", "减产", "库存", "去库存", "周期",
    "国产替代", "自主可控", "长鑫", "长江存储",
]

# 新闻过滤剔除过于宽泛、跨行业高频的词，避免大量误报
_NEWS_EXCLUDE = {"IP", "CIS", "周期", "产能", "扩产", "减产", "库存", "去库存"}
SEMI_NEWS_KEYWORDS: List[str] = [k for k in SEMI_KEYWORDS if k not in _NEWS_EXCLUDE]

# 拉丁字母关键词需按词边界匹配（避免 IP 命中 ship/HIP 等）
_ASCII_KEYWORD_RE = {
    kw: re.compile(rf"(?<![a-z0-9]){re.escape(kw.lower())}(?![a-z0-9])")
    for kw in SEMI_NEWS_KEYWORDS
    if kw.isascii()
}


def match_semi_keywords(text: str) -> List[str]:
    """返回文本命中的半导体关键词（拉丁词按词边界匹配）。"""
    lower = text.lower()
    matched: List[str] = []
    for kw in SEMI_NEWS_KEYWORDS:
        if kw.isascii():
            if _ASCII_KEYWORD_RE[kw].search(lower):
                matched.append(kw)
        elif kw in text:
            matched.append(kw)
    return matched
