# F-Droid-Repo

Eigenes [F-Droid](https://f-droid.org)-Repository für meine Android-Apps. Die APKs
kommen unverändert aus den **GitHub-Releases** der jeweiligen App. Ein GitHub-Workflow
prüft alle 3 Stunden, ob es neue Versionen gibt. Dann baut er einen signierten
F-Droid-Index und veröffentlicht alles auf **GitHub Pages**.

| App | Quelle | APK im Release |
|---|---|---|
| Wetter | [mohnstollen/regenradar](https://github.com/mohnstollen/regenradar) | `wetter.apk` |
| Aufgaben | [mohnstollen/aufgaben](https://github.com/mohnstollen/aufgaben) | `aufgaben.apk` |
| Spritpreise | [mohnstollen/spritpreise](https://github.com/mohnstollen/spritpreise) | `spritpreise.apk` |
| Beer Tracker | [mohnstollen/beer](https://github.com/mohnstollen/beer) | `beer-tracker.apk` |
| Timer | [mohnstollen/timer](https://github.com/mohnstollen/timer) | `timer-*.apk` |

## Repo in F-Droid hinzufügen

Auf dem Handy **https://mohnstollen.github.io/fdroid/** öffnen und auf „In F-Droid hinzufügen“
tippen. Alternativ kann man in F-Droid unter *Einstellungen → Repositorys → +* den QR-Code
von dieser Seite scannen. Auf der Seite stehen auch die Adresse und der Fingerabdruck.
Neo Store und Droid-ify funktionieren genauso.

- Adresse: `https://mohnstollen.github.io/fdroid/repo`
- Fingerabdruck (SHA-256): `1AD258B086A0E94F225940FAD432EFB98601EFE037CC1061ED809DBD27D4965C`
- Direktlink: https://mohnstollen.github.io/fdroid/repo?fingerprint=1AD258B086A0E94F225940FAD432EFB98601EFE037CC1061ED809DBD27D4965C

## Einrichten (einmalig)

1. **Signierschlüssel erzeugen.** Mit diesem Schlüssel wird der Index des Repos signiert.
   Die Apps selbst behalten ihre eigene Signatur.
   ```bash
   bash scripts/make-keystore.sh ~/fdroid-schluessel
   ```
   Den Schlüssel und das Passwort gut aufheben, zum Beispiel im Passwortmanager. Mit einem
   neuen Schlüssel ändert sich der Fingerabdruck, und dann muss jedes Handy das Repo neu
   hinzufügen.
2. **Secrets anlegen.** Im GitHub-Repo unter *Settings → Secrets and variables → Actions*:
   - `FDROID_KEYSTORE_BASE64`: Inhalt der Datei `fdroid-keystore.p12.base64`
   - `FDROID_KEYSTORE_PASS`: das ausgegebene Passwort
3. **GitHub Pages einschalten.** Unter *Settings → Pages → Build and deployment → Source*
   „**GitHub Actions**“ auswählen.
4. **Ersten Lauf starten.** Unter *Actions → F-Droid-Repo aktualisieren → Run workflow*
   den Haken „Auch ohne Änderungen neu veröffentlichen“ setzen.

## Apps hinzufügen oder ändern

Alle Apps stehen in [`apps.yml`](apps.yml). Für eine neue App reicht ein Eintrag mit dem
GitHub-Repo und dem Namen der APK im Release:

```yaml
  - github: mohnstollen/neue-app
    apk: neue-app.apk
    categories: [Internet]
```

Paketname, Version und Icon liest das Skript aus der APK. Lizenz, Kurzbeschreibung und die
Links zu Quellcode und Fehlermeldungen kommen aus dem GitHub-Repo. Weitere Felder wie
eigener Name, Beschreibung, Icon oder Vorab-Releases sind unten in `apps.yml` erklärt.
Nach einem Commit auf `main` wird das Repo sofort neu gebaut.

Pro App werden die neuesten 3 Versionen angeboten (`versions` in `apps.yml`). So kann man
in F-Droid auch auf eine ältere Version zurückwechseln.

## Wie schnell kommen Updates an?

- Der Workflow schaut **alle 3 Stunden** nach neuen Releases. Die F-Droid-App prüft
  ihrerseits regelmäßig auf Updates. Von Hand geht es in F-Droid durch Herunterziehen der
  Liste.
- **Optional sofort:** Eine App kann nach ihrem Release selbst einen Lauf anstoßen. Dazu
  einen [Fine-grained Token](https://github.com/settings/personal-access-tokens/new) nur
  für dieses Repo mit der Berechtigung *Contents: Read and write* erstellen. Ihn im
  App-Repo als Secret `FDROID_REPO_TOKEN` speichern und am Ende des Release-Workflows
  anhängen:
  ```yaml
      - name: F-Droid-Repo aktualisieren
        env:
          GH_TOKEN: ${{ secrets.FDROID_REPO_TOKEN }}
        run: gh api repos/mohnstollen/fdroid/dispatches -f event_type=app-release
  ```

## Wichtig für die Apps

- **Gleicher Signierschlüssel:** Android installiert ein Update nur, wenn es mit demselben
  Schlüssel signiert ist wie die installierte Version. Release-APKs müssen deshalb immer mit
  dem festen Release-Schlüssel gebaut werden.
- **Version erhöhen:** F-Droid bietet ein Update nur an, wenn der `versionCode` größer ist
  als bei der installierten Version.
- **Nur echte Releases:** Drafts werden ignoriert, Vorab-Releases nur mit
  `prerelease: true`. Workflow-Artefakte zählen nicht, die APK muss am Release hängen.
- **Private App-Repos** brauchen ein Token mit Lesezugriff statt des Standard-Tokens. Dafür
  im Workflow `GH_TOKEN` auf ein Secret umstellen.

## Lokal testen

```bash
pip install -r requirements.txt          # dazu Java (keytool) und apksigner
export GITHUB_REPOSITORY=mohnstollen/fdroid
export FDROID_KEYSTORE=~/fdroid-schluessel/fdroid-keystore.p12
export FDROID_KEYSTORE_PASS=…
python scripts/build_repo.py --force     # Ergebnis in build/site/
python -m http.server -d build/site      # Startseite ansehen
```

## Aufbau

```
apps.yml                      Liste der Apps und Repo-Einstellungen
scripts/build_repo.py         lädt die APKs, schreibt Metadaten, ruft „fdroid update“ auf, baut die Startseite
scripts/make-keystore.sh      erzeugt den Signierschlüssel
assets/icon.png               Icon des Repos
.github/workflows/update.yml  Zeitplan, Bauen, Veröffentlichen auf GitHub Pages
```

Die APKs selbst liegen nicht im Git-Repo. Sie werden bei jedem Lauf frisch aus den
Releases geladen und nur auf GitHub Pages veröffentlicht. Bei Änderungen wird der Index neu
erzeugt und signiert, ohne Änderungen wird nichts veröffentlicht.
