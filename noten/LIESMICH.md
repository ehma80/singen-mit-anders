Hier kommen die **verschlüsselten** Noten hin (`*.pdf.enc`), erzeugt über die Seite mit `#chorleitung`.
Keine unverschlüsselten PDFs hochladen – das Repository ist öffentlich.

Fertige Liedtexte für den Texttrainer des Musiktrainers: `*.liedtext.json.pkenc` (mit dem öffentlichen Schlüssel der Seite verschlüsselt). Daraus und aus den Texten aller Stücke baut die Automatik `texte.json.bin` (mit dem Chor-Passwort verschlüsselt).

Aufnahmen zum Anhören im Musiktrainer: `<Liedname>.mp3.enc` (über `#chorleitung` verschlüsselt) oder `.mp3.pkenc`. Der Name muss zum Lied passen (z. B. `Paradise.mp3.enc`). Die Automatik legt sie verschlüsselt unter `aufnahmen/` ab.
