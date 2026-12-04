# 2026-12-02 tradingview_screener 上游删除与 L1 去依赖

## 发生了什么

- `tradingview-screener`（作者 shner-elmo）**整个项目从 PyPI 删除**（`/pypi/…/json` 与 `/simple/` 均 404），GitHub 仓库 `shner-elmo/TradingView-Screener` 同日消失，无公开声明。
- 同生态 `tradingview-mcp-server` 被置为 archived、索引零文件；作者转做 `tradingmcp`，PR #150（2026-12-01）移除全部 TradingView 工具。
- 最可能的触发点：同生态 `tvscreener` 作者公开写明 **2026-11-30 收到 TradingView 律师函**（ToS §12 禁止 undocumented endpoints、§3 禁止基于其内容做产品）。
- 后果：`unified-finance-mcp 0.4.4` 依赖 `tradingview-screener>=3.0`，**新用户 `pip install` 100% 失败**；mcpo 的 `uvx --refresh` 每次都解析失败。
- 孤儿文件（2026-12-02 实测仍 200，sha256 与索引一致，**随时可能消失**）：
  - wheel `tradingview_screener-3.2.2-py3-none-any.whl` sha256 `e2e46332c1c4102ea2eb986538b0e3a901731804b5084be091c9af317fb2d9f6`
  - sdist `tradingview_screener-3.2.2.tar.gz` sha256 `cf0407c64cf10fec5b5e7454b8d1dc5a19f8c9adb111b68a5671a35afe50e4ca`

## 本轮做了什么（L1：只摘被删的包）

- `pyproject.toml`：删除 `tradingview-screener>=3.0`。
- `server.py`：删除 `tradingview_screener` eager import（pandas eager import 一并删除——它只是为 Query 的死锁规避）。
- `providers/tradingview.py`：删除 `screener()` 与 `MARKET_TO_TV_SCREENER`；`FILTER_COLUMNS`/`SORT_COLUMNS` 后来在 2026-12-03 一并删除（Yahoo 迁移后只剩 `LEGACY_UNSERVED={"rsi"}` 用于报错说明）。
- `tools/screener.py`：当时 `CHAIN = ["fmp"]`（已被 2026-12-03 的 Yahoo 迁移取代，见下文）。
- `tools/_tv_scanners.py`：两处 `Query` 改为走 `tradingview_ta`：
  - `_multi_tf_patterns` → `_fetch_analysis`（screener slug 仍由 `EXCHANGE_NAME_TO_TV_MARKET` 决定）；
  - `egx_fibonacci` → 从 TA `indicators` 读 `High.1M/3M/6M`、`price_52_week_*`、`High.All`，缺失时回退 pivot R3/S3（原行为）。
  - `candle_pattern` 的 TA-only venue 拦截已删除（现在 TA 路径本来就支持这些 venue；无 vendored 币种表时报 `No symbols found`）。
- 测试：`tests/test_tools_screener.py` 重写为 FMP-only；`tests/test_provider_tradingview.py` 删除 screener 用例；`tests/test_containers.py` / `tests/test_coinlist.py` 的 Query mock 改为 `tradingview_ta.get_multiple_analysis`。
- 验证：`pytest -q -m "not integration"` → **789 passed, 3 skipped**；`ruff check .` 干净；工具面不变（mcpo `/finance/openapi.json` 仍 30 paths）。

## 还没做（L2，需排期）

- `tradingview_ta` 仍在用（仍打 TradingView scanner 接口，法律风险残留；其 GitHub 自 2024-03 archived）。
- L2：摘掉 `tradingview_ta`，technicals 改为 yfinance/futu K 线自算指标；`cex_market` 改交易所公共 REST；退役 `tv_scan`/`tv_analyze`/`egx_market` 三个容器（它们本质是扫全市场，没有 screener 数据源无法重建）。
- 发布：需要打 tag 发新版本，新用户才能装；发版后 mcpo 的 `--offline` 才能改回 `--refresh`。

## 运维备注

- mcpo 当前 `finance` 用 `uvx --offline`（2026-12-02 应急），依赖 uv 缓存里的解析结果；缓存清理/镜像再升缓存版本会断，发版后应改回 `--refresh`。
- compose 里 `mcpo.user: "0:0"` 是同日修复（新镜像默认 `USER 1000`，写不了 root 属主的 `/config/uv-cache`，导致崩溃循环 1009 次），不要丢。

## 2026-12-03 追加：screener 迁到 Yahoo（L1.5）

- FMP 免费档实测**不支持** company-screener：`/api/v3/stock-screener` 403 legacy、
  `/stable/company-screener` 402 Restricted Endpoint → `run_screener` 曾经等于不可用。
- 新 backend：`YahooProvider.screener()`（yfinance >=1.8 的 `yf.screen` + `EquityQuery`），
  免费、无需 key、US only、单次 ≤250 行；`CHAIN=["yahoo"]`，`source="fmp"` 仅作显式 legacy。
- 可用字段：price / market_cap / pe_ratio / change_percent / volume / dividend_yield；
  `rsi` 不是 Yahoo screener 字段，工具层直接拒绝（不再走路由）。
- 字段映射（yfinance 1.8.0 实测）：intradayprice / intradaymarketcap /
  peratio.lasttwelvemonths / percentchange / dayvolume / **dividendyield**（无
  `.lasttwelvemonths` 后缀）。
- 实现要点：`size` 与 `count` 同时传（yfinance 会给自定义查询补默认 count=25）；
  无过滤时不能构造单操作数 AND（ValueError）；`change_percent`/`dividend_yield`
  是 Yahoo 的百分数直通（0.44 = 0.44%）；`region=us` 含 OTC/ADR。
- 测试：`tests/test_provider_yahoo.py` 的 screener 段 + `tests/test_tools_screener.py`；
  respx 不可用（yfinance 走 curl_cffi），monkeypatch `yf.screen`。

## 2026-12-04 追加：Yahoo 两个局限的处理

- **OTC/粉单噪音**：实测 `region=us` + mcap>=1e9 的 250 行样本里 ~40% 是
  PNK/OQX/OID。现在默认加 `exchange IS-IN [NMS,NGM,NCM,NYQ,ASE,PCX]`（Nasdaq 三层 +
  NYSE + NYSE American + NYSE Arca），total 从 6521 降到 2648。代价：OTC ADR
  （如 RHHBY/LVMUY）被排除；需要全池时设 `FINANCE_MCP_SCREENER_INCLUDE_OTC=1`。
- **限速**：yfinance 走 curl_cffi，不能用 `http.PoliteClient`。provider 内用
  `threading.Lock + settings.min_host_delay`（默认 0.5s）串行化并间隔 `yf.screen`
  调用（在工作线程内 sleep，不阻塞事件循环）。未做 TTL 缓存与 429 自动重试：
  Yahoo 无可靠 Retry-After，立即重试可能加重封禁，先让错误如实上报。
- 替代源调研结论：FMP screener 付费（Starter $19/月起）；Finviz robots 禁止自定义
  screener；Nasdaq 筛选接口 undocumented 且无 PE/股息；Tiingo/Polygon/EODHD 免费档
  不含 screener。Yahoo 仍是唯一免费且字段可用的选择。

## 2026-12-04 追加：tradingview_ta 处置（pin + vendor，L2 排期）

- 现状：PyPI 3.3.0（2022-10-05，未 yanked）；GitHub `AnalyzerREST/python-tradingview-ta`
  自 **2024-06-13 归档**，main 最后提交 2023-04-29；MIT；无维护中的 fork；未发现针对它的
  公开 C&D/DMCA（“不存在”未验证）。
- 合规：直接 POST `scanner.tradingview.com`，与 `tvscreener`（2026-11-30 收到律师函）行为同类；
  ToS §12(a) 禁止 undocumented endpoints、§12(e) 禁止分发使能软件、§3 仅限 display-only。
  风险：自用 Medium；**公开 PyPI 再分发 High**；上游撤包 Medium；无人维护 High（已发生）。
- 处置（用户 2026-12-04 裁决）：`pyproject.toml` 精确 pin `tradingview-ta==3.3.0`；
  wheel/sdist 落到 `vendor/`（sha256 见 `vendor/README.md`，`tests/test_vendor_artifacts.py` 校验）。
  **vendor 只保供应、不解决合规**。
- L2：把 technicals 改为本地 OHLCV 指标引擎、cex 改交易所公共 API、退役
  `tv_scan`/`tv_analyze`/`egx_market`，之后从公开包移除 `tradingview-ta`。待排期。
