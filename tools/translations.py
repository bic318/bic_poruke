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
FILTER_ARG_RE = re.compile(r"""_\((["'])(.+?)\1\)""")
PLURAL_RE = re.compile(r"\{%\s*plural\s*%\}")
APPS = ("poruke", "pristup", "donacije", "kalendar", "sigurnost")  # Python packages and app templates to scan


def _block_text(body, trimmed):
    if trimmed:
        body = " ".join(line.strip() for line in body.strip().splitlines())
    return VAR_RE.sub(lambda v: f"%({v.group(1)})s", body)


def template_files():
    files = list(ROOT.glob("templates/**/*.html"))
    for app in APPS:
        files += list((ROOT / app).glob("templates/**/*.html"))
    return sorted(set(files))


PLURALS = {}  # singular msgid -> plural msgid


def from_templates():
    ids = {}
    for path in template_files():
        text = path.read_text(encoding="utf-8")
        where = str(path.relative_to(ROOT))
        for m in TRANS_RE.finditer(text):
            ids.setdefault(m.group(2), where)
        for m in FILTER_ARG_RE.finditer(text):
            ids.setdefault(m.group(2), where)
        for m in BLOCK_RE.finditer(text):
            trimmed = "trimmed" in m.group(1)
            parts = PLURAL_RE.split(m.group(2))
            one = _block_text(parts[0], trimmed)
            ids.setdefault(one, where)
            if len(parts) > 1:
                PLURALS[one] = _block_text(parts[1], trimmed)
    return ids


def from_python():
    ids = {}
    paths = sorted(p for app in APPS for p in (ROOT / app).rglob("*.py"))
    for path in paths:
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
    def done(e):
        return bool(e.msgstr) or (e.msgid_plural and all(e.msgstr_plural.values()))

    missing = [m for m in found if m not in known or not done(known[m])]
    unused = [e.msgid for e in po if e.msgid not in found]
    for m in missing:
        print(f"MISSING  {found[m]}: {m}")
    for m in unused:
        print(f"unused   {m}")
    print(f"{len(found)} texts, {len(missing)} without Bosnian, {len(unused)} unused in the .po")
    if "--write" in sys.argv:
        for m in found:
            if m not in known:
                if m in PLURALS:
                    po.append(polib.POEntry(msgid=m, msgid_plural=PLURALS[m], msgstr_plural={0: "", 1: "", 2: ""},
                                            occurrences=[(found[m], "")]))
                else:
                    po.append(polib.POEntry(msgid=m, msgstr="", occurrences=[(found[m], "")]))
        PO.parent.mkdir(parents=True, exist_ok=True)
        po.save(str(PO))
        po.save_as_mofile(str(PO.with_suffix(".mo")))
        print(f"Wrote {PO} and the compiled .mo")
    return 1 if missing and "--strict" in sys.argv else 0


if __name__ == "__main__":
    sys.exit(main())
