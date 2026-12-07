import re

WIKILINK_RE = re.compile(r"\[\[([^\[\]\|#]+)((?:#[^\[\]\|]+)?(?:\|[^\[\]]+)?)?\]\]")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
FENCE_RE = re.compile(r"^(`{3,}|~{3,})")


def find_section_bounds(lines: list[str], target_heading: str) -> tuple[int, int, int] | None:
    """Return (heading_line_idx, section_end_idx, heading_level) for the first matching heading."""
    cleaned = target_heading.strip()
    explicit_match = HEADING_RE.match(cleaned)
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

        fence_match = FENCE_RE.match(stripped)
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

        h_match = HEADING_RE.match(line)
        if not h_match:
            continue

        level = len(h_match.group(1))
        text = h_match.group(2).strip().lower()

        if found_idx is None:
            if text == wanted_text and (wanted_level is None or level == wanted_level):
                found_idx = idx
                found_level = level
        elif level <= found_level:
            return found_idx, idx, found_level

    if found_idx is not None:
        return found_idx, len(lines), found_level
    return None