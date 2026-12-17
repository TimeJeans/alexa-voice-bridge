"""Refresh the two files copied inside setup/index.html: the Alexa model and the phone check script.

The page has to work offline from a double-click, so it carries its own copies. Run this after changing
skill/en-GB.json or home/phone-home.sh:   python setup/build.py      (the test suite fails if you forget)
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "setup" / "index.html"


def render(page: str) -> str:
    parts = {"skill-model": json.dumps(json.loads((ROOT / "skill" / "en-GB.json").read_text(encoding="utf-8")),
                                       separators=(",", ":")),
             "phone-home": (ROOT / "home" / "phone-home.sh").read_text(encoding="utf-8")}
    for name, text in parts.items():
        if "</script" in text.lower() or "<!--" in text:
            raise SystemExit(f"{name} cannot be put inside a script tag as it is")
        page, found = re.subn(rf'(<script type="[a-z/]+" id="{name}">).*?(</script>)',
                              lambda m: m[1] + "\n" + text + m[2], page, flags=re.S)
        if found != 1:
            raise SystemExit(f"expected one {name} block in {PAGE.name}, found {found}")
    return page


if __name__ == "__main__":
    PAGE.write_text(render(PAGE.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")
    print(f"refreshed {PAGE}")
