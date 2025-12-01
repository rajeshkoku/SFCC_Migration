# /mnt/data/ai_profiler.py
"""
Robust AI profiler with defensive error handling.

This module will attempt embeddings but will NEVER raise errors to callers.
On any embeddings/tokenizer/model failure it falls back to heuristics and
writes a full traceback to logs/ai_profiler_error.log for diagnosis.
"""

from typing import List, Dict
import hashlib
import json
import traceback
from pathlib import Path
import math
import os

LOG_PATH = Path("logs")
LOG_PATH.mkdir(parents=True, exist_ok=True)
ERR_LOG = LOG_PATH / "ai_profiler_error.log"

# Lazy imports
try:
    import numpy as np
except Exception:
    np = None

# Try import sentence-transformers only when needed
_MODEL = None

def _log_error(exc: Exception, context: str = ""):
    txt = f"\n--- ERROR: {context} ---\n"
    txt += traceback.format_exc()
    txt += "\n--- END ERROR ---\n"
    try:
        with open(ERR_LOG, "a", encoding="utf-8") as f:
            f.write(txt)
    except Exception:
        # last resort: print
        print(txt)

# Simple heuristic scorer
def heuristic_score(source: str, target: str) -> float:
    if not source or not target:
        return 0.0
    s = (source or "").lower().strip()
    t = (target or "").lower().strip()
    if s == t:
        return 1.0
    stoks = set(s.replace('-', ' ').replace('_', ' ').split())
    ttoks = set(t.replace('-', ' ').replace('_', ' ').split())
    overlap = len(stoks & ttoks) / max(1, max(len(stoks), len(ttoks)))
    bonus = 0.15 if (t.startswith(s) or s.startswith(t)) else 0.0
    return min(1.0, overlap + bonus)

def _simple_hash_embedding(text: str, dim: int = 192):
    """Deterministic pseudo-embedding when numpy/model not available."""
    h = hashlib.sha256(text.encode("utf8", "ignore")).digest()
    vec = [b for b in h] * ((dim // len(h)) + 1)
    vec = vec[:dim]
    if np is not None:
        arr = np.array(vec, dtype=float)
        norm = np.linalg.norm(arr)
        if norm == 0:
            return arr
        return arr / norm
    else:
        s = sum(vec) or 1.0
        return [v / s for v in vec]

def _try_load_st_model(model_name: str = "all-MiniLM-L6-v2"):
    global _MODEL
    if _MODEL is not None:
        return _MODEL
    try:
        from sentence_transformers import SentenceTransformer
    except Exception as e:
        _log_error(e, "import sentence_transformers failed")
        return None
    try:
        _MODEL = SentenceTransformer(model_name)
        # small sanity check
        if not hasattr(_MODEL, "encode"):
            _log_error(RuntimeError("Loaded model lacks encode()"), "_try_load_st_model sanity")
            _MODEL = None
        return _MODEL
    except Exception as e:
        _log_error(e, f"loading SentenceTransformer model {model_name} failed")
        _MODEL = None
        return None

def generate_mapping_suggestions(
    source_columns: List[str],
    target_paths: List[str],
    ai_cfg: Dict,
    return_top_k: int = 3
) -> Dict[str, List[Dict]]:
    """
    Defensive API. On any error, fall back to heuristic suggestions.
    """
    method = (ai_cfg or {}).get("method", "heuristic")
    method = method if method in ("embeddings", "heuristic") else "heuristic"

    src_names = [str(s).strip() for s in (source_columns or [])]
    tgt_names = [str(t).strip() for t in (target_paths or [])]

    # Heuristic path
    if method != "embeddings":
        out = {}
        for s in src_names:
            cand = []
            for t in tgt_names:
                sc = heuristic_score(s, t)
                cand.append((t, float(sc)))
            cand_sorted = sorted(cand, key=lambda x: x[1], reverse=True)[:return_top_k]
            out[s] = [{"target": t, "score": round(float(score), 4)} for t, score in cand_sorted if score > 0.0]
        return out

    # Embeddings requested - attempt robustly, else fallback
    model_name = ai_cfg.get("embeddings_model", "all-MiniLM-L6-v2")
    try:
        # require numpy for embeddings; if missing, fallback
        if np is None:
            raise RuntimeError("numpy not available for embeddings")

        model = _try_load_st_model(model_name)
        if model is None:
            raise RuntimeError("SentenceTransformer model not available")

        # canonicalization (split tokens so model gets good input)
        def canonicalize(p: str) -> str:
            p = p.replace(".", " ").replace("-", " ").replace("_", " ")
            last = p.split()[-1] if p else p
            return f"{p} {last}"

        src_texts = [canonicalize(s) for s in src_names]
        tgt_texts = [canonicalize(t) for t in tgt_names]

        # embed targets (small caching by hash)
        key_text = model_name + "|" + "|".join(sorted(tgt_texts))
        key = hashlib.sha256(key_text.encode("utf8")).hexdigest()[:12]
        cache_dir = Path(".emb_cache")
        cache_dir.mkdir(exist_ok=True)
        cache_file = cache_dir / f"tgt_{key}.npz"
        if cache_file.exists() and np is not None:
            try:
                tmp = np.load(str(cache_file))
                emb_tgt = tmp["arr"]
            except Exception:
                emb_tgt = None
        else:
            emb_tgt = None

        if emb_tgt is None:
            emb_tgt = model.encode(tgt_texts, convert_to_numpy=True, show_progress_bar=False)
            norms = np.linalg.norm(emb_tgt, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            emb_tgt = emb_tgt / norms
            try:
                np.savez_compressed(str(cache_file), arr=emb_tgt)
            except Exception:
                pass

        emb_src = model.encode(src_texts, convert_to_numpy=True, show_progress_bar=False)
        norms = np.linalg.norm(emb_src, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        emb_src = emb_src / norms

        sim = np.dot(emb_src, emb_tgt.T)  # n_src x n_tgt

        out = {}
        for i, s in enumerate(src_names):
            row = sim[i]
            pairs = [(j, float(row[j])) for j in range(len(tgt_names))]
            pairs_sorted = sorted(pairs, key=lambda x: x[1], reverse=True)[:return_top_k]
            candidates = [{"target": tgt_names[j], "score": round(float(score), 4)} for j, score in pairs_sorted]
            out[s] = candidates
        return out

    except Exception as e:
        # Log full traceback for diagnosis and fallback to heuristic
        _log_error(e, "embeddings path failed (falling back to heuristics)")
        # If it's a tokenizer/tokenize related error, add hint
        msg = str(e).lower()
        if "tokenize" in msg or "tokenizer" in msg or "transformers" in msg:
            hint = (
                "\nHint: tokenizer/model failure detected. Ensure compatible versions:\n"
                "  pip install --upgrade sentence-transformers transformers tokenizers numpy\n"
                "If caches are corrupted, clear ~/.cache/huggingface and retry.\n"
            )
            try:
                with open(ERR_LOG, "a", encoding="utf-8") as f:
                    f.write(hint)
            except Exception:
                pass
        # fallback to heuristic
        fallback_cfg = {"method": "heuristic"}
        return generate_mapping_suggestions(src_names, tgt_names, fallback_cfg, return_top_k)
