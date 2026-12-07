import json
import re
from typing import Any
from urllib.parse import urlparse

from obsidian_mcp.http_client import fetch_text

SERIALIZD_API_BASE = "https://serializd.onrender.com/api/show/"
SERIALIZD_HOSTS = {"serializd.com", "www.serializd.com"}
SERIALIZD_IMAGE_BASE = "https://serializd-tmdb-images.b-cdn.net/t/p/w500/"
SERIALIZD_HEADERS = {
    "Accept": "application/json",
    "Origin": "https://www.serializd.com",
    "Referer": "https://www.serializd.com/",
    "X-Requested-With": "serializd_vercel",
}


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _count(value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return ""


def _genres(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result = []
    for genre in value:
        if not isinstance(genre, dict):
            continue
        name = _text(genre.get("name")).lower()
        if name in {"science fiction", "sci-fi & fantasy"}:
            name = "sci-fi"
        if name and name not in result:
            result.append(name)
    return result


def _show_status(value: str) -> str:
    normalized = value.casefold()
    if normalized in {"running", "returning series"}:
        return "running"
    if normalized in {"ended", "canceled", "cancelled"}:
        return "ended"
    return ""


def _names(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    names = []
    for item in value:
        if isinstance(item, str) and item.strip():
            names.append(item.strip())
        elif isinstance(item, dict):
            n = _text(item.get("name"))
            if n:
                names.append(n)
    return names


def _cover_url(show: dict[str, Any]) -> str:
    # Note: Serializd's API returns the poster path inside bannerImage.
    image = (
        _text(show.get("posterPath"))
        or _text(show.get("poster_path"))
        or _text(show.get("posterImage"))
        or _text(show.get("poster_image"))
        or _text(show.get("poster"))
        or _text(show.get("bannerImage"))
    )
    if not image:
        return ""
    if image.startswith(("https://", "http://")):
        return image
    if image.startswith("/"):
        return SERIALIZD_IMAGE_BASE + image.lstrip("/")
    return SERIALIZD_IMAGE_BASE + image


def parse_serializd_show_url(show_url: str) -> tuple[int, str]:
    """Accept a Serializd URL (or <slug>-<id>) and return (show_id, canonical_url)."""
    raw = show_url.strip().split("?")[0].split("#")[0]
    if not raw:
        raise ValueError("Show URL cannot be empty.")

    if not raw.startswith(("http://", "https://")):
        slug = raw.strip("/")
        if slug.startswith("show/"):
            slug = slug[len("show/"):]
        raw = f"https://www.serializd.com/show/{slug}"
    elif raw.startswith("http://"):
        raw = "https://" + raw[len("http://"):]

    parsed = urlparse(raw)
    if parsed.hostname not in SERIALIZD_HOSTS:
        raise ValueError("Provide a https://www.serializd.com/show/<slug>-<id> URL.")

    match = re.match(r"^/show/((?:[^/]+-)?(\d+))(?:/.*)?$", parsed.path)
    if match is None:
        raise ValueError("The URL must be a Serializd show page with a numeric show ID.")

    show_slug_and_id, show_id_str = match.group(1), match.group(2)
    canonical_url = f"https://www.serializd.com/show/{show_slug_and_id}"
    return int(show_id_str), canonical_url


def fetch_serializd_show(show_url: str) -> dict[str, Any]:
    """Fetch and normalize public show metadata from a Serializd show URL or slug."""
    show_id, clean_url = parse_serializd_show_url(show_url)
    payload = fetch_text(SERIALIZD_API_BASE + str(show_id), headers=SERIALIZD_HEADERS, timeout=30)
    show = json.loads(payload)

    if not isinstance(show, dict) or not isinstance(show.get("name"), str):
        raise ValueError("Serializd returned an unexpected show-data response.")

    name = _text(show.get("name"))
    premiere = _text(show.get("premiereDate"))
    year_match = re.match(r"\d{4}", premiere)
    year = year_match.group(0) if year_match else ""
    title = f"{name} (TV Series {year})" if year else f"{name} (TV Series)"

    sanitized_name = re.sub(r'[\\/:*?"<>|]', "", name).strip()
    suggested_filename = (
        f"{sanitized_name} (TV Series {year}).md" if year else f"{sanitized_name} (TV Series).md"
    )

    tagline = _text(show.get("tagline"))
    summary = _text(show.get("summary"))
    raw_plot = f"{tagline}.. {summary}" if tagline and summary else tagline or summary
    sanitized_plot = raw_plot.replace(": ", " - ")

    creators = _names(show.get("creators") or show.get("createdBy"))
    creator = ", ".join(creators) if creators else _text(show.get("creator"))
    actors = _names(show.get("actors") or show.get("cast"))
    cover = _cover_url(show)

    result: dict[str, Any] = {
        "title": title,
        "raw_name": name,
        "year": year,
        "suggested_filename": suggested_filename,
        "type": "tv-series",
        "creator": creator,
        "actors": actors,
        "premiere": premiere,
        "last-aired": _text(show.get("lastAirDate")),
        "url": clean_url,
        "plot": sanitized_plot,
        "cover": cover,
        "seasons": _count(show.get("numSeasons")),
        "watched-seasons": "",
        "episodes": _count(show.get("numEpisodes")),
        "genres": _genres(show.get("genres")),
        "status": "to-watch",
        "show-status": _show_status(_text(show.get("status"))),
        "rating": "",
        "tags": [],
        "last-watched": "",
        "topics": [],
        "adapted-from": "",
        "moc-link": "[[Movies & TV Series.base]]",
    }
    if not cover:
        result["cover_note"] = "No poster URL returned by Serializd; leave cover blank."
    return result


def get_serializd_metadata(show_url: str) -> dict[str, Any]:
    """Fetch and normalize public TV series metadata from a canonical Serializd show URL.
    Pass a URL formatted as 'https://www.serializd.com/show/<slug>-<id>' (or '<slug>-<id>').
    """
    try:
        return fetch_serializd_show(show_url)
    except Exception as exc:
        return {
            "url": show_url,
            "error": f"Failed to fetch Serializd show metadata: {exc}",
            "cover": "",
        }