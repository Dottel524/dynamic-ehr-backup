#!/usr/bin/env python3
"""Gjenoppretting fra backupen. TØRRKJØRING er standard: viser bare hva som ville skjedd. Legg til --apply for å skrive.

  Forløp (domener) i Jasmin:
    python scripts/restore.py domains --client lis                      (viser forskjell mellom backup og live)
    python scripts/restore.py domains --client lis --name "navn" --apply
    Krever miljøvariablene JASMIN_BASE_URL, JASMIN_CLIENT_ID, JASMIN_CLIENT_SECRET (og eventuelt JASMIN_USER_ID, standard jstra).
    Skriver aldri over live-data uten --apply. Hver skriving verifiseres med ny henting; ved avvik stopper skriptet.
    Forløp som bare finnes live (ikke i backupen) røres aldri.

  Status og kommentarer (Netlify):
    python scripts/restore.py status --client lis [--apply]
    Krever SITE_URL og BACKUP_TOKEN. Legger bare til hendelser som mangler (sammenlignet på id); fjerner aldri noe.
"""
import argparse
import json
import os
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent.parent


def need(*names):
    miss = [n for n in names if not os.environ.get(n)]
    if miss:
        sys.exit("Mangler miljøvariabler: " + ", ".join(miss))
    return [os.environ[n] for n in names]


def http(method, url, body=None, headers=None):
    h = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8") if body is not None else None, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError("HTTP %s: %s" % (e.code, e.read()[:300].decode("utf-8", "replace")))


class Jasmin:
    def __init__(self):
        base, cid, sec = need("JASMIN_BASE_URL", "JASMIN_CLIENT_ID", "JASMIN_CLIENT_SECRET")
        self.base = base.rstrip("/")
        lg = http("POST", self.base + "/client/login", {"client_id": cid, "client_secret": sec})
        self.tok = lg.get("access_token") or lg.get("token") or list(lg.values())[0]

    def call(self, method, path, body=None):
        return http(method, self.base + path, body, {"Authorization": "Bearer " + self.tok, "user-id": os.environ.get("JASMIN_USER_ID", "jstra"), "subscription-type": "premium"})

    def get_domain(self, role, lang, cat, name):
        q = urllib.parse.urlencode({"user_role": role, "language": lang, "category": cat, "domain_name": name})
        try:
            r = self.call("GET", "/api/get_domain?" + q)
        except RuntimeError as e:
            if "js008" in str(e) or "Failed to Retrieve" in str(e):
                return None
            raise
        return r[0] if isinstance(r, list) else r


def read_backup(client):
    out = {}
    for p in sorted((ROOT / client / "domener").rglob("*.json")):
        role, lang, cat = [urllib.parse.unquote(x) for x in p.relative_to(ROOT / client / "domener").parts[:3]]
        d = json.loads(p.read_text(encoding="utf-8-sig"))
        out[(role, lang, cat, d["name"])] = d
    return out


def same(a, b):
    ka, kb = a["macros"], b["macros"]
    return a["description"] == b["description"] and len(ka) == len(kb) and all((ka.get(k) or "") == (kb.get(k) or "") for k in ka)


def restore_domains(a):
    bk = read_backup(a.client)
    if not bk:
        sys.exit("Fant ingen domener i %s/domener" % a.client)
    j = Jasmin()
    live = {}
    for g in j.call("GET", "/api/get_all_domain"):
        for n, d in (g.get("domains") or {}).items():
            live[(g["user_role"], g["language"], g["category"], n)] = {"name": n, "description": d.get("domain_description") or "", "macros": d.get("macros") or {}}
    todo = []
    for k, d in bk.items():
        if a.name and k[3].lower() != a.name.lower():
            continue
        if k not in live:
            todo.append(("mangler", k, d))
        elif not same(d, live[k]):
            todo.append(("avviker", k, d))
    n_same = sum(1 for k in bk if k in live and same(bk[k], live[k]))
    extra = [k for k in live if k not in bk]
    print("Backup: %d forløp. Like live: %d. Mangler live: %d. Avviker: %d. Bare live (røres ikke): %d" % (len(bk), n_same, sum(1 for t in todo if t[0] == "mangler"), sum(1 for t in todo if t[0] == "avviker"), len(extra)))
    for kind, k, d in todo:
        print("  %-8s %s / %s / %s / %s" % (kind, k[0], k[1], k[2], k[3]))
    if not a.apply:
        print("\nTørrkjøring: ingenting er skrevet. Legg til --apply for å gjenopprette (bruk gjerne --name for ett forløp).")
        return
    if not todo:
        return
    if not a.name and not a.all:
        sys.exit("Du ber om å gjenopprette %d forløp. Legg til --all for å bekrefte, eller bruk --name." % len(todo))
    for kind, (role, lang, cat, name), d in todo:
        if kind == "mangler":
            j.call("POST", "/api/add_domain", {"user_role": role, "language": lang, "category": cat, "domains": {name: {"domain_name": name, "domain_description": d["description"], "domain_embedding": [], "macros": d["macros"]}}})
        else:
            cur = live[(role, lang, cat, name)]
            j.call("POST", "/api/update_domain", {"old_user_role": role, "old_language": lang, "old_category": cat, "old_domain_name": name, "old_domain_description": cur["description"],
                                                   "new_user_role": None, "new_language": None, "new_category": None, "new_domain_name": None,
                                                   "new_domain_description": d["description"] if d["description"] != cur["description"] else None, "macros": d["macros"]})
        after = j.get_domain(role, lang, cat, name)
        ok = after and same(d, {"description": after.get("domain_description") or "", "macros": after.get("macros") or {}})
        print("  %s %s: %s" % (kind, name, "OK (verifisert)" if ok else "VERIFISERING FEILET"))
        if not ok:
            sys.exit("Stopper: forløpet i Jasmin er ikke lik backupen etter skriving. Sjekk «%s» før du fortsetter." % name)


def restore_status(a):
    site, tok = need("SITE_URL", "BACKUP_TOKEN")
    files = sorted((ROOT / a.client / "status").rglob("*.jsonl"))
    if not files:
        sys.exit("Fant ingen statusfiler i %s/status" % a.client)
    miss = tot = 0
    for p in files:
        profile = urllib.parse.unquote(p.parent.name)
        name = urllib.parse.unquote(p.stem)
        evs = [json.loads(x) for x in p.read_text(encoding="utf-8-sig").splitlines() if x.strip()]
        if a.name and name.lower() != a.name.lower():
            continue
        r = http("POST", "%s/api/backup/restore-status?client=%s" % (site.rstrip("/"), a.client), {"profile": profile, "name": name, "events": evs, "apply": a.apply}, {"Authorization": "Bearer " + tok})
        tot += 1
        miss += r["missing"]
        if r["missing"]:
            print("  %s / %s: %d hendelser %s" % (profile, name, r["missing"], "lagt til" if r.get("applied") else "mangler"))
    print("%d forløp sjekket, %d hendelser %s." % (tot, miss, "gjenopprettet" if a.apply else "mangler (tørrkjøring, ingenting skrevet)"))


ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("what", choices=["domains", "status"])
ap.add_argument("--client", choices=["lis", "main"], default="lis")
ap.add_argument("--name")
ap.add_argument("--apply", action="store_true")
ap.add_argument("--all", action="store_true", help="bekreft gjenoppretting av alle avvikende forløp")
args = ap.parse_args()
(restore_domains if args.what == "domains" else restore_status)(args)
