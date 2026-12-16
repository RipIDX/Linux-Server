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

CATEGORIES = {
    "all": "topic:self-hosted topic:linux-server",
    "monitoring": "topic:server-monitoring",
    "backups": "topic:backup topic:self-hosted",
    "containers": "topic:docker-compose topic:self-hosted",
    "storage": "topic:file-server",
    "addons": "topic:ripidx-linux-server",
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
        if category not in CATEGORIES or sort not in SORTS or len(text) > 100:
            raise ValueError("Choose a valid category, sort order and search text.")
        terms = re.findall(r"[^\W_][\w.-]*", text.casefold())[:8]
        if text.strip() and not terms:
            raise ValueError("Enter a repository name or search term.")
        query = CATEGORIES[category]
        if terms:
            repo_name = text.strip()
            if FULL_NAME.fullmatch(repo_name):
                query = f'repo:{repo_name}'
            elif category == "all":
                # Free-text search also finds Linux tools that omit the linux-server topic.
                query = " ".join(f'"{term}"' for term in terms) + " in:name,description,topics"
            else:
                query += " " + " ".join(f'"{term}"' for term in terms)
        key = (query, sort)
        with self.lock:
            now = time.monotonic()
            cached = self.cache.get(key)
            if cached:
                self.cache.move_to_end(key)
                if cached[0] + CACHE_SECONDS > now:
                    return cached[1]
            if key in self.in_flight:
                return self.fallback(cached, "Search is updating. Try again in a moment.")
            if now < self.pause_until or len(self.in_flight) >= 2:
                return self.fallback(cached, "GitHub search is temporarily unavailable. Try again shortly.")
            self.in_flight.add(key)

        try:
            items, count = search_github(query, SORTS[sort])
            result = {"items": items, "count": count, "source": "live",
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
            return self.fallback(cached, "GitHub search is temporarily unavailable. Try again shortly.")
        finally:
            with self.lock:
                self.in_flight.remove(key)

    @staticmethod
    def fallback(cached, message):
        if cached:
            return dict(cached[1], source="cached", message=message)
        return {"items": [], "count": 0, "source": "unavailable", "message": message}


# The eight projects named in the supplied videos. Installation links come from each project.
FEATURED = (
    ("immich-app/immich", "Immich", "Photo and video library with mobile backup.",
     "https://github.com/immich-app/immich/blob/HEAD/docs/docs/install/docker-compose.mdx"),
    ("jellyfin/jellyfin", "Jellyfin", "Stream your own movies, TV series and music.",
     "https://jellyfin.org/docs/general/installation/linux/"),
    ("dani-garcia/vaultwarden", "Vaultwarden", "A self-hosted server compatible with Bitwarden clients.",
     "https://github.com/dani-garcia/vaultwarden/wiki/Using-Docker-Compose"),
    ("AdguardTeam/AdGuardHome", "AdGuard Home", "DNS-based filtering for devices on your local network.",
     "https://github.com/AdguardTeam/AdGuardHome/wiki/Getting-Started"),
    ("syncthing/syncthing", "Syncthing", "Synchronize folders directly between your devices.",
     "https://docs.syncthing.net/intro/getting-started.html"),
    ("paperless-ngx/paperless-ngx", "Paperless-ngx", "Digitize, index and search scanned documents.",
     "https://github.com/paperless-ngx/paperless-ngx/blob/HEAD/docs/setup.md"),
    ("karakeep-app/karakeep", "Karakeep", "Save links and notes with full-text search and optional tagging.",
     "https://github.com/karakeep-app/karakeep/blob/HEAD/docs/docs/02-installation/01-docker.md"),
    ("advplyr/audiobookshelf", "Audiobookshelf", "Keep audiobooks and podcasts in one library with progress sync.",
     "https://www.audiobookshelf.org/docs/"),
)


def featured_repositories():
    return [
        dict(repository({"full_name": name, "description": description, "stars": 0, "updated": ""}),
             title=title, setup=setup)
        for name, title, description, setup in FEATURED
    ]
