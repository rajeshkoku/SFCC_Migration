"""
Validator module using xmlschema if available.
validate_file(xml_path, xsd_path) -> (ok:bool, error_message_or_none)
"""

from pathlib import Path

def validate_file(xml_path, xsd_path):
    if not xsd_path:
        return True, None
    try:
        import xmlschema
    except Exception as e:
        raise RuntimeError("xmlschema package required for validation") from e

    if not Path(xsd_path).exists():
        raise FileNotFoundError(f"XSD not found: {xsd_path}")
    schema = xmlschema.XMLSchema(xsd_path)
    ok = schema.is_valid(xml_path)
    if ok:
        return True, None
    else:
        # get validation errors
        errors = []
        for e in schema.iter_errors(xml_path):
            errors.append(str(e))
        return False, "\n".join(errors)
