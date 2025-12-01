# modules/webdav_uploader.py
"""
Robust WebDAV uploader helper (final corrected version).

Usage:
  upload_file(local_path, username, password, webdav_base_or_full_path, remote_path=None)

Behavior:
 - If webdav_base already contains the remote_path, remote_path will be ignored to avoid duplication.
 - If webdav_base lacks a scheme, "https://" is prepended.
 - If remote_path is provided and NOT already contained in webdav_base, upload is done to webdav_base/remote_path/<filename>.
 - Prints resolved final upload URL for debug.
"""

from urllib.parse import urljoin, urlparse
from pathlib import Path
from typing import Optional
import requests


def _ensure_scheme(url: str) -> str:
    """
    Ensure the URL has a scheme. If missing, prepend https://.
    Uses simple string checks (no regex) to avoid regex pitfalls.
    """
    if not url:
        return url
    u = url.strip()
    low = u.lower()
    if low.startswith("http://") or low.startswith("https://"):
        return u
    # missing scheme — assume https
    return "https://" + u.lstrip("/")


def _normalize_path_segment(p: Optional[str]) -> str:
    if not p:
        return ""
    return p.strip().lstrip("/")


def _base_already_contains_path(base: str, remote_path: Optional[str]) -> bool:
    """
    Return True if remote_path is already contained (case-insensitive) in base URL's path.
    """
    if not remote_path:
        return False
    try:
        parsed = urlparse(base)
        base_path = (parsed.path or "").lower()
        rp = "/" + _normalize_path_segment(remote_path).lower()
        return rp in base_path
    except Exception:
        # conservative string containment fallback
        return _normalize_path_segment(remote_path).lower() in base.lower()


def _join_base_and_remote(base_with_scheme: str, remote_path: Optional[str]) -> str:
    """
    Decide final base to use for uploading (folder URL). Does not append filename.
    """
    if not remote_path:
        return base_with_scheme if base_with_scheme.endswith("/") else base_with_scheme + "/"

    # if base already contains remote_path, use base as-is
    if _base_already_contains_path(base_with_scheme, remote_path):
        return base_with_scheme if base_with_scheme.endswith("/") else base_with_scheme + "/"

    # else append remote_path to base
    base_norm = base_with_scheme if base_with_scheme.endswith("/") else base_with_scheme + "/"
    rp_norm = _normalize_path_segment(remote_path)
    # ensure trailing slash
    return urljoin(base_norm, rp_norm + "/")


def upload_file(local_path: str, username: str, password: str, webdav_base: str, remote_path: Optional[str] = None) -> bool:
    """
    Upload local_path to webdav_base (optionally remote_path appended).
    Returns True on success; raises exceptions on failure.
    """
    local = Path(local_path)
    if not local.exists():
        raise FileNotFoundError(f"Local file not found: {local_path}")

    if not webdav_base:
        raise ValueError("webdav_base must be provided and non-empty")

    base_with_scheme = _ensure_scheme(webdav_base)
    target_base = _join_base_and_remote(base_with_scheme, remote_path)

    # final URL = target_base + filename
    if not target_base.endswith("/"):
        target_base = target_base + "/"
    final_url = urljoin(target_base, local.name)

    # Debug/log: show resolved final_url
    print(f"[webdav_uploader] Uploading to: {final_url}")

    # Perform PUT
    with open(local, "rb") as f:
        resp = requests.put(final_url, data=f, auth=(username, password))
    resp.raise_for_status()
    return True
