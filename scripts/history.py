#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""data 分支历史管理：已推送判断、ETF 份额快照、已推新闻链接。

把这三类跨日状态统一存到仓库的 data 分支，替代 Actions Cache：
- data/{date}.json 已存在 => 当日已推送，跳过（替代 sent_marker 缓存）
- data/etf_shares.json   => ETF 份额最新快照（替代 etf_shares 缓存）
- data/pushed_news.json  => 最近已推送的新闻链接（防跨日重复）

所有操作失败只打印日志并返回 False/空值，不中断主流程。
"""
import base64
import json
import os
import time

import requests

API = "https://api.github.com"


def _headers(token):
    return {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"}


def _request(method, path, token, **kwargs):
    response = requests.request(method, API + path, headers=_headers(token), timeout=30, **kwargs)
    if response.status_code >= 400:
        raise RuntimeError("%s %s -> %d: %s" % (method, path, response.status_code, response.text[:200]))
    return response.json() if response.content else {}


def _repo_token():
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    return repo, token


def _ensure_branch(repo, token):
    """data 分支不存在时从默认分支 HEAD 创建。返回最新 commit sha。"""
    try:
        ref = _request("GET", "/repos/%s/git/ref/heads/data" % repo, token)
        return ref["object"]["sha"]
    except Exception:  # noqa: BLE001  分支不存在
        repo_info = _request("GET", "/repos/" + repo, token)
        base = repo_info.get("default_branch") or "main"
        base_ref = _request("GET", "/repos/%s/git/ref/heads/%s" % (repo, base), token)
        base_sha = base_ref["object"]["sha"]
        try:
            _request("POST", "/repos/%s/git/refs" % repo, token,
                     json={"ref": "refs/heads/data", "sha": base_sha})
        except Exception as error:  # noqa: BLE001  并发创建时已存在
            print("[history] 创建 data 分支返回：", str(error)[:120])
        ref = _request("GET", "/repos/%s/git/ref/heads/data" % repo, token)
        return ref["object"]["sha"]


def _commit_files(repo, token, files, message):
    """把 {path: bytes} 提交到 data 分支，一次 commit。返回 True/False。"""
    try:
        branch_sha = _ensure_branch(repo, token)
        commit = _request("GET", "/repos/%s/git/commits/%s" % (repo, branch_sha), token)
        tree_sha = commit["tree"]["sha"]
        tree_items = []
        for path, content in files.items():
            blob = _request("POST", "/repos/%s/git/blobs" % repo, token, json={
                "content": base64.b64encode(content).decode("ascii"), "encoding": "base64"})
            tree_items.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        tree = _request("POST", "/repos/%s/git/trees" % repo, token, json={
            "base_tree": tree_sha, "tree": tree_items})
        new_commit = _request("POST", "/repos/%s/git/commits" % repo, token, json={
            "message": message, "tree": tree["sha"], "parents": [branch_sha]})
        last = None
        for attempt in range(3):
            try:
                _request("PATCH", "/repos/%s/git/refs/heads/data" % repo, token,
                         json={"sha": new_commit["sha"], "force": False})
                return True
            except Exception as error:  # noqa: BLE001
                last = error
                time.sleep(2 * (attempt + 1))
        print("[history] 更新 data 分支失败：", str(last)[:200])
        return False
    except Exception as error:  # noqa: BLE001
        print("[history] 提交失败：", str(error)[:200])
        return False


def _read_file(repo, token, path):
    try:
        payload = _request("GET", "/repos/%s/contents/%s?ref=data" % (repo, path), token)
        return base64.b64decode(payload.get("content") or "")
    except Exception:  # noqa: BLE001  404 或网络问题
        return None


def already_sent(date):
    """data/{date}.json 是否已存在（即当日已推送）。"""
    repo, token = _repo_token()
    if not repo or not token:
        return False
    try:
        _request("GET", "/repos/%s/contents/data/%s.json?ref=data" % (repo, date), token)
        return True
    except Exception:  # noqa: BLE001
        return False


def load_etf_snapshot():
    repo, token = _repo_token()
    if not repo or not token:
        return {}
    raw = _read_file(repo, token, "etf_shares.json")
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def load_pushed_news():
    repo, token = _repo_token()
    if not repo or not token:
        return {}
    raw = _read_file(repo, token, "pushed_news.json")
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def save_pushed_news(links, keep=200):
    """把本日推送过的新闻链接合并进 pushed_news.json（保留最近 keep 条）。"""
    repo, token = _repo_token()
    if not repo or not token or not links:
        return False
    existing = load_pushed_news()
    merged = list(dict.fromkeys((existing.get("links") or []) + list(links)))[-keep:]
    payload = {"updated": time.strftime("%Y-%m-%d %H:%M:%S"), "links": merged}
    return _commit_files(repo, token, {"pushed_news.json": json.dumps(
        payload, ensure_ascii=False, indent=1).encode("utf-8")},
        "chore(data): 更新已推送新闻链接")


def save_etf_snapshot(etfs):
    snapshot = {}
    for row in etfs or []:
        if row.get("fund_total_shares") and row.get("fund_shares_date"):
            snapshot[row["_code"]] = {
                "shares": row["fund_total_shares"],
                "date": row["fund_shares_date"],
                "name": row.get("name"),
            }
    if not snapshot:
        return False
    repo, token = _repo_token()
    if not repo or not token:
        return False
    return _commit_files(repo, token, {"etf_shares.json": json.dumps(
        snapshot, ensure_ascii=False, indent=1).encode("utf-8")},
        "chore(data): 更新 ETF 份额快照")
