"""Checks GitHub for a newer release and tells the UI about it.

Public repos serve their latest release as JSON with no authentication, so the
whole update notice is one HTTP call. Everything here fails quietly: if GitHub
is unreachable or no release exists yet, the app just starts normally.
"""

import re
import time

import httpx

from deckmanager import paths

# Change this if the repository is renamed or moved.
GITHUB_REPO = "Ben-Bobo/mtg-deck-manager"
RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"

CACHE_SECONDS = 3600
_cache = {"at": 0.0, "result": None}


def _as_tuple(version):
    """'v1.12.0' -> (1, 12, 0) so versions sort numerically, not alphabetically."""
    parts = [int(n) for n in re.findall(r"\d+", version or "")][:3]
    return tuple(parts + [0] * (3 - len(parts)))


def check(force=False):
    now = time.time()
    if not force and _cache["result"] and now - _cache["at"] < CACHE_SECONDS:
        return _cache["result"]

    result = {
        "current": paths.VERSION,
        "latest": None,
        "update_available": False,
        "download_url": None,
        "release_url": None,
        "notes": None,
        "error": None,
    }

    try:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": f"DeckManager/{paths.VERSION}",
        }
        with httpx.Client(timeout=6, headers=headers) as client:
            resp = client.get(RELEASES_API)

            if resp.status_code == 404:
                result["error"] = "No releases published yet."
            else:
                resp.raise_for_status()
                data = resp.json()

                tag = (data.get("tag_name") or "").lstrip("vV")
                result["latest"] = tag
                result["notes"] = (data.get("body") or "").strip()[:600] or None
                result["release_url"] = data.get("html_url")

                # Prefer the attached installer; fall back to the release page.
                asset = next(
                    (a for a in (data.get("assets") or [])
                     if (a.get("name") or "").lower().endswith(".exe")),
                    None,
                )
                result["download_url"] = (
                    (asset or {}).get("browser_download_url") or data.get("html_url")
                )
                result["update_available"] = _as_tuple(tag) > _as_tuple(paths.VERSION)

    except Exception as exc:  # noqa: BLE001 - offline is normal, never crash
        result["error"] = f"Couldn't reach GitHub: {exc}"

    _cache.update(at=now, result=result)
    return result
