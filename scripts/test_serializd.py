import argparse
import json
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from obsidian_mcp.config import BROWSER_UA
from obsidian_mcp.media.serializd import fetch_serializd_show


def verify_cover(cover_url: str) -> tuple[str, int]:
    if not cover_url:
        raise ValueError("The Serializd response did not produce a cover URL.")

    request = Request(cover_url, headers={"User-Agent": BROWSER_UA})
    with urlopen(request, timeout=30) as response:
        content_type = response.headers.get_content_type()
        image_data = response.read()

    if not content_type.startswith("image/"):
        raise ValueError(f"Cover URL returned {content_type}, not an image.")
    if not image_data:
        raise ValueError("Cover URL returned an empty image.")

    return content_type, len(image_data)


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch Serializd show metadata and verify its cover image.")
    parser.add_argument(
        "show_url",
        nargs="?",
        default="https://serializd.com/show/The-Big-Bang-Theory-1418",
    )
    args = parser.parse_args()

    try:
        show = fetch_serializd_show(args.show_url)
        image_type, image_size = verify_cover(show["cover"])
    except (HTTPError, URLError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
        print(f"Test failed: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(show, indent=2, ensure_ascii=False))
    print(f"\nCover verified: {image_type}, {image_size:,} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())