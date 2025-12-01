#!/usr/bin/env python3
import argparse
import os
import sys
import shutil
from datetime import datetime, timezone
from pathlib import Path
import yaml

from modules import ingestion, mapping as mapping_mod, xml_generator, transforms, validator
from modules import webdav_uploader
from modules.generate_system_object_multi import generate_combined_system_object_xml


def load_settings(path):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def prompt_use_existing(mapping_path):
    resp = input(
        f"Final mapping present: {mapping_path}\n"
        f"Use existing final mapping? (Enter=use / e=edit / r=regenerate / q=quit): "
    ).strip().lower()
    if resp == "q":
        print("Exiting.")
        sys.exit(0)
    return resp


def move_failed_xml(src_path: str, out_failed_dir: str = "output/failed"):
    """
    Move src_path to output/failed with a timestamp suffix; return new path.
    """
    outdir = Path(out_failed_dir)
    outdir.mkdir(parents=True, exist_ok=True)
    ts = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    dest = outdir / f"{Path(src_path).stem}_{ts}_failed.xml"
    try:
        shutil.move(src_path, dest)
        return str(dest)
    except Exception:
        return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config/settings.yaml")
    args = parser.parse_args()

    cfg = load_settings(args.config)
    ds = cfg.get("data_source", {})
    input_files = ds.get("input_files") or ds.get("input_file")
    if not input_files:
        raise RuntimeError("No input files defined in config/settings.yaml")

    # propagate AI config to env for mapping modules (if present)
    ai_cfg = cfg.get("ai", {})
    if ai_cfg.get("confidence_threshold") is not None:
        os.environ["AI_CONFIDENCE"] = str(ai_cfg.get("confidence_threshold"))
    if ai_cfg.get("method"):
        os.environ["AI_METHOD"] = ai_cfg.get("method")

    # Provide the raw input globs to mapping module so it can read headers directly
    if isinstance(input_files, (list, tuple)):
        os.environ["INPUT_PATTERNS"] = ",".join(input_files)
    else:
        os.environ["INPUT_PATTERNS"] = str(input_files)

    print("Loading & merging input files...")
    # ingestion.load_and_merge signature in your repo previously accepted (input_files, ds)
    df = ingestion.load_and_merge(input_files, ds)
    print("Loaded customers shape:", df.shape)

    mappings_dir = Path("config/mappings")
    mappings_dir.mkdir(parents=True, exist_ok=True)

    obj_type = cfg.get("object_type", "customers")
    autogen_path = mappings_dir / f"{obj_type}_mapping_autogen.json"
    final_map_path = mappings_dir / f"{obj_type}_mapping_final.json"
    obj_cfg = cfg.get("sfcc", {}).get("objects", {}).get(obj_type, {})

    # generate mapping (autogen) - try to use existing helper; fall back to generate_mapping_from_inputs
    raw_map = None
    try:
        if hasattr(mapping_mod, "build_mapping_and_save"):
            # older code path (keeps compatibility)
            raw_map = mapping_mod.build_mapping_and_save(df, str(autogen_path), obj_type, obj_cfg)
        elif hasattr(mapping_mod, "generate_mapping_from_inputs"):
            # pass input file list (mapping module will sample files and write autogen file)
            in_files_list = input_files if isinstance(input_files, (list, tuple)) else [input_files]
            raw_map = mapping_mod.generate_mapping_from_inputs(in_files_list, out_dir=str(mappings_dir))
        else:
            print("Warning: mapping module lacks recognized autogen entrypoint; skipping autogen generation.")
            raw_map = None
        if raw_map:
            print("Mapping generated ->", autogen_path)
    except Exception as e:
        print("Mapping generation failed:", e)
        raw_map = None

    # interactive / pick final mapping
    final_map = None

    if final_map_path.exists():
        choice = prompt_use_existing(str(final_map_path))

        if choice in ("", "use", "u"):
            # ensure we load with a string path
            final_map = mapping_mod.load_mapping(str(final_map_path))
            print("Loaded final mapping")

        elif choice == "e":
            # Load existing final mapping (may be sparse)
            final_map = mapping_mod.load_mapping(str(final_map_path))

            # If an autogen mapping exists, merge any missing sources into final_map
            if autogen_path.exists():
                try:
                    autogen_map = mapping_mod.load_mapping(str(autogen_path))
                    autogen_mappings = autogen_map.get("mappings", {}) if isinstance(autogen_map, dict) else {}
                    final_mappings = final_map.get("mappings", {}) if isinstance(final_map, dict) else {}

                    added = 0
                    for src, info in autogen_mappings.items():
                        if src not in final_mappings:
                            final_mappings[src] = info
                            added += 1

                    final_map["mappings"] = final_mappings
                    if added:
                        print(f"Merged {added} missing autogen mappings into existing final mapping for editing.")
                except Exception as ex:
                    print("Warning: failed to merge autogen into final mapping:", ex)

            # Now run interactive approval on the merged mapping
            try:
                # PASS df FIRST (fix to avoid dict.to_dict error)
                final_map = mapping_mod.interactive_confirm_mapping(df, final_map, mapping_out_path=str(final_map_path))
            except TypeError:
                # older signature: (df, mapping, mapping_out_path=...)
                final_map = mapping_mod.interactive_confirm_mapping(df, final_map, mapping_out_path=str(final_map_path))

        elif choice == "r":
            # regenerate final mapping from autogen (or raw_map)
            if autogen_path.exists():
                final_map = mapping_mod.load_mapping(str(autogen_path))
                mapping_mod.save_mapping(final_map, str(final_map_path))
                print("Regenerated final mapping from autogen")
            elif raw_map:
                final_map = raw_map
                # save_mapping is tolerant of either order
                try:
                    mapping_mod.save_mapping(final_map, str(final_map_path))
                except TypeError:
                    mapping_mod.save_mapping(str(final_map_path), final_map)
                print("Saved raw mapping as final")
            else:
                print("No autogen mapping to regenerate from; keeping existing final mapping.")
                final_map = mapping_mod.load_mapping(str(final_map_path))
        else:
            final_map = mapping_mod.load_mapping(str(final_map_path))
    else:
        # No final mapping exists yet: use autogen or raw_map and ask for approval
        autogen_loaded = None
        if autogen_path.exists():
            autogen_loaded = mapping_mod.load_mapping(str(autogen_path))

        if autogen_loaded:
            try:
                # PASS df FIRST (fix)
                final_map = mapping_mod.interactive_confirm_mapping(df, autogen_loaded, mapping_out_path=str(final_map_path))
            except TypeError:
                # fallback older signature
                final_map = mapping_mod.interactive_confirm_mapping(df, autogen_loaded, mapping_out_path=str(final_map_path))
        elif raw_map:
            try:
                # raw_map may already be autogen-like or final mapping
                final_map = mapping_mod.interactive_confirm_mapping(df, raw_map, mapping_out_path=str(final_map_path))
            except TypeError:
                final_map = mapping_mod.interactive_confirm_mapping(df, raw_map, mapping_out_path=str(final_map_path))
        else:
            # As a last attempt: generate autogen from input file globs (non-interactive) then prompt
            try:
                in_files_list = input_files if isinstance(input_files, (list, tuple)) else [input_files]
                autogen_like = None
                if hasattr(mapping_mod, "generate_mapping_from_inputs"):
                    autogen_like = mapping_mod.generate_mapping_from_inputs(in_files_list, out_dir=str(mappings_dir))
                if isinstance(autogen_like, dict) and autogen_like.get("mappings"):
                    try:
                        final_map = mapping_mod.interactive_confirm_mapping(df, autogen_like, mapping_out_path=str(final_map_path))
                    except TypeError:
                        final_map = mapping_mod.interactive_confirm_mapping(df, autogen_like, mapping_out_path=str(final_map_path))
                else:
                    raise RuntimeError("No mapping available")
            except Exception as ex:
                print("Mapping generation/approval failed:", ex)
                raise RuntimeError("No mapping available")

    # ensure final_map is a dict and has mappings
    if not final_map or not isinstance(final_map, dict) or not final_map.get("mappings"):
        raise RuntimeError("No mapping available")

    # apply auto-customer-number
    if obj_cfg.get("auto_increment"):
        # mapping_mod.add_auto_customer_no may exist in older code; try to use it falling back to simple impl
        if hasattr(mapping_mod, "add_auto_customer_no"):
            df = mapping_mod.add_auto_customer_no(
                df,
                key_field=obj_cfg.get("key_field", "email"),
                start_at=ds.get("auto_customer_start", 1),
            )
        else:
            # simple auto increment: add column 'customer_no' if key not present
            start = int(ds.get("auto_customer_start", 1))
            if obj_cfg.get("key_field", "email") not in df.columns:
                df[obj_cfg.get("key_field", "email")] = ""
            df = df.copy()
            df["_customer_no_tmp"] = [str(i + start) for i in range(len(df))]
            # The xml_generator uses the DataFrame records order and auto_increment flag to set customer-no attribute,
            # so keeping _customer_no_tmp is optional; leave as-is.
        print("Auto-customer-number applied.")

    # --- APPLY TRANSFORMS (gender, dates, etc.) BEFORE XML generation ---
    try:
        df = transforms.apply_transforms(df, final_map)
        print("Transforms applied (gender/dates/etc).")
    except Exception as ex:
        print("Warning: transforms failed:", ex)

    # generate XML
    out_dir = Path("output")
    out_dir.mkdir(exist_ok=True)
    out_path = out_dir / f"{obj_type}_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.xml"
    written = xml_generator.generate_xml_for_object(df, final_map, obj_cfg, str(out_path))
    print("Wrote XML to:", written)

    # --- VALIDATE XML against XSD if configured ---
    # obj_cfg may include xsd path; fallback to top-level cfg['xsd'] if present
    xsd_path = obj_cfg.get("xsd") or cfg.get("xsd")
    if xsd_path:
        try:
            ok, err = validator.validate_file(str(written), str(xsd_path))
        except Exception as ex:
            ok = False
            err = f"Validation error (validator module): {ex}"
        if ok:
            print("XML validated ✅")
            xml_valid = True
        else:
            print("XML validation failed ❌")
            print("Errors:")
            print(err)
            moved = move_failed_xml(str(written), out_failed_dir="output/failed")
            if moved:
                print("Moved failed XML to:", moved)
            else:
                print("Failed to move invalid XML to failed folder.")
            xml_valid = False
    else:
        print("No XSD configured; skipping XML validation.")
        xml_valid = True

    # --- UPLOAD to WebDAV if xml_valid and webdav configured ---
    webdav_cfg = cfg.get("webdav") or cfg.get("sfcc", {}).get("webdav") or obj_cfg.get("webdav")
    if xml_valid and webdav_cfg:
        webdav_url = webdav_cfg.get('url')
        webdav_path = cfg['sfcc']['webdav'].get('path') if cfg.get('sfcc') and cfg['sfcc'].get('webdav') else webdav_cfg.get('path')
        webdav_user = webdav_cfg.get("username") or webdav_cfg.get("user")
        webdav_pass = webdav_cfg.get("password") or webdav_cfg.get("pass")
        webdav_remote = webdav_cfg.get("remote_path") or webdav_cfg.get("path") or ""

        if not webdav_url or not webdav_user or not webdav_pass:
            print("WebDAV config incomplete (url/username/password). Skipping upload.")
        else:
            try:
                # uploader signature: upload_file(local_path, username, password, webdav_base_or_full_path, remote_path=None)
                success = webdav_uploader.upload_file(str(written), webdav_user, webdav_pass, webdav_url, webdav_path)
                if success:
                    print("Uploaded XML to WebDAV ✅")
                else:
                    print("WebDAV upload did not report success (see uploader).")
            except Exception as ex:
                print("WebDAV upload failed:", ex)
    else:
        if not xml_valid:
            print("Skipping WebDAV upload because XML validation failed.")
        else:
            print("No WebDAV configured; skipping upload.")

    print("Done.")

    try:
        from modules.generate_sfcc_metadata import generate_metadata_xml
        gen_cfg = cfg.get("generate_system_object_manifest", {}) if isinstance(cfg, dict) else {}

        enabled = gen_cfg.get("enabled", True)
        if enabled:
            mappings_glob = gen_cfg.get("mappings_glob", "config/mappings/*_mapping_final.json")
            out_path = gen_cfg.get("out", "output/metadata_system_attributes.xml")
            merge_existing = gen_cfg.get("merge_existing", True)

            print("Generating SFCC metadata manifest (safe, no data read)...")
            generated_path = generate_metadata_xml(
                mapping_globs=[mappings_glob],
                out_path=out_path,
                merge_existing=merge_existing
            )
            print("Generated SFCC metadata manifest:", generated_path)
        else:
            print("SFCC metadata manifest generation is disabled.")
    except Exception as e:
        print("Warning: failed to generate SFCC metadata manifest:", str(e))


if __name__ == "__main__":
    main()
