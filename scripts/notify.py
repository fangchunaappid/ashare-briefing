#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""workflow 失败时的飞书告警（推送一段文本，不依赖采集结果）。"""
import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)

import requests  # noqa: E402


def notify(text):
    webhook = os.environ.get("FEISHU_WEBHOOK", "").strip()
    if not webhook:
        print("[告警] 未配置 FEISHU_WEBHOOK，跳过告警")
        return False
    payload = {"msg_type": "text", "content": {"text": text[:4000]}}
    try:
        response = requests.post(webhook, json=payload, timeout=30)
        body = response.json()
        code = body.get("code", body.get("StatusCode"))
        if code == 0:
            print("[告警] 已发送")
            return True
        print("[告警] 发送失败：", body)
    except Exception as error:  # noqa: BLE001
        print("[告警] 发送异常：", error)
    return False


def main():
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    job = os.environ.get("GITHUB_JOB", "briefing")
    url = "https://github.com/%s/actions/runs/%s" % (repo, run_id) if repo and run_id else ""
    text = "❌ A股简报 workflow 失败\n仓库：%s\n任务：%s\n%s\n\n日志摘要：\n%s" % (
        repo or "未知", job, url, sys.stdin.read()[:3000] if not sys.stdin.isatty() else "")
    notify(text)


if __name__ == "__main__":
    main()
