import os, json, re
from collections import defaultdict
from typing import List, Dict

# Extended SFCC target list including commons like company, fax, vat/gstin, mobile variants
DEFAULT_TARGETS = [
    "profile.salutation",
    "profile.title",
    "profile.first-name",
    "profile.second-name",
    "profile.last-name",
    "profile.suffix",
    "profile.company-name",
    "profile.job-title",
    "profile.email",
    "credentials.login",
    "credentials.password",
    "profile.birthday",
    "profile.gender",
    "profile.phone-home",
    "profile.phone-business",
    "profile.phone-mobile",
    "profile.mobile_no",
    "profile.customer_mobile",
    "profile.vat-id",
    "profile.gstin",
    "profile.taxvat",
    "addresses.address.address1",
    "addresses.address.address2",
    "addresses.address.city",
    "addresses.address.postal-code",
    "addresses.address.state-code",
    "addresses.address.country-code",
    "addresses.address.phone",
    "customer-groups.customer-group.group-id"
]

def extract_sfcc_fields(xsd_path=None, obj_cfg=None):
    return DEFAULT_TARGETS.copy()

def _heuristic_map(src_cols: List[str], sfcc_fields: List[str]) -> Dict[str, Dict]:
    out = {}
    for s in src_cols:
        s_l = s.lower().replace("_","-")
        best=None; best_score=0.0
        for f in sfcc_fields:
            f_l = f.lower().replace("_","-")
            score=0.0
            if s_l==f_l or s_l==f_l.replace("-",""):
                score=1.0
            elif s_l in f_l or f_l in s_l:
                score=0.8
            elif any(tok in f_l for tok in re.split(r"[\s\-_]+", s_l)):
                score=0.5
            if score>best_score:
                best_score=score; best=f
        if best is None:
            out[s]={"target":f"custom-attributes.{s}","score":0.1}
        else:
            out[s]={"target":best,"score":round(best_score,4)}
    return out

def clean_and_finalize_mappings(raw_map, target_fields=None, out_path=None, min_confidence=0.4):
    items=[]
    for s,v in raw_map.items():
        if isinstance(v,dict):
            tgt=v.get("target"); sc=float(v.get("score",0.0))
        else:
            tgt=v; sc=0.0
        if tgt: tgt=tgt.strip()
        items.append((s,sc,tgt))
    by_tgt=defaultdict(list)
    for s,sc,tgt in items:
        by_tgt[tgt].append((s,sc,tgt))
    final={}; moved={}
    for tgt,lst in by_tgt.items():
        lst_sorted=sorted(lst,key=lambda x:x[1],reverse=True)
        winner=lst_sorted[0]
        if winner[1]>=min_confidence:
            final[winner[0]]={"target":tgt,"score":round(winner[1],4)}
            for loser in lst_sorted[1:]:
                moved[loser[0]]={"target":f"custom-attributes.{loser[0]}","reason":"conflict_demoted","orig":loser[2]}
        else:
            for s,sc,o in lst_sorted:
                moved[s]={"target":f"custom-attributes.{s}","reason":f"low_conf_{sc}","orig":o}
    out={"mappings":final,"moved_to_custom_attributes":moved}
    if out_path:
        os.makedirs(os.path.dirname(out_path),exist_ok=True)
        with open(out_path,"w",encoding="utf-8") as fh: json.dump(out,fh,indent=2,ensure_ascii=False)
    return out
