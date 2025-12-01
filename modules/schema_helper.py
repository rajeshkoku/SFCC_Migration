# modules/schema_helper.py
# Minimal helper to extract order from XSD if needed later.
def extract_xsd_field_order(xsd_path, object_type):
    # For POC we don't parse XSD deeply; return a default ordering for customers
    return ["credentials","profile","external-profiles","addresses","custom-attributes","customer-groups"]
