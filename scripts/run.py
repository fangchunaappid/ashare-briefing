#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""主流程：采集 → 交易日/收盘门槛 → 生成简报 → 推送飞书 → 归档。

用法：
    python scripts/run.py            # 正常：采集、生成、推送、归档
    python scripts/run.py --dry-run  # 只采集和生成，写 data.json/brief.md，不推送不归档
    python scripts/run.py --no-llm   # 跳过 LLM，直接用模板简报（可配合 --dry-run）
"""
import argparse
import json
import os
import sys
import time

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SCRIPT_DIR)
sys.path.insert(0, SCRIPT_DIR)

import archive  # noqa: E402
import brief  # noqa: E402
import collect  # noqa: E402
import push  # noqa: E402


def write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="不推送、不归档")
    parser.add_argument("--no-llm", action="store_true", help="跳过 LLM，用模板简报")
    args = parser.parse_args()

    print("== 1/4 采集数据并校验交易日 ==")
    data = collect.collect()
    print("数据源状态:", json.dumps(data.get("status", {}), ensure_ascii=False, indent=1))
    data_path = os.path.join(ROOT, "data.json")
    with open(data_path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=1)

    if data.get("trading_day") is not True:
        print("非交易日或无法确认已收盘（%s），静默结束，不推送。" % data.get("trading_day"))
        return 0

    print("== 2/4 生成简报 ==")
    text = brief.fallback_brief(data) if args.no_llm else brief.generate(data)
    brief_path = os.path.join(ROOT, "brief.md")
    write_text(brief_path, text)
    print("简报已写入 %s（%d 字符）" % (brief_path, len(text)))
    print("---- 简报预览（前 600 字）----")
    print(text[:600])

    if args.dry_run:
        print("== dry-run：跳过推送与归档 ==")
        print("简报条数:", len(text.splitlines()))
        return 0

    print("== 3/4 推送飞书 ==")
    result = push.push(text)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not result.get("ok"):
        return 1
    # 推送成功才写“当日已推送”标记，workflow 会把它存入 Actions Cache 供当天去重
    marker = os.path.join(ROOT, "output", "sent_marker")
    os.makedirs(os.path.dirname(marker), exist_ok=True)
    with open(marker, "w") as handle:
        handle.write(time.strftime("%Y-%m-%d %H:%M:%S %z"))
    print("推送成功：%d 条消息全部发送。" % result.get("total_chunks", 1))

    print("== 4/4 归档数据 ==")
    archive.archive(data_path, data.get("date") or time.strftime("%Y-%m-%d"))
    return 0


if __name__ == "__main__":
    sys.exit(main())