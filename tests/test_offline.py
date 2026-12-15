# -*- coding: utf-8 -*-
"""离线单元测试：不联网，覆盖纯函数逻辑。

运行：pytest tests/ -v
"""
import os
import sys

SCRIPT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
sys.path.insert(0, SCRIPT_DIR)

import brief  # noqa: E402
import push  # noqa: E402


# ---------------------------------------------------------------- push.split_text
def test_short_text_single_chunk():
    text = "1. 第一条\n2. 第二条"
    chunks = push.split_text(text)
    assert len(chunks) == 1
    assert chunks[0] == text


def test_long_text_multi_chunk_line_boundary():
    lines = ["第%d行 %s" % (i, "内容" * 30) for i in range(200)]
    text = "\n".join(lines)
    chunks = push.split_text(text, limit=500)
    assert len(chunks) > 1
    for chunk in chunks:
        assert len(chunk) <= 500
    assert "".join(chunk.replace("\n", "") for chunk in chunks) == text.replace("\n", "")


def test_extreme_long_line_hard_cut():
    text = "超长" * 3000
    chunks = push.split_text(text, limit=3800)
    assert len(chunks) == 2
    assert chunks[0] + chunks[1] == text


def test_empty_text():
    assert push.split_text("") == []


# ---------------------------------------------------------------- brief 数字提取与校验
DATA = {
    "date": "2026-12-15",
    "indices": {"上证指数": {"name": "上证指数", "price": 3456.78, "change_pct": 0.52}},
    "两市成交额_亿": 15234,
    "news": {},
    "status": {},
}


def test_numbers_from_data_pass():
    text = "1. 上证指数 3456.78 点（+0.52%），两市成交 15234 亿元。"
    ok, reason = brief.verify_numbers(text, DATA)
    assert ok, reason


def test_small_noise_passes():
    text = "1. 上证指数 3456.78 点，涨 0.52%。"
    ok, _ = brief.verify_numbers(text, DATA)
    assert ok


def test_fabricated_numbers_fail():
    text = ("1. 上证指数 8888.88 点，主力净流入 9999 亿元。2. 创业板指 4567.89 点。"
            "3. 成交 7777 亿元。4. 沪铝 22222 元/吨。")
    ok, reason = brief.verify_numbers(text, DATA)
    assert not ok
    assert "编造" in reason or "未在数据" in reason


def test_empty_payload_passes():
    ok, reason = brief.verify_numbers("1. 任意 12345 数字", {"date": "2026-12-15", "news": {}, "status": {}})
    assert ok


# ---------------------------------------------------------------- 新闻去重
def test_filter_seen_links():
    data = {"news": {
        "要闻": [{"title": "已推过", "link": "https://old.com/1"},
                 {"title": "新的", "link": "https://new.com/2"}],
        "公告": [{"title": "旧公告", "url": "https://old.com/3"}],
    }}
    out = brief.filter_seen_news(data, {"https://old.com/1", "https://old.com/3"})
    assert out["news"]["要闻"] == [{"title": "新的", "link": "https://new.com/2"}]
    assert out["news"]["公告"] == []


def test_no_seen_links_unchanged():
    data = {"news": {"要闻": [{"title": "x", "link": "https://a.com"}]}}
    assert brief.filter_seen_news(data, set()) is data


# ---------------------------------------------------------------- 模板简报
def test_basic_template():
    data = {
        "date": "2026-12-15",
        "indices": {
            "上证指数": {"name": "上证指数", "price": 3456.78, "change_pct": 0.52},
            "深证成指": {"name": "深证成指", "price": 12345.67, "change_pct": -0.31},
            "创业板指": {"name": "创业板指", "price": 2345.67, "change_pct": 1.02},
        },
        "两市成交额_亿": 15234,
        "两市成交额_万亿": 1.52,
        "news": {},
    }
    text = brief.fallback_brief(data)
    assert "【2026-12-15" in text
    assert "上证指数" in text and "3456.78" in text
    assert "15234" in text


def test_template_with_empty_data():
    text = brief.fallback_brief({"date": "2026-12-15", "news": {}})
    assert text.startswith("1. 【2026-12-15")


# ---------------------------------------------------------------- history（本地无 token 时静默）
def test_history_local_returns_empty(monkeypatch):
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    import history
    assert history.already_sent("2026-12-15") is False
    assert history.load_etf_snapshot() == {}
    assert history.load_pushed_news() == {}
    assert history.save_pushed_news(["https://x.com"]) is False
