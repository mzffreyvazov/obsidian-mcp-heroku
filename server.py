import html
import json
import os
import re
import subprocess
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import uvicorn
from mcp.server.fastmcp import FastMCP
from typing import Any
from urllib.parse import urlparse


VAULT_PATH = Path(os.environ.get("VAULT_PATH", "/tmp/vault")).resolve()
MCP_TOKEN = os.environ.get("VAULT_MCP_TOKEN", "").strip()
IGNORED_DIRS = {".obsidian", ".git", ".trash"}
SKILL_DIRS = ["skills", ".github/skills", "_skills"]

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

SERIALIZD_API_BASE = "https://serializd.onrender.com/api/show/"
SERIALIZD_HOSTS = {"serializd.com", "www.serializd.com"}
SERIALIZD_IMAGE_BASE = "https://serializd-tmdb-images.b-cdn.net/t/p/w500/"

SERVER_INSTRUCTIONS = (
    "You are connected to the user's personal Obsidian vault. "
    "MANDATORY WORKFLOW: Whenever the user asks to add, create, update, or organize notes "
    "(such as movies, TV series, people, or full notes), you MUST call `get_vault_skills` first before "
    "calling `write_note` or `append_note`. Follow `OBSIDIAN.md` and the matching skill's exact "
    "folder path, filename format, and YAML frontmatter template. "
    "When creating or updating a movie note, ALWAYS call `get_letterboxd_metadata` with the film's "
    "Letterboxd slug or URL to obtain the exact JSON-LD `cover` URL and page metadata. "
    "When creating or updating a TV series note, ALWAYS call `get_serializd_metadata` with the "
    "canonical Serializd show URL (https://www.serializd.com/show/<slug>-<id>) to obtain normalized show metadata."
)

try:
    from mcp.server.transport_security import TransportSecuritySettings
    mcp = FastMCP(
        "Obsidian Vault",
        instructions=SERVER_INSTRUCTIONS,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
except Exception:
    mcp = FastMCP("Obsidian Vault", instructions=SERVER_INSTRUCTIONS)


def _safe_path(rel_path: str) -> Path:
    cleaned = rel_path.strip().lstrip("/")
    target = (VAULT_PATH / cleaned).resolve()
    if target != VAULT_PATH and VAULT_PATH not in target.parents:
        raise ValueError("Access outside the vault directory is not allowed.")
    if ".obsidian" in target.relative_to(VAULT_PATH).parts:
        raise ValueError("Modifying .obsidian configuration files is blocked.")
    return target


class _LetterboxdParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_jsonld = False
        self.jsonld_buf = []
        self.jsonld_scripts = []
        self.meta = {}

        self.in_genres_panel = False
        self.genres_panel_depth = 0
        self.seen_first_sluglist = False
        self.in_first_sluglist = False
        self.sluglist_depth = 0
        self.in_genre_link = False
        self.genre_buf = []
        self.genres = []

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


def _fetch_letterboxd_html(url: str) -> str:
    headers = {
        "User-Agent": BROWSER_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    try:
        req = Request(url, headers=headers)
        with urlopen(req, timeout=25) as resp:
            return resp.read().decode("utf-8", "replace")
    except HTTPError as exc:
        if exc.code not in (403, 503):
            raise
        # Fallback to system curl if Cloudflare challenges Python's TLS signature
        res = subprocess.run(
            ["curl", "-fsSL", "-A", BROWSER_UA, "-H", "Accept-Language: en-US,en;q=0.9", url],
            capture_output=True,
            text=True,
            timeout=25,
            check=True,
        )
        return res.stdout


def _normalize_letterboxd_url(slug_or_url: str) -> str:
    raw = slug_or_url.strip()
    if raw.startswith("http://") or raw.startswith("https://"):
        cleaned = raw.split("?")[0].split("#")[0].rstrip("/") + "/"
        return cleaned.replace("http://", "https://", 1)
    slug = raw.strip("/").lower()
    if slug.startswith("film/"):
        slug = slug[len("film/"):]
    return f"https://letterboxd.com/film/{slug}/"

_WIKILINK_RE = re.compile(r"\[\[([^\[\]\|#]+)((?:#[^\[\]\|]+)?(?:\|[^\[\]]+)?)?\]\]")


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp_", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)
        raise


def _serializd_cover_url(show: dict[str, Any]) -> str:
    image = (
        _sz_text(show.get("posterPath"))
        or _sz_text(show.get("poster_path"))
        # Uncomment below only if you want wide landscape banners as a fallback:
        # or _sz_text(show.get("bannerImage"))
    )
    if not image:
        return ""
    if image.startswith(("https://", "http://")):
        return image
    if image.startswith("/"):
        return SERIALIZD_IMAGE_BASE + image.lstrip("/")
    return ""


def _show_id_from_url(show_url: str) -> int:
    parsed = urlparse(show_url.strip())
    if parsed.scheme != "https" or parsed.hostname not in SERIALIZD_HOSTS:
        raise ValueError("Provide an https://www.serializd.com/show/... URL.")

    match = re.fullmatch(r"/show/[^/]+-(\d+)/?", parsed.path)
    if match is None:
        raise ValueError("The URL must be a Serializd show page with a numeric show ID.")
    return int(match.group(1))


def _sz_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _sz_count(value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return ""


def _sz_genres(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []

    result = []
    for genre in value:
        if not isinstance(genre, dict):
            continue
        name = _sz_text(genre.get("name")).lower()
        if name in {"science fiction", "sci-fi & fantasy"}:
            name = "sci-fi"
        if name and name not in result:
            result.append(name)
    return result


def _sz_show_status(value: str) -> str:
    normalized = value.casefold()
    if normalized in {"running", "returning series"}:
        return "running"
    if normalized in {"ended", "canceled", "cancelled"}:
        return "ended"
    return ""


def _sz_names(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    names = []
    for item in value:
        if isinstance(item, str) and item.strip():
            names.append(item.strip())
        elif isinstance(item, dict):
            n = _sz_text(item.get("name"))
            if n:
                names.append(n)
    return names


@mcp.tool()
def get_serializd_metadata(show_url: str) -> dict[str, Any]:
    """Fetch and normalize public TV series metadata from a canonical Serializd show URL.
    Pass a URL formatted as 'https://www.serializd.com/show/<slug>-<id>'.
    """
    clean_url = show_url.strip().split("?")[0].split("#")[0]
    show_id = _show_id_from_url(clean_url)

    request = Request(
        SERIALIZD_API_BASE + str(show_id),
        headers={
            "Origin": "https://www.serializd.com",
            "Referer": "https://www.serializd.com/",
            "User-Agent": BROWSER_UA,
            "X-Requested-With": "serializd_vercel",
        },
    )
    with urlopen(request, timeout=30) as response:
        show = json.loads(response.read().decode("utf-8"))

    if not isinstance(show, dict) or not isinstance(show.get("name"), str):
        raise ValueError("Serializd returned an unexpected show-data response.")

    name = _sz_text(show.get("name"))
    premiere = _sz_text(show.get("premiereDate"))
    year_match = re.match(r"\d{4}", premiere)
    year = year_match.group(0) if year_match else ""
    title = f"{name} (TV Series {year})" if year else f"{name} (TV Series)"

    sanitized_name = re.sub(r'[\\/:*?"<>|]', "", name).strip()
    suggested_filename = (
        f"{sanitized_name} (TV Series {year}).md" if year else f"{sanitized_name} (TV Series).md"
    )

    tagline = _sz_text(show.get("tagline"))
    summary = _sz_text(show.get("summary"))
    raw_plot = f"{tagline}.. {summary}" if tagline and summary else tagline or summary
    sanitized_plot = raw_plot.replace(": ", " - ")

    # Extract optional creator/actor lists if returned by the endpoint
    creators = _sz_names(show.get("creators") or show.get("createdBy"))
    creator = ", ".join(creators) if creators else _sz_text(show.get("creator"))
    actors = _sz_names(show.get("actors") or show.get("cast"))

    # Only accept an explicit portrait poster URL (never bannerImage/backdrop)
    cover = _serializd_cover_url(show)
    for key in ("posterImage", "poster_image", "poster"):
        candidate = _sz_text(show.get(key))
        if candidate.startswith("http://") or candidate.startswith("https://"):
            cover = candidate
            break

    result: dict[str, Any] = {
        "title": title,
        "raw_name": name,
        "year": year,
        "suggested_filename": suggested_filename,
        "type": "tv-series",
        "creator": creator,
        "actors": actors,
        "premiere": premiere,
        "last-aired": _sz_text(show.get("lastAirDate")),
        "url": clean_url,
        "plot": sanitized_plot,
        "cover": cover,
        "seasons": _sz_count(show.get("numSeasons")),
        "watched-seasons": "",
        "episodes": _sz_count(show.get("numEpisodes")),
        "genres": _sz_genres(show.get("genres")),
        "status": "to-watch",
        "show-status": _sz_show_status(_sz_text(show.get("status"))),
        "rating": "",
        "tags": [],
        "last-watched": "",
        "topics": [],
        "adapted-from": "",
        "moc-link": "[[Movies & TV Series.base]]",
    }
    if not cover:
        result["cover_note"] = "No portrait poster URL returned by Serializd; leave cover blank."
    return result

@mcp.tool()
def rename_note(
    old_path: str,
    new_path: str,
    update_links: bool = True,
    overwrite: bool = False,
) -> dict:
    """Atomically rename or move a Markdown note and update incoming [[wikilinks]] across the vault.
    Pass vault-relative paths (e.g., old_path='Movies/Old.md', new_path='Movies/New.md').
    """
    if not old_path.endswith(".md"):
        old_path = f"{old_path}.md"
    if not new_path.endswith(".md"):
        new_path = f"{new_path}.md"

    src = _safe_path(old_path)
    dst = _safe_path(new_path)

    if not src.is_file():
        raise FileNotFoundError(f"Source note not found: {old_path}")
    if src == dst:
        return {"renamed": False, "reason": "Source and destination paths are identical."}
    if dst.exists() and not overwrite:
        raise FileExistsError(f"Destination already exists and overwrite=False: {new_path}")

    old_stem = src.stem
    new_stem = dst.stem
    old_rel_no_ext = src.relative_to(VAULT_PATH).with_suffix("").as_posix()
    new_rel_no_ext = dst.relative_to(VAULT_PATH).with_suffix("").as_posix()

    dst.parent.mkdir(parents=True, exist_ok=True)
    os.replace(src, dst)

    updated_files = []
    if update_links and (old_stem.lower() != new_stem.lower() or old_rel_no_ext.lower() != new_rel_no_ext.lower()):
        def _replace_link(match: re.Match) -> str:
            raw_target = match.group(1)
            suffix = match.group(2) or ""
            stripped = raw_target.strip()
            if stripped.lower() == old_rel_no_ext.lower():
                return f"[[{new_rel_no_ext}{suffix}]]"
            if stripped.lower() == old_stem.lower() and old_stem.lower() != new_stem.lower():
                return f"[[{new_stem}{suffix}]]"
            return match.group(0)

        for root, dirs, files in os.walk(VAULT_PATH):
            dirs[:] = [d for d in dirs if d not in IGNORED_DIRS and not d.startswith(".tmp_")]
            for f in files:
                if not f.endswith(".md"):
                    continue
                note_file = Path(root) / f
                original = note_file.read_text(encoding="utf-8", errors="ignore")
                modified = _WIKILINK_RE.sub(_replace_link, original)
                if modified != original:
                    _atomic_write_text(note_file, modified)
                    updated_files.append(note_file.relative_to(VAULT_PATH).as_posix())

    return {
        "renamed": True,
        "from": old_rel_no_ext + ".md",
        "to": new_rel_no_ext + ".md",
        "updated_links_in": updated_files,
    }

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FENCE_RE = re.compile(r"^(`{3,}|~{3,})")


def _find_section_bounds(lines: list[str], target_heading: str) -> tuple[int, int, int] | None:
    """Return (heading_line_idx, section_end_idx, heading_level) for the first matching heading."""
    cleaned = target_heading.strip()
    explicit_match = _HEADING_RE.match(cleaned)
    wanted_level = len(explicit_match.group(1)) if explicit_match else None
    wanted_text = (explicit_match.group(2) if explicit_match else cleaned).strip().lower()

    in_frontmatter = len(lines) > 0 and lines[0].strip() == "---"
    in_fence = False
    fence_char = ""
    found_idx = None
    found_level = 0

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if idx == 0 and in_frontmatter:
            continue
        if in_frontmatter:
            if stripped == "---":
                in_frontmatter = False
            continue

        fence_match = _FENCE_RE.match(stripped)
        if fence_match:
            marker = fence_match.group(1)[0]
            if not in_fence:
                in_fence = True
                fence_char = marker
            elif marker == fence_char:
                in_fence = False
            continue

        if in_fence:
            continue

        h_match = _HEADING_RE.match(line)
        if not h_match:
            continue

        level = len(h_match.group(1))
        text = h_match.group(2).strip().lower()

        if found_idx is None:
            if text == wanted_text and (wanted_level is None or level == wanted_level):
                found_idx = idx
                found_level = level
        else:
            if level <= found_level:
                return found_idx, idx, found_level

    if found_idx is not None:
        return found_idx, len(lines), found_level
    return None


@mcp.tool()
def patch_note_section(
    path: str,
    heading: str,
    content: str,
    mode: str = "append",
    create_if_missing: bool = True,
) -> dict:
    """Append, prepend, or replace content under a specific Markdown heading without rewriting the whole note.
    Pass `path` (e.g., '2 - Media & Resources/Movies/28 Days Later (2002).md'), `heading` (e.g., 'Notes' or '## Notes'),
    `content`, and `mode` ('append', 'prepend', or 'replace').
    """
    if not path.endswith(".md"):
        path = f"{path}.md"
    target = _safe_path(path)
    if not target.is_file():
        raise FileNotFoundError(f"Note not found: {path}")

    norm_mode = mode.strip().lower()
    if norm_mode not in {"append", "prepend", "replace"}:
        raise ValueError("mode must be one of: 'append', 'prepend', or 'replace'.")

    raw_text = target.read_text(encoding="utf-8")
    lines = raw_text.splitlines()
    patch_lines = content.strip("\n").splitlines()
    bounds = _find_section_bounds(lines, heading)

    if bounds is None:
        if not create_if_missing:
            raise ValueError(f"Heading '{heading}' not found in {path}")
        clean_heading = heading.strip()
        if not _HEADING_RE.match(clean_heading):
            clean_heading = f"## {clean_heading}"
        new_lines = list(lines)
        if new_lines and new_lines[-1].strip() != "":
            new_lines.append("")
        new_lines.append(clean_heading)
        new_lines.extend(patch_lines)
        _atomic_write_text(target, "\n".join(new_lines) + "\n")
        return {
            "updated": True,
            "path": target.relative_to(VAULT_PATH).as_posix(),
            "heading": clean_heading,
            "action": "created_section",
        }

    h_idx, end_idx, _ = bounds
    body_lines = lines[h_idx + 1 : end_idx]

    # Trim leading/trailing blank lines inside the existing section body for clean spacing
    while body_lines and body_lines[0].strip() == "":
        body_lines.pop(0)
    trailing_blanks = []
    while body_lines and body_lines[-1].strip() == "":
        trailing_blanks.append(body_lines.pop())

    if norm_mode == "replace":
        updated_body = patch_lines
    elif norm_mode == "prepend":
        updated_body = patch_lines + ([""] if body_lines and patch_lines else []) + body_lines
    else:  # append
        updated_body = body_lines + ([""] if body_lines and patch_lines else []) + patch_lines

    rebuilt = lines[: h_idx + 1] + updated_body
    if end_idx < len(lines):
        rebuilt.append("")
        rebuilt.extend(lines[end_idx:])
    elif trailing_blanks:
        rebuilt.extend(trailing_blanks)

    _atomic_write_text(target, "\n".join(rebuilt).rstrip("\n") + "\n")
    return {
        "updated": True,
        "path": target.relative_to(VAULT_PATH).as_posix(),
        "heading": lines[h_idx].strip(),
        "action": norm_mode,
    }


@mcp.tool()
def get_backlinks(path_or_title: str, include_unlinked: bool = False) -> dict:
    """Find all notes in the vault that link to a given note via [[wikilinks]].
    Pass either a vault-relative path or a note title (e.g., '28 Days Later (2002)').
    Set `include_unlinked=True` to also scan for plain-text mentions not wrapped in [[brackets]].
    """
    query = path_or_title.strip()
    if not query:
        raise ValueError("path_or_title cannot be empty.")

    target_file: Path | None = None
    candidate_rel = query if query.endswith(".md") else f"{query}.md"
    try:
        candidate = _safe_path(candidate_rel)
        if candidate.is_file():
            target_file = candidate
    except ValueError:
        pass

    if target_file is None:
        wanted_stem = Path(query).stem.lower()
        for root, dirs, files in os.walk(VAULT_PATH):
            dirs[:] = [d for d in dirs if d not in IGNORED_DIRS and not d.startswith(".tmp_")]
            for f in sorted(files):
                if f.endswith(".md") and Path(f).stem.lower() == wanted_stem:
                    target_file = Path(root) / f
                    break
            if target_file is not None:
                break

    if target_file is not None:
        target_stem = target_file.stem
        target_rel_no_ext = target_file.relative_to(VAULT_PATH).with_suffix("").as_posix()
        resolved_path = target_file.relative_to(VAULT_PATH).as_posix()
    else:
        target_stem = Path(query).stem
        target_rel_no_ext = query[:-3] if query.endswith(".md") else query
        resolved_path = ""

    unlinked_re = (
        re.compile(rf"(?<!\[)\b{re.escape(target_stem)}\b(?!\])", re.IGNORECASE)
        if include_unlinked and len(target_stem) >= 3
        else None
    )

    backlinks = []
    unlinked_mentions = []

    for root, dirs, files in os.walk(VAULT_PATH):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS and not d.startswith(".tmp_")]
        for f in sorted(files):
            if not f.endswith(".md"):
                continue
            note_file = Path(root) / f
            if target_file is not None and note_file == target_file:
                continue

            rel_path = note_file.relative_to(VAULT_PATH).as_posix()
            text = note_file.read_text(encoding="utf-8", errors="ignore")

            for line_no, line in enumerate(text.splitlines(), start=1):
                matched_this_line = False
                for m in _WIKILINK_RE.finditer(line):
                    link_target = m.group(1).strip()
                    if (
                        link_target.lower() == target_stem.lower()
                        or link_target.lower() == target_rel_no_ext.lower()
                    ):
                        backlinks.append({
                            "source": rel_path,
                            "line": line_no,
                            "link": m.group(0),
                            "snippet": line.strip()[:200],
                        })
                        matched_this_line = True

                if unlinked_re and not matched_this_line:
                    # Strip existing [[...]] spans before checking for plain-text mentions
                    plain_line = _WIKILINK_RE.sub("", line)
                    if unlinked_re.search(plain_line):
                        unlinked_mentions.append({
                            "source": rel_path,
                            "line": line_no,
                            "snippet": line.strip()[:200],
                        })

    result = {
        "target": resolved_path or target_stem,
        "backlink_count": len(backlinks),
        "backlinks": backlinks,
    }
    if include_unlinked:
        result["unlinked_count"] = len(unlinked_mentions)
        result["unlinked_mentions"] = unlinked_mentions
    return result


@mcp.tool()
def get_letterboxd_metadata(slug_or_url: str) -> dict:
    """Fetch exact movie metadata and JSON-LD poster URL from a Letterboxd film page.
    Pass either a Letterboxd slug (e.g., '28-days-later' or 'dune-part-two') or full film URL.
    """
    url = _normalize_letterboxd_url(slug_or_url)
    try:
        page_html = _fetch_letterboxd_html(url)
    except Exception as exc:
        return {
            "url": url,
            "error": f"Failed to fetch Letterboxd page: {exc}",
            "cover": "",
        }

    parser = _LetterboxdParser()
    parser.feed(page_html)

    film_obj = {}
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

    # Title and 4-digit release year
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

    # Director from twitter:data1 (with JSON-LD fallback)
    director = parser.meta.get("twitter:data1", "")
    if not director and isinstance(film_obj.get("director"), list):
        names = [d.get("name", "").strip() for d in film_obj["director"] if isinstance(d, dict) and d.get("name")]
        director = ", ".join(names)

    # Plot from og:description with ': ' sanitized to ' - '
    raw_plot = parser.meta.get("og:description", "")
    sanitized_plot = raw_plot.replace(": ", " - ")

    # Runtime in minutes -> 'Xh Ym'
    duration = ""
    unescaped_page = html.unescape(page_html)
    runtime_match = re.search(r"(\d+)\s*mins?\b", unescaped_page)
    if runtime_match:
        total_mins = int(runtime_match.group(1))
        duration = f"{total_mins // 60}h {total_mins % 60}m"

    # Genres from #tab-panel-genres .text-sluglist:first-of-type a (with JSON-LD fallback)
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


@mcp.tool()
def get_vault_skills() -> dict:
    """Fetch workspace guidelines (OBSIDIAN.md) and all available vault skills from skills/.
    ALWAYS call this tool first before creating or modifying any note in the vault.
    """
    found_skills = []
    seen_names = set()

    for rel_dir in SKILL_DIRS:
        base = VAULT_PATH / rel_dir
        if not base.is_dir():
            continue
        for skill_file in sorted(base.rglob("*.md")):
            skill_name = skill_file.parent.name if skill_file.name.lower() == "skill.md" else skill_file.stem
            if skill_name in seen_names:
                continue
            seen_names.add(skill_name)
            found_skills.append({
                "skill": skill_name,
                "path": skill_file.relative_to(VAULT_PATH).as_posix(),
                "instructions": skill_file.read_text(encoding="utf-8"),
            })

    guidelines = ""
    obsidian_md = VAULT_PATH / "OBSIDIAN.md"
    if obsidian_md.is_file():
        guidelines = obsidian_md.read_text(encoding="utf-8")

    return {
        "workspace_guidelines": guidelines,
        "skills": found_skills,
    }


@mcp.tool()
def list_files(folder: str = "") -> list[str]:
    """List Markdown files in the vault or inside a specific subfolder."""
    base = _safe_path(folder) if folder.strip() else VAULT_PATH
    if not base.exists():
        return []
    results = []
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS and not d.startswith(".tmp_")]
        for f in sorted(files):
            if f.endswith(".md"):
                full = Path(root) / f
                results.append(full.relative_to(VAULT_PATH).as_posix())
    return sorted(results)


@mcp.tool()
def read_note(path: str) -> str:
    """Read the full content of a Markdown note by its relative path in the vault."""
    target = _safe_path(path)
    if not target.is_file():
        raise FileNotFoundError(f"Note not found: {path}")
    return target.read_text(encoding="utf-8")


@mcp.tool()
def write_note(path: str, content: str, overwrite: bool = True) -> str:
    """Atomically create or update a Markdown note in the vault.
    IMPORTANT: Call `get_vault_skills` first to ensure the folder path, filename, and YAML template match the user's skills.
    """
    if not path.endswith(".md"):
        path = f"{path}.md"
    target = _safe_path(path)
    if target.exists() and not overwrite:
        raise FileExistsError(f"Note already exists and overwrite=False: {path}")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp_", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)
        raise
    return f"Saved: {target.relative_to(VAULT_PATH).as_posix()}"


@mcp.tool()
def append_note(path: str, content: str) -> str:
    """Atomically append text to an existing note (or create it if missing).
    IMPORTANT: Call `get_vault_skills` first if formatting rules apply.
    """
    if not path.endswith(".md"):
        path = f"{path}.md"
    target = _safe_path(path)
    existing = target.read_text(encoding="utf-8") if target.exists() else ""
    sep = "\n" if existing and not existing.endswith("\n") else ""
    return write_note(path, f"{existing}{sep}{content}", overwrite=True)


@mcp.tool()
def search_notes(query: str, folder: str = "") -> list[dict]:
    """Search note filenames and contents (case-insensitive) across the vault or a subfolder."""
    q = query.strip().lower()
    if not q:
        return []
    base = _safe_path(folder) if folder.strip() else VAULT_PATH
    if not base.exists():
        return []
    matches = []
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS and not d.startswith(".tmp_")]
        for f in sorted(files):
            if not f.endswith(".md"):
                continue
            full = Path(root) / f
            rel = full.relative_to(VAULT_PATH).as_posix()
            text = full.read_text(encoding="utf-8", errors="ignore")
            if q in rel.lower() or q in text.lower():
                snippet = next((line.strip() for line in text.splitlines() if q in line.lower()), "")
                matches.append({"path": rel, "snippet": snippet[:200]})
                if len(matches) >= 25:
                    return matches
    return matches


class TokenAuthMiddleware:
    def __init__(self, app, token: str):
        self.app = app
        self.token = token
        self.prefix = f"/mcp/{token}"

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and self.token:
            path = scope.get("path", "")
            auth = ""
            for k, v in scope.get("headers", []):
                if k.lower() == b"authorization":
                    auth = v.decode("latin-1")
                    break
            if path == self.prefix or path.startswith(self.prefix + "/"):
                new_path = "/mcp" + path[len(self.prefix):]
                scope = dict(scope, path=new_path, raw_path=new_path.encode("utf-8"))
            elif auth == f"Bearer {self.token}":
                pass
            else:
                body = b'{"error":"Unauthorized"}'
                await send({
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                })
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8420))
    asgi_app = TokenAuthMiddleware(mcp.streamable_http_app(), MCP_TOKEN)
    uvicorn.run(asgi_app, host="0.0.0.0", port=port)