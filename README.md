# Dash App 2

Mandantenfähige Videothek mit lokalem WeMM. Der Home-Server betreibt Web-App, Medien-Worker und PostgreSQL mit Docker Compose. Bellatrix führt die Modellanalyse nativ unter Windows/WSL aus. Der Medien-Worker speichert Titelbilder und Kapitelvorschauen dauerhaft auf der SSD. Die NAS-Videos sind im Container schreibgeschützt.

## Home-Server

1. NAS und SSD auf dem Home-Server einhängen. `VIDEO_DIR` zeigt auf das gemeinsame Elternverzeichnis der Bestände. `PREVIEW_DIR` ist ein eigenes SSD-Verzeichnis. Die Container-UID `10001` braucht Lesezugriff auf das NAS und Schreibzugriff auf dieses SSD-Verzeichnis.
2. `cp .env.example .env` und in `.env` beide Pfade sowie drei unterschiedliche Zufallswerte für `DASH_SECRET_KEY`, `POSTGRES_PASSWORD` und `APP_DB_PASSWORD` eintragen. Mit `openssl rand -hex 32` lässt sich jeweils ein Wert erzeugen.
3. `docker compose up -d --build` startet die Dienste. PostgreSQL-Daten liegen im benannten Volume `daten`. Die App ist standardmäßig unter `http://127.0.0.1:8182` erreichbar.
4. Ein Konto und einen Bestand anlegen:

   ```sh
   docker compose run --rm migrate python manage.py createuser anna
   docker compose run --rm migrate python manage.py provision_library \
     --tenant privat --name Privat --collection Urlaub --folder "privat/Urlaub" --user anna
   ```

Danach anmelden und unter **Aufträge** den Ordner einlesen. `--folder` ist ein relativer Pfad unter `VIDEO_DIR`. Jeder Bestand gehört zu einem Mandanten. Der Befehl kann für weitere Bestände und Konten wiederholt werden. `--viewer` vergibt reine Leserechte.

Für den Aufruf aus dem Heimnetz `WEB_BIND` auf die LAN-Adresse des Servers und `DASH_ALLOWED_HOSTS` auf den verwendeten Hostnamen oder die LAN-IP setzen. Bei HTTPS über einen Reverse Proxy zusätzlich `DASH_HTTPS=1` und `DASH_CSRF_ORIGINS=https://<hostname>` setzen. Der Proxy setzt den Header `X-Forwarded-Proto`. Den Web-Port für diesen Betrieb lokal gebunden lassen.

## Bellatrix

Python 3.12, FFmpeg/FFprobe und die WeMM-35B-A3B-Installation in Windows/WSL müssen verfügbar sein. `WEMM_DIR` zeigt auf den Ordner mit `wemm.py`. Ohne Angabe verwendet der Adapter `%USERPROFILE%\Documents\MiniCPM-Lokal\WeMM`. Die Modellgewichte und die CUDA-Laufzeit liegen in der bestehenden WSL-Installation.

Der Datenbankport bleibt standardmäßig auf dem Home-Server an Loopback gebunden. Auf Bellatrix hält ein SSH-Tunnel die Verbindung zum Server offen:

```powershell
ssh -N -L 5544:127.0.0.1:5544 <konto>@<home-server>
```

In einem zweiten PowerShell-Fenster aus dem App-Verzeichnis:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-worker.txt
$env:DB_HOST = "127.0.0.1"
$env:DB_PORT = "5544"
$env:VIDEOS_ROOT = "\\NAS\Videos"
$env:OMNI_STAGE_ROOT = "D:\Dash2\Arbeitskopien"
# DB_PASSWORD mit dem Wert von APP_DB_PASSWORD bereitstellen.
.\BELLATRIX-szenen.bat
```

`VIDEOS_ROOT` muss dieselben Unterordner wie `VIDEO_DIR` auf dem Home-Server enthalten. `OMNI_STAGE_ROOT` ist optional und hält pro Auftrag eine temporäre lokale Kopie. Ist derselbe SSD-Vorschauordner auf Bellatrix beschreibbar eingebunden, kann `PREVIEWS_ROOT` auf diesen Mount zeigen. Dann nutzt der Worker seine Arbeitskopie auch für Kapitelbilder. Sonst übernimmt der Medien-Worker auf dem Home-Server die Kapitelbilder.

Für die erste Version gelten die Kontextgrenzen des vorhandenen WeMM-Adapters. Bei 320 px und 2 FPS liegt die Grenze je nach Clip ungefähr bei 34 Minuten. Die Kapitel können später über die gespeicherte Originaldateiversion und Zeitmarken als Grundlage für eine Schnittliste dienen.

## Vorhandene v1-Ergebnisse übernehmen

Zuerst den Zielbestand in v2 einlesen. Die Bestands-ID liefert `provision_library`. `LEGACY_DB_URL` im aufrufenden Prozess bereitstellen. Die alte Datenbank ist aus dem Migrationscontainer erreichbar und wird nur gelesen. Zuerst einen Testlauf durchführen:

```sh
docker compose run --rm -e LEGACY_DB_URL migrate python manage.py import_legacy \
  --collection <bestands-id> --legacy-prefix 'F:/Videos/Urlaub' --dry-run
```

Bei alten relativen Pfaden den damaligen Bestandspfad oder ein leeres Präfix angeben. Ohne `--dry-run` übernimmt der Befehl passende Bewertungen und Omni-Kapitel mit übereinstimmender Dateiversion. Die SSD-Vorschauen werden für die neue Bibliothek erzeugt.

## Prüfung und Updates

```sh
docker compose ps -a
docker compose logs --tail=80 web media
docker compose up -d --build
```

Den PostgreSQL-Bestand regelmäßig per `pg_dump` sichern. Die SSD-Vorschauen lassen sich aus den Originalen und Kapitelzeitmarken wieder erzeugen.
