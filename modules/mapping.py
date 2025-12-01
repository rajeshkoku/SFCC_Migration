# modules/mapping.py
"""
Mapping generator (improved) with optional LLM / embeddings-assisted mapping.

Behavior:
 - Collects all source columns (including nested address keys)
 - Extracts SFCC fields from XSD (schema_profiler)
 - If ai_method == "llm" will call modules.ai_profiler.suggest_mapping_safe(...)
   with ONLY non-sensitive inputs (column names, list of SFCC targets, and XSD
   path) to obtain suggested mappings. No sample values or PII are sent.
 - If ai_method == "embeddings" will call modules.ai_profiler.generate_mapping_suggestions(...)
   which uses local embeddings (sentence-transformers) or Ollama embeddings if configured.
 - Otherwise uses robust local heuristics.

Config:
 - AI method controlled via env AI_METHOD or obj_cfg["ai"]["method"]
   accepted values: "llm", "embeddings", "heuristic" (default)
 - Ollama/local LLM usage: modules/ai_profiler will attempt to talk to local
   ollama client if installed and running (only if embeddings or llm chosen).
"""

import json
import os
import re
import traceback
from pathlib import Path
from typing import List, Dict, Any, Optional

from modules import mapping_cleaner, schema_profiler

# attempt to import ai_profiler (safe wrapper). It will NOT send PII unless
# you modify it yourself.
try:
    from modules import ai_profiler
except Exception:
    ai_profiler = None


# -----------------------
# JSON helpers
# -----------------------
def load_mapping(path_like: Any) -> Dict[str, Any]:
    p = Path(path_like)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_mapping(mapping: Dict[str, Any], path_like: Any) -> None:
    p = Path(path_like)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(mapping, indent=2, ensure_ascii=False), encoding="utf-8")


# -----------------------
# Source column collection (customer + nested addresses)
# -----------------------
def _collect_all_source_columns(df) -> List[str]:
    cols = [c for c in list(df.columns) if c != "__addresses"]

    # collect address keys from ALL rows
    addr_keys = []
    try:
        rows = df.to_dict(orient="records") if hasattr(df, "to_dict") else df
        for r in rows:
            if not isinstance(r, dict):
                continue
            addrs = r.get("__addresses") or r.get("addresses") or []
            if isinstance(addrs, list) and addrs:
                for a in addrs:
                    if isinstance(a, dict):
                        for ak in a.keys():
                            if ak is None:
                                continue
                            ak_norm = str(ak).strip()
                            if ak_norm and ak_norm not in addr_keys:
                                addr_keys.append(ak_norm)
    except Exception:
        addr_keys = []

    all_src = []
    for c in cols:
        if c == "__addresses":
            continue
        all_src.append(c.strip() if isinstance(c, str) else str(c))
    for ak in addr_keys:
        if ak not in all_src:
            all_src.append(ak)

    # dedupe case-insensitively
    seen = set()
    out = []
    for c in all_src:
        lc = c.lower()
        if lc not in seen:
            seen.add(lc)
            out.append(c)
    return out


# -----------------------
# Simple validators (local; operate on samples only if provided locally)
# -----------------------
def _is_email_list(samples: List[str]) -> float:
    if not samples:
        return 0.0
    p = re.compile(r"[^@]+@[^@]+\.[^@]+")
    good = sum(1 for s in samples if p.match(str(s or "")))
    return good / len(samples)


def _is_phone_like(samples: List[str]) -> float:
    if not samples:
        return 0.0
    c = 0
    for v in samples:
        s = re.sub(r"[^\d]", "", str(v or ""))
        if 7 <= len(s) <= 15:
            c += 1
    return c / len(samples)


def _is_date_like(samples: List[str]) -> float:
    if not samples:
        return 0.0
    from dateutil import parser as dateparser
    p = 0
    total = 0
    for v in samples:
        sv = str(v or "").strip()
        if sv == "":
            continue
        try:
            _ = dateparser.parse(sv)
            p += 1
        except Exception:
            pass
        total += 1
    return p / total if total > 0 else 0.0


# -----------------------
# Fallback decision logic (used if AI not chosen)
# -----------------------
CANONICAL_KEYWORD_MAP = {
    ("email",): "profile.email",
    ("login", "username"): "credentials.login",
    ("password", "pwd", "pass"): "credentials.password",
    ("firstname", "first-name", "first_name", "first"): "profile.first-name",
    ("lastname", "last-name", "last_name", "last"): "profile.last-name",
    ("dob", "date_of_birth", "birthdate", "birth_date"): "profile.birthday",
    ("mobile", "mobile_no", "mobile-number", "phone_mobile"): "profile.phone-mobile",
    ("telephone", "phone", "tel"): "addresses.address.phone",
    ("street", "address1", "address_line1", "street1"): "addresses.address.address1",
    ("city",): "addresses.address.city",
    ("postcode", "postal_code", "postal-code", "zip"): "addresses.address.postal-code",
    ("country", "country_id", "countrycode"): "addresses.address.country-code",
    ("region", "state", "state_code", "region_id"): "addresses.address.state-code",
}


def decide_target_for_column(src_col: str, originating_files: List[str], sample_vals: List[str]) -> (str, str, float):
    """
    Local heuristic mapping when AI is not used (or AI fails).
    Returns (target, explanation, confidence)
    """
    col = str(src_col or "").strip()
    norm = re.sub(r"[\-\_\s]+", " ", col.lower()).strip()

    origin_addr = any(("address" in Path(f).name.lower() or "addr" in Path(f).name.lower() or "shipping" in Path(f).name.lower() or "billing" in Path(f).name.lower()) for f in (originating_files or []))

    email_conf = _is_email_list(sample_vals)
    phone_conf = _is_phone_like(sample_vals)
    date_conf = _is_date_like(sample_vals)

    unique_vals = list({str(v).strip() for v in (sample_vals or []) if str(v).strip() != ""})
    non_empty_count = len([v for v in (sample_vals or []) if str(v).strip() != ""])
    avg_len = sum(len(v) for v in unique_vals) / (len(unique_vals) or 1)
    if 0 < len(unique_vals) <= 5 and non_empty_count > 0 and avg_len <= 60:
        safe = re.sub(r"[^a-z0-9_]+", "_", col.lower()).strip("_") or col.lower()
        return f"custom-attributes.{safe}", "small set of distinct short values -> custom attribute (enum-like)", 0.95

    for keys, tgt in CANONICAL_KEYWORD_MAP.items():
        for k in keys:
            if re.search(rf"\b{re.escape(k)}\b", norm):
                conf = 0.98
                if tgt.startswith("addresses.") and not origin_addr:
                    conf = 0.8
                if tgt.endswith(".email") and email_conf > 0.6:
                    conf = max(conf, 0.995)
                if "phone" in tgt and phone_conf > 0.6:
                    conf = max(conf, 0.99)
                if "birthday" in tgt and date_conf > 0.6:
                    conf = max(conf, 0.95)
                return tgt, f"keyword exact match -> {tgt}", float(conf)

    if email_conf > 0.6:
        return "profile.email", "values look like emails", min(0.999, 0.5 + email_conf / 2)
    if phone_conf > 0.6:
        tgt = "addresses.address.phone" if origin_addr else "profile.phone-mobile"
        return tgt, "values look like phone numbers", min(0.97, 0.4 + phone_conf / 1.5)
    if date_conf > 0.6:
        return "profile.birthday", "values parse as dates", min(0.95, 0.4 + date_conf / 1.5)

    if re.search(r"id$|_id$|^id$", col.lower()):
        safe = re.sub(r"[^a-z0-9_]+", "_", col.lower()).strip("_")
        return f"custom-attributes.{safe}", "looks like an id column -> custom attribute", 0.85

    if any(tok in norm for tok in ("street", "address", "city", "postcode", "zip", "country", "state", "telephone", "phone")):
        # fallback to mapping_cleaner heuristic for address-like tokens
        try:
            fb = mapping_cleaner._heuristic_map([src_col], [])
            f_tgt = fb.get(src_col, {}).get("target") if isinstance(fb, dict) else None
            if f_tgt:
                return f_tgt, "address-like name -> fallback heuristic target", 0.7
        except Exception:
            pass

    safe = re.sub(r"[^a-z0-9_]+", "_", col.lower()).strip("_") or col.lower()
    return f"custom-attributes.{safe}", "fallback: custom attribute", 0.5


# -----------------------
# Top-level mapping generator
# -----------------------
def build_mapping_and_save(df, outpath: str, obj_type: str, obj_cfg: Dict[str, Any]):
    """
    Build autogen mapping. If AI_METHOD == "llm" attempt safe AI-based mapping using only column names +
    SFCC targets + XSD path (no sample values). If AI_METHOD == "embeddings", use embeddings-based suggestions.
    Otherwise use local heuristics.
    """
    src_cols = _collect_all_source_columns(df)
    sfcc_fields = schema_profiler.extract_sfcc_fields(obj_cfg.get("xsd"), obj_cfg) or []
    if not sfcc_fields:
        try:
            sfcc_fields = mapping_cleaner.DEFAULT_TARGETS.copy()
        except Exception:
            sfcc_fields = []

    extras = [
        "profile.phone-mobile", "profile.phone-home", "profile.phone-business",
        "profile.company-name", "profile.title",
        "addresses.address.address1", "addresses.address.city",
        "addresses.address.postal-code", "addresses.address.state-code",
        "addresses.address.country-code"
    ]
    for e in extras:
        if e not in sfcc_fields:
            sfcc_fields.append(e)

    # Determine AI method from env or obj_cfg
    ai_method = os.environ.get("AI_METHOD", "").lower() or obj_cfg.get("ai", {}).get("method", "heuristic")
    ai_method = ai_method.lower() if isinstance(ai_method, str) else "heuristic"

    mapping_out = {"mappings": {}, "moved_to_custom_attributes": {}, "mapping_sources": {}}

    # collect simple local samples (for heuristic decisions) but DO NOT send them to AI
    col_samples_local = {}
    try:
        rows = df.to_dict(orient="records") if hasattr(df, "to_dict") else df
        for c in src_cols:
            col_samples_local[c] = []
            for r in rows:
                if isinstance(r, dict) and c in r and r[c] not in (None, ""):
                    col_samples_local[c].append(r[c])
                    if len(col_samples_local[c]) >= 10:
                        break
    except Exception:
        col_samples_local = {}

    # --- 1) LLM safe suggestion path (unchanged) ---
    if ai_method == "llm" and ai_profiler is not None and hasattr(ai_profiler, "suggest_mapping_safe"):
        try:
            xsd_path = obj_cfg.get("xsd")
            # safe call: only send list of column names, sfcc_fields and xsd_path (path string or None)
            ai_suggest = ai_profiler.suggest_mapping_safe(src_cols, sfcc_fields, xsd_path=xsd_path)
            # ai_suggest expected format: { src_col: {"target": "...", "score":0.9, "explanation": "..."} }
            if isinstance(ai_suggest, dict) and ai_suggest:
                for src in src_cols:
                    info = ai_suggest.get(src)
                    if info:
                        mapping_out["mappings"][src] = {
                            "target": info.get("target"),
                            "score": float(info.get("score", 0.5)),
                            "explanation": info.get("explanation", "ai suggestion")
                        }
                    else:
                        # fallback to local heuristic for this src
                        tgt, expl, sc = decide_target_for_column(src, [], col_samples_local.get(src, []))
                        mapping_out["mappings"][src] = {"target": tgt, "score": sc, "explanation": expl}
                    mapping_out["mapping_sources"][src] = []  # AI call does not include file names
                outp = Path(outpath)
                outp.parent.mkdir(parents=True, exist_ok=True)
                outp.write_text(json.dumps(mapping_out, indent=2, ensure_ascii=False), encoding="utf-8")
                return mapping_out
            else:
                # fall through to other methods if AI returned nothing useful
                pass
        except Exception as ex:
            print("AI mapping failed (falling back to embeddings/heuristics):", ex)
            traceback.print_exc()

    # --- 2) Embeddings-based suggestions (new) ---
    if ai_method == "embeddings" and ai_profiler is not None and hasattr(ai_profiler, "generate_mapping_suggestions"):
        try:
            # Build ai_cfg to pass model selection / ollama flags from env or obj_cfg
            ai_cfg = {
                "method": "embeddings",
                "embeddings_model": (obj_cfg.get("ai", {}) or {}).get("embeddings_model") or os.environ.get("EMBEDDINGS_MODEL"),
                "use_ollama": ((obj_cfg.get("ai", {}) or {}).get("use_ollama") or os.environ.get("USE_OLLAMA") == "true"),
                "ollama_model": (obj_cfg.get("ai", {}) or {}).get("ollama_model") or os.environ.get("OLLAMA_MODEL"),
                "confidence_threshold": float((obj_cfg.get("ai", {}) or {}).get("confidence_threshold", os.environ.get("AI_CONFIDENCE", 0.75)))
            }
            # generate suggestions: NOTE we only pass source column names and sfcc target paths (no PII)
            try:
                suggestions = ai_profiler.generate_mapping_suggestions(src_cols, sfcc_fields, ai_cfg, return_top_k=5)
            except Exception as ex:
                # Defensive: if ai_profiler raises, log full traceback and fallback to heuristics
                print("Embeddings call raised an exception — falling back to heuristics. Exception:", ex)
                traceback.print_exc()
                suggestions = {}

            # Validate suggestions structure
            if not isinstance(suggestions, dict):
                print("Embeddings returned unexpected result (not a dict). Falling back to heuristics.")
                suggestions = {}

            # suggestions: { src_col: [ {target, score}, ... ] }
            for src in src_cols:
                cand = suggestions.get(src, []) or []
                if not cand:
                    # fallback to heuristic for this src
                    tgt, explain, score = decide_target_for_column(src, [], col_samples_local.get(src, []))
                    mapping_out["mappings"][src] = {"target": tgt, "score": float(score), "explanation": explain}
                else:
                    top = cand[0]
                    # defensive: ensure top has 'target'
                    tgt_val = top.get("target") if isinstance(top, dict) else None
                    if not tgt_val:
                        tgt, explain, score = decide_target_for_column(src, [], col_samples_local.get(src, []))
                        mapping_out["mappings"][src] = {"target": tgt, "score": float(score), "explanation": explain}
                    else:
                        mapping_out["mappings"][src] = {
                            "target": tgt_val,
                            "score": float(top.get("score", 0.0)),
                            "candidates": cand,
                            "explanation": "embeddings suggestion"
                        }
                mapping_out["mapping_sources"][src] = []
            outp = Path(outpath)
            outp.parent.mkdir(parents=True, exist_ok=True)
            outp.write_text(json.dumps(mapping_out, indent=2, ensure_ascii=False), encoding="utf-8")
            return mapping_out
        except Exception as ex:
            print("Embeddings mapping failed (falling back to heuristics):", ex)
            traceback.print_exc()

    # --- 3) Heuristic / local mapping (default fallback) ---
    for src in src_cols:
        samples = col_samples_local.get(src, []) if isinstance(col_samples_local, dict) else []
        tgt, explain, score = decide_target_for_column(src, [], samples)
        mapping_out["mappings"][src] = {"target": tgt, "score": float(score), "explanation": explain}
        mapping_out["mapping_sources"][src] = []

    outp = Path(outpath)
    outp.parent.mkdir(parents=True, exist_ok=True)
    outp.write_text(json.dumps(mapping_out, indent=2, ensure_ascii=False), encoding="utf-8")
    return mapping_out


# -----------------------
# small helpers used by main.py
# -----------------------
def add_auto_customer_no(df, key_field="email", start_at=1):
    df = df.copy()
    if "customer_no" in df.columns:
        return df
    df["customer_no"] = range(start_at, start_at + len(df))
    return df


def interactive_confirm_mapping(df, mapping, mapping_out_path=None):
    rows = df.to_dict(orient="records")
    print("\n=== Mapping Approval ===")
    print("y=accept, e=edit, c=custom, s=skip, q=quit")
    maps = mapping.get("mappings", {})
    keys = list(maps.keys())
    for src in keys:
        info = maps.get(src, {})
        tgt = info.get("target")
        sc = info.get("score", 0.0)
        samples = []
        for r in rows:
            if src in r and r[src]:
                samples.append(r[src])
            if len(samples) >= 3:
                break
        print("\nSource:", src)
        print("Samples:", samples)
        print(f"Suggested target: {tgt} (score={sc})")
        while True:
            r = input("Choice [y/e/c/s/q] (Enter=accept): ").strip().lower()
            if r == "" or r == "y":
                maps[src] = {"target": tgt, "score": sc, "approved": True}
                break
            if r == "s":
                maps[src] = {"target": tgt, "score": sc, "approved": False}
                break
            if r == "q":
                if mapping_out_path:
                    save_mapping(mapping, mapping_out_path)
                print("Exiting mapping approval.")
                return mapping
            if r == "c":
                maps[src] = {"target": f"custom-attributes.{src}", "score": 1.0, "approved": True}
                break
            if r == "e":
                newt = input(f"Enter new target for {src}: ").strip()
                if newt:
                    maps[src] = {"target": newt, "score": 1.0, "approved": True}
                break
            print("Invalid choice.")
    if mapping_out_path:
        save_mapping(mapping, mapping_out_path)
        print("Saved final mapping to:", mapping_out_path)
    return mapping
