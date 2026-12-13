#!/usr/bin/env python3
"""Validate freshness and verify generated pages contain the latest reviewed activity."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
from common import load_yaml

ROOT = Path(__file__).resolve().parents[1]
MAX_AGE = timedelta(days=3)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def parse_time(value, label):
    require(bool(value), f"Missing timestamp: {label}")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def main():
    now = datetime.now(timezone.utc)
    stats = json.loads((ROOT / "data/stats.json").read_text(encoding="utf-8"))
    generated_at = parse_time(stats.get("generated_at"), "stats.generated_at")
    require(now - generated_at <= MAX_AGE, "Statistics snapshot is older than 3 days.")
    contribution_status = (stats.get("source_status") or {}).get("contribution_calendar") or {}
    require(contribution_status.get("status") == "success", "Contribution calendar was not fetched successfully.")
    contribution_fetched = parse_time(
        (stats.get("contributions") or {}).get("fetched_at"), "contributions.fetched_at"
    )
    require(now - contribution_fetched <= MAX_AGE, "Contribution calendar data is stale.")

    records = load_yaml("activity/records.yml").get("activities", [])
    featured = [a for a in records if a.get("review_status") == "featured"]
    if featured:
        latest = max(featured, key=lambda a: a.get("date") or a.get("updated_at") or "")
        url = latest.get("url")
        day = latest.get("date") or (latest.get("updated_at") or "")[:10]
        require(bool(url), "Latest featured activity has no URL.")
        for relative in ("README.md", "README.en.md", "activity/ACTIVITY.md", "activity/ACTIVITY.en.md"):
            content = (ROOT / relative).read_text(encoding="utf-8")
            require(url in content, f"{relative} does not contain the latest featured activity URL.")
            if day:
                require(day in content, f"{relative} does not contain the latest featured activity date.")
    print("Publication validation passed: statistics are fresh and latest featured activity is present.")


if __name__ == "__main__":
    main()
