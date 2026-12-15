#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""通过 GitHub REST API 把 data.json + brief.md 归档到 data 分支。

workflow 里已有 contents: write 权限，用内置 GITHUB_TOKEN（GitHub App 临时令牌）。
不再在运行目录里 git checkout data，避免工作区文件冲突导致任务失败。
归档失败只记日志，不影响推送结果。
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
            print("[归档] 创建 data 分支返回：", str(error)[:120])
        ref = _request("GET", "/repos/%s/git/ref/heads/data" % repo, token)
        return ref["object"]["sha"]


def archive(data_path, date, brief_path=None):
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not repo or not token:
        print("[归档] 未配置 GITHUB_REPOSITORY/GITHUB_TOKEN，跳过（本地运行属正常）。")
        return False
    try:
        branch_sha = _ensure_branch(repo, token)
        commit = _request("GET", "/repos/%s/git/commits/%s" % (repo, branch_sha), token)
        tree_sha = commit["tree"]["sha"]

        tree_items = []
        for path, source in (("data/%s.json" % date, data_path),
                             ("data/%s.brief.md" % date, brief_path)):
            if not source or not os.path.exists(source):
                continue
            with open(source, "rb") as handle:
                raw = handle.read()
            blob = _request("POST", "/repos/%s/git/blobs" % repo, token,
                            json={"content": base64.b64encode(raw).decode("ascii"), "encoding": "base64"})
            tree_items.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        if not tree_items:
            print("[归档] 无可归档文件")
            return False
        tree = _request("POST", "/repos/%s/git/trees" % repo, token, json={
            "base_tree": tree_sha, "tree": tree_items})
        new_commit = _request("POST", "/repos/%s/git/commits" % repo, token, json={
            "message": "chore(data): 归档 %s 收盘数据" % date,
            "tree": tree["sha"],
            "parents": [branch_sha],
        })
        last = None
        for attempt in range(3):
            try:
                _request("PATCH", "/repos/%s/git/refs/heads/data" % repo, token,
                         json={"sha": new_commit["sha"], "force": False})
                print("[归档] 已提交 %d 个文件到 data 分支（%s）" % (len(tree_items), new_commit["sha"][:8]))
                return True
            except Exception as error:  # noqa: BLE001
                last = error
                time.sleep(2 * (attempt + 1))
        print("[归档] 更新 data 分支失败：", str(last)[:200])
        return False
    except Exception as error:  # noqa: BLE001
        print("[归档] 失败（不影响推送）：", str(error)[:200])
        return False


if __name__ == "__main__":
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ok = archive(os.path.join(root, "data.json"), time.strftime("%Y-%m-%d"),
                 os.path.join(root, "brief.md"))
    print("归档结果:", ok)
