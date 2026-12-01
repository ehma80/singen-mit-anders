# Noten von Lehrkräften (Musiktrainer)

Hier legt der Upload-Weiterleiter die Noten ab, die Lehrkräfte im Musiktrainer (musik.grammarbox.de → „Für Lehrkräfte“) hochladen:
`eingang/<kürzel>/<zeit>-<zufall>.lkenc`

- Die Dateien sind mit dem öffentlichen Schlüssel der Lieder-Seite verschlüsselt. Nur die GitHub Action kann sie öffnen (mit `CHOR_PASSWORT`).
- Die Action „Lehrkräfte-Noten“ (`.github/workflows/lehrkraefte.yml`) macht daraus Übungsmelodien und veröffentlicht sie pro Klasse verschlüsselt unter `lk/` im Branch `site`.
- Ein Stück entfernen: die `.lkenc`-Datei löschen (oder die Lehrkraft löscht es in der App).
- Eine Lehrkraft sperren: ihr Kürzel beim Weiterleiter unter `LK_GESPERRT` eintragen und ihren Ordner hier löschen.
