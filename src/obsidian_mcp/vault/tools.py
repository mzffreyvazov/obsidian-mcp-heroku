import os
import re
from pathlib import Path

from obsidian_mcp.config import SKILL_DIRS, VAULT_PATH
from obsidian_mcp.vault.fs import atomic_write_text, iter_markdown_files, safe_path
from obsidian_mcp.vault.markdown import HEADING_RE, WIKILINK_RE, find_section_bounds


def _ensure_md(path: str) -> str:
    return path if path.endswith(".md") else f"{path}.md"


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

    obsidian_md = VAULT_PATH / "OBSIDIAN.md"
    guidelines = obsidian_md.read_text(encoding="utf-8") if obsidian_md.is_file() else ""

    return {
        "workspace_guidelines": guidelines,
        "skills": found_skills,
    }


def list_files(folder: str = "") -> list[str]:
    """List Markdown files in the vault or inside a specific subfolder."""
    base = safe_path(folder) if folder.strip() else VAULT_PATH
    return sorted(p.relative_to(VAULT_PATH).as_posix() for p in iter_markdown_files(base))


def read_note(path: str) -> str:
    """Read the full content of a Markdown note by its relative path in the vault."""
    target = safe_path(path)
    if not target.is_file() and not path.endswith(".md"):
        target = safe_path(f"{path}.md")
    if not target.is_file():
        raise FileNotFoundError(f"Note not found: {path}")
    return target.read_text(encoding="utf-8")


def write_note(path: str, content: str, overwrite: bool = True) -> str:
    """Atomically create or update a Markdown note in the vault.
    IMPORTANT: Call `get_vault_skills` first to ensure the folder path, filename, and YAML template match the user's skills.
    """
    target = safe_path(_ensure_md(path))
    if target.exists() and not overwrite:
        raise FileExistsError(f"Note already exists and overwrite=False: {path}")
    atomic_write_text(target, content)
    return f"Saved: {target.relative_to(VAULT_PATH).as_posix()}"


def append_note(path: str, content: str) -> str:
    """Atomically append text to an existing note (or create it if missing).
    IMPORTANT: Call `get_vault_skills` first if formatting rules apply.
    """
    norm_path = _ensure_md(path)
    target = safe_path(norm_path)
    existing = target.read_text(encoding="utf-8") if target.exists() else ""
    sep = "\n" if existing and not existing.endswith("\n") else ""
    return write_note(norm_path, f"{existing}{sep}{content}", overwrite=True)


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
    target = safe_path(_ensure_md(path))
    if not target.is_file():
        raise FileNotFoundError(f"Note not found: {path}")

    norm_mode = mode.strip().lower()
    if norm_mode not in {"append", "prepend", "replace"}:
        raise ValueError("mode must be one of: 'append', 'prepend', or 'replace'.")

    lines = target.read_text(encoding="utf-8").splitlines()
    patch_lines = content.strip("\n").splitlines()
    bounds = find_section_bounds(lines, heading)

    if bounds is None:
        if not create_if_missing:
            raise ValueError(f"Heading '{heading}' not found in {path}")
        clean_heading = heading.strip()
        if not HEADING_RE.match(clean_heading):
            clean_heading = f"## {clean_heading}"
        new_lines = list(lines)
        if new_lines and new_lines[-1].strip() != "":
            new_lines.append("")
        new_lines.append(clean_heading)
        new_lines.extend(patch_lines)
        atomic_write_text(target, "\n".join(new_lines) + "\n")
        return {
            "updated": True,
            "path": target.relative_to(VAULT_PATH).as_posix(),
            "heading": clean_heading,
            "action": "created_section",
        }

    h_idx, end_idx, _ = bounds
    body_lines = lines[h_idx + 1 : end_idx]

    while body_lines and body_lines[0].strip() == "":
        body_lines.pop(0)
    while body_lines and body_lines[-1].strip() == "":
        body_lines.pop()

    if norm_mode == "replace":
        updated_body = patch_lines
    elif norm_mode == "prepend":
        updated_body = patch_lines + ([""] if body_lines and patch_lines else []) + body_lines
    else:
        updated_body = body_lines + ([""] if body_lines and patch_lines else []) + patch_lines

    rebuilt = lines[: h_idx + 1] + updated_body
    if end_idx < len(lines):
        rebuilt.append("")
        rebuilt.extend(lines[end_idx:])

    atomic_write_text(target, "\n".join(rebuilt).rstrip("\n") + "\n")
    return {
        "updated": True,
        "path": target.relative_to(VAULT_PATH).as_posix(),
        "heading": lines[h_idx].strip(),
        "action": norm_mode,
    }


def rename_note(
    old_path: str,
    new_path: str,
    update_links: bool = True,
    overwrite: bool = False,
) -> dict:
    """Atomically rename or move a Markdown note and update incoming [[wikilinks]] across the vault.
    Pass vault-relative paths (e.g., old_path='Movies/Old.md', new_path='Movies/New.md').
    """
    src = safe_path(_ensure_md(old_path))
    dst = safe_path(_ensure_md(new_path))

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
            stripped = raw_target.strip().removesuffix(".md")
            if stripped.lower() == old_rel_no_ext.lower():
                return f"[[{new_rel_no_ext}{suffix}]]"
            if stripped.lower() == old_stem.lower() and old_stem.lower() != new_stem.lower():
                return f"[[{new_stem}{suffix}]]"
            return match.group(0)

        for note_file in iter_markdown_files():
            original = note_file.read_text(encoding="utf-8", errors="ignore")
            modified = WIKILINK_RE.sub(_replace_link, original)
            if modified != original:
                atomic_write_text(note_file, modified)
                updated_files.append(note_file.relative_to(VAULT_PATH).as_posix())

    return {
        "renamed": True,
        "from": old_rel_no_ext + ".md",
        "to": new_rel_no_ext + ".md",
        "updated_links_in": updated_files,
    }


def search_notes(query: str, folder: str = "") -> list[dict]:
    """Search note filenames and contents (case-insensitive) across the vault or a subfolder."""
    q = query.strip().lower()
    if not q:
        return []
    base = safe_path(folder) if folder.strip() else VAULT_PATH
    matches = []
    for full in iter_markdown_files(base):
        rel = full.relative_to(VAULT_PATH).as_posix()
        text = full.read_text(encoding="utf-8", errors="ignore")
        if q in rel.lower() or q in text.lower():
            snippet = next((line.strip() for line in text.splitlines() if q in line.lower()), "")
            matches.append({"path": rel, "snippet": snippet[:200]})
            if len(matches) >= 25:
                return matches
    return matches


def get_backlinks(path_or_title: str, include_unlinked: bool = False) -> dict:
    """Find all notes in the vault that link to a given note via [[wikilinks]].
    Pass either a vault-relative path or a note title (e.g., '28 Days Later (2002)').
    Set `include_unlinked=True` to also scan for plain-text mentions not wrapped in [[brackets]].
    """
    query = path_or_title.strip()
    if not query:
        raise ValueError("path_or_title cannot be empty.")

    target_file: Path | None = None
    try:
        candidate = safe_path(_ensure_md(query))
        if candidate.is_file():
            target_file = candidate
    except ValueError:
        pass

    if target_file is None:
        wanted_stem = Path(query).stem.lower()
        for note_file in iter_markdown_files():
            if note_file.stem.lower() == wanted_stem:
                target_file = note_file
                break

    if target_file is not None:
        target_stem = target_file.stem
        target_rel_no_ext = target_file.relative_to(VAULT_PATH).with_suffix("").as_posix()
        resolved_path = target_file.relative_to(VAULT_PATH).as_posix()
    else:
        target_stem = Path(query).stem
        target_rel_no_ext = query.removesuffix(".md")
        resolved_path = ""

    unlinked_re = (
        re.compile(rf"(?<!\[)\b{re.escape(target_stem)}\b(?!\])", re.IGNORECASE)
        if include_unlinked and len(target_stem) >= 3
        else None
    )

    backlinks = []
    unlinked_mentions = []

    for note_file in iter_markdown_files():
        if target_file is not None and note_file == target_file:
            continue

        rel_path = note_file.relative_to(VAULT_PATH).as_posix()
        text = note_file.read_text(encoding="utf-8", errors="ignore")

        for line_no, line in enumerate(text.splitlines(), start=1):
            matched_this_line = False
            for m in WIKILINK_RE.finditer(line):
                link_target = m.group(1).strip().removesuffix(".md")
                if link_target.lower() in {target_stem.lower(), target_rel_no_ext.lower()}:
                    backlinks.append({
                        "source": rel_path,
                        "line": line_no,
                        "link": m.group(0),
                        "snippet": line.strip()[:200],
                    })
                    matched_this_line = True

            if unlinked_re and not matched_this_line:
                plain_line = WIKILINK_RE.sub("", line)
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