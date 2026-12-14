#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A股收盘数据采集。

数据源分层（全部直连，不依赖 AkShare）：
- 腾讯行情 qt.gtimg.cn / ifzq.gtimg.cn：指数、ETF、交易日判断主源
- 新浪 hq.sinajs.cn / 板块 / 个股榜 / 7x24 / 滚动：各主源的备用
- 东方财富 push2：板块资金、个股榜、涨跌家数、ETF 份额、沪铝/LME（主源，但不唯一；
  接口偶发整站断连，带双域名 + 退避重试，失败后逐项降级）
- 上交所 query.sse.com.cn：ETF 基金份额官方接口（次日上午更新，带统计日期）
- 99 期货网 fx168 接口：沪铝库存（周度，单位：吨）
- 巨潮资讯 / Google News RSS / 东财公告：新闻与公告（带原文链接）

任一数据源失败只写 status，不中断整体；缺失项在简报中如实写“未查到”。
"""
import json
import os
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from html import unescape
from xml.etree import ElementTree as ET

import requests

TZ = timezone(timedelta(hours=8))
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
DATA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SNAPSHOT_PATH = os.path.join(DATA_DIR, "output", "etf_shares.json")

# 国家队常用宽基 ETF：(腾讯代码, 基金代码, 东财 secid)
NATIONAL_ETFS = [("sh510300", "510300", "1.510300"), ("sh510500", "510500", "1.510500"),
                 ("sh510050", "510050", "1.510050"), ("sh512100", "512100", "1.512100")]
ALUMINUM_STOCKS = ["sh601600", "sz000807", "sz000933", "sz002532"]  # 中国铝业/云铝/神火/天山铝业


# ---------------------------------------------------------------- 基础工具
def http_get(url, referer=None, timeout=20, gbk=False, retries=1, headers=None):
    h = {"User-Agent": USER_AGENT}
    if referer:
        h["Referer"] = referer
    if headers:
        h.update(headers)
    last = None
    for attempt in range(retries + 1):
        try:
            response = requests.get(url, headers=h, timeout=timeout)
            response.raise_for_status()
            if gbk:
                response.encoding = "gbk"
            return response.text
        except Exception as error:  # noqa: BLE001
            last = error
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
    raise last


def to_num(value):
    try:
        if value in (None, "", "-"):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def yi(value):
    number = to_num(value)
    return round(number / 1e8, 1) if number else None


# ---------------------------------------------------------------- 腾讯行情
def tencent_quotes(codes):
    raw = http_get("https://qt.gtimg.cn/q=" + ",".join(codes), gbk=True)
    out = {}
    for match in re.finditer(r'v_(\w+)="([^"]*)"', raw):
        key, fields = match.group(1), match.group(2).split("~")
        if len(fields) < 40:
            continue
        amount = None
        try:
            amount = float(fields[35].split("/")[2])
        except (IndexError, ValueError):
            pass
        out[key] = {
            "name": fields[1],
            "price": to_num(fields[3]),
            "prev_close": to_num(fields[4]),
            "open": to_num(fields[5]),
            "change": to_num(fields[31]),
            "change_pct": to_num(fields[32]),
            "high": to_num(fields[33]),
            "low": to_num(fields[34]),
            "amount_yuan": amount,
            "amount_yi": round(amount / 1e8, 1) if amount else None,
            "volume_ratio": to_num(fields[49]) if len(fields) > 49 else None,
            "quote_time": fields[30] if len(fields) > 30 else "",
        }
    return out


def tencent_kline(code, n=6):
    url = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?"
           "param=%s,day,,,%d,qfq" % (code, n))
    payload = json.loads(http_get(url))
    data = payload["data"][code]
    bars = data.get("day") or data.get("qfqday") or []
    return [(bar[0], to_num(bar[5])) for bar in bars]


def sina_kline(code, n=6):
    url = ("https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData"
           "?symbol=%s&scale=240&ma=no&datalen=%d" % (code, n))
    rows = json.loads(http_get(url, referer="https://finance.sina.com.cn"))
    return [(row["day"][:10], to_num(row.get("volume"))) for row in rows]


def daily_kline(code, n=6):
    try:
        bars = tencent_kline(code, n)
        if bars:
            return bars
    except Exception:
        pass
    return sina_kline(code, n)


def sina_quotes(codes):
    """新浪完整行情备用源。"""
    raw = http_get("https://hq.sinajs.cn/list=" + ",".join(codes),
                   referer="https://finance.sina.com.cn", gbk=True)
    out = {}
    for match in re.finditer(r'hq_str_(\w+)="([^"]*)"', raw):
        key, fields = match.group(1), match.group(2).split(",")
        if len(fields) < 32 or to_num(fields[3]) is None:
            continue
        price, prev = to_num(fields[3]), to_num(fields[2])
        amount = to_num(fields[9])
        out[key] = {
            "name": fields[0],
            "price": price,
            "prev_close": prev,
            "open": to_num(fields[1]),
            "change": round(price - prev, 3) if price is not None and prev is not None else None,
            "change_pct": round((price / prev - 1) * 100, 2) if price and prev else None,
            "high": to_num(fields[4]),
            "low": to_num(fields[5]),
            "amount_yuan": amount,
            "amount_yi": round(amount / 1e8, 1) if amount else None,
            "quote_time": (fields[30] + fields[31]).replace("-", "").replace(":", "") if len(fields) > 31 else "",
        }
    return out


def stock_quotes(codes):
    """统一行情入口：腾讯为主，新浪兜底。"""
    try:
        quotes = tencent_quotes(codes)
        if quotes:
            return quotes
    except Exception:
        pass
    return sina_quotes(codes)


# ---------------------------------------------------------------- 东方财富
EM_HOSTS = ("push2.eastmoney.com", "push2delay.eastmoney.com")


def em_json(path, rounds=3):
    """东财 push2 双域名互备 + 退避重试（接口偶发整站断连）。"""
    last = None
    for round_ in range(rounds):
        for host in EM_HOSTS:
            try:
                return json.loads(http_get("https://%s%s" % (host, path), retries=0, timeout=15))
            except Exception as error:  # noqa: BLE001
                last = error
        if round_ < rounds - 1:
            time.sleep((2, 5)[round_])
    raise last


def em_diff(payload):
    diff = (payload.get("data") or {}).get("diff")
    if isinstance(diff, dict):
        diff = list(diff.values())
    return diff or []


def em_boards(board_type, po, pz=8):
    fs = "m:90+t:2+f:!50" if board_type == "industry" else "m:90+t:3+f:!50"
    payload = em_json("/api/qt/clist/get?pn=1&pz=%d&po=%d&np=1&fltt=2&invt=2&fid=f3"
                      "&fs=%s&fields=f3,f12,f14,f62,f128,f136" % (pz, po, fs))
    return [{
        "name": row.get("f14"),
        "change_pct": to_num(row.get("f3")),
        "main_inflow_yuan": to_num(row.get("f62")),
        "main_inflow_yi": yi(row.get("f62")),
        "leader_stock": row.get("f128"),
        "leader_change_pct": to_num(row.get("f136")),
    } for row in em_diff(payload)]


def em_stock_rank(sort_field, pz=10):
    payload = em_json("/api/qt/clist/get?pn=1&pz=%d&po=1&np=1&fltt=2&invt=2&fid=%s"
                      "&fs=m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"
                      "&fields=f2,f3,f5,f6,f12,f14" % (pz, sort_field))
    return [{
        "code": row.get("f12"),
        "name": row.get("f14"),
        "price": to_num(row.get("f2")),
        "change_pct": to_num(row.get("f3")),
        "volume": to_num(row.get("f5")),
        "amount_yuan": to_num(row.get("f6")),
        "amount_yi": yi(row.get("f6")),
    } for row in em_diff(payload)]


def em_market_overview():
    payload = em_json("/api/qt/ulist.np/get?fltt=2&invt=2"
                      "&fields=f12,f14,f62,f104,f105,f106&secids=1.000001,0.399001")
    return [{
        "name": row.get("f14"),
        "main_inflow_yuan": to_num(row.get("f62")),
        "main_inflow_yi": yi(row.get("f62")),
        "advancers": to_num(row.get("f104")),
        "decliners": to_num(row.get("f105")),
        "flat": to_num(row.get("f106")),
    } for row in em_diff(payload)]


def em_quote_extra(secid, fields):
    payload = em_json("/api/qt/stock/get?invt=2&fltt=2&secid=%s&fields=%s" % (secid, fields))
    return payload.get("data") or {}


def em_futures_main(secid):
    data = em_quote_extra(secid, "f43,f58,f60,f170,f47,f48")
    if not data or data.get("f43") in (None, "-", ""):
        return None
    return {
        "name": data.get("f58"),
        "price": to_num(data.get("f43")),
        "prev_close": to_num(data.get("f60")),
        "change_pct": to_num(data.get("f170")),
        "volume": to_num(data.get("f47")),
        "amount": to_num(data.get("f48")),
    }


def em_notices(n=15):
    payload = json.loads(http_get(
        "https://np-anotice-stock.eastmoney.com/api/security/ann?sr=-1&page_size=%d"
        "&page_index=1&ann_type=A&client_source=web&f_node=0&s_node=0" % n))
    out = []
    for item in (payload.get("data") or {}).get("list") or []:
        codes = item.get("codes") or []
        code = codes[0].get("stock_code") if codes else ""
        art = item.get("art_code")
        out.append({
            "title": item.get("title"),
            "stock_code": code,
            "date": (item.get("notice_date") or "")[:10],
            "link": ("https://data.eastmoney.com/notices/detail/%s/%s.html" % (code or "0", art)) if art else "",
        })
    return out


def em_roll_news(n=30):
    payload = json.loads(http_get(
        "https://np-listapi.eastmoney.com/comm/web/getNewsByColumns?client=web&biz=web_news_col"
        "&column=350&order=1&needInteractData=0&page_index=1&page_size=%d&req_trace=%d"
        % (n, int(time.time() * 1000))))
    out = []
    for item in ((payload.get("data") or {}).get("list")) or []:
        out.append({
            "title": item.get("title") or "",
            "link": item.get("uniqueUrl") or item.get("url") or "",
            "time": (item.get("showTime") or "")[:16],
            "source": item.get("mediaName") or "",
        })
    return out


# ---------------------------------------------------------------- 上交所 ETF 份额
def sse_etf_shares():
    """上交所基金规模接口（官方，次日上午更新）。

    返回 {基金代码: {"shares": 份, "date": "YYYY-MM-DD", "name": 简称}}；
    不带统计日期时返回最新一期。TOT_VOL 单位为万份。
    """
    params = {
        "isPagination": "true", "pageHelp.pageSize": "10000", "pageHelp.pageNo": "1",
        "pageHelp.beginPage": "1", "pageHelp.cacheSize": "1", "pageHelp.endPage": "1",
        "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
    }
    url = "https://query.sse.com.cn/commonQuery.do?" + urllib.parse.urlencode(params)
    payload = json.loads(http_get(url, referer="https://www.sse.com.cn/", timeout=25))
    out = {}
    for row in payload.get("result") or []:
        code = str(row.get("SEC_CODE") or "")
        volume = to_num(row.get("TOT_VOL"))
        if code and volume:
            out[code] = {
                "shares": round(volume * 1e4),  # 万份 -> 份
                "date": (row.get("STAT_DATE") or "")[:10],
                "name": row.get("SEC_NAME") or "",
            }
    return out


# ---------------------------------------------------------------- 99 期货网库存
def _99qh_token():
    response = requests.get("https://centerapi.fx168api.com/app/common/v.js",
                            headers={"User-Agent": USER_AGENT, "Referer": "https://www.99qh.com/",
                                     "Origin": "https://www.99qh.com"}, timeout=20)
    response.raise_for_status()
    token = response.headers.get("_pcc")
    if not token:
        raise RuntimeError("99qh 未返回 _pcc 令牌")
    return token


def _99qh_product_id(name="铝"):
    page = http_get("https://www.99qh.com/data/stockIn", headers={"User-Agent": USER_AGENT}, timeout=25)
    match = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', page, re.S)
    if not match:
        raise RuntimeError("99qh 页面结构变化，找不到品种表")
    payload = json.loads(match.group(1))
    for block in payload["props"]["pageProps"]["data"]["varietyListData"]:
        for item in block.get("productList") or []:
            if item.get("name") == name:
                return item.get("productId")
    raise RuntimeError("99qh 品种表里没有 %s" % name)


def inventory_99qh(name="铝", pz=6):
    """99 期货网-大宗商品库存（沪铝为周度，单位：吨）。返回按日期倒序的最近几期。"""
    token = _99qh_token()
    product_id = _99qh_product_id(name)
    params = {
        "productId": product_id, "type": "1", "pageNo": "1", "pageSize": str(pz),
        "startDate": "", "endDate": datetime.now(TZ).strftime("%Y-%m-%d"), "appCategory": "web",
    }
    url = "https://centerapi.fx168api.com/app/qh/api/stock/trend?" + urllib.parse.urlencode(params)
    body = http_get(url, timeout=25, headers={
        "User-Agent": USER_AGENT, "_pcc": token, "site-channel": "003",
        "Content-Type": "application/json;charset=UTF-8",
        "Referer": "https://www.99qh.com", "Origin": "https://www.99qh.com",
    })
    rows = ((json.loads(body).get("data") or {}).get("list")) or []
    out = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 3:
            continue
        out.append({"date": str(row[0])[:10], "close": to_num(row[1]), "stock": to_num(row[2])})
    out.sort(key=lambda item: item["date"], reverse=True)
    return out


# ---------------------------------------------------------------- 新浪板块/排行
def sina_boards(kind):
    """新浪板块列表。字段: 1名称 5涨跌幅 9领涨股涨跌幅 12领涨股名称（无主力资金）。"""
    url = ("https://money.finance.sina.com.cn/q/view/newSinaHy.php" if kind == "industry"
           else "https://money.finance.sina.com.cn/q/view/newFLJK.php?param=class")
    raw = http_get(url, gbk=True)
    rows = []
    for match in re.finditer(r'"(\w+)":"([^"]+)"', raw):
        fields = match.group(2).split(",")
        if len(fields) < 13 or to_num(fields[5]) is None:
            continue
        rows.append({
            "name": fields[1],
            "change_pct": to_num(fields[5]),
            "main_inflow_yuan": None,
            "main_inflow_yi": None,
            "leader_stock": fields[12],
            "leader_change_pct": to_num(fields[9]),
        })
    rows.sort(key=lambda row: row["change_pct"] or 0, reverse=True)
    return rows


def sina_stock_rank(sort_field, pz=10):
    sort = "changepercent" if sort_field == "f3" else "amount"
    url = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
           "Market_Center.getHQNodeData?page=1&num=%d&sort=%s&asc=0&node=hs_a" % (pz, sort))
    rows = json.loads(http_get(url)) or []
    out = []
    for row in rows:
        amount = to_num(row.get("amount"))
        out.append({
            "code": row.get("code"),
            "name": row.get("name"),
            "price": to_num(row.get("trade")),
            "change_pct": to_num(row.get("changepercent")),
            "volume": to_num(row.get("volume")),
            "amount_yuan": amount,
            "amount_yi": round(amount / 1e8, 1) if amount else None,
        })
    return out


# ---------------------------------------------------------------- 新闻与公告
def sina_7x24(n=30):
    payload = json.loads(http_get("https://zhibo.sina.com.cn/api/zhibo/feed"
                                  "?page=1&page_size=%d&zhibo_id=152&tag_id=0" % n))
    items = (((payload.get("result") or {}).get("data") or {}).get("feed") or {}).get("list") or []
    return [{
        "time": item.get("create_time"),
        "text": re.sub(r"<[^>]+>", "", item.get("rich_text") or "")[:220],
        "link": item.get("docurl") or "",
    } for item in items]


def sina_roll_news(n=50):
    payload = json.loads(http_get("https://feed.mix.sina.com.cn/api/roll/get"
                                  "?pageid=153&lid=2516&num=%d&page=1" % n))
    out = []
    for item in (payload.get("result") or {}).get("data") or []:
        ctime = item.get("ctime")
        out.append({
            "title": re.sub(r"<[^>]+>", "", item.get("title") or ""),
            "link": item.get("url") or "",
            "time": datetime.fromtimestamp(int(ctime), TZ).strftime("%m-%d %H:%M")
                    if ctime and str(ctime).isdigit() else "",
            "source": item.get("media_name") or "",
        })
    return out


def google_news(query, n=6):
    url = ("https://news.google.com/rss/search?q=" + urllib.parse.quote(query)
           + "&hl=zh-CN&gl=CN&ceid=CN:zh-Hans")
    root = ET.fromstring(http_get(url, timeout=20))
    items = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        source = item.find("source")
        items.append({
            "title": re.sub(r"\s*-\s*[^-]{1,30}$", "", title),
            "link": (item.findtext("link") or "").strip(),
            "pubDate": (item.findtext("pubDate") or "").strip(),
            "source": (source.text or "").strip() if source is not None else "",
        })
        if len(items) >= n:
            break
    return items


def cninfo_announcements(searchkey, days=3, n=8):
    """巨潮资讯网公告检索（证监会指定信披平台），返回官方原文链接。"""
    end = datetime.now(TZ).strftime("%Y-%m-%d")
    start = (datetime.now(TZ) - timedelta(days=days)).strftime("%Y-%m-%d")
    out = []
    succeeded = 0
    for column in ("sse", "szse"):
        body = ("pageNum=1&pageSize=%d&column=%s&tabName=fulltext"
                "&searchkey=%s&seDate=%s~%s" % (n, column, urllib.parse.quote(searchkey), start, end))
        request = urllib.request.Request(
            "http://www.cninfo.com.cn/new/hisAnnouncement/query", data=body.encode("utf-8"),
            headers={"User-Agent": USER_AGENT, "Content-Type": "application/x-www-form-urlencoded",
                     "X-Requested-With": "XMLHttpRequest"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                payload = json.loads(response.read().decode("utf-8", "replace"))
        except Exception:
            continue
        succeeded += 1
        for item in payload.get("announcements") or []:
            title = re.sub(r"</?em>", "", item.get("announcementTitle") or "").strip()
            sec_name = (item.get("secName") or "").strip()
            # 巨潮检索是全文匹配，会带入正文提及关键词的无关公告；只保留标题/证券简称命中的
            if searchkey not in title and searchkey not in sec_name:
                continue
            adjunct = item.get("adjunctUrl") or ""
            out.append({
                "title": title,
                "sec_name": sec_name,
                "date": datetime.fromtimestamp((item.get("announcementTime") or 0) / 1000, TZ).strftime("%Y-%m-%d"),
                "url": ("http://static.cninfo.com.cn/" + adjunct) if adjunct else None,
                "source": "巨潮资讯",
            })
    if not succeeded:
        raise RuntimeError("巨潮两个栏目均请求失败")
    seen, unique = set(), []
    for item in out:
        if item["title"] not in seen:
            seen.add(item["title"])
            unique.append(item)
    return unique[:n]


# ---------------------------------------------------------------- ETF 份额快照
def load_snapshot():
    try:
        with open(SNAPSHOT_PATH, encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return {}


def save_snapshot(etfs):
    snapshot = {}
    for row in etfs or []:
        if row.get("fund_total_shares") and row.get("fund_shares_date"):
            snapshot[row["_code"]] = {
                "shares": row["fund_total_shares"],
                "date": row["fund_shares_date"],
                "name": row.get("name"),
            }
    try:
        os.makedirs(os.path.dirname(SNAPSHOT_PATH), exist_ok=True)
        with open(SNAPSHOT_PATH, "w", encoding="utf-8") as handle:
            json.dump(snapshot, handle, ensure_ascii=False, indent=1)
        return True
    except Exception as error:  # noqa: BLE001
        print("[快照] 写入失败:", error)
        return False


# ---------------------------------------------------------------- 主采集
def collect():
    today = datetime.now(TZ).strftime("%Y-%m-%d")
    data = {"date": today, "fetch_time": datetime.now(TZ).isoformat(), "status": {}}
    previous = load_snapshot()
    print("[快照] 已加载 ETF 份额历史快照（%d 只）" % len(previous))

    def status(name, ok, note=""):
        data["status"][name] = ("ok" if ok else "失败") + (("(%s)" % note) if note else "")

    # 1) 交易日校验：上证指数当日是否有K线
    try:
        bars = daily_kline("sh000001", 6)
        data["index_kline_tail"] = bars
        if not bars:
            raise RuntimeError("K线为空")
        data["trading_day"] = bars[-1][0] == today
        status("交易日校验", True)
    except Exception as error:  # noqa: BLE001
        try:
            quote = tencent_quotes(["sh000001"]).get("sh000001") or {}
            quote_day = (quote.get("quote_time") or "")[:8]
            data["trading_day"] = quote_day == today.replace("-", "") if quote_day else None
            status("交易日校验", data["trading_day"] is not None, "K线失败改用快照时间")
        except Exception as error2:  # noqa: BLE001
            data["trading_day"] = None
            data["index_kline_tail"] = []
            status("交易日校验", False, str(error)[:50] + "|" + str(error2)[:50])
    if data["trading_day"] is not True:
        return data

    # 2) 收盘校验：指数快照必须是今天且不早于 15:00
    try:
        quote = stock_quotes(["sh000001"]).get("sh000001") or {}
        quote_time = quote.get("quote_time") or ""
        if quote_time and not (quote_time[:8] == today.replace("-", "") and quote_time[8:14] >= "150000"):
            data["trading_day"] = "盘中/快照未收盘(%s)" % quote_time
            return data
    except Exception:  # noqa: BLE001
        pass  # 校验失败不拦截，以K线交易日判断为准

    # 3) 指数与两市成交额：腾讯为主，新浪兜底
    try:
        try:
            quotes = tencent_quotes(["sh000001", "sz399001", "sz399006"])
        except Exception:  # noqa: BLE001
            quotes = sina_quotes(["sh000001", "sz399001", "sz399006"])
        sh_index, sz_index, chinext = quotes.get("sh000001"), quotes.get("sz399001"), quotes.get("sz399006")
        data["indices"] = {"上证指数": sh_index, "深证成指": sz_index, "创业板指": chinext}
        if sh_index and sz_index and sh_index.get("amount_yuan") and sz_index.get("amount_yuan"):
            total = sh_index["amount_yuan"] + sz_index["amount_yuan"]
            data["两市成交额_元"] = total
            data["两市成交额_亿"] = round(total / 1e8)
            data["两市成交额_万亿"] = round(total / 1e12, 2)
        status("指数行情", True)
    except Exception as error:  # noqa: BLE001
        status("指数行情", False, str(error)[:80])

    # 4) 板块热点：东财（含主力资金）为主，新浪兜底（无资金字段）
    try:
        data["行业板块领涨"] = em_boards("industry", po=1)
        data["行业板块领跌"] = em_boards("industry", po=0)
        data["概念板块领涨"] = em_boards("concept", po=1)
        status("板块数据", True)
    except Exception as error:  # noqa: BLE001
        try:
            industries, concepts = sina_boards("industry"), sina_boards("concept")
            data["行业板块领涨"] = industries[:8]
            data["行业板块领跌"] = list(reversed(industries[-8:]))
            data["概念板块领涨"] = concepts[:8]
            status("板块数据", True, "新浪备用源(无主力资金)")
        except Exception as error2:  # noqa: BLE001
            status("板块数据", False, str(error)[:40] + "|新浪:" + str(error2)[:40])

    # 5) 个股榜：东财为主，新浪兜底
    try:
        data["涨幅榜"] = em_stock_rank("f3")
        data["成交额榜"] = em_stock_rank("f6")
        status("个股榜", True)
    except Exception as error:  # noqa: BLE001
        try:
            data["涨幅榜"] = sina_stock_rank("f3")
            data["成交额榜"] = sina_stock_rank("f6")
            status("个股榜", True, "新浪备用源")
        except Exception as error2:  # noqa: BLE001
            status("个股榜", False, str(error)[:40] + "|新浪:" + str(error2)[:40])

    # 6) 大盘资金与涨跌家数（仅东财有公开接口，失败则简报写“未查到”）
    try:
        data["大盘资金与涨跌家数"] = em_market_overview()
        status("大盘资金", True)
    except Exception as error:  # noqa: BLE001
        status("大盘资金", False, str(error)[:80])

    # 7) 国家队宽基ETF：行情/日K来自腾讯，份额东财→上交所
    try:
        etf_quotes = stock_quotes([code for code, _, _ in NATIONAL_ETFS])
        sse_shares = None
        etfs = []
        for code, fund_code, secid in NATIONAL_ETFS:
            row = dict(etf_quotes.get(code) or {"name": fund_code})
            row["_code"] = fund_code
            try:
                bars = daily_kline(code, 6)
                if len(bars) >= 2 and bars[-1][0] == today:
                    previous_volumes = [volume for _, volume in bars[:-1] if volume]
                    average = sum(previous_volumes) / len(previous_volumes) if previous_volumes else None
                    row["today_volume"] = bars[-1][1]
                    if average:
                        row["prev_avg_volume"] = round(average, 2)
                        row["volume_spike_ratio"] = round(bars[-1][1] / average, 2)
            except Exception:  # noqa: BLE001
                pass
            shares, shares_date, shares_source = None, "", ""
            try:  # 东财 f84：总份额（份），每日更新
                extra = em_quote_extra(secid, "f58,f84")
                shares = to_num(extra.get("f84"))
                if shares:
                    shares_date, shares_source = today, "东财"
            except Exception:  # noqa: BLE001
                pass
            if not shares:  # 上交所官方接口（次日上午更新，带统计日期）
                try:
                    if sse_shares is None:
                        sse_shares = sse_etf_shares()
                    entry = sse_shares.get(fund_code)
                    if entry:
                        shares, shares_date, shares_source = entry["shares"], entry["date"], "上交所"
                except Exception:  # noqa: BLE001
                    if sse_shares is None:
                        sse_shares = {}
            if shares:
                row["fund_total_shares"] = shares
                row["fund_total_shares_yi"] = round(shares / 1e8, 2)
                row["fund_shares_date"] = shares_date
                row["_shares_src"] = shares_source
                previous_shares = (previous.get(fund_code) or {})
                if (previous_shares.get("shares") and previous_shares.get("date")
                        and previous_shares["date"] != shares_date):
                    row["fund_total_shares_prev"] = previous_shares["shares"]
                    row["fund_share_change"] = round(shares - previous_shares["shares"], 0)
                    row["fund_share_change_from"] = previous_shares["date"]
            etfs.append(row)
        data["国家队宽基ETF"] = etfs
        status("宽基ETF", True, "" if any(row.get("fund_total_shares") for row in etfs)
               else "份额暂未取到")
    except Exception as error:  # noqa: BLE001
        status("宽基ETF", False, str(error)[:80])

    # 8) 沪铝：东财主力连续 → 新浪沪铝连续
    futures = None
    try:
        futures = em_futures_main("113.alm")
    except Exception:  # noqa: BLE001
        futures = None
    if not futures:
        try:
            raw = http_get("https://hq.sinajs.cn/list=nf_AL0", referer="https://finance.sina.com.cn", gbk=True)
            match = re.search(r'"([^"]*)"', raw)
            if match:
                fields = match.group(1).split(",")
                if len(fields) >= 19:
                    price, prev_settle = to_num(fields[8]), to_num(fields[10])
                    if price and prev_settle:
                        futures = {
                            "name": "沪铝主力/连续(%s)" % fields[0],
                            "price": price,
                            "prev_settlement": prev_settle,
                            "change_pct": round((price / prev_settle - 1) * 100, 2),
                            "open": to_num(fields[2]),
                            "high": to_num(fields[3]),
                            "low": to_num(fields[4]),
                            "open_interest": to_num(fields[13]),
                            "quote_date": fields[17],
                        }
        except Exception:  # noqa: BLE001
            futures = None
    data["沪铝主力"] = futures
    status("沪铝期价", futures is not None)

    # 9) LME 铝：东财外盘 → 新浪外盘（新浪该代码目前返回空）
    lme = None
    try:
        lme = em_futures_main("109.LALT")
        if lme:
            lme["source"] = "eastmoney"
    except Exception:  # noqa: BLE001
        lme = None
    if not lme:
        try:
            raw = http_get("https://hq.sinajs.cn/list=hf_ALI", referer="https://finance.sina.com.cn", gbk=True)
            match = re.search(r'"([^"]*)"', raw)
            if match and match.group(1).strip():
                fields = match.group(1).split(",")
                price, prev = to_num(fields[0]), to_num(fields[7]) if len(fields) > 7 else None
                if price and prev:
                    lme = {"name": "LME铝(3个月)", "price": price, "prev_close": prev,
                           "change_pct": round((price / prev - 1) * 100, 2), "source": "sina"}
        except Exception:  # noqa: BLE001
            lme = None
    data["LME铝"] = lme
    status("LME铝", lme is not None)

    # 10) 铝板块个股
    try:
        data["铝板块个股"] = list(stock_quotes(ALUMINUM_STOCKS).values())
        status("铝个股", True)
    except Exception as error:  # noqa: BLE001
        status("铝个股", False, str(error)[:80])

    # 11) 沪铝库存（99期货网，周度，单位：吨）
    try:
        rows = inventory_99qh("铝")
        if rows:
            data["库存数据"] = {"沪铝库存_99qh": rows}
            status("沪铝库存(99qh)", True, "最新 %s" % rows[0]["date"])
        else:
            data["库存数据"] = {}
            status("沪铝库存(99qh)", False, "接口无数据")
    except Exception as error:  # noqa: BLE001
        data["库存数据"] = {}
        status("沪铝库存(99qh)", False, str(error)[:80])

    # 12) 新闻与公告（全部带原文链接）
    news = {}
    topics = [
        ("A股收盘", "A股 收盘 沪指"),
        ("国家队", "汇金 OR 国家队 ETF 增持"),
        ("电解铝库存", "电解铝 社会库存 OR LME铝库存"),
        ("氧化铝", "氧化铝 价格 利润"),
        ("电解铝产能", "电解铝 产能 政策 电价"),
        ("铝板块", "电解铝 板块 中国铝业"),
    ]
    for key, query in topics:
        try:
            news[key] = google_news(query)
            status("新闻-" + key, True)
        except Exception as error:  # noqa: BLE001
            news[key] = []
            status("新闻-" + key, False, str(error)[:60])
    try:
        news["新浪7x24快讯"] = sina_7x24()
        status("新浪7x24", True)
    except Exception as error:  # noqa: BLE001
        news["新浪7x24快讯"] = []
        status("新浪7x24", False, str(error)[:60])
    try:
        news["新浪财经滚动"] = sina_roll_news()
        status("新浪滚动", True)
    except Exception as error:  # noqa: BLE001
        news["新浪财经滚动"] = []
        status("新浪滚动", False, str(error)[:60])
    try:
        news["东方财富公告"] = em_notices()
        status("公告", True)
    except Exception as error:  # noqa: BLE001
        news["东方财富公告"] = []
        status("公告", False, str(error)[:60])
    try:
        news["东财滚动要闻"] = em_roll_news()
        status("东财滚动", True)
    except Exception as error:  # noqa: BLE001
        news["东财滚动要闻"] = []
        status("东财滚动", False, str(error)[:60])
    try:
        news["官方公告-汇金增持"] = cninfo_announcements("汇金")
        status("公告-汇金(巨潮)", True, "" if news["官方公告-汇金增持"] else "近3日无相关公告")
    except Exception as error:  # noqa: BLE001
        news["官方公告-汇金增持"] = []
        status("公告-汇金(巨潮)", False, str(error)[:60])
    try:
        news["官方公告-份额变动"] = cninfo_announcements("基金份额变动")
        status("公告-份额变动(巨潮)", True, "" if news["官方公告-份额变动"] else "近3日无相关公告")
    except Exception as error:  # noqa: BLE001
        news["官方公告-份额变动"] = []
        status("公告-份额变动(巨潮)", False, str(error)[:60])
    data["news"] = news

    if data.get("国家队宽基ETF") and save_snapshot(data["国家队宽基ETF"]):
        data["status"]["ETF份额快照"] = "ok"

    return data


if __name__ == "__main__":
    result = collect()
    out = os.path.join(DATA_DIR, "data.json")
    with open(out, "w", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=1)
    print("交易日:", result.get("trading_day"), "| 已写入", out)
    print("各数据源状态:", json.dumps(result.get("status", {}), ensure_ascii=False))