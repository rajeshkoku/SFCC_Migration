# modules/xml_utils.py
from pathlib import Path
import re

def strip_bom_and_leading_whitespace(path: str):
    p = Path(path)
    b = p.read_bytes()
    # remove utf-8 bom
    if b.startswith(b'\xef\xbb\xbf'):
        b = b[3:]
    s = b.decode('utf-8', errors='replace')
    # find first '<?xml' or first '<' and strip everything before it
    idx = s.find('<?xml')
    if idx >= 0:
        s = s[idx:]
    else:
        i2 = s.find('<')
        if i2 > 0:
            s = s[i2:]
    # remove control characters except newline/tab
    s = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', s)
    p.write_text(s, encoding='utf-8')
    return str(p)
