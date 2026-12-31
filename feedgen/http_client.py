"""Proxy-aware HTTP client preferring curl --http1.1 for robust TLS through proxies."""

from __future__ import annotations

import json
import shutil
import subprocess
import time
import urllib.request
from typing import Any

from .config import FEEDS_PROXY

DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)


def _fetch_via_curl(
    url: str,
    *,
    proxy: str | None,
    timeout: int,
    headers: dict[str, str],
) -> bytes:
    cmd = [
        "curl",
        "-sS",
        "-L",
        "--fail-with-body",
        "--http1.1",
        "--max-time",
        str(timeout),
        "--retry",
        "1",
        "--retry-delay",
        "1",
    ]
    if proxy:
        cmd.extend(["--proxy", proxy])
    for k, v in headers.items():
        cmd.extend(["-H", f"{k}: {v}"])
    cmd.append(url)
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()[:200]
        raise RuntimeError(f"curl exit {proc.returncode}: {err}")
    return proc.stdout


def _fetch_via_urllib(
    url: str,
    *,
    proxy: str | None,
    timeout: int,
    headers: dict[str, str],
) -> bytes:
    handler = (
        urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        if proxy
        else urllib.request.ProxyHandler({})
    )
    opener = urllib.request.build_opener(handler)
    req = urllib.request.Request(url, headers=headers)
    with opener.open(req, timeout=timeout) as resp:
        return resp.read()


def fetch_bytes(
    url: str,
    *,
    proxy: str | None = FEEDS_PROXY,
    timeout: int = 20,
    retries: int = 2,
    headers: dict[str, str] | None = None,
) -> bytes:
    """Fetch raw bytes with retry/backoff, respecting FEEDS_PROXY."""
    req_headers = {"User-Agent": DEFAULT_UA, "Accept": "*/*"}
    if headers:
        req_headers.update(headers)
    use_curl = shutil.which("curl") is not None
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            if use_curl:
                return _fetch_via_curl(url, proxy=proxy, timeout=timeout, headers=req_headers)
            return _fetch_via_urllib(url, proxy=proxy, timeout=timeout, headers=req_headers)
        except Exception as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"GET failed for {url}: {last_exc}") from last_exc


def _fetch_via_curl_with_meta(
    url: str,
    *,
    proxy: str | None,
    timeout: int,
    headers: dict[str, str],
) -> tuple[bytes, str]:
    import tempfile
    from pathlib import Path

    with tempfile.NamedTemporaryFile(prefix="df-hdr-", delete=True) as hdr_file:
        cmd = [
            "curl",
            "-sS",
            "-L",
            "--fail-with-body",
            "--http1.1",
            "--max-time",
            str(timeout),
            "--retry",
            "1",
            "--retry-delay",
            "1",
            "-D",
            hdr_file.name,
        ]
        if proxy:
            cmd.extend(["--proxy", proxy])
        for k, v in headers.items():
            cmd.extend(["-H", f"{k}: {v}"])
        cmd.append(url)
        proc = subprocess.run(cmd, capture_output=True)
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()[:200]
            raise RuntimeError(f"curl exit {proc.returncode}: {err}")
        hdr_text = Path(hdr_file.name).read_text(encoding="utf-8", errors="replace")
        content_type = ""
        for line in hdr_text.splitlines():
            if line.lower().startswith("content-type:"):
                content_type = line.split(":", 1)[1].strip()
        return proc.stdout, content_type


def _fetch_via_urllib_with_meta(
    url: str,
    *,
    proxy: str | None,
    timeout: int,
    headers: dict[str, str],
) -> tuple[bytes, str]:
    handler = (
        urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        if proxy
        else urllib.request.ProxyHandler({})
    )
    opener = urllib.request.build_opener(handler)
    req = urllib.request.Request(url, headers=headers)
    with opener.open(req, timeout=timeout) as resp:
        return resp.read(), str(resp.headers.get("Content-Type") or "")


def fetch_bytes_with_meta(
    url: str,
    *,
    proxy: str | None = FEEDS_PROXY,
    timeout: int = 20,
    retries: int = 1,
    headers: dict[str, str] | None = None,
) -> tuple[bytes, str]:
    """Fetch raw bytes and final Content-Type header, respecting FEEDS_PROXY."""
    req_headers = {"User-Agent": DEFAULT_UA, "Accept": "*/*"}
    if headers:
        req_headers.update(headers)
    use_curl = shutil.which("curl") is not None
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            if use_curl:
                return _fetch_via_curl_with_meta(url, proxy=proxy, timeout=timeout, headers=req_headers)
            return _fetch_via_urllib_with_meta(url, proxy=proxy, timeout=timeout, headers=req_headers)
        except Exception as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(f"GET failed for {url}: {last_exc}") from last_exc


def fetch_json(
    url: str,
    *,
    proxy: str | None = FEEDS_PROXY,
    timeout: int = 20,
    retries: int = 2,
    headers: dict[str, str] | None = None,
) -> Any:
    raw = fetch_bytes(url, proxy=proxy, timeout=timeout, retries=retries, headers=headers)
    return json.loads(raw.decode("utf-8"))


def kaggle_get_json(
    url: str,
    token: str,
    *,
    proxy: str | None = FEEDS_PROXY,
    timeout: int = 25,
    retries: int = 2,
) -> Any:
    """Call Kaggle REST API via curl --http1.1 with Bearer auth."""
    return fetch_json(
        url,
        proxy=proxy,
        timeout=timeout,
        retries=retries,
        headers={"Authorization": f"Bearer {token}"},
    )
