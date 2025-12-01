# modules/transforms.py
"""
Transforms applied prior to XML generation.

- sample_profile: small profiler for printing example values
- apply_transforms: normalize gender, dates, coerce numeric -> strings, move empty fields

Gender mapping rule (as requested):
  "0" -> "female"
  "1" -> "male"

Dates: attempt ISO formatting; if parsing fails, keep original string (do not drop).
"""

from typing import Optional, Dict
import pandas as pd
from dateutil import parser as dateparser
import re


def sample_profile(df: pd.DataFrame, sample_n: int = 3):
    """
    Return a tiny sample of values for the first N columns.
    Convert unhashable types (list/dict) to string before calling unique()
    to avoid 'unhashable type: list' errors.
    """
    out = {}
    if not hasattr(df, "columns"):
        return out
    for c in list(df.columns)[:40]:
        try:
            ser = df[c].dropna().map(lambda v: v if isinstance(v, (str, int, float, bool)) else repr(v))
            vals = ser.unique().tolist()[:sample_n]
        except Exception:
            vals = df[c].dropna().astype(str).unique().tolist()[:sample_n]
        out[c] = vals
    return out


def _clean_str(value: Optional[object]) -> str:
    if value is None:
        return ""
    s = str(value).strip()
    # normalize whitespace
    s = re.sub(r"\s+", " ", s)
    return s


def gender_map(value: Optional[object]) -> str:
    """
    Normalize gender according to requested mapping:
      - numeric 0 -> "female"
      - numeric 1 -> "male"
    Also handle textual values like "m","f","male","female".
    If unknown, return the original token (not empty) to preserve data.
    """
    s = _clean_str(value).lower()
    if s == "":
        return ""

    # handle numeric-looking values (allow "1.0", "0.0")
    if re.fullmatch(r"[0-9]+(?:\.[0]+)?", s):
        num = s.split(".", 1)[0]
        if num == "0":
            return "female"
        if num == "1":
            return "male"
        # other numeric codes preserved
        return num

    # textual tokens
    if s in ("1", "one", "male", "m", "man"):
        return "male"
    if s in ("0", "zero", "female", "f", "woman"):
        return "female"

    # if it's something else like "unknown", "n/a", preserve it rather than returning empty
    return s


def try_iso_datetime(v: Optional[object]) -> str:
    """
    Try to parse value `v` to an ISO datetime string (seconds precision).
    If parsing fails, return the original string (so we don't drop information).
    Empty-like inputs return empty string.
    """
    if v is None:
        return ""
    s = _clean_str(v)
    if s == "":
        return ""
    try:
        dt = dateparser.parse(s)
        # If parsing produced None, keep original
        if dt is None:
            return s
        # produce ISO with seconds (no timezone conversion)
        return dt.isoformat(timespec='seconds')
    except Exception:
        # fallback: keep original text
        return s


def apply_transforms(df: pd.DataFrame, mapping: Dict) -> pd.DataFrame:
    """
    Apply row-level transforms including:
    - gender normalization (if mapping mentions profile.gender)
    - birthday/creation-date normalization if present in mapping

    mapping: mapping dict (contains mapping["mappings"] with targets)
    """
    if not hasattr(df, "columns"):
        return df
    df = df.copy()

    # invert mapping: target -> [src_cols]
    inv = {}
    for src, info in mapping.get("mappings", {}).items():
        try:
            tgt = info.get("target") if isinstance(info, dict) else info
        except Exception:
            tgt = None
        if tgt:
            inv.setdefault(tgt, []).append(src)

    # Apply gender normalization to any source column mapped to profile.gender
    for src in inv.get("profile.gender", []):
        # vectorized apply if possible
        try:
            df[src] = df[src].apply(lambda v: gender_map(v))
        except Exception:
            df[src] = [gender_map(r.get(src) if isinstance(r, dict) else r[src]) for _, r in df.to_dict(orient="records")]

    # Normalize date-like fields
    date_targets = ("profile.birthday", "profile.creation-date", "profile.last-login-time", "profile.last-visit-time")
    for tgt in date_targets:
        for src in inv.get(tgt, []):
            try:
                df[src] = df[src].apply(lambda v: try_iso_datetime(v))
            except Exception:
                df[src] = [try_iso_datetime(r.get(src) if isinstance(r, dict) else r[src]) for _, r in df.to_dict(orient="records")]

    return df
