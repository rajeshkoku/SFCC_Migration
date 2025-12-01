from xml.etree import ElementTree as ET
from xml.etree.ElementTree import QName
from pathlib import Path
import pandas as pd


def _qname(ns, tag):
    return QName(ns, tag) if ns else tag


def _set_simple(parent, ns, tag, text):
    if not text:
        return
    el = ET.SubElement(parent, _qname(ns, tag))
    el.text = str(text)


PROFILE_ORDER = [
    "salutation",
    "title",
    "first-name",
    "second-name",
    "last-name",
    "suffix",
    "company-name",
    "job-title",
    "email",
    "phone-home",
    "phone-business",
    "phone-mobile",
    "fax",
    "birthday",
    "gender",
    "creation-date",
    "last-login-time",
    "last-visit-time",
]


def generate_xml_for_object(df, mapping, obj_cfg, out_path):
    ns = obj_cfg.get("namespace")
    root_tag = obj_cfg.get("root", "customers")
    rec_tag = obj_cfg.get("record_tag", "customer")
    key_field = obj_cfg.get("key_field", "email")
    key_attr = obj_cfg.get("key_attr", "customer-no")
    auto_increment = obj_cfg.get("auto_increment", True)

    if ns:
        ET.register_namespace("", ns)

    root = ET.Element(_qname(ns, root_tag))

    records = df.to_dict(orient="records")

    maps = mapping.get("mappings", {})

    def resolve_target(src):
        if src in maps:
            return maps[src]["target"]
        return None

    def collect_profile(r):
        prof = {}
        custom = {}

        for s, v in r.items():
            tgt = resolve_target(s)
            if not tgt:
                continue

            if tgt.startswith("profile."):
                tag = tgt.split(".", 1)[1]
                prof[tag] = v
            elif tgt == "credentials.password":
                pass  # handled earlier
            elif tgt.startswith("custom-attributes."):
                key = tgt.split(".", 1)[1]
                custom[key] = v

        return prof, custom

    for i, rec in enumerate(records):
        rec_el = ET.SubElement(root, _qname(ns, rec_tag))

        # customer-no
        cust_no = (i + 1) if auto_increment else rec.get(key_field, i + 1)
        rec_el.set(key_attr, str(cust_no))

        # credentials
        cred = ET.SubElement(rec_el, _qname(ns, "credentials"))

        email_val = rec.get("email")
        if not email_val:
            for k in rec.keys():
                if "email" in k.lower():
                    email_val = rec[k]
                    break

        if email_val:
            _set_simple(cred, ns, "login", email_val.lower())

        for s, info in maps.items():
            if info["target"] == "credentials.password" and rec.get(s):
                pw = ET.SubElement(cred, _qname(ns, "password"))
                pw.set("encrypted", "true")
                pw.text = rec[s]
                break

        # profile
        prof_vals, custom_vals = collect_profile(rec)
        p_el = ET.SubElement(rec_el, _qname(ns, "profile"))

        for tag in PROFILE_ORDER:
            if tag in prof_vals:
                _set_simple(p_el, ns, tag, prof_vals[tag])

        if custom_vals:
            ca = ET.SubElement(p_el, _qname(ns, "custom-attributes"))
            for k, v in sorted(custom_vals.items()):
                if v:
                    a = ET.SubElement(ca, _qname(ns, "custom-attribute"))
                    a.set("attribute-id", k)
                    a.text = v

        # external profiles container
        ET.SubElement(rec_el, _qname(ns, "external-profiles"))

        # addresses
        adds_el = ET.SubElement(rec_el, _qname(ns, "addresses"))

        addrs = rec.get("__addresses") or []
        if addrs:
            for idx, ad in enumerate(addrs, start=1):
                adr = ET.SubElement(adds_el, _qname(ns, "address"))
                adr.set("address-id", f"{cust_no}-addr{idx}")

                addr1 = ad.get("street") or ad.get("address1")
                if addr1:
                    _set_simple(adr, ns, "address1", addr1)

                city = ad.get("city")
                if city:
                    _set_simple(adr, ns, "city", city)

                post = (
                    ad.get("postcode")
                    or ad.get("postal-code")
                    or ad.get("postal")
                )
                if post:
                    _set_simple(adr, ns, "postal-code", post)

                state = ad.get("region") or ad.get("state")
                if state:
                    _set_simple(adr, ns, "state-code", state)

                country = ad.get("country_id") or ad.get("country")
                if country:
                    _set_simple(adr, ns, "country-code", country)

                phone = ad.get("telephone") or ad.get("phone")
                if phone:
                    _set_simple(adr, ns, "phone", phone)

    tree = ET.ElementTree(root)
    outp = Path(out_path)
    outp.parent.mkdir(parents=True, exist_ok=True)
    tree.write(str(outp), encoding="utf-8", xml_declaration=True)
    return out_path
