#!/usr/bin/env python3
"""Collect public GitHub profile metrics; never mark stale fallback data as fresh."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import json
import os

ROOT = Path(__file__).resolve().parents[1]
USERNAME = os.getenv("GITHUB_USERNAME", "zshebjtzs")
TOKEN = os.getenv("GITHUB_TOKEN", "")
OUTPUT = ROOT / "data" / "stats.json"


def request_json(url, method="GET", payload=None):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "zshebjtzs-profile-stats",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    data = json.dumps(payload).encode() if payload is not None else None
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=headers, method=method)
    with urlopen(req, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def search_count(query):
    url = "https://api.github.com/search/commits?" + urlencode({"q": query, "per_page": 1})
    return int(request_json(url).get("total_count", 0))


def issue_count(query):
    url = "https://api.github.com/search/issues?" + urlencode({"q": query, "per_page": 1})
    return int(request_json(url).get("total_count", 0))


def collect_repositories():
    repos, page = [], 1
    while True:
        url = "https://api.github.com/users/" + USERNAME + "/repos?" + urlencode({
            "type": "owner", "per_page": 100, "page": page, "sort": "updated"
        })
        batch = request_json(url)
        repos.extend(r for r in batch if not r.get("fork") and not r.get("private"))
        if len(batch) < 100:
            break
        page += 1
    return repos


def collect_contributions(now):
    start = now - timedelta(days=364)
    query = """
    query($login: String!, $from: DateTime!, $to: DateTime!) {
      user(login: $login) {
        contributionsCollection(from: $from, to: $to) {
          contributionCalendar {
            totalContributions
            weeks { contributionDays { date contributionCount } }
          }
        }
      }
    }
    """
    payload = {
        "query": query,
        "variables": {
            "login": USERNAME,
            "from": start.strftime("%Y-%m-%dT00:00:00Z"),
            "to": now.strftime("%Y-%m-%dT23:59:59Z"),
        },
    }
    result = request_json("https://api.github.com/graphql", method="POST", payload=payload)
    if result.get("errors"):
        raise RuntimeError("GitHub GraphQL returned errors: " + json.dumps(result["errors"]))
    user = (result.get("data") or {}).get("user") or {}
    calendar = user.get("contributionsCollection", {}).get("contributionCalendar")
    if not calendar:
        raise RuntimeError("Contribution calendar is unavailable")
    days = [
        {"date": d["date"], "count": int(d["contributionCount"])}
        for week in calendar.get("weeks", [])
        for d in week.get("contributionDays", [])
        if d.get("date")
    ]
    return {
        "total": int(calendar.get("totalContributions", 0)),
        "days": days,
        "fetched_at": now.isoformat(),
    }


def main():
    now = datetime.now(timezone.utc)
    fetched_at = now.isoformat()

    # Required sources are fail-fast. The previous snapshot remains untouched on error.
    repos = collect_repositories()
    metrics = {
        "total_commits": search_count(f"author:{USERNAME}"),
        "total_pull_requests": issue_count(f"author:{USERNAME} type:pr"),
        "total_issues": issue_count(f"author:{USERNAME} type:issue"),
        "followers": int(request_json(f"https://api.github.com/users/{USERNAME}").get("followers", 0)),
    }
    contributions = collect_contributions(now)

    languages = {}
    language_failures = []
    for repo in repos:
        try:
            values = request_json(repo["languages_url"])
            for name, size in values.items():
                languages[name] = languages.get(name, 0) + int(size)
        except (HTTPError, URLError, TimeoutError, ValueError, KeyError) as exc:
            language_failures.append({"repository": repo.get("full_name"), "error": str(exc)})

    data = {
        "schema_version": 2,
        "username": USERNAME,
        "generated_at": fetched_at,
        "source": "GitHub REST and GraphQL APIs; public data only",
        "source_status": {
            "repositories": {"status": "success", "fetched_at": fetched_at},
            "metrics": {"status": "success", "fetched_at": fetched_at},
            "contribution_calendar": {"status": "success", "fetched_at": contributions["fetched_at"]},
            "languages": {
                "status": "partial" if language_failures else "success",
                "fetched_at": fetched_at,
                "failed_repository_count": len(language_failures),
                "failures": language_failures[:20],
            },
        },
        "metrics": {
            **metrics,
            "public_repositories": len(repos),
            "stars": sum(int(r.get("stargazers_count", 0)) for r in repos),
            "forks": sum(int(r.get("forks_count", 0)) for r in repos),
            "yearly_contributions": contributions["total"],
        },
        "languages": dict(sorted(languages.items(), key=lambda item: item[1], reverse=True)[:8]),
        "contributions": contributions,
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Updated public GitHub profile statistics from successful API responses.")
    if language_failures:
        print(f"Warning: language data is partial; {len(language_failures)} repositories could not be queried.")


if __name__ == "__main__":
    main()
