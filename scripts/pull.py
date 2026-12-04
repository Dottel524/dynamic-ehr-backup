#!/usr/bin/env python3
"""Henter eksport fra Dynamic EHR (Netlify) og skriver den som filer i dette repoet.
Kjøres av GitHub Actions hver time. Leser først siste ferdige snapshot fra Netlify (laget av bakgrunnsfunksjonen, rask og uten tidsgrense-problemer);
er den eldre enn 150 minutter eller har feil, hentes eksporten live som reserve (og det vises som advarsel i jobbloggen). Git-historikken er versjonsloggen: bare endrede filer gir en commit.

Miljøvariabler: SITE_URL (https://...netlify.app), BACKUP_TOKEN. Valgfritt: ALLOW_SHRINK=1 (tillat at mange filer forsvinner).
Avbryter (exit 1) uten å endre noe hvis eksporten har feil, domenelisten er tom, eller antall filer faller kraftig.
"""
import datetime
import hashlib
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent.parent
SITE = os.environ.get("SITE_URL", "").rstrip("/")
TOKEN = os.environ.get("BACKUP_TOKEN", "")
if not SITE or not TOKEN:
    sys.exit("SITE_URL og BACKUP_TOKEN må være satt (GitHub: Settings -> Secrets and variables -> Actions)")


def get(path):
    try:
        return fetch_json(path)
    except RuntimeError as e:
        sys.exit("Henting feilet (%s): %s" % (path, e))


def fetch_json(path):
    last = None
    for i in range(4):
        try:
            req = urllib.request.Request(SITE + path, headers={"Authorization": "Bearer " + TOKEN})
            with urllib.request.urlopen(req, timeout=180) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last = "HTTP %s: %s" % (e.code, e.read()[:200].decode("utf-8", "replace"))
            if e.code in (401, 403, 404):
                break   # feil token/adresse hjelper ikke å prøve igjen
        except Exception as e:  # nettverk, timeout
            last = str(e)
        time.sleep(5 * (i + 1))
    raise RuntimeError(last)


UNSAFE = set('<>:"/\\|?*%')


def slug(name):
    """Filnavn fra forløpsnavn. Bare ulovlige tegn (og %) kodes som %XX, så navnet kan gjenvinnes med urllib.parse.unquote."""
    s = "".join("%%%02X" % ord(c) if c in UNSAFE or ord(c) < 32 else c for c in name)
    if s and s[-1] in ". ":
        s = s[:-1] + "%%%02X" % ord(s[-1])
    return s or "%00"


def dumps(o, indent=None):
    return json.dumps(o, ensure_ascii=False, sort_keys=True, indent=indent) + "\n"


def build(client, ex, want_domains):
    """Returnerer {relativ filsti: tekst} for én klient."""
    files = {}
    if ex.get("errors"):
        sys.exit("Eksporten for %s hadde feil: %s" % (client, "; ".join(ex["errors"])))
    if want_domains:
        doms = ex.get("domains")
        if not doms:
            sys.exit("Eksporten for %s mangler domener (tom liste). Avbryter uten å endre noe." % client)
        used = set()
        for d in doms:
            base = "%s/domener/%s/%s/%s/%s" % (client, slug(d["user_role"]), slug(d["language"]), slug(d["category"]), slug(d["name"]))
            if base.lower() in used:   # to navn som bare skiller på store/små bokstaver (Windows/macOS)
                base += "~" + hashlib.sha1(d["name"].encode("utf-8")).hexdigest()[:6]
            used.add(base.lower())
            files[base + ".json"] = dumps({"name": d["name"], "description": d["description"], "macros": d["macros"]}, 2)
    for key, evs in (ex.get("status") or {}).items():
        profile, _, enc = key.partition("/")
        name = urllib.parse.unquote(enc)
        files["%s/status/%s/%s.jsonl" % (client, slug(profile), slug(name))] = "".join(dumps(e) for e in evs)
    months = {}
    for key, rec in (ex.get("historikk") or {}).items():
        months.setdefault(key[:7], []).append((key, rec))
    for m, rows in months.items():
        files["%s/historikk/%s.jsonl" % (client, m)] = "".join(dumps({"_key": k, "rec": r}) for k, r in sorted(rows))
    files["%s/manifest.json" % client] = dumps({"client": client, "counts": ex.get("counts", {})}, 2)
    return files


def sync(client, files, subtrees):
    """Skriver endrede filer og fjerner filer som ikke lenger finnes i kilden (historikken beholder dem i git)."""
    existing = {}
    for st in subtrees:
        d = ROOT / client / st
        if d.exists():
            for p in d.rglob("*"):
                if p.is_file():
                    existing[p.relative_to(ROOT).as_posix()] = p
    wanted = {k for k in files if any(k.startswith("%s/%s/" % (client, st)) for st in subtrees)}
    for st in subtrees:
        pre = "%s/%s/" % (client, st)
        have = [k for k in existing if k.startswith(pre)]
        want = [k for k in wanted if k.startswith(pre)]
        if len(have) > 20 and len(want) < 0.9 * len(have) and os.environ.get("ALLOW_SHRINK") != "1":
            sys.exit("%s%s: %d filer i dag, men bare %d i eksporten. Ser ut som tap av data, avbryter. (Kjør manuelt med allow_shrink hvis det er riktig.)" % (client, "/" + st, len(have), len(want)))
    written = removed = 0
    for rel, text in files.items():
        p = ROOT / rel
        if p.exists() and p.read_text(encoding="utf-8") == text:
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
        written += 1
    for rel, p in existing.items():
        if rel not in files:
            p.unlink()
            removed += 1
    return written, removed


MAX_AGE_MIN = 150


def get_export(client, dom):
    """Siste ferdige snapshot hvis den er fersk og feilfri, ellers live-eksport. Returnerer (eksport, kilde)."""
    why = None
    try:
        sn = fetch_json("/api/backup/snapshot?client=%s&latest=1" % client)
        ts = datetime.datetime.strptime(sn["ts"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)
        age = (datetime.datetime.now(datetime.timezone.utc) - ts).total_seconds() / 60
        if sn.get("errors"):
            why = "snapshot har feil"
        elif age > MAX_AGE_MIN:
            why = "snapshot er %d min gammel (grense %d)" % (age, MAX_AGE_MIN)
        elif dom and not sn.get("domains"):
            why = "snapshot mangler domener"
        else:
            return sn, "snapshot (%d min gammel)" % age
    except RuntimeError as e:
        why = "fant ingen snapshot (%s)" % str(e)[:120]
    print("::warning::%s: %s. Henter live-eksport i stedet. Sjekk at backup-snapshot-background kjører i Netlify." % (client, why))
    return get("/api/backup/export?client=%s%s" % (client, "&domains=1" if dom else "")), "live-eksport"


def main():
    plan = [("lis", True), ("main", False)]
    summary = []
    for client, dom in plan:
        ex, kilde = get_export(client, dom)
        files = build(client, ex, dom)
        w, r = sync(client, files, (["domener"] if dom else []) + ["status", "historikk"])
        (ROOT / client / "manifest.json").write_text(files[client + "/manifest.json"], encoding="utf-8", newline="\n")
        summary.append("%s [%s]: %s, %d skrevet, %d fjernet" % (client, kilde, json.dumps(ex.get("counts", {}), ensure_ascii=False), w, r))
    iso = datetime.date.today().isocalendar()   # ukentlig hjerteslag, så GitHub ikke skrur av planlagte jobber ved inaktivitet
    hb = ROOT / "HEARTBEAT.txt"
    txt = "%d-W%02d\n" % (iso[0], iso[1])
    if not hb.exists() or hb.read_text() != txt:
        hb.write_text(txt, newline="\n")
    print("\n".join(summary))


main()
