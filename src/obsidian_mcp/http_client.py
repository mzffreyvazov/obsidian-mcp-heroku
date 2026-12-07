import subprocess
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from obsidian_mcp.config import BROWSER_UA

_FALLBACK_STATUS_CODES = {403, 429, 503}


def fetch_text(url: str, headers: dict[str, str] | None = None, timeout: int = 30) -> str:
    """Fetch a URL as UTF-8 text, falling back to curl if challenged by Cloudflare/TLS."""
    merged_headers = {"User-Agent": BROWSER_UA, **(headers or {})}
    req = Request(url, headers=merged_headers)

    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")
    except HTTPError as exc:
        if exc.code not in _FALLBACK_STATUS_CODES:
            raise
    except URLError:
        # Retry via system curl in case Python's SSL/TLS handshake is rejected
        pass

    cmd = ["curl", "-fsSL", "--max-time", str(timeout)]
    for k, v in merged_headers.items():
        cmd.extend(["-H", f"{k}: {v}"])
    cmd.append(url)

    res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 5, check=True)
    return res.stdout