#!/usr/bin/env python3
"""Collect public GitHub activity into data/ without publishing unreviewed records."""
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from common import dump_json, load_json

API = "https://api.github.com"
USERNAME = os.environ.get("GITHUB_USERNAME", "zshebjtzs")
TOKEN = os.environ.get("GITHUB_TOKEN", "")
STATE_PATH = "data/sync-state.json"
MAX_SEARCH_PAGES = 10  # GitHub Search API exposes at most 1,000 results per query.
HEADERS = {
    "Accept": "application/vnd.github+json",
    "User-Agent": "living-developer-profile/1.0",
    "X-GitHub-Api-Version": "2022-11-28",
}
if TOKEN:
    HEADERS["Authorization"] = f"Bearer {TOKEN}"


def get_json(url):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def paginate(url, max_pages=10):
    out = []
    for page in range(1, max_pages + 1):
        separator = "&" if "?" in url else "?"
        data = get_json(f"{url}{separator}per_page=100&page={page}")
        if not data:
            break
        out.extend(data)
        if len(data) < 100:
            break
    else:
        print(f"Pagination reached its {max_pages}-page safety limit: {url}", file=sys.stderr)
    return out


def search_items(query, kind):
    encoded = urllib.parse.quote(query, safe=":+><=-")
    items = []
    total_count = None
    for page in range(1, MAX_SEARCH_PAGES + 1):
        url = f"{API}/search/issues?q={encoded}&sort=updated&order=desc&per_page=100&page={page}"
        data = get_json(url)
        if data.get("incomplete_results"):
            raise RuntimeError(f"GitHub Search API marked {kind} results incomplete.")
        total_count = int(data.get("total_count", 0))
        items.extend(data.get("items", []))
        if len(items) >= total_count or len(data.get("items", [])) < 100:
            break
    if total_count is not None and len(items) < total_count:
        raise RuntimeError(
            f"GitHub Search API returned only {len(items)} of {total_count} {kind} results. "
            "The 1,000-result search cap was reached; narrow the query before advancing the sync checkpoint."
        )
    return [normalize_search_item(x, kind) for x in items]


def search_commits(query):
    encoded = urllib.parse.quote(query, safe=":><=-")
    items = []
    total_count = None
    for page in range(1, MAX_SEARCH_PAGES + 1):
        url = f"{API}/search/commits?q={encoded}&sort=committer-date&order=desc&per_page=100&page={page}"
        data = get_json(url)
        if data.get("incomplete_results"):
            raise RuntimeError("GitHub Commit Search marked results incomplete.")
        total_count = int(data.get("total_count", 0))
        items.extend(data.get("items", []))
        if len(items) >= total_count or len(data.get("items", [])) < 100:
            break
    if total_count is not None and len(items) < total_count:
        raise RuntimeError(
            f"GitHub Commit Search returned only {len(items)} of {total_count} results. "
            "The 1,000-result search cap was reached; narrow the query before advancing the sync checkpoint."
        )
    return [normalize_commit(item) for item in items]


def normalize_search_item(item, kind):
    repo = item.get("repository") or {}
    repository_name = repo.get("full_name")
    if not repository_name:
        repository_url = item.get("repository_url") or ""
        marker = "/repos/"
        if marker in repository_url:
            repository_name = repository_url.split(marker, 1)[1].strip("/")
    number = item.get("number")
    actual_kind = "pull_request" if item.get("pull_request") else "issue"
    merged = bool(item.get("pull_request", {}).get("merged_at"))
    state = "merged" if actual_kind == "pull_request" and merged else item.get("state", "unknown")
    return {
        "id": item.get("node_id") or item.get("html_url"),
        "source": "github",
        "repository": repository_name,
        "url": item.get("html_url"),
        "type": actual_kind,
        "title": item.get("title") or f"{kind} #{number}",
        "description": (item.get("body") or "").strip()[:500],
        "status": state,
        "created_at": item.get("created_at"),
        "updated_at": item.get("updated_at"),
        "author": item.get("user", {}).get("login"),
        "number": number,
        "merged": merged,
        "review_status": "pending",
    }


def normalize_commit(item):
    commit = item.get("commit") or {}
    author = item.get("author") or {}
    message = (commit.get("message") or "").strip()
    return {
        "id": f"commit:{item.get('sha')}",
        "source": "github_commit_search",
        "repository": (item.get("repository") or {}).get("full_name"),
        "url": item.get("html_url"),
        "type": "commit",
        "title": message.splitlines()[0][:180] if message else "Commit",
        "description": message[:500],
        "status": "committed",
        "created_at": (commit.get("author") or {}).get("date"),
        "updated_at": (commit.get("committer") or {}).get("date") or (commit.get("author") or {}).get("date"),
        "author": author.get("login") or (commit.get("author") or {}).get("name"),
        "sha": item.get("sha"),
        "review_status": "pending",
    }


def normalize_event(event):
    actor = (event.get("actor") or {}).get("login")
    if not actor or actor.lower() != USERNAME.lower():
        return None
    typ = event.get("type")
    payload = event.get("payload") or {}
    repo = (event.get("repo") or {}).get("name")
    base = {
        "id": f"event:{event.get('id')}",
        "source": "github_event",
        "repository": repo,
        "created_at": event.get("created_at"),
        "updated_at": event.get("created_at"),
        "author": actor,
        "review_status": "pending",
    }
    if typ == "PushEvent":
        commits = payload.get("commits") or []
        if not commits:
            return None
        return {**base, "type": "push", "title": f"Pushed updates to {repo}",
                "description": f"{len(commits)} commit(s) in this push.", "status": "pushed",
                "commit_count": len(commits), "url": f"https://github.com/{repo}/commits"}
    if typ == "PullRequestReviewEvent":
        pr = payload.get("pull_request") or {}
        return {**base, "type": "review", "title": f"Reviewed: {pr.get('title', 'Pull request')}",
                "description": "", "status": payload.get("action", "submitted"),
                "url": pr.get("html_url")}
    if typ == "ReleaseEvent":
        rel = payload.get("release") or {}
        return {**base, "type": "release", "title": rel.get("name") or rel.get("tag_name") or "Published a release",
                "description": (rel.get("body") or "")[:500], "status": payload.get("action", "published"),
                "url": rel.get("html_url")}
    return None


def main():
    try:
        now = datetime.now(timezone.utc)
        state = load_json(STATE_PATH, {}) or {}
        last_collected = state.get("last_collected_at")
        since = None
        if last_collected:
            previous = datetime.fromisoformat(last_collected.replace("Z", "+00:00"))
            # Two-day overlap protects against delayed indexing and timestamp boundary races.
            since = (previous - timedelta(days=2)).date().isoformat()
        date_filter = f" updated:>={since}" if since else ""

        owned = paginate(f"{API}/users/{USERNAME}/repos?type=owner&sort=updated", max_pages=10)
        repos = [{
            "id": r.get("id"), "full_name": r.get("full_name"), "description": r.get("description"),
            "html_url": r.get("html_url"), "default_branch": r.get("default_branch"),
            "language": r.get("language"), "topics": r.get("topics", []),
            "updated_at": r.get("updated_at"), "pushed_at": r.get("pushed_at"),
            "archived": r.get("archived"), "fork": r.get("fork"),
        } for r in owned]

        activities = []
        activities += search_items(f"author:{USERNAME} is:pr{date_filter}", "pull_request")
        activities += search_items(f"author:{USERNAME} is:issue{date_filter}", "issue")
        commit_filter = f" committer-date:>={since}" if since else ""
        activities += search_commits(f"author:{USERNAME}{commit_filter}")
        events = paginate(f"{API}/users/{USERNAME}/events/public", max_pages=3)
        for event in events:
            item = normalize_event(event)
            if item:
                activities.append(item)

        by_id = {}
        for item in activities:
            key = item.get("id")
            if not key:
                continue
            old = by_id.get(key)
            if old is None or (item.get("updated_at") or "") >= (old.get("updated_at") or ""):
                by_id[key] = item

        seen = set(state.get("seen_ids") or [])
        seen.update(by_id)
        payload = {
            "generated_at": now.isoformat(),
            "username": USERNAME,
            "collection_mode": "full_backfill" if not last_collected else "incremental_with_two_day_overlap",
            "since": since,
            "repositories": repos,
            "activities": sorted(by_id.values(), key=lambda x: x.get("updated_at") or "", reverse=True),
        }
        dump_json("data/collected-activity.json", payload)
        dump_json(STATE_PATH, {
            "last_collected_at": now.isoformat(),
            "previous_collected_at": last_collected,
            "seen_ids": sorted(seen)[-5000:],
            "last_run": {
                "completed_at": now.isoformat(),
                "repository_count": len(repos),
                "activity_count": len(by_id),
                "collection_mode": payload["collection_mode"],
                "since": since,
                "status": "success",
            },
        })
        print(f"Collected {len(repos)} owned repositories and {len(by_id)} activity candidates.")
    except Exception as exc:
        print(f"Collection failed; sync checkpoint was not advanced: {exc}", file=sys.stderr)
        raise


if __name__ == "__main__":
    main()
