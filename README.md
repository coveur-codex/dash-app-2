# Dash App 2

Mandantenfähige Videothek mit lokalem WeMM. Der Home-Server betreibt Web-App, Medien-Worker und PostgreSQL mit Docker Compose. Bellatrix führt die Modellanalyse nativ unter Windows/WSL aus. Die NAS-Videos sind im Container schreibgeschützt.

## Home-Server

1. Das NAS auf dem Home-Server einhängen. `VIDEO_DIR` zeigt auf das gemeinsame Elternverzeichnis der Bestände. Die Container-UID `10001` braucht Lesezugriff darauf.
2. `cp .env.example .env` und in `.env` den NAS-Pfad sowie drei unterschiedliche Zufallswerte für `DASH_SECRET_KEY`, `POSTGRES_PASSWORD` und `APP_DB_PASSWORD` eintragen. Mit `openssl rand -hex 32` lässt sich jeweils ein Wert erzeugen.
3. `docker compose up -d --build` startet die Dienste. PostgreSQL nutzt das Volume `daten`. Der Medien-Worker schreibt Titelbilder und Kapitelvorschauen ins Volume `vorschauen`. Die Web-App liest dieses Volume. Es liegt auf derselben SSD, sofern dort Dockers Datenverzeichnis liegt. Die App ist standardmäßig unter `http://127.0.0.1:8182` erreichbar.
4. Einmalig das erste Administratorkonto anlegen:

   ```sh
   docker compose run --rm migrate python manage.py createsuperuser
   ```

Danach anmelden und in **Verwaltung** weitere Konten, Mandanten, Bestände und Zugänge einrichten. Bestandsordner sind relativ zu `VIDEO_DIR`. Unter **Aufträge** können Mitglieder mit Bearbeitungsrechten den gewählten Ordner einlesen. **Ordner einlesen** stellt jedes erfolgreich importierte Video sofort in die Warteschlange für die Szenenanalyse. Das gilt auch für bereits bekannte Videos ohne Analyse. Laufende, wartende oder veröffentlichte Analysen derselben Dateiversion werden übersprungen. Geänderte Dateien und fehlgeschlagene Analysen werden beim nächsten Einlesen berücksichtigt.

Für Zugriff aus dem Heimnetz die IP des Home-Servers in `WEB_BIND` und `DASH_ALLOWED_HOSTS` eintragen. `PORT` bestimmt den veröffentlichten Port, zum Beispiel `PORT=8080`. Nach einer Änderung `docker compose up -d` ausführen. `docker compose ps -a` zeigt den Zustand, `docker compose port web 8080` die tatsächlich veröffentlichte Adresse. Bei HTTPS über einen Reverse Proxy zusätzlich `DASH_HTTPS=1` und `DASH_CSRF_ORIGINS=https://<hostname>` setzen. Der Proxy setzt den Header `X-Forwarded-Proto`. Den Web-Port für diesen Betrieb lokal gebunden lassen.

## Aufträge verwalten

Unter **Aufträge** stehen laufende und wartende Aufträge des gewählten Mandanten. Mitglieder mit Bearbeitungsrechten können einzelne wartende Aufträge über **Löschen** entfernen. **Alle wartenden Aufträge löschen** zeigt vor der Bestätigung eine Übersicht nach Auftragsart und gilt für alle Seiten. Ein Sammelauftrag kann mehrere Videos umfassen.

Laufende Aufträge bleiben aktiv und können weitere Aufträge erzeugen. Neu hinzugekommene Aufträge nach der Vorschau bleiben erhalten. Ein späterer Ordnerimport mit automatischer Analyse kann gelöschte Aufträge erneut anlegen. Wird ein Upload-Import entfernt, bleibt die Datei auf dem NAS und lässt sich durch erneutes Einlesen importieren.

**Aus Verlauf entfernen** blendet den Eintrag für den Mandanten aus. Fertige Analysen, Kapitel und Transkripte bleiben in der Videoansicht verfügbar.

## Videoübersicht und Analyse

Die Titelbilder zeigen die Laufzeit in Minuten und Sekunden, die gespeicherte Pixelauflösung, den Analysestatus der aktuellen Dateiversion und den Dynamikumfang. FFprobe liest die erste Videospur. PQ, HLG und Dolby Vision gelten als HDR. Bei fehlender oder unklarer Kennzeichnung erscheint „HDR ?“. Beim Update gibt der Migrationsdienst fehlende Metadaten an den Medien-Worker. Er ergänzt sie im Hintergrund, ohne eine KI-Analyse auszulösen.

Bei Einzelvideos, in der Übersicht, beim Upload und beim Ordnerimport stehen das Modell WeMM-Video-35B-A3B Q4_K_M und zwei Prompts zur Wahl.

- **Urlaub & Schnitt · Deutsch** ist voreingestellt. Titel, Beschreibungen und Tags sind auf Deutsch angefordert. Der Prompt berücksichtigt Reiseetappen, Handlungswechsel, Kamerabewegungen, Originalton und mögliche Schnittstellen.
- **Allgemein · Englisch** verwendet den bisherigen Kapitelprompt.

**Alle … analysieren** erfasst die aktuelle Trefferliste über alle Seiten. Ohne Filter umfasst sie alle verfügbaren Videos des Mandanten. Der Medien-Worker verteilt die Aufträge in Gruppen von bis zu 200 Videos. Bei manueller Auswahl werden auch fertige Analysen neu erstellt. Alte Ergebnisse bleiben bis zur erfolgreichen Veröffentlichung sichtbar. Wartende und laufende Aufträge behalten ihre ursprüngliche Auswahl. Beim automatischen Import werden fertige Analysen übersprungen.

Für deutsche Kapitel und ein Transkript bei älteren Videos nach dem Update den deutschen Prompt wählen und die Analyse erneut starten. Die Szenengrenzen sind bei 2 Bildern pro Sekunde Anhaltspunkte für den Schnitt und können von Bildwechseln abweichen.

## Analyseversionen vergleichen und aktivieren

In der Videoansicht listet **Analyseversion** die abgeschlossenen Analysen der aktuellen Dateiversion mit Datum, Modell und Prompt auf. Unter **Vergleichen mit** eine zweite Version auswählen und **Anzeigen** drücken. Die Wiedergabe markiert in beiden Listen das Kapitel an der aktuellen Abspielposition, auch bei unterschiedlichen Schnittgrenzen. Die Zeitmarken beider Listen steuern denselben Player.

Neben den Beschreibungen und Tags sind die Kapitelgrenzen, die Anzahl der Kapitel und, soweit gespeichert, die Modelllaufzeit, der genaue Prompt und die Sprachtranskripte sichtbar. Die Transkription erfolgt separat mit Whisper. Unterschiede im Transkript sagen daher wenig über die Qualität des Videomodells aus.

Ansehen und Vergleichen sind für alle Mitglieder möglich. **Als aktiv festlegen** wechselt mit Bearbeitungsrechten die Standardansicht und die Szenensuche für den ganzen Mandanten. Der Wechsel löscht keine Ergebnisse und startet keine KI-Analyse. Fehlende Kapitelbilder kann der Medien-Worker nachliefern. Eine später erfolgreich abgeschlossene Neuanalyse wird automatisch aktiv. Nach einem Austausch der Videodatei bleiben die früheren Ergebnisse gespeichert, gehören aber zur alten Dateiversion.

## HDR-Farben für Vorschaubilder und Wiedergabe

Der Docker-Dienst `media` wandelt PQ und HLG mit FFmpeg in einen für SDR-Bildschirme geeigneten Helligkeits- und Farbbereich um. Das Möbius-Tone-Mapping verwendet 1.000 Nits als Referenz für die Spitzlichter. Titelbilder und Szenenbilder werden als sRGB-JPEG gespeichert. Bei Dolby Vision wird nur eine kompatible PQ- oder HLG-Basisspur verarbeitet. Dynamische Dolby-Vision-Metadaten werden nicht ausgewertet. Für SDR und unbekannte Kennzeichnungen bleibt die bisherige Darstellung erhalten.

Nach dem Docker-Update erneuert der Medien-Worker bestehende HDR-Titelbilder und veröffentlichte Kapitelbilder im Hintergrund. Bei großen Beständen kann das einige Zeit dauern. Das NAS muss lesbar sein. Eine neue Szenenanalyse ist dafür nicht erforderlich.

Im Videoplayer bleibt das Original voreingestellt. Mitglieder mit Bearbeitungsrechten können bei unterstützten HDR-Videos **SDR-Vorschau erstellen** wählen. Über **Status prüfen** lässt sich nach Abschluss die Kopie öffnen. **Original** und **SDR-Vorschau** wechseln die Quelle an der aktuellen Abspielposition. Die Konvertierung läuft im Medien-Worker und kann andere Medienaufträge verzögern. Pro gewählter Dateiversion bleibt eine zusätzliche MP4-Datei im Volume `vorschauen` gespeichert (maximal 1280 × 720, H.264, BT.709, erste Tonspur als AAC). Die Quelldatei bleibt unverändert.

## Szenenbilder

Bei unterschiedlichen Benutzer-IDs für `web` und `media` müssen beide Dienste dieselbe Gruppe für das Volume `vorschauen` verwenden. Der Medien-Worker speichert JPEGs mit Modus `0640`. Bei älteren Bildern mit Modus `0600` stellt **Fehlende Szenenbilder erstellen** das Gruppenleserecht wieder her. Für Titelbilder den Bestand erneut einlesen.

Sobald Kapitel gespeichert oder importiert sind, erstellt der Docker-Dienst `media` mit FFmpeg je ein JPEG aus der Kapitelmitte. Der Auftrag kann hinter einem laufenden Ordnerimport warten. Die Web-App liest die fertigen Bilder aus dem Volume `vorschauen`. MEISSA wird dafür nicht benötigt.

Bei fehlenden Bildern unter **Aufträge** am betreffenden Bestand **Fehlende Szenenbilder erstellen** wählen. Der Medien-Worker prüft die veröffentlichten Kapitel verfügbarer Videos und ergänzt fehlende oder leere Dateien. Er benötigt dafür nur die gespeicherten Kapitel und die Originalvideos. Bellatrix kann ausgeschaltet bleiben. **Aktualisieren** zeigt nach Abschluss die Zahl der erstellten Bilder und Fehler. Danach die Szenenseite neu laden. Bei Fehlern mit `docker compose logs --tail=100 media` das Protokoll prüfen.

## Video-Uploads

`UPLOAD_SUBDIR` in `.env` legt den beschreibbaren Bereich unter `VIDEO_DIR` fest. Für Uploads in alle eingerichteten Bestände setzt du `UPLOAD_SUBDIR=.`. Mit `UPLOAD_SUBDIR=Urlaub` beschränkst du Uploads auf den Ordner `Urlaub` und seine Unterordner. Der Standardwert `_uploads` unterstützt bisher eingerichtete Upload-Bestände.

Der gewählte Ordner muss auf dem NAS existieren. Die Container-UID `10001` braucht Schreibzugriff in den Zielordnern und Bellatrix Lesezugriff. Den Stack mit der Upload-Erweiterung starten:

```sh
docker compose -f compose.yaml -f compose.uploads.yaml up -d --build
```

Bei weiteren Starts und Updates beide Compose-Dateien angeben. In der Videothek auf **Videos hochladen** klicken, den Zielbestand wählen und eine oder mehrere Videodateien auswählen. Die App setzt für Videodateien kein Größenlimit. Sie speichert die Dateien direkt im NAS-Ordner des Bestands. Bei einem bereits vorhandenen Dateinamen erhält die neue Datei einen Zusatz, etwa `Urlaub (2).mp4`. Der Medien-Worker importiert die gespeicherten Videos und erstellt die Titelbilder. Nach erfolgreichem Import stellt er jedes hochgeladene Video automatisch in die Warteschlange für die Szenenanalyse. Unter **Aufträge** ist der Status sichtbar. Ist Bellatrix offline, wartet der Auftrag bis zum nächsten Worker-Start.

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

`VIDEOS_ROOT` muss dieselben Unterordner wie `VIDEO_DIR` auf dem Home-Server enthalten. `OMNI_STAGE_ROOT` ist optional und hält pro Auftrag eine temporäre lokale Kopie. Der Medien-Worker auf dem Home-Server erzeugt die Kapitelbilder anhand der von Bellatrix ermittelten Zeitmarken.

Für die erste Version gelten die Kontextgrenzen des vorhandenen WeMM-Adapters. Bei 320 px und 2 FPS liegt die Grenze je nach Clip ungefähr bei 34 Minuten. Die Kapitel können später über die gespeicherte Originaldateiversion und Zeitmarken als Grundlage für eine Schnittliste dienen.

## Sprachtranskript auf Bellatrix

Beim Update den Bellatrix-Worker beenden, auf beiden Rechnern denselben Code beziehen und die Docker-Dienste wie oben neu bauen. In der bestehenden Bellatrix-Umgebung vor dem Neustart die Abhängigkeiten aktualisieren.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-worker.txt
.\BELLATRIX-szenen.bat
```

Beim Start zeigt das Fenster **Bellatrix v2** und bei erfolgreichem Modelltest **Whisper bereit.** Neue Aufträge nutzen die Warteschlange `omni_v2`, damit ältere Worker sie nicht mit einem fest eingebauten englischen Prompt ausführen. Die aktualisierte Batchdatei bedient auch den bisherigen Rückstand in `omni`. Alte Worker vor dem Update schließen. Bei einem manuellen Worker-Start beide Warteschlangen mit `--queues omni_v2,omni` angeben.

Für bisher englische Kapitel das Video mit **Urlaub & Schnitt · Deutsch** erneut analysieren. Der deutsche Prompt verwendet deutsche Feldnamen und einen deutschen Korrekturversuch. Eine Prüfung auf typische englische Wörter in Beschreibungen kann klare Sprachabweichungen erkennen. Bei wiederholtem Fehler bleibt die letzte erfolgreiche Analyse aktiv. Die Prüfung ist keine Übersetzung und kann einzelne Fremdwörter oder kurze englische Passagen übersehen.

Bei fehlendem oder fehlgeschlagenem Transkript unter **Sprachtranskript → Nur Transkript erstellen** die Tonspur für die gewählte Analyse nachverarbeiten. Das Ergebnis ergänzt diese Version. Kapitel und aktive Auswahl bleiben erhalten. Die Anzeige nach Abschluss aktualisieren.

Nach der Kapitelanalyse verarbeitet faster-whisper die vollständige erste Tonspur lokal auf der CPU. Das mehrsprachige Modell `small` wird bei der ersten Nutzung von Hugging Face geladen. Für Offline-Betrieb vor dem Start `ASR_MODEL` auf ein lokales mehrsprachiges CTranslate2-Modell setzen. Der Worker braucht Zugriff auf FFmpeg. Es wird keine Tonspur an einen Transkriptionsdienst übertragen.

Die Videoansicht zeigt die erkannten Passagen in Originalsprache mit Start, Ende und geschätztem Sprachkürzel. Ein Klick springt zur Stelle im Video. Bei sehr kurzen oder unsicheren Passagen wird die erkannte Hauptsprache verwendet. Hintergrundmusik, Wind, überlappende Stimmen und Sprachwechsel können zu Fehlern oder Auslassungen führen. Bei einem Fehler bleiben die neuen Kapitel verfügbar und der Auftrag weist auf das fehlende Transkript hin.

### Optionale Sprecherunterscheidung

Für anonyme Sprecherlabels das Modell [pyannote Community-1](https://huggingface.co/pyannote/speaker-diarization-community-1) nach Zustimmung zu seinen Nutzungsbedingungen vollständig lokal bereitstellen. Auf Bellatrix zusätzlich die zu PyTorch und TorchCodec passenden FFmpeg-Bibliotheken installieren. In derselben PowerShell vor dem Start des Workers ausführen:

```powershell
.\.venv\Scripts\python.exe -m pip install "pyannote.audio==4.2.0"
$env:DIARIZATION_MODEL = "D:\Modelle\speaker-diarization-community-1"
```

Pro Passage wird die Stimme mit der größten zeitlichen Überschneidung angezeigt. „Sprecher 1“ gilt nur innerhalb des Videos. Ohne diese Einstellung bleibt das Transkript ohne Sprecherlabels.

## Vorhandene v1-Ergebnisse übernehmen

Zuerst unter **Aufträge** die Option **Ohne automatische Szenenanalyse** aktivieren und den Zielbestand in v2 einlesen. Vorhandene Analyseaufträge blockieren die Übernahme für die jeweilige Dateiversion. Die Bestands-ID liefert `provision_library`. `LEGACY_DB_URL` im aufrufenden Prozess bereitstellen. Die alte Datenbank ist aus dem Migrationscontainer erreichbar und wird nur gelesen. Zuerst einen Testlauf durchführen:

```sh
docker compose run --rm -e LEGACY_DB_URL migrate python manage.py import_legacy \
  --collection <bestands-id> --legacy-prefix 'F:/Videos/Urlaub' --dry-run
```

Bei alten relativen Pfaden den damaligen Bestandspfad oder ein leeres Präfix angeben. Ohne `--dry-run` übernimmt der Befehl passende Bewertungen und Omni-Kapitel mit übereinstimmender Dateiversion. Die Vorschauen werden im Docker-Volume erzeugt.

## Bestehenden Vorschauordner übernehmen

Wenn eine frühere Dash-App-2-Installation bereits Vorschauen erzeugt hat, den bisherigen Wert von `PREVIEW_DIR` einmal als `alter_vorschauordner` einsetzen. Der folgende Aufruf kopiert vorhandene Dateien ins Volume und behält dort eventuell bereits vorhandene Vorschauen bei.

```sh
alter_vorschauordner=/pfad/zum/bisherigen/vorschauordner
docker compose stop web media
docker compose run --build --rm --no-deps --user 0:0 \
  --volume "$alter_vorschauordner:/alt:ro" media \
  sh -c 'cp -an /alt/. /previews/ && chown -R dash2:dash2 /previews'
docker compose up -d --build
```

`PREVIEW_DIR` kann bei diesem Update aus `.env` entfernt werden.

## Prüfung und Updates

```sh
docker compose ps -a
docker compose logs --tail=80 web media
docker compose up -d --build
```

Den PostgreSQL-Bestand regelmäßig per `pg_dump` sichern. Das Volume `vorschauen` bleibt beim Neuerstellen der Container erhalten.
