"""Free music and sound effects from the internet (Jamendo, Freesound). Needs your own free API keys.
Only these sites are allowed, so a downloaded link can never point somewhere unexpected."""
import json
import os
import urllib.parse
import urllib.request
from urllib.parse import urlparse

ALLOWED = ("freesound.org", "jamendo.com")
UA = {"User-Agent": "Kiri/0.1"}


class SourceError(Exception):
    pass


def _ok_host(url):
    u = urlparse(url)
    return u.scheme == "https" and any(u.hostname == d or (u.hostname or "").endswith("." + d) for d in ALLOWED)


def _get(url, limit=80 * 1024 * 1024, timeout=30):
    if not _ok_host(url):
        raise SourceError("Blocked a download from an unexpected website.")
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise SourceError("That file is too large.")
    return data


def search_jamendo(query, client_id, n=5):
    url = "https://api.jamendo.com/v3.0/tracks/?" + urllib.parse.urlencode({"client_id": client_id, "format": "json", "limit": n, "search": query,
                                                                               "audioformat": "mp32", "order": "popularity_total", "include": "musicinfo"})
    return [{"title": r["name"], "author": r.get("artist_name"), "url": r["audio"], "license": r.get("license_ccurl"), "page": r.get("shareurl"),
             "duration": r.get("duration")} for r in json.loads(_get(url)).get("results", [])]


def search_freesound(query, token, kind="sfx", n=5):
    dur = "[0.3 TO 12]" if kind == "sfx" else "[30 TO 300]"
    url = "https://freesound.org/apiv2/search/text/?" + urllib.parse.urlencode({"query": query, "token": token, "page_size": n,
                                                                                  "fields": "id,name,previews,license,username,duration", "filter": f"duration:{dur}"})
    return [{"title": r["name"], "author": r.get("username"), "url": r["previews"]["preview-hq-mp3"], "license": r.get("license"),
             "page": f"https://freesound.org/s/{r['id']}/", "duration": r.get("duration")} for r in json.loads(_get(url)).get("results", [])]


def search(kind, query, env=None):
    env = os.environ if env is None else env
    if kind == "music" and env.get("JAMENDO_CLIENT_ID"):
        return search_jamendo(query, env["JAMENDO_CLIENT_ID"])
    if env.get("FREESOUND_TOKEN"):
        return search_freesound(query, env["FREESOUND_TOKEN"], kind)
    raise SourceError("To search the internet for sounds, set JAMENDO_CLIENT_ID (music) and/or FREESOUND_TOKEN (effects), both free. "
                      "Or upload an audio file yourself.")


def download(url, dest):
    with open(dest, "wb") as f:
        f.write(_get(url))
    return dest
