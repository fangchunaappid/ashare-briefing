# ashare-briefing

每个交易日收盘后（北京时间 18:00）自动采集 A 股市场数据，用大模型生成收盘简报，推送到飞书群，并把当日原始数据与简报归档到 `data` 分支。

## 功能

- 市场概览：上证指数、深证成指、创业板指、两市成交额、涨跌家数与主力资金
- 板块热点：行业/概念领涨领跌、主力净流入、领涨股
- 个股与资金：涨幅榜、成交额榜
- 国家队动向：4 只宽基 ETF（510300/510500/510050/512100）行情、成交量放大倍数、基金份额及跨日增减
- 工业金属·电解铝：沪铝主力、LME 铝、铝板块个股、99 期货网沪铝周度库存
- 消息面：Google News 六大主题、新浪 7x24、新浪/东财滚动新闻、东财公告、巨潮资讯官方公告（均带原文链接）

非交易日或尚未收盘（行情时间早于 15:00）时静默结束，不发送任何消息。
- **防编造校验**：LLM 简报中的数字会与采集数据交叉比对，超阈值不符时自动回退到模板简报
- **新闻跨日去重**：已推送过的新闻链接记录在 `data` 分支，次日自动过滤
- **失败告警**：workflow 失败时自动推送到飞书

## 目录结构

```
.github/workflows/briefing.yml   定时与手动触发
scripts/run.py                   编排：采集 → 门槛校验 → 简报 → 推送 → 归档
scripts/collect.py               数据采集（全部直连，不依赖 AkShare）
scripts/brief.py                 LLM 简报 + 模板兜底
scripts/push.py                  飞书分片推送
scripts/archive.py               GitHub API 归档到 data 分支
scripts/history.py               data 分支历史管理（已推送判断/ETF快照/新闻去重）
scripts/notify.py                workflow 失败时的飞书告警
tests/test_offline.py            离线单元测试（pytest，不联网）
```

## Secrets

| 名称 | 必填 | 说明 |
| :--- | :--- | :--- |
| `FEISHU_WEBHOOK` | 是 | 飞书群机器人 Webhook 地址 |
| `LLM_API_KEY` | 否 | OpenAI 兼容接口密钥；缺省时使用模板简报 |
| `LLM_BASE_URL` | 否 | 默认 `https://open.bigmodel.cn/api/paas/v4` |
| `LLM_MODEL` | 否 | 默认 `glm-4.7-flash`；付费模型欠费（1113）时自动切换到免费模型 |

`GITHUB_TOKEN` 由 Actions 自动提供，需要 workflow 的 `permissions: contents: write`（已配置）。

## 触发

- 定时：`schedule: 0 10 * * *`（UTC）= 北京时间每天 18:00，非交易日自动跳过
- 手动：Actions 页面 `Run workflow`
- 外部兜底：cron-job.org 调用 workflow_dispatch（与原来一致，无需改动）

同一自然日只推送一次：推送成功后归档 `data/{日期}.json` 到 data 分支，下次运行时检测到该文件即跳过（不再依赖 Actions Cache，不会被 7 天清理）。`--force` 或 workflow 手动运行可强制再推。

## 数据源与降级

| 数据 | 主源 | 备用 |
| :--- | :--- | :--- |
| 指数/ETF/交易日 | 腾讯行情、腾讯日 K | 新浪行情/日 K |
| 板块、个股榜、涨跌家数 | 东方财富 push2（双域名 + 3 轮退避） | 新浪板块/排行（无主力资金） |
| ETF 份额 | 东财 f84 | 上交所 `query.sse.com.cn`（带统计日期，次日上午更新） |
| 沪铝期价 | 东财 113.alm | 新浪 nf_AL0 |
| LME 铝 | 东财 109.LALT | 新浪 hf_ALI（目前返回空）→ 简报写“未查到” |
| 沪铝库存 | 99 期货网（`_pcc` 令牌 → stock/trend，周度，吨） | 无，失败写“未查到” |

每项采集独立 try，结果记入 `data.json` 的 `status`，单项失败不影响其他部分。

## 本地运行

```powershell
pip install -r requirements.txt
$env:FEISHU_WEBHOOK = "https://open.feishu.cn/open-apis/bot/v2/hook/xxx"   # 仅正式推送需要
python scripts/run.py --dry-run     # 只采集 + 生成，写 data.json / brief.md
python scripts/run.py --no-llm      # 跳过 LLM，直接用模板
python scripts/run.py               # 正式：采集 + 生成 + 推送 + 归档
```

`--dry-run` 不会发消息、不会归档。正式运行会真实推送飞书，请确认后再执行。

## 归档

`archive.py` 通过 GitHub REST API 把 `data.json` 和 `brief.md` 写到 `data` 分支的 `data/{YYYY-MM-DD}.json` / `data/{YYYY-MM-DD}.brief.md`，不需要在工作区切分支，归档失败只记日志，不影响推送结果。`history.py` 额外维护 `data/etf_shares.json`（ETF 份额快照）和 `data/pushed_news.json`（已推送新闻链接），全部走 data 分支而非 Actions Cache。

## 测试

```powershell
pip install pytest
python -m pytest tests/ -v
```

全部为离线测试，不联网、不调用 LLM、不推送飞书。
