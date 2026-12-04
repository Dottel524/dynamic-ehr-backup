# Dynamic EHR backup

Timesvis kopi av dataene til Dynamic EHR. Hver commit er et tidspunkt der noe endret seg; git-historikken er versjonsloggen.

| Mappe | Innhold |
|---|---|
| `lis/domener/<rolle>/<språk>/<kategori>/<forløp>.json` | alle forløp i LIS-klienten (navn, beskrivelse, tekster), uten embeddings |
| `lis/status/<profil>/<forløp>.jsonl` | status og kommentarer (én hendelse per linje) for LIS-legene |
| `lis/historikk/<år-måned>.jsonl` | lagringshistorikken til forløp (hvem endret hva) |
| `main/status`, `main/historikk` | det samme for testklienten (domener tas ikke med) |
| `*/manifest.json` | antall per del |
| `HEARTBEAT.txt` | endres ukentlig så GitHub ikke skrur av planlagte jobber |

Netlify lager en snapshot hver time i en bakgrunnsfunksjon (Blobs-lagringen `backup`, timesvis i 2 døgn, deretter daglig i 30 døgn). GitHub-jobben leser den siste ferdige snapshoten; er den eldre enn 150 minutter eller har feil, hentes eksporten live som reserve og jobben viser en advarsel.

## Oppsett (én gang)
GitHub: Settings → Secrets and variables → Actions → New repository secret:
- `BACKUP_TOKEN`: samme verdi som miljøvariabelen `BACKUP_TOKEN` i Netlify
- `SITE_URL`: adressen til Netlify-siden, f.eks. `https://navn.netlify.app` (uten skråstrek på slutten)

Kjør første gang manuelt: Actions → Backup → Run workflow.

## Hvis en jobb feiler
GitHub sender e-post. Jobben stopper uten å endre noe når eksporten har feil, domenelisten er tom, eller antall filer faller mer enn 10 %. Bruk «Run workflow» med `allow_shrink` bare hvis nedgangen er riktig.

## Gjenoppretting (tørrkjøring er standard)
Forløp i Jasmin, trenger `JASMIN_BASE_URL`, `JASMIN_CLIENT_ID`, `JASMIN_CLIENT_SECRET` som miljøvariabler:
```
python scripts/restore.py domains --client lis
python scripts/restore.py domains --client lis --name "forløpsnavn" --apply
```
Status og kommentarer, trenger `SITE_URL` og `BACKUP_TOKEN`:
```
python scripts/restore.py status --client lis
python scripts/restore.py status --client lis --apply
```
En gammel versjon av ett forløp finner du i git-historikken: `git log -- "lis/domener/.../navn.json"`, og `git show <commit>:<sti>`.
