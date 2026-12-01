"""X API v2 collector (pay-per-use).

Reads each creator's recent original posts (no retweets, no replies) with
public metrics. Needs X_BEARER_TOKEN in .env. Posts are billed per post
returned, so `max_per_creator` and `since_id` keep the bill small: after the
first sync, only posts newer than the last one stored are fetched.

Check current prices at https://docs.x.com/x-api/getting-started/pricing.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import httpx

from brand.db import Database
from brand.models import PostIn

API = "https://api.x.com/2"
EST_COST_PER_POST_USD = 0.005  # list price at time of writing; check the pricing page
EST_COST_PER_USER_USD = 0.010


class XApiError(RuntimeError):
    pass


@dataclass
class SyncStats:
    posts: int = 0
    user_lookups: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def est_cost_usd(self) -> float:
        return round(self.posts * EST_COST_PER_POST_USD + self.user_lookups * EST_COST_PER_USER_USD, 3)


class XApiCollector:
    name = "x_api"

    def __init__(
        self, bearer_token: str, creators: list[str], db: Database,
        max_per_creator: int = 20, client: httpx.Client | None = None,
    ):
        if not bearer_token:
            raise XApiError("X_BEARER_TOKEN is not set in .env")
        self.creators = [c.lstrip("@") for c in creators]
        self.db = db
        self.max_per_creator = max(5, min(100, max_per_creator))  # API limits: 5..100
        self.client = client or httpx.Client(
            base_url=API, headers={"Authorization": f"Bearer {bearer_token}"}, timeout=30
        )
        self.stats = SyncStats()

    def _get(self, path: str, params: dict | None = None) -> dict:
        r = self.client.get(path, params=params)
        if r.status_code == 429:
            raise XApiError("Rate limited by X (HTTP 429). Try again later.")
        if r.status_code in (401, 403):
            raise XApiError(f"X refused the request (HTTP {r.status_code}). Check X_BEARER_TOKEN and credits.")
        if r.status_code >= 400:
            raise XApiError(f"X API error {r.status_code}: {r.text[:300]}")
        return r.json()

    def user_id(self, username: str) -> str:
        data = self._get(f"/users/by/username/{username}")
        self.stats.user_lookups += 1
        if "data" not in data:
            raise XApiError(f"User @{username} not found")
        return data["data"]["id"]

    def fetch_creator(self, username: str) -> list[PostIn]:
        uid = self.user_id(username)
        params = {
            "max_results": self.max_per_creator,
            "exclude": "retweets,replies",
            "tweet.fields": "created_at,public_metrics,note_tweet",
        }
        since = self.db.latest_external_id(username)
        if since:
            params["since_id"] = since
        data = self._get(f"/users/{uid}/tweets", params)
        posts = []
        for t in data.get("data", []) or []:
            m = t.get("public_metrics", {}) or {}
            text = (t.get("note_tweet") or {}).get("text") or t.get("text", "")
            posts.append(
                PostIn(
                    creator=username,
                    text=text,
                    url=f"https://x.com/{username}/status/{t['id']}",
                    published_at=t.get("created_at"),
                    likes=m.get("like_count"),
                    reposts=(m.get("retweet_count") or 0) + (m.get("quote_count") or 0),
                    replies=m.get("reply_count"),
                    views=m.get("impression_count"),
                    bookmarks=m.get("bookmark_count"),
                    source="x_api",
                    external_id=t["id"],
                )
            )
        self.stats.posts += len(posts)
        return posts

    def fetch(self) -> list[PostIn]:
        out: list[PostIn] = []
        for username in self.creators:
            try:
                out.extend(self.fetch_creator(username))
            except XApiError as e:
                self.stats.errors.append(f"@{username}: {e}")
                if "429" in str(e) or "refused" in str(e):
                    break
        return out


def estimate_cost(n_creators: int, max_per_creator: int) -> float:
    return round(n_creators * (max_per_creator * EST_COST_PER_POST_USD + EST_COST_PER_USER_USD), 2)
