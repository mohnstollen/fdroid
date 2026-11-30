#!/usr/bin/env python3
"""Baut das F-Droid-Repo aus den GitHub-Releases der Apps in apps.yml.

Ablauf:
  1. Releases jeder App über die GitHub-API abfragen und die APKs laden
  2. Metadaten (Name, Lizenz, Links, Beschreibung) aus GitHub übernehmen
  3. Mit dem deployten Stand vergleichen: hat sich etwas geändert?
  4. `fdroid update` erzeugt den signierten Index, dazu eine Startseite

Umgebungsvariablen:
  GH_TOKEN / GITHUB_TOKEN   Token für die GitHub-API (optional, für private Repos nötig)
  GITHUB_REPOSITORY         besitzer/repo dieses Repos, daraus wird die Repo-Adresse gebildet
  FDROID_KEYSTORE           Pfad zum Signierschlüssel (PKCS12)
  FDROID_KEYSTORE_PASS      Passwort des Schlüssels
  FDROID_KEY_ALIAS          Alias im Schlüsselbund (Standard: fdroid)
  GITHUB_API                API-Adresse (Standard: https://api.github.com)

Ergebnis: build/site/ (wird nach GitHub Pages hochgeladen) und in $GITHUB_OUTPUT
die Werte changed=true|false und url=<Repo-Adresse>.
"""

import argparse
import fnmatch
import hashlib
import html
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import requests
import yaml

try:  # androguard meldet sonst jede Kleinigkeit
    from androguard.util import set_log
    set_log("ERROR")
except ImportError:
    pass

ROOT = Path(__file__).resolve().parent.parent
API = os.environ.get("GITHUB_API", "https://api.github.com").rstrip("/")
TOKEN = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
STATE_FILE = "build-state.json"
# F-Droid zeigt „Neu in dieser Version“ bis 500 Zeichen, die Kurzbeschreibung bis 80
CHANGELOG_MAX = 500
SUMMARY_MAX = 80

session = requests.Session()
session.headers["User-Agent"] = "fdroid-repo-builder"
session.headers["X-GitHub-Api-Version"] = "2022-11-28"
if TOKEN:
    # requests entfernt den Header bei Weiterleitungen auf andere Hosts (Download-Server)
    session.headers["Authorization"] = f"Bearer {TOKEN}"


def log(msg):
    print(msg, flush=True)


def warn(msg):
    # Wird in GitHub Actions als gelbe Warnung angezeigt
    print(f"::warning::{msg}", flush=True)


def api(path):
    r = session.get(f"{API}{path}", headers={"Accept": "application/vnd.github+json"}, timeout=60)
    if r.status_code == 404:
        raise SystemExit(f"GitHub: {path} nicht gefunden (Repo falsch geschrieben oder privat ohne Token?)")
    r.raise_for_status()
    return r.json()


def download(url, dest):
    with session.get(url, headers={"Accept": "application/octet-stream"}, stream=True, timeout=300) as r:
        r.raise_for_status()
        sha = hashlib.sha256()
        with open(dest, "wb") as f:
            for chunk in r.iter_content(1 << 16):
                f.write(chunk)
                sha.update(chunk)
    return sha.hexdigest()


def parse_time(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def clean_changelog(text):
    """Release-Text (Markdown) als schlichten Text für F-Droid aufbereiten."""
    lines = []
    for line in (text or "").replace("\r\n", "\n").split("\n"):
        # Download- und Installationshinweise sind in F-Droid überflüssig
        if re.search(r"/releases/(latest/)?download/|^\W*download\b", line, re.I):
            continue
        line = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", line)          # Bilder
        line = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", line)      # Links → Linktext
        line = re.sub(r"^#+\s*", "", line)                         # Überschriften
        line = re.sub(r"^(\s*)[-*+]\s+", r"\1• ", line)            # Aufzählungen
        line = line.replace("**", "").replace("__", "").replace("`", "")
        lines.append(line.rstrip())
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    if len(text) > CHANGELOG_MAX:
        cut = text[: CHANGELOG_MAX - 1]
        text = (cut[: cut.rfind("\n")] if "\n" in cut else cut).rstrip() + "\n…"
    return text


def shorten(text, limit):
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-–") + "…"


def get_apk_id(path):
    from fdroidserver import common
    return common.get_apk_id(str(path))


def iter_releases(gh, pages=3):
    """Releases, neueste zuerst. Mehrere Seiten, weil sich mehrere Apps ein Repo teilen können."""
    for page in range(1, pages + 1):
        batch = api(f"/repos/{gh}/releases?per_page=100&page={page}")
        yield from batch
        if len(batch) < 100:
            return


def collect_app(app, versions, repo_dir, meta_dir, tmp_dir):
    """Lädt die neuesten APKs einer App und schreibt ihre Metadaten."""
    gh = app["github"]
    pattern = app.get("apk", "*.apk")
    log(f"\n== {gh} ({pattern})")
    info = api(f"/repos/{gh}")
    found = []  # (versionCode, versionName, Datei, Release)
    appid = None
    for rel in iter_releases(gh):
        if len(found) >= versions:
            break
        if rel.get("draft") or (rel.get("prerelease") and not app.get("prerelease")):
            continue
        assets = [a for a in rel.get("assets", []) if fnmatch.fnmatch(a["name"], pattern)]
        if not assets:
            continue
        if len(assets) > 1:
            warn(f"{gh} {rel['tag_name']}: mehrere APKs passen zu „{pattern}“, nehme {assets[0]['name']}")
        asset = assets[0]
        tmp = Path(tmp_dir) / f"{len(found)}-{asset['id']}.apk"
        download(asset["url"], tmp)
        try:
            pkg, vc, vn = get_apk_id(tmp)
        except Exception as e:  # kaputte oder keine APK
            warn(f"{gh} {rel['tag_name']}: {asset['name']} ist keine lesbare APK ({e})")
            continue
        vc = int(vc)
        if app.get("id") and pkg != app["id"]:
            warn(f"{gh} {rel['tag_name']}: Paketname {pkg} statt {app['id']} – übersprungen")
            continue
        if appid and pkg != appid:
            warn(f"{gh} {rel['tag_name']}: anderer Paketname {pkg} als {appid} – übersprungen")
            continue
        appid = pkg
        if any(f[0] == vc for f in found):
            log(f"   {rel['tag_name']}: Version {vc} schon vorhanden")
            continue
        dest = repo_dir / f"{pkg}_{vc}.apk"
        shutil.move(tmp, dest)
        # fdroid update --use-date-from-apk nimmt das Änderungsdatum der Datei als „hinzugefügt am“
        ts = parse_time(asset.get("updated_at") or rel["published_at"]).timestamp()
        os.utime(dest, (ts, ts))
        found.append((vc, vn, dest, rel))
        log(f"   {rel['tag_name']}: {pkg} {vn} ({vc})")

    if not found:
        warn(f"{gh}: kein Release mit einer APK „{pattern}“ gefunden")
        return None

    license_id = (info.get("license") or {}).get("spdx_id")
    if not license_id or license_id == "NOASSERTION":
        license_id = app.get("license")
    summary = app.get("summary") or info.get("description") or ""
    meta = {}
    if app.get("categories"):
        meta["Categories"] = list(app["categories"])
    if license_id:
        meta["License"] = license_id
    meta["AuthorName"] = info["owner"]["login"]
    if info.get("homepage"):
        meta["WebSite"] = info["homepage"]
    meta["SourceCode"] = info["html_url"]
    if info.get("has_issues"):
        meta["IssueTracker"] = f"{info['html_url']}/issues"
    meta["Changelog"] = f"{info['html_url']}/releases"
    if app.get("name"):
        meta["Name"] = app["name"]
    if summary:
        meta["Summary"] = shorten(summary, SUMMARY_MAX)
    desc = (app.get("description") or summary).strip()
    if desc:
        meta["Description"] = desc + "\n"
    found.sort(key=lambda f: f[0])
    meta["CurrentVersion"] = found[-1][1]
    meta["CurrentVersionCode"] = found[-1][0]
    # Ein Eintrag je Version, damit F-Droid die Änderungsnotizen der Version zuordnet
    meta["Builds"] = [{"versionName": vn, "versionCode": vc, "commit": rel["tag_name"]}
                      for vc, vn, _f, rel in found]
    (meta_dir / f"{appid}.yml").write_text(
        yaml.safe_dump(meta, allow_unicode=True, sort_keys=False, width=1000), encoding="utf-8"
    )

    # „en-US“ ist die Rückfallsprache und wird auf allen Geräten angezeigt
    loc_dir = meta_dir / appid / "en-US"
    if app.get("changelog"):
        for vc, _vn, _f, rel in found:
            text = clean_changelog(rel.get("body"))
            if text:
                (loc_dir / "changelogs").mkdir(parents=True, exist_ok=True)
                (loc_dir / "changelogs" / f"{vc}.txt").write_text(text + "\n", encoding="utf-8")

    icon = loc_dir / "images" / "icon.png"
    if app.get("icon"):
        fetch_repo_file(gh, app["icon"], icon)
    elif not extract_icon(found[-1][2], icon):
        warn(f"{gh}: kein Icon in der APK gefunden – mit „icon:“ in apps.yml eine Bilddatei aus dem Repo angeben")
    return appid


def save_png(data, dest):
    from PIL import Image
    dest.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(io.BytesIO(data)) as img:
        img.save(dest, "PNG")


def extract_icon(apk_path, dest):
    """Größtes Bitmap-Icon aus der APK holen.

    fdroid update findet Icons nicht, wenn der Build die Ressourcenpfade verkürzt
    (res/a1.png statt res/mipmap-xxxhdpi/ic_launcher.png); androguard schon.
    """
    from androguard.core.apk import APK
    try:
        apk = APK(str(apk_path))
        for dpi in (640, 480, 320, 240, 160, 120):
            name = apk.get_app_icon(max_dpi=dpi)
            if name and name.lower().endswith((".png", ".webp", ".jpg")):
                save_png(apk.get_file(name), dest)
                return True
    except Exception as e:
        log(f"   Icon nicht lesbar: {e}")
    return False


def fetch_repo_file(gh, path, dest):
    """Datei aus dem Standard-Branch eines GitHub-Repos laden (für icon: in apps.yml)."""
    if path.startswith(("http://", "https://")):
        r = session.get(path, timeout=60)
    else:
        r = session.get(f"{API}/repos/{gh}/contents/{path.lstrip('/')}",
                        headers={"Accept": "application/vnd.github.raw"}, timeout=60)
    r.raise_for_status()
    save_png(r.content, dest)


def default_repo_url():
    gr = os.environ.get("GITHUB_REPOSITORY")
    if not gr:
        raise SystemExit("Repo-Adresse unbekannt: GITHUB_REPOSITORY setzen oder repo.url in apps.yml angeben")
    owner, name = gr.split("/", 1)
    owner = owner.lower()
    if name.lower() == f"{owner}.github.io":
        return f"https://{owner}.github.io/repo"
    return f"https://{owner}.github.io/{name}/repo"


def state_hash(fdroid_dir, settings):
    """Prüfsumme über alles, was ins Repo einfließt: APKs, Metadaten, Einstellungen, Skript, Icon."""
    h = hashlib.sha256(json.dumps(settings, sort_keys=True).encode())
    files = sorted(p for p in fdroid_dir.rglob("*") if p.is_file() and p.name != "config.yml")
    for p in files:
        h.update(str(p.relative_to(fdroid_dir)).encode() + b"\0")
        h.update(hashlib.sha256(p.read_bytes()).digest())
    h.update(hashlib.sha256(Path(__file__).read_bytes()).digest())
    return h.hexdigest()


def deployed_state(repo_url):
    try:
        r = requests.get(f"{repo_url}/{STATE_FILE}", timeout=30)
        if r.ok:
            return r.json().get("hash")
    except (requests.RequestException, ValueError):
        pass
    return None


def fingerprint(keystore, alias):
    out = subprocess.run(
        ["keytool", "-exportcert", "-keystore", keystore, "-alias", alias,
         "-storepass:env", "FDROID_KEYSTORE_PASS"],
        check=True, capture_output=True,
    ).stdout
    return hashlib.sha256(out).hexdigest().upper()


def write_site(site, fdroid_dir, repo_url, fp, repo_cfg):
    import qrcode

    repo = fdroid_dir / "repo"
    # Statusdateien und die Standard-Startseite von fdroid werden nicht gebraucht
    shutil.copytree(repo, site / "repo", ignore=shutil.ignore_patterns("status", "index.css", "index.png"))
    index = json.loads((repo / "index-v2.json").read_text(encoding="utf-8"))
    add_link = f"{repo_url}?fingerprint={fp}"
    qrcode.make(add_link, border=2).save(site / "repo" / "qr.png")

    def loc(d):
        if not d:
            return ""
        return d.get("de") or d.get("en-US") or next(iter(d.values()))

    cards = []
    for appid, pkg in sorted(index["packages"].items(), key=lambda kv: loc(kv[1]["metadata"].get("name")).lower()):
        m = pkg["metadata"]
        vers = sorted(pkg["versions"].values(), key=lambda v: v["manifest"]["versionCode"], reverse=True)
        v = vers[0]
        icon = loc(m.get("icon"))
        icon_html = f'<img src="repo{html.escape(icon["name"])}" alt="" width="56" height="56">' if icon else '<span class="noicon"></span>'
        added = datetime.fromtimestamp(v["added"] / 1000, timezone.utc).strftime("%d.%m.%Y")
        links = [f'<a href="repo{html.escape(v["file"]["name"])}">APK laden</a>']
        if m.get("sourceCode"):
            links.append(f'<a href="{html.escape(m["sourceCode"])}">Quellcode</a>')
        cards.append(f"""
      <li class="app">
        {icon_html}
        <div>
          <h3>{html.escape(loc(m.get("name")) or appid)}</h3>
          <p class="sum">{html.escape(loc(m.get("summary")))}</p>
          <p class="meta">Version {html.escape(v["manifest"]["versionName"])} · {added} · <code>{html.escape(appid)}</code></p>
          <p class="links">{" · ".join(links)}</p>
        </div>
      </li>""")

    name = html.escape(repo_cfg["name"])
    desc = html.escape(repo_cfg.get("description", ""))
    fp_spaced = " ".join(fp[i:i + 2] for i in range(0, len(fp), 2))
    updated = datetime.now(timezone.utc).strftime("%d.%m.%Y, %H:%M UTC")
    deep_link = "fdroidrepos://" + repo_url.split("://", 1)[1] + f"?fingerprint={fp}"
    page = f"""<!doctype html>
<html lang="de">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{name}</title>
  <meta name="description" content="{desc}">
  <link rel="icon" href="repo/icons/icon.png">
  <style>
    :root {{ --bg:#f6f7f9; --card:#fff; --fg:#1b1f24; --muted:#5d6670; --line:#dde1e6; --accent:#1565c0; --accent-fg:#fff; }}
    @media (prefers-color-scheme: dark) {{
      :root {{ --bg:#111418; --card:#1b2026; --fg:#e8eaed; --muted:#9aa3ad; --line:#2d343c; --accent:#64a8ff; --accent-fg:#0b1a2e; }}
    }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; background:var(--bg); color:var(--fg); font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; }}
    main {{ max-width:760px; margin:0 auto; padding:32px 16px 48px; }}
    header {{ display:flex; gap:16px; align-items:center; margin-bottom:24px; }}
    header img {{ width:64px; height:64px; border-radius:16px; }}
    h1 {{ font-size:1.6rem; margin:0; line-height:1.25; }}
    h2 {{ font-size:1.15rem; margin:32px 0 12px; }}
    h3 {{ font-size:1.05rem; margin:0; }}
    p {{ margin:4px 0; }}
    .muted, .meta {{ color:var(--muted); }}
    .meta {{ font-size:.85rem; }}
    .box {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:20px; }}
    .add {{ display:grid; grid-template-columns:1fr auto; gap:20px; align-items:center; }}
    .add img {{ width:168px; height:168px; background:#fff; border-radius:8px; }}
    .btn {{ display:inline-block; background:var(--accent); color:var(--accent-fg); padding:10px 18px; border-radius:8px; text-decoration:none; font-weight:600; margin:8px 0 12px; }}
    code, .fp {{ font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; font-size:.82rem; word-break:break-all; }}
    .fp {{ color:var(--muted); word-break:normal; }}
    ol {{ padding-left:20px; margin:8px 0; }}
    ul.apps {{ list-style:none; padding:0; margin:0; display:grid; gap:12px; }}
    .app {{ display:flex; gap:16px; background:var(--card); border:1px solid var(--line); border-radius:12px; padding:16px; }}
    .app img, .noicon {{ flex:none; width:56px; height:56px; border-radius:12px; background:var(--line); }}
    .app > div {{ min-width:0; }}
    a {{ color:var(--accent); }}
    footer {{ margin-top:32px; font-size:.85rem; color:var(--muted); }}
    @media (max-width:560px) {{
      .add {{ grid-template-columns:1fr; }} .add img {{ justify-self:center; }}
      h1 {{ font-size:1.35rem; }} header img {{ width:52px; height:52px; border-radius:13px; }}
    }}
  </style>
</head>
<body>
<main>
  <header>
    <img src="repo/icons/icon.png" alt="">
    <div>
      <h1>{name}</h1>
      <p class="muted">{desc}</p>
    </div>
  </header>

  <section class="box add">
    <div>
      <h2 style="margin-top:0">Repo in F-Droid hinzufügen</h2>
      <p>Auf dem Handy mit installiertem F-Droid (oder Neo Store, Droid-ify):</p>
      <a class="btn" href="{html.escape(deep_link)}">In F-Droid hinzufügen</a>
      <p>Oder in F-Droid unter <b>Einstellungen → Repositorys → +</b> den QR-Code scannen bzw. diese Adresse eintragen:</p>
      <p><code>{html.escape(repo_url)}</code></p>
      <p class="fp">Fingerabdruck (SHA-256):<br>{fp_spaced}</p>
    </div>
    <img src="repo/qr.png" alt="QR-Code mit der Repo-Adresse">
  </section>

  <h2>Apps</h2>
  <ul class="apps">{"".join(cards)}
  </ul>

  <footer>Zuletzt aktualisiert: {updated}. Die APKs stammen unverändert aus den GitHub-Releases der jeweiligen App.</footer>
</main>
</body>
</html>
"""
    (site / "index.html").write_text(page, encoding="utf-8")
    # Wer die Repo-Adresse im Browser öffnet, landet auf derselben Seite
    (site / "repo" / "index.html").write_text(
        '<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0; url=../">'
        '<link rel="canonical" href="../"><a href="../">Weiter zur Übersicht</a>\n',
        encoding="utf-8",
    )
    (site / ".nojekyll").write_text("")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(ROOT / "build"), help="Arbeitsordner (wird geleert)")
    ap.add_argument("--force", action="store_true", help="auch ohne Änderungen neu bauen")
    args = ap.parse_args()

    cfg = yaml.safe_load((ROOT / "apps.yml").read_text(encoding="utf-8"))
    repo_cfg = cfg.get("repo") or {}
    repo_cfg.setdefault("name", "F-Droid-Repo")
    versions = int(repo_cfg.get("versions", 3))
    repo_url = (repo_cfg.get("url") or default_repo_url()).rstrip("/")

    keystore = os.environ.get("FDROID_KEYSTORE")
    alias = os.environ.get("FDROID_KEY_ALIAS", "fdroid")
    if not keystore or not Path(keystore).is_file() or not os.environ.get("FDROID_KEYSTORE_PASS"):
        raise SystemExit("Signierschlüssel fehlt: FDROID_KEYSTORE und FDROID_KEYSTORE_PASS setzen (siehe README)")
    keystore = str(Path(keystore).resolve())

    out = Path(args.out).resolve()
    if out.exists():
        shutil.rmtree(out)
    fdroid_dir = out / "fdroid"
    repo_dir = fdroid_dir / "repo"
    meta_dir = fdroid_dir / "metadata"
    repo_dir.mkdir(parents=True)
    meta_dir.mkdir()

    appids = []
    with tempfile.TemporaryDirectory() as tmp:
        for app in cfg.get("apps") or []:
            appid = collect_app(app, versions, repo_dir, meta_dir, tmp)
            if appid:
                if appid in appids:
                    raise SystemExit(f"Paketname {appid} kommt in apps.yml doppelt vor")
                appids.append(appid)
    if not appids:
        raise SystemExit("Keine einzige APK gefunden – Abbruch, damit das bestehende Repo erhalten bleibt")

    icon = ROOT / "assets" / "icon.png"
    fdroid_cfg = {
        "repo_url": repo_url,
        "repo_name": repo_cfg["name"],
        "repo_description": " ".join(repo_cfg.get("description", "").split()),
        "repo_icon": "icon.png",
        "archive_older": 0,
        "keystore": keystore,
        "repo_keyalias": alias,
        "keystorepass": {"env": "FDROID_KEYSTORE_PASS"},
        "keypass": {"env": "FDROID_KEYSTORE_PASS"},
        "make_current_version_link": False,
    }
    (fdroid_dir / "config.yml").write_text(
        yaml.safe_dump(fdroid_cfg, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    (fdroid_dir / "config.yml").chmod(0o600)
    if icon.exists():
        shutil.copy(icon, fdroid_dir / "icon.png")

    # Der Schlüsselpfad in config.yml kann sich je Lauf ändern – daher ohne ihn vergleichen
    current = state_hash(fdroid_dir, {k: v for k, v in fdroid_cfg.items() if k != "keystore"})
    previous = deployed_state(repo_url)
    changed = args.force or current != previous
    log(f"\nRepo: {repo_url}\nStand: {current[:12]} (veröffentlicht: {(previous or '–')[:12]}) → "
        f"{'neu bauen' if changed else 'unverändert'}")

    if changed:
        subprocess.run(["fdroid", "update", "--use-date-from-apk", "--pretty"], cwd=fdroid_dir, check=True)
        site = out / "site"
        site.mkdir()
        fp = fingerprint(keystore, alias)
        write_site(site, fdroid_dir, repo_url, fp, repo_cfg)
        (site / "repo" / STATE_FILE).write_text(json.dumps({"hash": current}) + "\n")
        log(f"\nFertig: {site}\nHinzufügen: {repo_url}?fingerprint={fp}")

    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"changed={'true' if changed else 'false'}\nurl={repo_url}\n")


if __name__ == "__main__":
    main()
