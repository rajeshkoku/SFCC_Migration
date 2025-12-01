# modules/generate_sfcc_metadata.py
"""
Generate only custom-attribute definitions and group references for SFCC metadata.

Behavior:
 - Reads final mapping JSONs (mapping_globs) and extracts attributes that map to custom-attributes.*
 - Infers a conservative type per attribute using sample values (string/boolean/integer/decimal/date/enum-of-string)
 - Writes or merges into a metadata XML at out_path.
 - If out_path exists, preserves existing content and only appends missing <attribute-definition>
   elements under <custom-attribute-definitions> and missing <attribute> refs under
   <group-definitions>/<attribute-group group-id="Custom">.
 - Does NOT add sample-values or sample data, and does not create other unrelated nodes.
 - Safe: reads only mapping files and optional sample CSVs locally (no external calls).
"""

from pathlib import Path
import json
import xml.etree.ElementTree as ET
from typing import List, Dict, Optional, Set, Any
from glob import glob
from collections import defaultdict
import pandas as pd
from dateutil import parser as dateparser

SFCC_NS = "http://www.demandware.com/xml/impex/metadata/2006-10-31"


def _sample_values_for_columns(src_cols: Set[str], input_globs: List[str], max_samples_per_col: int = 50) -> Dict[str, List[str]]:
    samples: Dict[str, List[str]] = {c: [] for c in src_cols}
    if not input_globs:
        return samples
    files = []
    for g in input_globs:
        files.extend(glob(g))
    files = list(dict.fromkeys(files))
    if not files:
        return samples

    for fp in files:
        try:
            df = pd.read_csv(fp, dtype=str, keep_default_na=False, na_values=[""], low_memory=False)
        except Exception:
            try:
                df = pd.read_csv(fp, dtype=str, low_memory=False)
            except Exception:
                continue
        df = df.astype(str).applymap(lambda v: v.strip() if isinstance(v, str) else v)
        for col in src_cols:
            if col in df.columns:
                vals = df[col].dropna().astype(str).map(lambda s: s.strip()).loc[lambda s: s != ""]
                for v in vals.unique():
                    if v not in samples[col]:
                        samples[col].append(v)
                        if len(samples[col]) >= max_samples_per_col:
                            break
    return samples


def _infer_type_from_samples(samples: List[str]) -> str:
    if not samples:
        return "string"
    cleaned = [s for s in (x.strip() for x in samples if x is not None) if s != ""]
    if not cleaned:
        return "string"
    low = [s.lower() for s in cleaned]
    bool_like = set(["0", "1", "true", "false", "yes", "no", "y", "n"])
    if all((s in bool_like) for s in low):
        return "boolean"
    int_ok = True
    dec_ok = True
    for s in cleaned:
        s_norm = s.replace(",", "")
        try:
            if "." in s_norm:
                _ = float(s_norm)
                int_ok = False
            else:
                _ = int(s_norm)
        except Exception:
            int_ok = False
            try:
                _ = float(s_norm)
            except Exception:
                dec_ok = False
    if int_ok:
        return "integer"
    if dec_ok and any("." in x.replace(",", "") for x in cleaned):
        return "decimal"
    parsed = 0
    total = 0
    for s in cleaned:
        total += 1
        try:
            _ = dateparser.parse(s, fuzzy=False)
            parsed += 1
        except Exception:
            pass
    if total > 0 and parsed / total >= 0.6:
        return "date"
    uniq = list(dict.fromkeys(cleaned))
    if 1 < len(uniq) <= 5 and all(len(x) <= 64 for x in uniq):
        return "enum-of-string"
    return "string"


def _collect_mappings(mapping_globs: List[str]) -> Dict[str, dict]:
    out = {}
    for pattern in mapping_globs:
        for p in Path(".").glob(pattern):
            try:
                m = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            stem = p.stem
            obj_name = stem.split("_mapping")[0] if "_mapping" in stem else stem
            out[obj_name] = {"path": str(p), "mapping": m}
    return out


def _collect_custom_attrs_from_mapping(mapping: dict) -> Dict[str, List[str]]:
    out = {}
    for src, info in mapping.get("mappings", {}).items():
        tgt = info.get("target") if isinstance(info, dict) else info
        if isinstance(tgt, str) and tgt.startswith("custom-attributes."):
            aid = tgt.split(".", 1)[1]
            out.setdefault(aid, []).append(src)
    for src, info in mapping.get("moved_to_custom_attributes", {}).items():
        tgt = info.get("target") if isinstance(info, dict) else info
        if isinstance(tgt, str) and tgt.startswith("custom-attributes."):
            aid = tgt.split(".", 1)[1]
            out.setdefault(aid, []).append(src)
    return out


def _parse_existing_custom_attrs(path: Path) -> Dict[str, Set[str]]:
    """
    Parse existing metadata and return mapping: type-id -> set(attribute-id)
    Only looks at <custom-attribute-definitions>/<attribute-definition@attribute-id>.
    """
    if not path.exists():
        return {}
    try:
        tree = ET.parse(str(path))
        root = tree.getroot()
        namespace = ""
        if root.tag.startswith("{"):
            namespace = root.tag.split("}")[0].strip("{")
        result = {}
        for te in root.findall(f".//{{{namespace}}}type-extension"):
            tid = te.get("type-id") or te.get("type")
            attrset = set()
            cad = te.find(f"{{{namespace}}}custom-attribute-definitions")
            if cad is None:
                continue
            for ad in cad.findall(f"{{{namespace}}}attribute-definition"):
                aid = ad.get("attribute-id")
                if not aid:
                    aid_el = ad.find(f"{{{namespace}}}attribute-id")
                    if aid_el is not None and aid_el.text:
                        aid = aid_el.text.strip()
                if aid:
                    attrset.add(aid)
            result[tid] = attrset
        return result
    except Exception:
        return {}


def generate_metadata_xml(
    mapping_globs: List[str],
    out_path: Optional[str] = None,
    merge_existing: bool = True,
    input_globs: Optional[List[str]] = None,
    max_samples_per_col: int = 50
) -> str:
    """
    Generate/merge metadata XML that ONLY contains custom-attribute-definitions
    and group-definitions (attribute-group Custom) additions.

    mapping_globs: list of globs to final mapping JSON files
    out_path: where to write the metadata XML
    merge_existing: if True and file exists, preserve existing content and only append missing attributes
    input_globs: optional list of input CSV globs to sample values and infer types
    """
    mappings = _collect_mappings(mapping_globs)
    if not mappings:
        raise RuntimeError("No mapping files found for provided globs")

    # gather per-type attributes
    per_type_attrs: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for obj_name, info in mappings.items():
        mapping = info["mapping"]
        custom = _collect_custom_attrs_from_mapping(mapping)
        for attr_id, src_cols in custom.items():
            # Decide owner: if any mapping target mentioned addresses, treat as CustomerAddress (common SFCC type)
            owner = None
            for sc in src_cols:
                tinfo = mapping.get("mappings", {}).get(sc, {})
                tgt = tinfo.get("target") if isinstance(tinfo, dict) else tinfo
                if isinstance(tgt, str) and "addresses" in tgt.lower():
                    owner = "CustomerAddress"
                    break
            if owner is None:
                # default owner = object name (e.g., customers)
                owner = obj_name
            per_type_attrs.setdefault(owner, {})
            per_type_attrs[owner].setdefault(attr_id, {"sources": set(), "samples": [], "inferred_type": None})
            per_type_attrs[owner][attr_id]["sources"].update(src_cols)

    if not per_type_attrs:
        raise RuntimeError("No custom attributes found in mappings")

    # collect all source cols to sample
    all_src_cols: Set[str] = set()
    for attrs in per_type_attrs.values():
        for meta in attrs.values():
            all_src_cols.update(meta.get("sources", set()))

    input_globs = input_globs or ["./input/*.csv"]
    samples_by_col = _sample_values_for_columns(all_src_cols, input_globs, max_samples_per_col=max_samples_per_col)

    # infer types per attribute from collected samples
    for owner, attrs in per_type_attrs.items():
        for attr_id, meta in attrs.items():
            collected = []
            for sc in meta.get("sources", []):
                collected.extend(samples_by_col.get(sc, []))
            uniq = list(dict.fromkeys(collected))
            meta["samples"] = uniq
            meta["inferred_type"] = _infer_type_from_samples(uniq)

    out_file = Path(out_path) if out_path else Path("output/metadata_system_attributes.xml")
    out_file.parent.mkdir(parents=True, exist_ok=True)
    existing = _parse_existing_custom_attrs(out_file) if merge_existing else {}

    NS = SFCC_NS
    ET.register_namespace("", NS)

    # parse existing document if present, otherwise create root
    if merge_existing and out_file.exists():
        try:
            tree = ET.parse(str(out_file))
            root = tree.getroot()
        except Exception:
            root = ET.Element(f"{{{NS}}}metadata")
            tree = ET.ElementTree(root)
    else:
        root = ET.Element(f"{{{NS}}}metadata")
        tree = ET.ElementTree(root)

    additions: Dict[str, List[str]] = {}

    # For each owner/type, ensure a <type-extension type-id="..."> exists and add missing attr defs & group refs
    for typeid, attrs in per_type_attrs.items():
        existing_attrs = existing.get(typeid, set())
        # find or create type-extension
        te = None
        for el in root.findall(f"{{{NS}}}type-extension"):
            if el.get("type-id") == typeid:
                te = el
                break
        if te is None:
            te = ET.SubElement(root, f"{{{NS}}}type-extension")
            te.set("type-id", typeid)

        # find or create custom-attribute-definitions container
        cad = te.find(f"{{{NS}}}custom-attribute-definitions")
        if cad is None:
            cad = ET.SubElement(te, f"{{{NS}}}custom-attribute-definitions")

        # find or create group-definitions and attribute-group Custom
        gd = te.find(f"{{{NS}}}group-definitions")
        if gd is None:
            gd = ET.SubElement(te, f"{{{NS}}}group-definitions")

        group_el = None
        for g in gd.findall(f"{{{NS}}}attribute-group"):
            if g.get("group-id") == "Custom":
                group_el = g
                break
        if group_el is None:
            group_el = ET.SubElement(gd, f"{{{NS}}}attribute-group")
            group_el.set("group-id", "Custom")
            dn = ET.SubElement(group_el, f"{{{NS}}}display-name")
            dn.set("{http://www.w3.org/XML/1998/namespace}lang", "x-default")
            dn.text = "Custom Attributes"

        added_this_type: List[str] = []

        # Add missing attribute-definition entries
        for attr_id, meta in sorted(attrs.items()):
            if merge_existing and attr_id in existing_attrs:
                # already present, ensure group ref exists below
                continue
            inferred = meta.get("inferred_type") or "string"
            ad = ET.SubElement(cad, f"{{{NS}}}attribute-definition")
            ad.set("attribute-id", attr_id)
            # only add minimal necessary children (display-name, type, flags, min-length for strings)
            display = ET.SubElement(ad, f"{{{NS}}}display-name")
            display.set("{http://www.w3.org/XML/1998/namespace}lang", "x-default")
            # human-friendly name from attr_id
            display.text = " ".join([p.capitalize() for p in attr_id.replace("_", " ").replace("-", " ").split()])
            tnode = ET.SubElement(ad, f"{{{NS}}}type")
            tnode.text = inferred
            mf = ET.SubElement(ad, f"{{{NS}}}mandatory-flag")
            mf.text = "false"
            emf = ET.SubElement(ad, f"{{{NS}}}externally-managed-flag")
            emf.text = "false"
            if inferred == "string":
                ml = ET.SubElement(ad, f"{{{NS}}}min-length")
                ml.text = "0"
            added_this_type.append(attr_id)

        # Ensure group references exist for all attributes (existing + newly added)
        existing_refs = {a.get("attribute-id") for a in group_el.findall(f"{{{NS}}}attribute")}
        to_ref = set(list(attrs.keys()))
        for aid in sorted(to_ref):
            if aid in existing_refs:
                continue
            attr_ref = ET.SubElement(group_el, f"{{{NS}}}attribute")
            attr_ref.set("attribute-id", aid)
            # mark as system so SFCC sees it as system attribute
            attr_ref.set("system", "true")

        if added_this_type:
            additions[typeid] = added_this_type

    # write back
    ET.indent(tree) if hasattr(ET, "indent") else None
    tree.write(str(out_file), encoding="utf-8", xml_declaration=True)

    print(f"Generated/merged custom-attribute metadata -> {out_file}")
    for t, a in additions.items():
        print(f"  {t}: added {len(a)} attributes")

    return str(out_file)


if __name__ == "__main__":
    try:
        generate_metadata_xml(
            mapping_globs=["config/mappings/*_mapping_final.json"],
            out_path="output/metadata_system_attributes.xml",
            merge_existing=True,
            input_globs=["./input/*.csv"]
        )
    except Exception as e:
        print("Generation failed:", e)
