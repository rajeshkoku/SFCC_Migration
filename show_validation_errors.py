# show_validation_errors.py
import xmlschema, os, sys
from xml.etree import ElementTree as ET

FAILED = "output/failed/customers_failed.xml"
XSD = "schemas/customer.xsd"

def pretty_print_errors(xml_path, xsd_path):
    xml_path = os.path.normpath(xml_path)
    xsd_path = os.path.normpath(xsd_path)
    if not os.path.exists(xml_path):
        print("Failed XML not found:", xml_path)
        return
    if not os.path.exists(xsd_path):
        print("XSD not found:", xsd_path)
        return

    schema = xmlschema.XMLSchema(xsd_path)
    errors = list(schema.iter_errors(xml_path))
    if not errors:
        print("No validation errors found.")
        return

    print(f"Found {len(errors)} validation errors:\n")
    for i, err in enumerate(errors, 1):
        # xmlschema.ValidationError has path, reason, and maybe line info
        print(f"{i}) Message: {err.message}")
        try:
            print(f"   Path: {err.path}")
        except Exception:
            pass
        try:
            print(f"   Line: {err.line}, Column: {err.column}")
        except Exception:
            pass
        print("   >>>", err)
        print("-" * 60)

if __name__ == "__main__":
    pretty_print_errors(FAILED, XSD)
