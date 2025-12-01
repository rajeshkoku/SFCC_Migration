from pathlib import Path
import glob, re
import pandas as pd
import xml.etree.ElementTree as ET
from typing import List, Optional

EMAIL_RE = re.compile(r"[^@]+@[^@]+\.[^@]+")

def _expand_inputs(input_spec) -> List[str]:
    if isinstance(input_spec, (list, tuple)):
        paths=[]
        for p in input_spec:
            if not p: continue
            paths.extend(glob.glob(str(p)))
        seen=set(); out=[]
        for p in paths:
            if p not in seen: seen.add(p); out.append(p)
        return out
    elif isinstance(input_spec, str):
        return glob.glob(input_spec)
    else:
        return []

def _load_csv_or_xml(path: str) -> pd.DataFrame:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(path)
    suf = p.suffix.lower()
    if suf in (".csv", ".txt"):
        try:
            return pd.read_csv(str(p), dtype=str).fillna("")
        except UnicodeDecodeError:
            return pd.read_csv(str(p), dtype=str, encoding="latin-1").fillna("")
    if suf == ".xml":
        try:
            tree = ET.parse(str(p)); root = tree.getroot()
            rows=[]
            for el in root:
                rec={}
                for child in el:
                    rec[child.tag] = child.text or ""
                rows.append(rec)
            return pd.DataFrame(rows).astype(str).fillna("")
        except Exception as e:
            raise RuntimeError(f"Failed to parse XML {path}: {e}")
    try:
        return pd.read_csv(str(p), dtype=str).fillna("")
    except Exception as e:
        raise RuntimeError(f"Unsupported file type for {path}: {e}")

def _find_email_column(df: pd.DataFrame) -> str:
    for c in df.columns:
        if "email" in c.lower():
            return c
    sample = df.head(20).astype(str).fillna("")
    for c in df.columns:
        if any(EMAIL_RE.match(str(v).strip()) for v in sample[c]):
            return c
    return ""

def identify_files(paths: List[str]):
    """
    Identify which input paths are customer files and which are address files.
    Heuristics: filename contains 'address'/'addr' OR columns look like addresses.
    """
    cust_files=[]; addr_files=[]
    for p in paths:
        name = Path(p).name.lower()
        if "address" in name or "addr" in name:
            addr_files.append(p); continue
        try:
            df = _load_csv_or_xml(p)
        except Exception:
            cust_files.append(p); continue
        cols = [c.lower() for c in df.columns]
        addr_like = any(x in cols for x in ("street","address1","address","city","postcode","postal","telephone"))
        email_col = _find_email_column(df)
        if addr_like and email_col:
            addr_files.append(p)
        else:
            cust_files.append(p)
    return cust_files, addr_files

def load_and_merge(input_spec, data_source: Optional[dict] = None) -> pd.DataFrame:
    """
    Load customer file(s) + address file(s), attach addresses to customers in __addresses.
    Returns a DataFrame of customers where each row has __addresses = list[dict].
    """
    paths = _expand_inputs(input_spec)
    if not paths:
        raise RuntimeError(f"No input files found for spec: {input_spec}")

    cust_files, addr_files = identify_files(paths)
    if not cust_files:
        # fallback: treat first path as customer
        cust_files = [paths[0]]

    # load customers
    cust_dfs=[]
    for p in cust_files:
        cust_dfs.append(_load_csv_or_xml(p))
    cust_df = pd.concat(cust_dfs, ignore_index=True, copy=False) if len(cust_dfs)>1 else cust_dfs[0]

    # strip whitespace using vectorized operations where possible (avoids applymap deprecation)
    cust_df = cust_df.astype(str)
    for c in cust_df.columns:
        try:
            cust_df[c] = cust_df[c].str.strip()
        except Exception:
            cust_df[c] = cust_df[c].apply(lambda x: x.strip() if isinstance(x, str) else x)

    # load addresses if present and group by email
    addr_map = {}
    if addr_files:
        addrs_list=[]
        for p in addr_files:
            addrs_list.append(_load_csv_or_xml(p))
        addrs = pd.concat(addrs_list, ignore_index=True, copy=False) if len(addrs_list)>1 else addrs_list[0]
        addrs = addrs.astype(str)
        for c in addrs.columns:
            try:
                addrs[c] = addrs[c].str.strip()
            except Exception:
                addrs[c] = addrs[c].apply(lambda x: x.strip() if isinstance(x, str) else x)

        addr_email_col = _find_email_column(addrs)
        if not addr_email_col:
            raise RuntimeError("Could not find email column in address files")

        # group addresses by email — compatible across pandas versions
        try:
            grouped = addrs.groupby(addr_email_col, sort=False, dropna=False).apply(
                lambda g: g.to_dict(orient="records"), include_groups=False
            ).to_dict()
        except TypeError:
            grouped = addrs.groupby(addr_email_col, sort=False, dropna=False).apply(
                lambda g: g.to_dict(orient="records")
            ).to_dict()

        # normalize keys to lowercase stripped emails
        addr_map = { (str(k).strip().lower() if k is not None else ""): v for k,v in grouped.items() }

    # find email column in customers
    email_col = _find_email_column(cust_df)
    if not email_col:
        candidate=None
        for c in cust_df.columns:
            if "email" in c.lower():
                candidate = c; break
        if candidate:
            email_col = candidate
        else:
            raise RuntimeError("No email column found in customer file")

    # attach addresses for each customer row into __addresses (list of dicts)
    def _attach_wrapper(r):
        raw = r.get(email_col, "") if isinstance(r, dict) else r[email_col]
        key = (str(raw).strip().lower() if raw is not None else "")
        return addr_map.get(key, [])

    cust_df = cust_df.copy()
    cust_df["__addresses"] = cust_df.apply(_attach_wrapper, axis=1)
    return cust_df
