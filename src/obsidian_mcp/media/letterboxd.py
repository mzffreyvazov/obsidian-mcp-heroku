import html
import json
import re
from html.parser import HTMLParser

from obsidian_mcp.http_client import fetch_text


class _LetterboxdParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_jsonld = False
        self.jsonld_buf: list[str] = []
        self.jsonld_scripts: list[str] = []
        self.meta: dict[str, str] = {}

        self.in_genres_panel = False
        self.genres_panel_depth = 0
        self.seen_first_sluglist = False
        self.in_first_sluglist = False
        self.sluglist_depth = 0
        self.in_genre_link = False
        self.genre_buf: list[str] = []
        self.genres: list[str] = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if t == "script" and attr_map.get("type", "").lower() == "application/ld+json":
            self.in_jsonld = True
            self.jsonld_buf = []
            return

        if t == "meta":
            key = (attr_map.get("name") or attr_map.get("property") or "").strip().lower()
            content = attr_map.get("content", "")
            if key and content and key not in self.meta:
                self.meta[key] = html.unescape(content).strip()
            return

        if t == "div":
            if not self.in_genres_panel and attr_map.get("id") == "tab-panel-genres":
                self.in_genres_panel = True
                self.genres_panel_depth = 1
                return
            if self.in_genres_panel:
                self.genres_panel_depth += 1
                classes = attr_map.get("class", "").split()
                if not self.seen_first_sluglist and "text-sluglist" in classes:
                    self.seen_first_sluglist = True
                    self.in_first_sluglist = True
                    self.sluglist_depth = 1
                elif self.in_first_sluglist:
                    self.sluglist_depth += 1

        if t == "a" and self.in_first_sluglist:
            self.in_genre_link = True
            self.genre_buf = []

    def handle_data(self, data):
        if self.in_jsonld:
            self.jsonld_buf.append(data)
        if self.in_genre_link:
            self.genre_buf.append(data)

    def handle_endtag(self, tag):
        t = tag.lower()
        if t == "script" and self.in_jsonld:
            self.jsonld_scripts.append("".join(self.jsonld_buf))
            self.in_jsonld = False
            return

        if t == "a" and self.in_genre_link:
            genre = html.unescape("".join(self.genre_buf)).strip().lower()
            if genre:
                if genre == "science fiction":
                    genre = "sci-fi"
                if genre not in self.genres:
                    self.genres.append(genre)
            self.in_genre_link = False

        if t == "div" and self.in_genres_panel:
            if self.in_first_sluglist:
                self.sluglist_depth -= 1
                if self.sluglist_depth <= 0:
                    self.in_first_sluglist = False
            self.genres_panel_depth -= 1
            if self.genres_panel_depth <= 0:
                self.in_genres_panel = False


def normalize_letterboxd_url(slug_or_url: str) -> str:
    raw = slug_or_url.strip()
    if raw.startswith(("http://", "https://")):
        cleaned = raw.split("?")[0].split("#")[0].rstrip("/") + "/"
        return cleaned.replace("http://", "https://", 1)
    slug = raw.strip("/").lower()
    if slug.startswith("film/"):
        slug = slug[len("film/"):]
    return f"https://letterboxd.com/film/{slug}/"


def get_letterboxd_metadata(slug_or_url: str) -> dict:
    """Fetch exact movie metadata and JSON-LD poster URL from a Letterboxd film page.
    Pass either a Letterboxd slug (e.g., '28-days-later' or 'dune-part-two') or full film URL.
    """
    url = normalize_letterboxd_url(slug_or_url)
    try:
        page_html = fetch_text(
            url,
            headers={
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
            timeout=25,
        )
    except Exception as exc:
        return {
            "url": url,
            "error": f"Failed to fetch Letterboxd page: {exc}",
            "cover": "",
        }

    parser = _LetterboxdParser()
    parser.feed(page_html)

    film_obj: dict = {}
    cover_url = ""
    for script in parser.jsonld_scripts:
        json_text = re.sub(r"/\*.*?\*/", "", script, flags=re.S).strip()
        if not json_text:
            continue
        try:
            data = json.loads(json_text)
        except json.JSONDecodeError:
            continue
        objects = data if isinstance(data, list) else [data]
        for obj in objects:
            if not isinstance(obj, dict):
                continue
            if url in (obj.get("url"), obj.get("@id")) or obj.get("@type") == "Movie":
                film_obj = obj
                if obj.get("image"):
                    cover_url = str(obj["image"]).strip()
                    break
        if cover_url:
            break

    raw_title = html.unescape(str(film_obj.get("name", ""))).strip()
    year = ""
    released = film_obj.get("releasedEvent")
    if isinstance(released, list) and released and isinstance(released[0], dict):
        year = str(released[0].get("startDate", ""))[:4]
    elif isinstance(released, dict):
        year = str(released.get("startDate", ""))[:4]
    if not year and film_obj.get("datePublished"):
        year = str(film_obj["datePublished"])[:4]

    og_title = parser.meta.get("og:title", "")
    year_match = re.search(r"\((\d{4})\)\s*$", og_title)
    if year_match:
        if not year:
            year = year_match.group(1)
        if not raw_title:
            raw_title = og_title[:year_match.start()].strip()
    elif og_title and not raw_title:
        raw_title = og_title

    director = parser.meta.get("twitter:data1", "")
    if not director and isinstance(film_obj.get("director"), list):
        names = [d.get("name", "").strip() for d in film_obj["director"] if isinstance(d, dict) and d.get("name")]
        director = ", ".join(names)

    raw_plot = parser.meta.get("og:description", "")
    sanitized_plot = raw_plot.replace(": ", " - ")

    duration = ""
    unescaped_page = html.unescape(page_html)
    runtime_match = re.search(r"(\d+)\s*mins?\b", unescaped_page)
    if runtime_match:
        total_mins = int(runtime_match.group(1))
        duration = f"{total_mins // 60}h {total_mins % 60}m"

    genres = parser.genres
    if not genres and isinstance(film_obj.get("genre"), list):
        genres = [
            "sci-fi" if str(g).strip().lower() == "science fiction" else str(g).strip().lower()
            for g in film_obj["genre"]
            if str(g).strip()
        ]

    sanitized_title = re.sub(r'[\\/:*?"<>|]', "", raw_title).strip()
    note_title = f"{raw_title} ({year})" if raw_title and year else raw_title
    note_filename = f"{sanitized_title} ({year}).md" if sanitized_title and year else ""

    result = {
        "url": url,
        "title": note_title,
        "raw_title": raw_title,
        "year": year,
        "suggested_filename": note_filename,
        "director": director,
        "plot": sanitized_plot,
        "cover": cover_url,
        "duration": duration,
        "genres": genres,
    }
    if not cover_url:
        result["cover_note"] = "Poster URL unavailable in Letterboxd JSON-LD; leave cover blank."
    return result