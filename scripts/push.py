#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""飞书群机器人分片推送：单条 ≤3800 字符，失败重试一次。"""
import os
import time

import requests

CHUNK_LIMIT = 3800


def split_text(text, limit=CHUNK_LIMIT):
    chunks, current = [], ""
    for line in text.splitlines():
        while len(line) > limit:  # 极端长行硬切
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) + 1 > limit:
            chunks.append(current)
            current = line
        else:
            current = (current + "\n" + line) if current else line
    if current:
        chunks.append(current)
    return chunks


def send_one(webhook, text):
    payload = {"msg_type": "text", "content": {"text": text}}
    last = None
    for attempt in range(2):
        try:
            response = requests.post(webhook, json=payload, timeout=30)
            payload_json = response.json()
            code = payload_json.get("code", payload_json.get("StatusCode"))
            if code == 0:
                return True, ""
            last = "code=%s msg=%s" % (code, payload_json.get("msg") or payload_json.get("StatusMessage"))
        except Exception as error:  # noqa: BLE001
            last = str(error)
        if attempt == 0:
            print("[飞书] 发送失败（%s），3 秒后重试" % last)
            time.sleep(3)
    return False, str(last)


def push(text):
    webhook = os.environ.get("FEISHU_WEBHOOK", "").strip()
    if not webhook:
        return {"ok": False, "error": "未配置 FEISHU_WEBHOOK", "total_chunks": 0}
    chunks = split_text(text)
    total = len(chunks)
    for index, chunk in enumerate(chunks, 1):
        prefix = "（第%d/共%d条）\n" % (index, total) if total > 1 else ""
        ok, error = send_one(webhook, prefix + chunk)
        if not ok:
            return {"ok": False, "error": error, "failed_chunk": index, "total_chunks": total}
        print("[飞书] 第 %d/%d 条发送成功（%d 字符）" % (index, total, len(chunk)))
        if index < total:
            time.sleep(0.5)
    return {"ok": True, "total_chunks": total}