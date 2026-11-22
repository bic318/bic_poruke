"""Find links in a message and block public short links (carriers filter them)."""
import re

from django.utils.translation import gettext as _

URL_RE = re.compile(r"(?:https?://)?(?:www\.)?((?:[a-z0-9-]+\.)+[a-z]{2,})(/[^\s]*)?", re.I)
FULL_URL_RE = re.compile(r"https?://([^/\s]+)", re.I)


def hosts_in(text):
    hosts = []
    for match in FULL_URL_RE.finditer(text or ""):
        host = match.group(1).lower()
        host = host[4:] if host.startswith("www.") else host
        hosts.append(host)
    # Short links are often pasted without https:// (e.g. "bit.ly/abc")
    for match in re.finditer(r"(?<![\w/.])([a-z0-9-]+\.[a-z]{2,})/\S+", text or "", re.I):
        host = match.group(1).lower()
        if host not in hosts:
            hosts.append(host)
    return hosts


def blocked_hosts(text, blocked_domains):
    blocked = set(blocked_domains)
    return [h for h in hosts_in(text) if h in blocked]


def fix_hint(host):
    if host == "forms.gle":
        return _("Open the form and copy the full docs.google.com/forms/… address.")
    if host == "youtu.be":
        return _("Use the full youtube.com/watch?v=… address.")
    return _("Open the link in a browser and paste the full address it goes to.")
