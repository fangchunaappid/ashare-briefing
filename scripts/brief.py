#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 A 股收盘简报：优先 LLM，失败时用结构化模板兜底。"""
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone

import requests

TZ = timezone(timedelta(hours=8))
MAX_ITEMS = 30
DEFAULT_BASE = "https://open.bigmodel.cn/api/paas/v4"
DEFAULT_MODEL = "glm-4.7-flash"
# 智谱官方标注的免费文本模型（按新到旧）；付费模型欠费时自动切换，不额外花钱
FREE_MODELS = ("glm-4.7-flash", "glm-4.5-flash", "glm-4-flash-250414")

SYSTEM_PROMPT = (
    "你是一名 A 股收盘复盘编辑，熟悉国家队资金、宽基 ETF 份额、电解铝产业链。"
    "只根据用户给出的 JSON 数据写简报，不添油加醋，不输出 JSON 以外的推测。"
)

RULES = """写作规则（必须遵守）：
1. 用简体中文，输出一个有编号的列表（1. 2. 3. ...），最多 30 条；不要标题、不要 Markdown 表格。
2. 事实与数字只能取自输入 JSON。缺什么就写“未查到”，绝不估算、补全或编造。
3. 涉及链接时，只能原样使用 JSON 里 link/url 字段的地址；没有链接的条目不得自行生成链接。
4. 北向资金明细自 2024 年 8 月起不再实时披露，不得编造相关数字。
5. ETF 份额变动：fund_share_change 为正表示净申购（资金流入），为负表示净赎回；必须注明对比区间
   fund_share_change_from → fund_shares_date。如果缺少 fund_share_change，只描述份额存量与统计日期，不比较。
6. 沪铝库存来自 99 期货网周度数据，单位吨；取“沪铝库存_99qh”最新与上一期说明增减。LME 库存数据已长期停更，
   不得引用任何旧值。
7. 巨潮资讯（cninfo）公告是证监会指定信披渠道，有相关公告时优先引用其官方链接。
8. 六个板块按顺序覆盖：市场概览 / 板块热点 / 个股与资金 / 国家队动向 / 工业金属·电解铝 / 消息面。
   每条 1~2 句话，数字带单位（点、亿元、吨、元/吨）。数据确实为零的板块可合并或省略。
9. change_pct 是百分比，change 是涨跌点数（指数）或金额；二者不可混用。不要出现“涨 0.1 点”这类把百分比当点数的写法。
10. 不要自行定性：缩量、放量、大幅流入、资金出逃等词，必须有对应字段（成交量、成交额对比、资金净流入）支撑；
    只有单日成交额而没有对比基准时，只陈述成交额，不写“缩量/放量”。下跌板块的条目只写板块自身涨跌幅，
    不要把“领涨股上涨”写成板块上涨。
"""


def _news_digest(data, per_topic=4):
    """把新闻压缩成“标题 + 链接”列表，控制提示词体积。"""
    out = {}
    for topic, items in (data.get("news") or {}).items():
        picked = []
        for item in (items or [])[:per_topic]:
            title = (item.get("title") or item.get("text") or "").strip()
            if not title:
                continue
            picked.append({"title": title[:160],
                           "link": item.get("link") or item.get("url") or ""})
        if picked:
            out[topic] = picked
    return out


def build_payload(data):
    trimmed = {key: value for key, value in data.items()
               if key not in ("status", "news", "index_kline_tail")}
    trimmed["news"] = _news_digest(data)
    return trimmed


def _try_model(base, api_key, model, messages):
    """对单个模型最多请求两次；返回正文，失败抛异常（附带最后一次响应文本）。"""
    body = {"model": model, "messages": messages, "temperature": 0.3, "reasoning_effort": "low"}
    last, last_text = None, ""
    for attempt in range(2):
        response = None
        try:
            response = requests.post(base + "/chat/completions", json=body, timeout=300, headers={
                "Authorization": "Bearer " + api_key, "Content-Type": "application/json"})
            last_text = response.text or ""
            if response.status_code == 400 and "reasoning_effort" in last_text:
                body.pop("reasoning_effort", None)  # 个别兼容网关不认该字段
                continue
            if response.status_code != 200:
                print("[LLM] %s HTTP %d：%s" % (model, response.status_code, last_text[:200]))
            response.raise_for_status()
            return response.json()["choices"][0]["message"]["content"].strip()
        except Exception as error:  # noqa: BLE001
            last = error
            if '"code":"1113"' in last_text or "余额不足" in last_text:
                raise RuntimeError("MODEL_UNAVAILABLE:" + last_text[:120])
            if attempt == 0:
                time.sleep(3)
    raise RuntimeError(str(last))


def llm_chat(messages):
    api_key = os.environ.get("LLM_API_KEY", "").strip()
    base = (os.environ.get("LLM_BASE_URL", "").strip() or DEFAULT_BASE).rstrip("/")
    if not api_key:
        raise RuntimeError("未配置 LLM_API_KEY")
    primary = os.environ.get("LLM_MODEL", "").strip() or DEFAULT_MODEL
    candidates = [primary] + [model for model in FREE_MODELS if model != primary]
    errors = []
    for model in candidates:
        try:
            text = _try_model(base, api_key, model, messages)
            if not text.strip():
                raise RuntimeError("返回内容为空")
            print("[LLM] 模型 %s 生成成功" % model)
            return text
        except Exception as error:  # noqa: BLE001
            errors.append("%s: %s" % (model, str(error)[:150]))
            print("[LLM] 模型 %s 不可用，尝试下一个" % model)
    raise RuntimeError("所有模型均失败 -> " + " | ".join(errors))


def _fmt(value, digits=2, suffix=""):
    if value is None:
        return "未查到"
    return ("%%.%df%s" % (digits, suffix)) % value


def _pct(value):
    if value is None:
        return "未查到"
    return "%+.2f%%" % value


def _link(item):
    url = (item.get("link") or item.get("url") or "").strip()
    return (" <%s>" % url) if url else ""


def _extract_numbers(text):
    """从简报中提取候选数值（跳过编号、日期、百分比前后缀噪声）。"""
    numbers = set()
    for match in re.finditer(r"(?<![\d.])(\d{1,8}(?:\.\d{1,4})?)(?![\d.])", text):
        value = match.group(1)
        if "." in value:
            numbers.add(float(value))
        else:
            numbers.add(int(value))
    return numbers


def _collect_reference_numbers(data, payload_text):
    """从输入 payload JSON 中收集所有出现过的数值，作为合法数字白名单。"""
    numbers = set()
    for match in re.finditer(r"(?<![\d.])(\d{1,14}(?:\.\d{1,8})?)(?![\d.])", payload_text):
        raw = match.group(1)
        try:
            numbers.add(float(raw))
        except ValueError:  # noqa: PERF203
            continue
        if "." not in raw:
            numbers.add(int(raw))
    return numbers


def verify_numbers(text, data):
    """防幻觉校验：简报中出现的数字必须能在输入 payload 的 JSON 里找到。

    返回 (通过, 原因)。编号/日期类数字已排除；白名单只基于实际传入的 payload。
    """
    payload = build_payload(data)
    payload_text = json.dumps(payload, ensure_ascii=False)
    allowed = _collect_reference_numbers(data, payload_text)
    if not allowed:
        return True, "payload 无数字可比对"
    # 简报正文里去掉行首编号 "12. " 再提取
    body = "\n".join(re.sub(r"^\s*\d+\.\s*", "", line) for line in text.splitlines())
    body = re.sub(r"【(20\d{2})-(\d{2})-(\d{2})[^】]*】", "", body)
    suspicious = []
    for number in sorted(_extract_numbers(body)):
        if number in allowed:
            continue
        # 容忍 LLM 对数字做合理舍入（±0.05 内匹配某个白名单数）
        if any(abs(number - float(value)) <= 0.05 for value in allowed):
            continue
        suspicious.append(number)
    if len(suspicious) > 3:
        return False, "过多未在数据中出现的数字: %s" % suspicious[:8]
    if suspicious:
        print("[校验] 疑似编造数字（容忍≤3 个，通过）:", suspicious[:8])
    return True, "ok"


def filter_seen_news(data, seen_links):
    """过滤已推送过的新闻链接（跨日去重）。seen_links 为历史链接集合。"""
    if not seen_links:
        return data
    news = data.get("news")
    if not news:
        return data
    filtered = {}
    for topic, items in news.items():
        kept = [item for item in (items or [])
                if (item.get("link") or item.get("url") or "") not in seen_links]
        filtered[topic] = kept
    out = dict(data)
    out["news"] = filtered
    return out


def fallback_brief(data):
    """LLM 不可用时的结构化模板：覆盖六板块，全部数字来自采集结果。"""
    lines, index = [], 0

    def add(text):
        nonlocal index
        if index >= MAX_ITEMS:
            return False
        index += 1
        lines.append("%d. %s" % (index, text))
        return True

    day = data.get("date", "")
    add("【%s A股收盘】数据采集完成，以下为收盘要点（模板生成）。" % day)

    indices = data.get("indices") or {}
    parts = []
    for name in ("上证指数", "深证成指", "创业板指"):
        quote = indices.get(name) or {}
        if quote.get("price") is not None:
            parts.append("%s %s 点（%s）" % (name, _fmt(quote.get("price"), 2), _pct(quote.get("change_pct"))))
    if parts:
        add("；".join(parts) + "。")
    turnover = data.get("两市成交额_亿")
    if turnover:
        add("两市合计成交约 %s 亿元（%s 万亿元）。" % (turnover, _fmt(data.get("两市成交额_万亿"), 2)))

    overview = data.get("大盘资金与涨跌家数") or []
    totals = {"advancers": None, "decliners": None, "flat": None}
    inflow_yuan = None
    for row in overview:  # 沪市 + 深市两行分别给家数，合计才是全市场
        for key in totals:
            if row.get(key) is not None:
                totals[key] = (totals[key] or 0) + row[key]
        if row.get("main_inflow_yuan") is not None:
            inflow_yuan = (inflow_yuan or 0) + row["main_inflow_yuan"]
    overview_bits = []
    if totals["advancers"] is not None:
        overview_bits.append("上涨 %d 家、下跌 %d 家、平盘 %d 家"
                             % (totals["advancers"], totals["decliners"] or 0, totals["flat"] or 0))
    if inflow_yuan is not None:
        amount = abs(inflow_yuan) / 1e8
        overview_bits.append("主力资金净%s %s 亿元" % ("流入" if inflow_yuan >= 0 else "流出", _fmt(amount, 1)))
    add("全市场（沪深合计）" + ("，".join(overview_bits) if overview_bits else "涨跌家数与主力资金未查到") + "。")

    for label, key in (("行业领涨", "行业板块领涨"), ("行业领跌", "行业板块领跌")):
        rows = data.get(key) or []
        rows = rows[:5]
        if rows:
            text = "、".join("%s（%s%s）" % (row.get("name"), _pct(row.get("change_pct")),
                                            "，主力净流入%s亿" % row["main_inflow_yi"]
                                            if row.get("main_inflow_yi") is not None else "")
                            for row in rows)
            add("%s：%s。" % (label, text))
    concepts = (data.get("概念板块领涨") or [])[:5]
    if concepts:
        add("概念领涨：%s。" % "、".join("%s（%s）" % (row.get("name"), _pct(row.get("change_pct")))
                                        for row in concepts))

    gainers = (data.get("涨幅榜") or [])[:5]
    if gainers:
        add("个股涨幅榜：%s。" % "、".join("%s %s（%s）" % (row.get("name") or row.get("code"),
                                                        _fmt(row.get("price"), 2),
                                                        _pct(row.get("change_pct")))
                                          for row in gainers))
    turnover_rank = (data.get("成交额榜") or [])[:5]
    if turnover_rank:
        add("成交额榜：%s。" % "、".join("%s（%s 亿元）" % (row.get("name") or row.get("code"),
                                                         _fmt(row.get("amount_yi"), 1))
                                        for row in turnover_rank))

    etfs = data.get("国家队宽基ETF") or []
    for row in etfs:
        text = "%s 收盘 %s（%s）" % (row.get("name") or row.get("_code"), _fmt(row.get("price"), 3),
                                    _pct(row.get("change_pct")))
        if row.get("volume_spike_ratio"):
            text += "，成交量为前 5 日均量的 %.2f 倍" % row["volume_spike_ratio"]
        if row.get("fund_total_shares_yi") is not None:
            text += "；份额 %s 亿份（%s，%s）" % (_fmt(row.get("fund_total_shares_yi"), 2),
                                                 row.get("fund_shares_date") or "日期未查到",
                                                 row.get("_shares_src") or "")
        if row.get("fund_share_change") is not None:
            change = row["fund_share_change"]
            if abs(change) < 0.1e8:  # 小于 100 万份视为持平，避免展示舍入噪声
                text += "；较 %s 基本持平" % row.get("fund_share_change_from")
            else:
                text += "；较 %s %s %s 亿份" % (
                    row.get("fund_share_change_from"),
                    "净申购" if change > 0 else "净赎回", _fmt(abs(change) / 1e8, 2))
        add(text + "。")

    futures = data.get("沪铝主力")
    if futures:
        add("沪铝主力收盘 %s 元/吨（%s）%s。" % (
            _fmt(futures.get("price"), 0), _pct(futures.get("change_pct")),
            "，持仓 %s 手" % _fmt(futures.get("open_interest"), 0) if futures.get("open_interest") else ""))
    lme = data.get("LME铝")
    if lme:
        add("LME 铝 %s 美元/吨（%s）。" % (_fmt(lme.get("price"), 1), _pct(lme.get("change_pct"))))
    else:
        add("LME 铝：未查到（新浪该代码返回空，东财外盘接口失败）。")
    stocks = data.get("铝板块个股") or []
    if stocks:
        add("铝板块个股：%s。" % "、".join("%s %s（%s）" % (row.get("name"), _fmt(row.get("price"), 2),
                                                          _pct(row.get("change_pct")))
                                          for row in stocks))

    inventory = (data.get("库存数据") or {}).get("沪铝库存_99qh") or []
    if len(inventory) >= 2:
        latest, previous = inventory[0], inventory[1]
        change = (latest.get("stock") or 0) - (previous.get("stock") or 0)
        add("沪铝库存（99期货网，周度，吨）：%s 期 %s 吨，较 %s 期 %s 吨%s %s 吨。"
            % (latest["date"], _fmt(latest.get("stock"), 0), previous["date"],
               _fmt(previous.get("stock"), 0), "增加" if change >= 0 else "减少", _fmt(abs(change), 0)))
    elif inventory:
        add("沪铝库存（99期货网）：%s 期 %s 吨，暂无上一期对比。" %
            (inventory[0]["date"], _fmt(inventory[0].get("stock"), 0)))
    else:
        add("沪铝库存：未查到。")

    news = data.get("news") or {}
    for topic in ("官方公告-汇金增持", "国家队", "电解铝库存", "氧化铝", "电解铝产能"):
        items = (news.get(topic) or [])[:2]
        for item in items:
            title = (item.get("title") or item.get("text") or "").strip()
            if title and not add("%s：%s%s" % (topic, title[:120], _link(item))):
                break
    market_news = (news.get("东财滚动要闻") or news.get("新浪财经滚动") or [])[:4]
    for item in market_news:
        title = (item.get("title") or "").strip()
        if title and not add("消息面：%s%s" % (title[:120], _link(item))):
            break

    return "\n".join(lines)


def generate(data):
    payload = build_payload(data)
    user_prompt = (
        "下面是 %s 的 A 股收盘数据（JSON，时间均为北京时间）：\n```json\n%s\n```\n\n%s\n"
        "请直接输出编号列表，不要任何前后说明。"
        % (data.get("date", ""), json.dumps(payload, ensure_ascii=False)[:24000], RULES)
    )
    try:
        text = llm_chat([
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ])
        lines = [line for line in text.splitlines() if line.strip()]
        if len(lines) < 3:
            raise RuntimeError("LLM 返回内容过短")
        print("[LLM] 简报生成成功（%d 行）" % len(lines))
        ok, reason = verify_numbers(text, data)
        if not ok:
            print("[校验] LLM 简报未通过数字校验（%s），改用模板" % reason)
            text = fallback_brief(data)
            print("[模板] 已生成 %d 条要点" % len(text.splitlines()))
        return text
    except Exception as error:  # noqa: BLE001
        print("[LLM] 生成失败，改用模板：", error)
        text = fallback_brief(data)
        print("[模板] 已生成 %d 条要点" % len(text.splitlines()))
        return text


if __name__ == "__main__":
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "data.json"), encoding="utf-8") as handle:
        data = json.load(handle)
    brief = generate(data)
    with open(os.path.join(root, "brief.md"), "w", encoding="utf-8") as handle:
        handle.write(brief)
    print(brief)
