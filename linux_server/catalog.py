"""Search public GitHub repositories from the coordinator."""
from collections import OrderedDict
from datetime import datetime, timezone
import json
import re
import threading
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

TOPICS = {
    "all": ("self-hosted", "linux"),
    "monitoring": ("server-monitoring",),
    "backups": ("backup", "self-hosted"),
    "containers": ("docker-compose", "self-hosted"),
    "storage": ("file-server",),
    "media": ("media-server",),
    "documents": ("document-management",),
    "addons": ("ripidx-linux-server",),
}
SORTS = {"relevance": "", "stars": "stars", "updated": "updated"}
FULL_NAME = re.compile(r"[a-zA-Z0-9-]{1,39}/[a-zA-Z0-9_.-]{1,100}")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
CACHE_SECONDS = 300
MAX_RESPONSE = 1024 * 1024


def repository(item):
    """Validate and reduce GitHub or browser data to the fields the panel stores."""
    name = item.get("full_name")
    if not isinstance(name, str) or not FULL_NAME.fullmatch(name) or name.split("/")[-1] in (".", ".."):
        raise ValueError("Invalid GitHub repository name.")
    stars = item.get("stars")
    if type(stars) is not int or not 0 <= stars <= 2**31:
        raise ValueError("Invalid GitHub star count.")
    date = item.get("updated")
    if not isinstance(date, str) or (date and not DATE.fullmatch(date)):
        raise ValueError("Invalid GitHub update date.")
    description = item.get("description") or ""
    language = item.get("language") or ""
    license_name = item.get("license") or ""
    if not all(isinstance(value, str) for value in (description, language, license_name)):
        raise ValueError("Invalid GitHub repository metadata.")
    return {"full_name": name, "description": description[:400], "language": language[:40],
            "license": license_name[:40], "stars": stars, "updated": date,
            "url": "https://github.com/" + name}


def search_github(query, sort):
    params = {"q": query + " is:public archived:false fork:false", "per_page": 24}
    if sort:
        params.update(sort=sort, order="desc")
    request = Request("https://api.github.com/search/repositories?" + urlencode(params),
                      headers={"Accept": "application/vnd.github+json",
                               "User-Agent": "RipIDX-Linux-Server",
                               "X-GitHub-Api-Version": "2022-11-28"})
    with urlopen(request, timeout=4) as response:
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError("GitHub returned too much data.")
    data = json.loads(raw)
    results = [
        repository({"full_name": item["full_name"], "description": item["description"],
                    "language": item["language"], "license": (item.get("license") or {}).get("spdx_id"),
                    "stars": item["stargazers_count"], "updated": (item.get("pushed_at") or "")[:10]})
        for item in data["items"]
    ]
    return results, data["total_count"]


class Catalog:
    def __init__(self):
        self.cache = OrderedDict()
        self.lock = threading.Lock()
        self.in_flight = set()
        self.pause_until = 0

    def search(self, category, text, sort):
        if category not in TOPICS or sort not in SORTS or len(text) > 100:
            raise ValueError("Choose a valid category, sort order and search text.")
        terms = re.findall(r"[^\W_][\w.-]*", text.casefold())[:8]
        if text.strip() and not terms:
            raise ValueError("Enter a repository name or search term.")
        topics = TOPICS[category]
        qualifiers = " ".join(f"topic:{topic}" for topic in topics)
        name = text.strip()
        if FULL_NAME.fullmatch(name):
            query = f"{qualifiers} repo:{name}"
        elif terms:
            query = qualifiers + " " + " ".join(f'"{term}"' for term in terms) + " in:name,description,topics"
        else:
            query = qualifiers
        key = (query, sort)
        with self.lock:
            now = time.monotonic()
            cached = self.cache.get(key)
            if cached:
                self.cache.move_to_end(key)
                if cached[0] + CACHE_SECONDS > now:
                    return cached[1]
            if key in self.in_flight:
                return self.fallback(cached, topics, "Search is updating. Try again in a moment.")
            if now < self.pause_until or len(self.in_flight) >= 2:
                return self.fallback(cached, topics, "GitHub search is temporarily unavailable. Try again shortly.")
            self.in_flight.add(key)

        try:
            items, count = search_github(query, SORTS[sort])
            result = {"items": items, "count": count, "source": "live", "topics": topics,
                      "updated": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            with self.lock:
                self.cache[key] = (time.monotonic(), result)
                if len(self.cache) > 64:
                    self.cache.popitem(last=False)
            return result
        except (URLError, OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            cooldown = 60 if getattr(error, "code", None) in (403, 429) else 8
            with self.lock:
                self.pause_until = max(self.pause_until, time.monotonic() + cooldown)
            return self.fallback(cached, topics, "GitHub search is temporarily unavailable. Try again shortly.")
        finally:
            with self.lock:
                self.in_flight.remove(key)

    @staticmethod
    def fallback(cached, topics, message):
        if cached:
            return dict(cached[1], source="cached", message=message)
        return {"items": [], "count": 0, "source": "unavailable", "topics": topics, "message": message}
