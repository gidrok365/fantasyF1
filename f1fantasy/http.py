"""HTTP-загрузка с файловым кэшем (только stdlib)."""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

USER_AGENT = "Mozilla/5.0 (compatible; f1fantasy-helper/0.1)"
CACHE_DIR = Path(os.environ.get("F1F_CACHE_DIR", Path.cwd() / ".cache"))

# TTL в секундах: None = хранить вечно (данные прошедших этапов не меняются)
DEFAULT_TTL = 30 * 60


class FetchError(RuntimeError):
    pass


def _cache_path(url: str) -> Path:
    h = hashlib.sha1(url.encode()).hexdigest()[:20]
    return CACHE_DIR / h


def fetch_text(url: str, ttl: float | None = DEFAULT_TTL, retries: int = 3, offline: bool = False) -> str:
    path = _cache_path(url)
    if path.exists():
        age = time.time() - path.stat().st_mtime
        if offline or ttl is None or age < ttl:
            return path.read_text(encoding="utf-8")
    if offline:
        raise FetchError(f"нет в кэше (offline): {url}")

    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=25) as resp:
                text = resp.read().decode("utf-8", errors="replace")
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            return text
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (403, 404, 401):
                break
            time.sleep(1.5 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last_err = e
            time.sleep(1.5 * (attempt + 1))
    # Сеть недоступна — отдаём устаревший кэш, если он есть
    if path.exists():
        return path.read_text(encoding="utf-8")
    host = urllib.parse.urlsplit(url).netloc
    raise FetchError(f"{host}: {last_err}")


def fetch_json(url: str, ttl: float | None = DEFAULT_TTL, **kw):
    return json.loads(fetch_text(url, ttl=ttl, **kw))
