"""
Bosnian translations without GNU gettext.

    pip install polib
    python tools/translations.py           # check: lists texts that have no Bosnian translation yet
    python tools/translations.py --write   # add missing texts to the .po file and compile the .mo

Edit locale/bs/LC_MESSAGES/django.po (msgstr = Bosnian), then run with --write.
If you have GNU gettext installed, `python manage.py makemessages -l bs` and
`python manage.py compilemessages` work too.
"""
import ast
import re
import sys
from pathlib import Path

import polib

ROOT = Path(__file__).resolve().parent.parent
PO = ROOT / "locale" / "bs" / "LC_MESSAGES" / "django.po"

TRANS_RE = re.compile(r"""\{%\s*translate\s+(["'])(.+?)\1(?:\s+as\s+\w+)?\s*%\}""", re.S)
BLOCK_RE = re.compile(r"\{%\s*blocktranslate\b([^%]*)%\}(.*?)\{%\s*endblocktranslate\s*%\}", re.S)
VAR_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")


def from_templates():
    ids = {}
    for path in sorted(ROOT.glob("templates/**/*.html")):
        text = path.read_text(encoding="utf-8")
        for m in TRANS_RE.finditer(text):
            ids.setdefault(m.group(2), str(path.relative_to(ROOT)))
        for m in BLOCK_RE.finditer(text):
            body = m.group(2)
            if "trimmed" in m.group(1):
                body = " ".join(line.strip() for line in body.strip().splitlines())
            body = VAR_RE.sub(lambda v: f"%({v.group(1)})s", body)
            ids.setdefault(body, str(path.relative_to(ROOT)))
    return ids


def from_python():
    ids = {}
    for path in sorted((ROOT / "poruke").rglob("*.py")):
        if "migrations" in path.parts or path.name == "tests.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("_", "_l")
                    and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                ids.setdefault(node.args[0].value, str(path.relative_to(ROOT)))
    return ids


def main():
    found = {**from_python(), **from_templates()}
    po = polib.pofile(str(PO)) if PO.exists() else polib.POFile()
    po.metadata.setdefault("Content-Type", "text/plain; charset=UTF-8")
    po.metadata.setdefault("Language", "bs")
    po.metadata.setdefault("Plural-Forms",
                           "nplurals=3; plural=(n%10==1 && n%100!=11 ? 0 : n%10>=2 && n%10<=4 && (n%100<10 || n%100>=20) ? 1 : 2);")
    known = {e.msgid: e for e in po}
    missing = [m for m in found if m not in known or not known[m].msgstr]
    unused = [e.msgid for e in po if e.msgid not in found]
    for m in missing:
        print(f"MISSING  {found[m]}: {m}")
    for m in unused:
        print(f"unused   {m}")
    print(f"{len(found)} texts, {len(missing)} without Bosnian, {len(unused)} unused in the .po")
    if "--write" in sys.argv:
        for m in found:
            if m not in known:
                po.append(polib.POEntry(msgid=m, msgstr="", occurrences=[(found[m], "")]))
        PO.parent.mkdir(parents=True, exist_ok=True)
        po.save(str(PO))
        po.save_as_mofile(str(PO.with_suffix(".mo")))
        print(f"Wrote {PO} and the compiled .mo")
    return 1 if missing and "--strict" in sys.argv else 0


if __name__ == "__main__":
    sys.exit(main())
