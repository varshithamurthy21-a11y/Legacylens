"""Minimal GitHub REST helpers (diff download + one sticky PR comment)."""
from __future__ import annotations

import json
import os

import requests

from .report import MARKER

API = os.getenv("GITHUB_API_URL", "https://api.github.com")


def event_context() -> dict:
    path = os.getenv("GITHUB_EVENT_PATH")
    if not path or not os.path.exists(path):
        return {}
    ev = json.load(open(path))
    pr = ev.get("pull_request") or {}
    return {"repo": os.getenv("GITHUB_REPOSITORY") or ev.get("repository", {}).get("full_name"),
            "number": pr.get("number"), "title": pr.get("title", ""), "body": pr.get("body") or "",
            "head_sha": pr.get("head", {}).get("sha"),
            "server": os.getenv("GITHUB_SERVER_URL", "https://github.com")}


class GitHub:
    def __init__(self, token: str, repo: str):
        self.repo = repo
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                               "X-GitHub-Api-Version": "2022-11-28"})

    def pr_diff(self, number: int) -> str:
        r = self.s.get(f"{API}/repos/{self.repo}/pulls/{number}", headers={"Accept": "application/vnd.github.v3.diff"}, timeout=30)
        r.raise_for_status()
        return r.text

    def upsert_comment(self, number: int, body: str) -> str:
        """Edit our previous comment if there is one, so re-runs don't spam the PR."""
        url = f"{API}/repos/{self.repo}/issues/{number}/comments"
        page = 1
        while True:
            r = self.s.get(url, params={"per_page": 100, "page": page}, timeout=30)
            r.raise_for_status()
            items = r.json()
            for c in items:
                if MARKER in (c.get("body") or ""):
                    self.s.patch(f"{API}/repos/{self.repo}/issues/comments/{c['id']}", json={"body": body}, timeout=30).raise_for_status()
                    return "updated"
            if len(items) < 100:
                break
            page += 1
        self.s.post(url, json={"body": body}, timeout=30).raise_for_status()
        return "created"
