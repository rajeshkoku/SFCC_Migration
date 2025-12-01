# modules/generate_system_object_multi.py
"""
Backward-compatible wrapper so existing main.py continues to work.

main.py imports:
    from modules.generate_system_object_multi import generate_combined_system_object_xml

This wrapper delegates to modules.generate_sfcc_metadata.generate_metadata_xml
(which produces the SFCC <metadata> / <type-extension> XML).
"""

from typing import List, Optional, Any
# Import the real generator (must exist)
from modules.generate_sfcc_metadata import generate_metadata_xml


def generate_combined_system_object_xml(
    mapping_globs: List[str],
    input_patterns: Optional[List[str]] = None,
    out_path: Optional[str] = None,
    use_embeddings: Optional[bool] = None,
    embedding_model: Optional[str] = None,
    merge_existing: bool = True,
    validate_against_xsd: Optional[str] = None,
    **kwargs: Any
) -> str:
    """
    Backwards-compatible wrapper.

    - mapping_globs: list of glob(s) pointing to final mapping JSON files
    - input_patterns / use_embeddings / embedding_model / validate_against_xsd: ignored
    - out_path: forwarded (default will be used if None)
    - merge_existing: forwarded

    Returns: path to generated metadata XML (string)
    """
    if out_path is None:
        out_path = "output/metadata_system_attributes.xml"

    return generate_metadata_xml(
        mapping_globs=mapping_globs,
        out_path=out_path,
        merge_existing=merge_existing
    )
