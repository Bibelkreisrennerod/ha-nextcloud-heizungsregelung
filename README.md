# Nextcloud Raumbelegung

Integration für Home Assistant: liest Raumbuchungen aus Nextcloud-Kalendern und
stellt je Raum einen Sensor „Heizbedarf“ bereit. Gedacht für die
kalenderbasierte Steuerung von Heizungsthermostaten.

Ein Raum gilt als gebucht, wenn er im Termin als Ressource eingetragen ist
(Nextcloud: Termin > Ressourcen). Technisch ist das ein Teilnehmer vom Typ
Raum (`CUTYPE=ROOM`). Die eingebaute CalDAV-Integration von Home Assistant
gibt diese Information nicht weiter, deshalb fragt diese Integration
Nextcloud direkt ab.

> Stand: Version 0.10.5. Modell, Lernen und Planung sind mit Simulationen
> getestet, der Betrieb mit echten Thermostaten steht noch aus.

## Was die Steuerung macht

- **Physikalisches Modell:** Je Raum vier gelernte Größen: Auskühlrate
  (Wärmeverlust, K/h je Kelvin Unterschied nach außen), maximale
  Aufheizrate (K/h bei offenen Ventilen und vollem Puffer),
  Leistungsbedarf (Anteil der Kessel-Dauerleistung bei offenen Ventilen)
  und Totzeit (wie lange es nach dem Öffnen der Ventile dauert, bis die
  Wärme am Temperaturfühler ankommt) und **Trägheit der Heizkörper** (Wasser
  und Stahl speichern Wärme: sie kommt verzögert an und wirkt nach dem
  Schließen nach; beim Boost im Saal am 20.11.2026 gemessen: 10 min Totzeit,
  35 min Trägheit, die Temperatur stieg noch eine Stunde nach dem Schließen).
  Dazu je Raum die **Ventilkennlinie**: wie weit die Homematic-Thermostate
  beim Aufheizen öffnen, abhängig davon, wie weit der Raum unter dem
  Sollwert liegt. Gemessen öffnen sie nie ganz (Saal höchstens 48 %,
  Nebenraum (groß) 83 %) und drosseln schon 2–3 K vor dem Ziel. Die
  Kennlinie wird aus den gemeldeten Ventilstellungen gelernt und im
  Attribut des Sensors „Ventilstellung“ angezeigt. Aufheizrate und
  Leistungsbedarf gelten je 100 % Ventilstellung; die Schwellen für „Ventil
  offen“ beziehen sich auf die Höchstöffnung des Raums. Weil die
  Thermostate einen I-Anteil haben, hält das Modell einen Raum am Sollwert
  mit genau der Öffnung, die er dort braucht.
  Für die Anlage: Kessel-Dauerleistung, Anlaufzeit und nutzbare
  Pufferreserve. Zieht ein Raum mehr als der Kessel liefert (der Saal), deckt
  der Puffer die Lücke, bis er leer ist; danach teilen sich alle offenen
  Räume die Kesselleistung und heizen langsamer.
- **Planen:** Alle Räume werden zusammen simuliert, mit der Wetterprognose,
  in 10-Minuten-Schritten bis zur spätesten Frist (höchstens 24 Stunden).
  Jeder Raum beginnt so spät wie möglich und ist 15 Minuten vor
  Terminbeginn warm (Komforttemperatur minus 0,5 K). Heizen andere Räume
  gleichzeitig, verlängert sich die Vorheizzeit entsprechend. Reicht die Zeit
  nicht für alle, entscheidet die Priorität. Wo es Energie spart, gibt es eine
  Vorstufe: früh auf einen Zwischen-Sollwert (Komfort minus 3 K), spät auf
  Komfort. Räume ohne Termin werden während knapper Phasen 2 K unter die
  Absenkung gesetzt, damit ihre Ventile den aufheizenden Räumen keinen
  Vorlauf wegnehmen.
- **Sparsam rechnen:** Ein fertiger Plan bleibt, solange er aufgeht. Alle
  10 Minuten prüft ein einziger Simulationslauf das; neu geplant wird nur bei
  geänderten Terminen oder Einstellungen, neuen gelernten Werten, spätestens
  nach 3 Stunden, oder wenn ein Raum zu spät käme.
- **Lernen:** Alle 5 Minuten ein Messpunkt (Raumtemperatur, Ventilstellung,
  Außentemperatur, Kesselleistung, Vorlauf falls ein eigener Sensor gewählt
  ist). Auskühlphasen ergeben den Wärmeverlust, Heizphasen Aufheizrate,
  Leistungsbedarf und Pufferreserve. Ein
  Sicherheitszuschlag passt sich so an, dass rund 95 % der Termine pünktlich
  warm sind (Start 25 %). Gelernt wird auch bei ausgeschalteter Automatik,
  dann aus dem Homematic-Profil.
- **Lernen aus der Historie:** Beim ersten Start liest die Integration die
  vom Recorder gespeicherten Raumtemperaturen, Sollwerte und Ventilstellungen
  (meist die letzten 10 Tage) und lernt daraus, statt bei null anzufangen.
  Der Dienst `nextcloud_raumbelegung.aus_historie_lernen` wiederholt das und
  verwirft dabei die bisher gelernten Werte.
- **Gemeinsame Anpassung (ab 0.4):** Einmal am Tag, in einer Ruhephase,
  passt die Integration alle Werte gemeinsam an die neuen Messpunkte an:
  Auskühlrate, Aufheizrate, Totzeit, Trägheit und Leistungsbedarf je Raum
  sowie die Pufferreserve. Gesucht werden die Werte, mit denen das Modell die
  gemessenen Verläufe 30, 60 und 120 Minuten voraus am besten nachrechnet
  (Systemidentifikation mit Grey-Box-Modell, Levenberg-Marquardt). Das
  Ergebnis der letzten Anpassung geht als Vorwissen ein und verliert je Tag
  an Gewicht (Halbwertszeit etwa 12 Tage); feste Werte gibt es nicht, nur
  Startwerte, die Messungen überstimmen. Aus der Krümmung der Fehlerfläche
  (Fisher-Information) folgt die Unsicherheit jedes Werts; sie steht als
  Attribut an den Sensoren und bestimmt den Sicherheitszuschlag
  (95 % der Aufheizdauern). Die Rechnung läuft im Hintergrund und dauert
  für einen Tag unter einer Sekunde.
- **0.10.5:** „Heizbedarf“ zeigt „Heizen“, sobald die Steuerung mindestens 2 °C über der
  Absenktemperatur vorgibt (oder 1 °C unter der Komforttemperatur, falls das niedriger
  ist). Bisher fehlte die Anzeige, wenn ein Kalibrierlauf oder eine
  Regel unter der Komforttemperatur blieb.
- **0.10.4:** „Neu konfigurieren“ kann auch das Konto wechseln (andere Nextcloud oder
  anderer Benutzer). Gelernte Werte, Einstellungen und Messpunkte bleiben erhalten.
- **0.10.3: Laufdauer und Pünktlichkeit**
  - Bei jeder Anpassung spielt die Steuerung die letzten gemessenen Aufheizphasen im
    Modell nach (`replay.py`) und lernt daraus, wie viel Wärme die Räume ziehen, wie
    lange der Puffer reicht und wie träge die Ventile öffnen. Damit rechnen Planung,
    Aufheizdauer und Testlauf-Empfehlung. Saal, je Lauf ohne ihn angepasst: 190, 445 und
    125 min, gemessen 150, 445 und 135 min, bisher 75, 930 und 85 min (Dezember 2026).
  - Dauerten Aufheizphasen eines Raums länger als im Modell, steigt sein
    Sicherheitsfaktor entsprechend (90-%-Quantil, höchstens 2).
  - Vergleich je Phase: Attribut `nachgespielte_aufheizphasen` der „Modellanpassung“.
  - Die Testlauf-Empfehlung rechnet ab den jetzigen Temperaturen statt ab 14 °C und
    prüft auch „alle außer einem Raum“ für jeden Raum.
- **0.10.2:** Planung, Aufheizdauer und Testlauf-Empfehlung rechnen mit der gemessenen
  Volllast des Kessels statt mit der Nennleistung (95-%-Quantil bei laufendem Kessel,
  ab 6 h Messung; Dezember 2026: 75 %, nie mehr). Der Lauf vom 28./29.12. dauerte
  7,4 h, geschätzt waren mit 100 % 2,9 h, mit 75 % 10,8 h.
- **0.10.1:** Nach einem Update mit neuem Modell bricht der Steuerungstakt nicht mehr
  ab, bis neu gelernt ist (28.12.2026: zwei Takte). Beim Lernen aus der Historie
  gilt ein Ventil, das über 12 h nichts Neues gemeldet hat, als unbekannt statt als
  geschätzt offen; die Ruhezeit vor einem Kalibrierlauf läuft dadurch weiter.
- **Ab 0.10.0: Heizkörper als Wärmespeicher, Fühler am Heizkörper**
  - **Heizkörper:** Bei offenem Ventil ist ein Heizkörper in Minuten heiß,
    abgesperrt wirkt er ein bis zwei Stunden nach. Bisher rechnete das Modell in
    beiden Richtungen mit derselben Trägheit.
  - **Fühler:** Ein Thermostat am Heizkörper misst dessen Wärme mit. Das Modell
    lernt je Raum, wie viel (`fuehler_mehr_bei_voller_waerme_k`), und schätzt die
    Raumluft (`raumluft_geschaetzt` an der Raumtemperatur). Nebenraum (groß),
    19.12.2026: Anzeige 23 °C, nachgerechnet etwa 16 °C im Raum. Sollwerte und
    „warm“ beziehen sich weiter auf die Anzeige; genau misst nur ein Fühler
    abseits des Heizkörpers.
  - **Knappe Wärme:** Was dem Puffer fehlt, teilt sich die Kesselleistung auf
    die offenen Heizkörper auf. Bisher zählte nur der Speicherfühler.
  - **Genauigkeit:** Messungen 18.–28.12.2026, 2 h voraus, geprüft an Tagen, die
    nicht in der Anpassung waren, Mittel der sechs Räume: beim Heizen 1,85 → 0,66 K
    (in jedem Raum besser), ohne Heizen 0,42 → 0,32 K. Nebenraum (klein) (0,86 K),
    Sonntagsschulraum (0,80 K) und Vorraum Küche 2 (1,21 K) liegen beim Heizen noch
    über der Grenze von 0,75 K.
  - **Ehrlicher Vorhersagefehler:** Vor jeder Anpassung (alle 12 h) sagt das
    bisherige Modell die Stunden seit der letzten voraus, die es noch nicht kennt.
    Angezeigt wird das Mittel der letzten 14 Tage je Raum, danach richtet sich auch
    „kalibriert“. Bis 0.9.4 kam der Fehler aus denselben Tagen wie das Gelernte und
    war zu günstig. Startwert nach dem Update: eine eigene Anpassung ohne die
    letzten 3 Tage, geprüft an diesen. Gibt es für einen Raum noch zu wenige
    unbekannte Stunden, gilt der alte Wert (Attribut `geprueft_beim_heizen`).
  - **Empfohlener Testlauf:** Ein simulierter Lauf wird jetzt ausgewertet wie ein
    gemessener. Wiederholungen sahen vorher viel lohnender aus, als sie waren;
    Läufe, die laut Modell nach 24 h nicht alle Räume warm haben, stehen am Ende.
  - **Einmal neu lernen:** Nach dem Update rechnet die Steuerung beim ersten Start
    alle Werte aus Recorder und Messpunkt-Archiv neu.
- **Ab 0.9.0: Störungsmeldung, Luft und Wände, gemessener Puffer**
  - **Sensor „Störung“** (Gerät Heizungssteuerung): an, sobald die Steuerung
    nicht wie vorgesehen arbeiten kann. Gründe im Attribut `gruende`: Kalender
    länger als 30 min nicht lesbar, Thermostat länger als 30 min nicht
    erreichbar, Befehle kommen länger als 15 min nicht an, Thermostat
    übernimmt den Sollwert nicht (45 min), Fehler in einem Raum oder im
    Rechentakt (10 min). Bei ausgeschalteter Automatik zählt der Kalender
    trotzdem, das Ausschalten selbst nicht. Beispiel für eine E-Mail: siehe
    „E-Mail bei Störung“.
  - **Zwei Wärmespeicher je Raum:** Die Luft wird schnell warm, Wände und
    Möbel langsam. Bisher gab es nur eine Temperatur je Raum; das schnelle
    Abkühlen nach dem Heizen passte dann nicht zum langsamen über Nacht. Neu
    gelernt je Raum: Übergang Luft–Wände und Verhältnis der Speicher.
  - **Gemessener Pufferstand:** Der Sensor „Warmwasser“ aus StokerCloud fällt
    beim Heizen in etwa einer Stunde von 57 auf 25 °C, danach werden die Räume
    trotz offener Ventile kaum wärmer. Das Modell rechnet jetzt mit diesem
    Wert und lernt je Raum, wie viel Wärme bei leerem Puffer noch ankommt.
  - **Geprüft an den Messdaten der Gemeinde (Stand 22.12.2026):** In der
    laufenden Anlage sank der Fehler 2 h voraus im Mittel von fünf Räumen ohne
    Heizen von 0,48 auf 0,40 K und beim Heizen von 0,75 auf 0,72 K (Küche
    0,72 → 0,52, Vorraum Küche 2 0,96 → 0,85, Saal 0,46 → 0,51, Nebenraum
    (klein) 0,83 → 0,93). In einem vereinfachten Vergleich an Tagen, die nicht
    in die Anpassung eingingen: ohne Heizen 0,48 → 0,37 K, Saal beim Heizen
    1,20 → 0,68 K, Küche beim Heizen schlechter (1,63 → 2,86 K). Die kleinen
    Räume haben erst 2–3 Heizvorgänge, ihre Werte beim Heizen sind noch nicht
    belastbar. Grenzen für „kalibriert“ unverändert.
  - **Ausfallsicherer:** Kein Aufruf kann den Rechentakt mehr anhalten
    (30 s Zeitlimit), ein Fehler in einem Raum hält die anderen nicht auf, eine
    fehlgeschlagene Rückgabe an das Homematic-Profil wird wiederholt, eine
    veraltete Wetterprognose wird nicht fortgeschrieben, Schalter und
    Zieltemperaturen haben einen eigenen Speicher (Home Assistant vergisst sie
    sonst nach 7 Tagen ohne die Integration).
  - Nach dem Update lernt die Steuerung einmal neu.
- **Ab 0.8.0: Betrieb ohne Kalender, Fühlerwechsel**
  - **Ohne Nextcloud** startet die Integration trotzdem: mit dem letzten
    gespeicherten Stand der Termine, sonst mit den bekannten Räumen. Messen,
    Lernen, Anzeigen und Kalibrierläufe laufen weiter, nur die Steuerung
    pausiert, wenn es keinen brauchbaren Kalenderstand gibt (siehe Verhalten).
  - **Fühlerwechsel:** Kommt in einem Raum ein Wandthermostat dazu, misst ab
    dann ein anderer Fühler. Die Steuerung erkennt das aus Homematic IP. Ein
    Fühler am Heizkörper zeigt beim Heizen dessen Wärme mit an (Nebenraum
    (groß), 11. bis 21.12.2026: bis etwa 10 K; Saal mit Wandthermostat: keine).
    Alte Messwerte zählen deshalb getrennt: Ruhephasen immer, Heizvorgänge
    umgerechnet (alt = Raum + Anteil × Wärmeabgabe), sobald der neue Fühler
    3 h Heizen gemessen hat und das Umrechnen neue Messwerte besser vorhersagt.
    Der Offset wird nur innerhalb desselben Fühlers umgerechnet. Welches
    Verfahren gilt, zeigt „Modellanpassung“, Attribut `raeume`, `fuehlerwechsel`.
    Die ersten 2 h nach dem Einbau zählen nicht (Handwärme).
  - Nach dem Update einmal neu lernen; das füllt auch Lücken im Archiv aus dem
    Recorder.
- **Ab 0.7.5: Kennlinie mit Sättigung und gamma**
  - Nach 0.7.3/0.7.4 lagen Nebenraum (groß), Nebenraum (klein) und Vorraum
    Küche 2 beim Heizen weiter von „kalibriert“ entfernt als vorher: Sie
    heizen eher proportional oder stärker als proportional, was die reine
    Sättigung nicht abbilden kann (Nebenraum (klein) an der Obergrenze).
    Jetzt gilt ((1 − e^(−u/s)) / (1 − e^(−1/s)))^gamma: großes s ergibt die
    Potenz bis 0.7.2, kleines s die Sättigung. Die Anpassung wählt je Raum.
    Nach dem Update einmal neu lernen.
- **Ab 0.7.4: Vorwissen passend zur Kennlinie**
  - Die Startwerte für Aufheizrate b und Leistungsbedarf w galten je Einheit
    Ventilstellung (proportional). Mit der sättigenden Kennlinie werden sie
    so umgerechnet, dass an der Höchstöffnung dieselbe Leistung herauskommt
    (Saal mit 48 % Höchstöffnung bekam sonst doppelten Bedarf im Vorwissen;
    nach dem Update auf 0.7.3 waren dadurch mehrere Räume weiter von
    „kalibriert“ entfernt). Nach dem Update einmal neu lernen.
- **Ab 0.7.3: Sättigende Ventilkennlinie, Kalibrierläufe**
  - **Ventilstellung → Wärme:** Die Recorder-Daten vom 2. bis 12.12.2026
    zeigen, dass die Heizkörper fast die volle Wärme abgeben, sobald das
    Ventil wenige Prozent offen ist (Küche am 11.12.: Ventil öffnet in 3 h
    von 23 auf 74 %, die Temperatur steigt dabei immer langsamer). Statt
    Öffnung hoch gamma (ab 0,3) gilt jetzt je Raum
    (1 − e^(−u/s)) / (1 − e^(−1/s)) mit gelernter Sättigung s: klein heißt
    „schon wenig offen heizt fast voll“, ab etwa 1 proportional. Geprüft an
    Tagen, die nicht in die Anpassung eingingen: Fehler beim Heizen 2 h voraus
    etwa 13 % kleiner (1,95 statt 2,24 K über alle Räume), ohne Heizen gleich.
    Attribut `ventil_saettigung` der „Modellanpassung“ statt `ventil_waerme_gamma`.
  - **Geteilte Kalibrierläufe:** Dauert ein Lauf länger als 8 h oder sind die
    Ventile zwischendurch 30 min fast zu, wird er in zwei Heizphasen
    ausgewertet. Die zweite galt bisher fälschlich als „Puffer voll“; jetzt
    nur nach 90 min Ruhe.
  - **Kalibrierlauf vor einem Termin:** Die Prüfung auf gebuchte Räume reicht
    jetzt über das späteste Laufende hinaus um die Aufheizdauer danach (mit
    Sicherheitszuschlag, höchstens 12 h). Ein Lauf in der Nacht vor dem
    Gottesdienst wird also abgelehnt.
  - **Lernen aus der Historie:** Abgeschlossene Kalibrierläufe werden
    gespeichert und beim Lernen aus der Historie wieder als Kalibrierlauf
    gewertet (dreifaches Gewicht).
  - **Einmal neu lernen:** Nach dem Update lernt die Steuerung beim ersten
    Start neu aus Recorder-Historie und Messpunkt-Archiv.
- **Ab 0.7.2: „Kalibriert“ nachvollziehbar**
  - Der Sensor „Vorhersagefehler“ zeigt nur den Fehler **beim Heizen**.
    Für „kalibriert“ zählen aber zwei Fehler: ohne Heizen unter 0,5 K
    **und** beim Heizen unter 0,75 K. Deshalb konnte ein Raum mit 0,73 K
    kalibriert sein und einer mit 0,56 K nicht.
  - Der Binärsensor „Modell kalibriert“ hat jetzt die Attribute
    `fehler_ohne_heizen`, `fehler_beim_heizen`, `grenze_ohne_heizen`,
    `grenze_beim_heizen` und `fehlt_noch` (Liste der nicht erfüllten
    Bedingungen, zum Beispiel „Fehler ohne Heizen 0,62 K (Grenze unter
    0,50 K)“; leer, wenn kalibriert).
- **Ab 0.7.1: Messpunkte über Monate**
  - **Eigenes Archiv:** Die Messpunkte (alle 5 min) bleiben bis zu 365 Tage
    erhalten, unabhängig vom Recorder (der meist nur 10 Tage hält). Sie
    stehen in `.storage/nextcloud_raumbelegung.<Eintrag>.messpunkte.gz`
    (ein Jahr etwa 2 MB, im Speicher gut 6 MB), werden alle 3 h und beim
    Beenden geschrieben und bleiben bei Modelländerungen und beim Dienst
    `aus_historie_lernen` erhalten; die Recorder-Historie füllt nur Lücken.
  - **Anpassungsfenster:** Einstellung „Anpassungsfenster“ (7–90 Tage,
    Standard 30) am Gerät Heizungssteuerung. Längere Fenster werden
    gleichmäßig ausgedünnt (je Raum höchstens 250 Vorhersagen mit und 250
    ohne Heizen), die Rechenzeit bleibt etwa gleich.
  - **Fenstervergleich:** Wöchentlich (und per Dienst
    `nextcloud_raumbelegung.fenster_vergleichen`) wird für 7, 14, 30, 60 und
    90 Tage – soweit Messpunkte da sind – ohne die letzten 3 Tage angepasst
    und an diesen 3 Tagen geprüft. Ergebnis im Attribut `fenstervergleich`
    der Modellanpassung; eine Benachrichtigung kommt beim Dienst immer,
    wöchentlich nur, wenn ein anderes Fenster deutlich genauer ist.
- **Ab 0.7 (Modell an den Messungen der Gemeinde geprüft, 22.11.–3.12.2026):**
  - **Anpassung über das ganze Fenster:** Jede gemeinsame Anpassung (alle
    12 h) rechnet über alle gespeicherten Messpunkte der letzten 10 Tage,
    mit festem physikalischem Vorwissen. Bis 0.6 sah jede Anpassung nur die
    Messpunkte seit der letzten und übernahm deren Ergebnis als Vorwissen;
    dieselben Messungen zählten so mehrfach, und Werte liefen davon
    (Küche 49 K/h, Vorraum Küche 2 mit 231 % der Kesselleistung).
  - **Leistungsbedarf nach Heizkörpern:** Aus Raumtemperaturen ist nur der
    gesamte Bedarf gut bestimmbar, nicht seine Aufteilung. Das Vorwissen
    teilt ihn nach Zahl der Heizkörper auf (Saal 5); mit den Messungen der
    Gemeinde erklärt das die Verläufe so gut wie frei angepasste Werte.
  - **„Kalibriert“ mit demselben Modell:** Die Prüfung rechnet alle 30
    bis 60 min 2 Stunden voraus, mit Nachbarräumen, Türen und dem
    Versorgungsanteil aus Puffer und gemessener Kesselleistung, genau wie die
    Anpassung. Bis 0.6 rechnete sie ohne Nachbarräume und mit dem
    Pufferstand der Steuerung und lag beim Heizen um mehrere Kelvin daneben
    (Nebenraum (groß) 6,2 K), obwohl das Modell selbst etwa 0,4 K traf.
    Kalibriert: unter 0,5 K ohne Heizen und 0,75 K beim Heizen (bei 3 bis
    6 K/h etwa 10 bis 15 min Zeitfehler). Räume, deren Heizkörper bei
    gleichzeitigem Heizen deutlich weniger Wärme bekommen (Nebenraum groß,
    Nachtlauf 2./3.12.: 4 h bei 100 % Ventil auf 17 °C), bleiben
    gegebenenfalls unkalibriert und werden mit Sicherheitszuschlag geplant.
  - **Sicherheitsfaktor unkalibriert mindestens 1,25:** Bis 0.6 galt die
    Untergrenze nur vor der ersten Anpassung; danach bestimmte allein die
    Unsicherheit der Werte den Zuschlag (Nebenraum (groß) 1,08 bei 6 K
    Vorhersagefehler). Jetzt plant die Steuerung jeden unkalibrierten Raum
    mit mindestens 1,25.
  - **Historie mit Kesselleistung:** Das Lernen aus der Historie liest auch
    die Kesselleistung (Sensor „Kessel Leistung“; „unbekannt“ zählt als
    Lücke).
  - **Seltener speichern:** Die gelernten Werte werden nach normalen
    Messpunkten höchstens alle 30 min geschrieben.
  - **Einmal neu lernen:** Nach dem Update verwirft die Steuerung beim
    ersten Start die alten Modellwerte und lernt neu aus der Recorder-Historie
    (Heizprotokolle und Sicherheitsfaktoren bleiben).
- **Ab 0.6:**
  - **Ventilstellung → Wärme je Raum (gamma):** Ein halb offenes Ventil gibt
    mehr als die halbe Wärme ab (Boost im Saal: etwa 0,8). Wärme = Öffnung
    hoch gamma, gelernt je Raum, Startwert 0,8.
  - **Nachbarräume:** Räume, die durch Türen verbunden sind (Option
    „Durch Türen verbundene Räume“, eine Gruppe je Zeile), tauschen Wärme aus.
    Die Anpassung lernt je Raum, wie stark (k in 1/h), und schätzt für jede
    halbe Stunde, ob die Türen der Gruppe offen oder zu waren (Viterbi,
    Wechsel kosten etwas, im Zweifel offen). Die Planung rechnet mit dem
    Anteil der Zeit, in der die Türen offen waren, und nutzt k nur, soweit die
    Messungen ihn sicher belegen (untere 95-%-Grenze). Voreingestellt für die
    Gemeinde: „Saal, Küche“ und „Nebenraum (groß), Nebenraum (klein),
    Ehemaliger Sonntagsschulraum, Vorraum Küche 2, Küche 2“.
  - **Keine Plausibilitätsgrenzen mehr (0.6.2):** Die Werte dürfen
    beschreiben, was die Thermostate messen, auch wenn der Fühler am
    Heizkörper sitzt und der Raum dadurch schneller warm „aussieht“. Es
    bleiben nur weite Rechengrenzen; ein Wert dort steht im Attribut
    `grenzen` der „Modellanpassung“.
  - **Temperatur-Offset der Thermostate (0.6.2):** Der in der Homematic-App
    eingestellte Offset (−3,5 bis +3,5 K) wird aus der Integration
    Homematic IP Cloud gelesen und mit jedem Messpunkt gespeichert. Wird er
    verstellt, rechnet die Anpassung die früheren Messpunkte auf den neuen
    Offset um, statt einen Temperatursprung zu lernen; das gilt auch für
    0,5-K-Schritte. Ab 0.6.3 ist der Offset ein eigener Sensor je Raum
    („Thermostat-Offset“, in K), damit der Recorder seinen Verlauf speichert;
    das Lernen aus der Historie rechnet die gemessenen Temperaturen damit um
    (vor 0.6.3 aus dem Attribut `thermostat_offset` der Raumtemperatur).
    Für Zeiten davor lässt sich der Verlauf mit dem Dienst
    `offset_nachtragen` eintragen (Raum, Liste aus Zeitpunkt und Offset);
    er gilt dort, wo der Recorder nichts hat.
    Leer, wenn die Integration ihn nicht hergibt; dann arbeitet die
    Steuerung wie bisher.
  - **Kesseldaten richtig gedeutet:** Die Kesseltemperatur aus StokerCloud
    ist kein Vorlauf (Puffer und Mischer liegen dazwischen; die Heizkreise
    laufen nicht über die Kesselsteuerung) und wird nicht mehr als Vorlauf
    verwendet; frühere so gespeicherte Werte werden verworfen. Die
    Kesselleistung (kW) geht als gemessene Energiezufuhr in den Puffer ein,
    in der Anpassung und in der Pufferreserve. Ein echter Vorlauf-Sensor kann
    weiterhin in den Optionen gewählt werden. Geprüft am 21.11.2026: Die
    StokerCloud der Anlage liefert neben Kesseltemperatur, Warmwasser und
    Leistung (kW und Prozent, `outputpct`) nur Wetter, Pelletverbrauch,
    Restsauerstoff und Einstellungen; Puffer-, Vorlauf- oder Rücklauffühler
    sind am Kessel nicht angeschlossen (Wetterführung aus, Mindest-Rücklauf 0).
  - **„Vorheizzeit Startwert“ entfällt:** Bis zur ersten Anpassung gilt
    intern 120 Minuten (14 → 21 °C allein bei 0 °C außen).
- **Empfohlener Testlauf:** Nach jeder Anpassung rechnet die Integration
  für mögliche Kalibrierläufe (jeder Raum allein, der größte Raum mit jedem
  anderen, alle außer dem größten, alle zusammen) aus, wie stark sie die
  Unsicherheit verkleinern würden, bei der kältesten Außentemperatur der
  nächsten 24 Stunden. Der beste steht im Sensor „Empfohlener Testlauf“.
- **Kalibriert:** Bei jeder Modellanpassung rechnet die Steuerung alle 30
  bis 60 Minuten 2 Stunden voraus und vergleicht mit der Messung, getrennt
  ohne und mit Heizen. Kalibriert ist ein Raum, wenn **beide** mittleren
  Fehler unter ihrer Grenze liegen: ohne Heizen unter 0,5 K (aus mindestens
  24 Vorhersagen), beim Heizen unter 0,75 K (aus mindestens 6). Was fehlt,
  steht im Attribut `fehlt_noch` des Sensors „Modell kalibriert“. Bis zur ersten
  gemeinsamen Anpassung plant sie mit mindestens 25 % Sicherheitszuschlag.
- **Kalibrierlauf:** Der Dienst `nextcloud_raumbelegung.kalibrierlauf` heizt
  an einem freien Tag einen oder mehrere Räume unter idealen Bedingungen auf
  (Puffer voll, andere Räume tiefer abgesenkt). Zwei Läufe reichen für den
  Anfang: der Saal allein, dann alle kleinen Räume zusammen. Er wartet, bis
  90 Minuten lang kein Raum aufgeheizt hat, und gibt die Räume danach zurück.
  Ein Neustart oder Ausfall bis etwa 5 Minuten unterbricht diese Ruhezeit nicht:
  Sie wird aus den gespeicherten Messpunkten fortgeführt.
  Eine Zeitgrenze gibt es nicht: Er läuft, bis alle Räume das Ziel erreicht
  haben. Vorher endet er nur, wenn der nächste Termin das Aufheizen braucht,
  über `kalibrierlauf_abbrechen` oder zur Uhrzeit
  `spaetestens` oder nach `hoechstens_stunden`, falls angegeben. Die Räume sind im
  Formular (Entwicklerwerkzeuge → Aktionen) zum Ankreuzen.
- **Kesseldaten (optional):** Mit dem StokerCloud-Anlagennamen (z. B.
  „nawatec“ aus `stokercloud.dk/dev/nawatec.html`) liest die Integration
  Kesseltemperatur, Warmwasser, Leistung und Status des NBE-Kessels, nur
  lesend und ohne Passwort, am eigenen Gerät „Kessel“. Werte, die älter als
  30 Minuten sind, werden ignoriert; liefert der Kessel länger als 2 Stunden
  keine Daten, gibt es eine Meldung. Der Status zeigt „heizt“, „in
  Bereitschaft“, „aus“ oder „Störung“; die Nummer von StokerCloud (z. B.
  `state_7`) steht im Attribut `code`.
- **Funkkontingent:** Sie sendet nur echte Änderungen, höchstens alle
  3 Minuten je Raum. Ist der Duty Cycle des Homematic Access Points über
  70 %, sendet sie nur noch Aufheiz-Befehle. Meldet der Access Point keinen
  Duty Cycle, gilt eine eigene Obergrenze von 30 Befehlen je Stunde.
  Kommt ein Befehl nicht an (z. B. kurze Cloud-Unterbrechung), wird er
  nach 3 Minuten wiederholt statt als Handverstellung gewertet.
- **Boost:** Während ein Thermostat im Boost läuft (Ventil fest offen, meist
  80 %), sendet die Steuerung nichts, und die Einzelschätzungen
  (Kennlinie, Heizfenster, Totzeit) lassen diese Zeit aus. Die gemeinsame
  Anpassung nutzt den Boost dagegen gern: Ein kurzer Wärmestoß trennt
  Totzeit und Trägheit am besten.
- **Handverstellung:** Wer während eines Termins am Thermostat dreht, behält
  seinen Wert bis Terminende (außerhalb von Terminen 2 Stunden). Solche
  Vorgänge zählen nicht für den Sicherheitszuschlag.
- **Automatik aus:** Schaltet man die Automatik (global oder je Raum) aus,
  gibt die Steuerung die Thermostate sofort an ihr Homematic-Profil zurück
  (Automodus neu gesetzt). Im Heizprotokoll stehen dessen Aufheizvorgänge
  als „Homematic-Profil“.
- **Betriebsart der Thermostate:** Solange die Automatik an ist, stellt die
  Steuerung die gesteuerten Heizgruppen auf „Manuell“; das Homematic-Profil
  greift dann nicht ein. Fällt Home Assistant aus, bleibt der letzte
  Sollwert stehen.
- **Neustart von Home Assistant:** Ein laufender Kalibrierlauf geht weiter.
  Steht eine Heizgruppe noch auf „Manuell“, liest die Steuerung am Sollwert
  ab, was vorher lief: Komfort = Aufheizen oder Halten, zwischen Absenkung
  und Komfort = Vorstufe. Das wird dann nicht verschoben. Melden die
  Thermostate nach dem Neustart noch „nicht verfügbar“, wartet die Steuerung
  auf den ersten gültigen Wert; der zählt nicht als Handverstellung. Der globale Schalter
  „Automatik“ ist bei einer neuen Einrichtung aus und schaltet sich auch
  nach einem holprigen Neustart nicht von selbst ein.
- **Kalender nicht erreichbar:** Fällt ein einzelner Kalender aus, gelten
  für ihn die zuletzt gelesenen Termine weiter. Nur wenn kein Kalender
  lesbar ist oder die Anmeldung abgelehnt wird, meldet die Integration einen
  Fehler.

## Voraussetzungen in Homematic IP

1. Je Raum eine Heizgruppe mit allen Thermostaten (und ggf. dem
   Thermometer) des Raums. Home Assistant zeigt sie als eine
   `climate`-Entität.
2. Die Gruppe in Home Assistant dem Bereich mit **genau dem Namen der
   Nextcloud-Ressource** zuordnen (z. B. „Saal“).
3. Das bisherige Heizprofil kann bleiben: Es gilt immer dann, wenn die
   Automatik aus ist.
4. Temperatur-Offsets direkt in der Homematic-App einstellen. Die
   Steuerung liest sie mit (siehe oben); Messpunkte vor dem ersten
   Auslesen (vor 0.6.2) kennen den Offset nicht und bleiben, wie sie sind.

## Installation

Voraussetzung: Home Assistant 2026.11 oder neuer (Marketplace).

1. Einstellungen > Marketplace öffnen und, falls noch nicht geschehen, mit
   einem GitHub-Konto verbinden.
2. Oben rechts „Add from link“ wählen und
   `Bibelkreisrennerod/ha-nextcloud-heizungsregelung` als Integration hinzufügen.
3. Die Integration installieren und Home Assistant neu starten.

## Einrichtung

1. In Nextcloud ein App-Passwort erzeugen (Einstellungen > Sicherheit), am
   besten für einen eigenen Benutzer, der die Kalender nur lesen darf.
2. In Home Assistant: Einstellungen > Geräte & Dienste > Integration
   hinzufügen > „Nextcloud Raumbelegung“.
3. Adresse der Nextcloud, Benutzername und App-Passwort eingeben.
4. Die Kalender auswählen, aus denen Raumbuchungen gelesen werden. Angeboten
   werden eigene, freigegebene und übertragene (delegierte) Kalender.

Die Kalenderauswahl lässt sich später ändern, ohne Gelerntes zu verlieren:
Geräte & Dienste > Nextcloud Raumbelegung > ⋮ > Neu konfigurieren. Fehlt dort
ein Kalender, muss er in Nextcloud erst für den Benutzer der Integration
freigegeben werden. Den Eintrag zu löschen und neu anzulegen löscht dagegen
alle gelernten Werte.

## Was angelegt wird

Jede Entität erklärt sich selbst: Beim Antippen steht im Attribut
`erklaerung`, was der Wert bedeutet und wie er entsteht.

Je Raum ein Gerät:

| Entität | Bedeutung |
| --- | --- |
| Heizbedarf | An, solange die Steuerung mindestens 2 °C über der Absenktemperatur vorgibt, oder 1 °C unter der Komforttemperatur, falls das niedriger ist (aufheizen, warm halten, Kalibrierlauf) |
| Belegt | An, solange laut Kalender ein Termin läuft |
| Sollwert Steuerung | Was die Steuerung gerade vorgibt, auch Zwischenwerte; Attribut Betriebsart |
| Geplanter Heizstart | Beginn von Vorstufe oder Komfort; Attribute mit beiden Zeiten und Frist |
| Warm um (Prognose) | Wann der Raum laut Plan warm ist (mit Sicherheitszuschlag) |
| Vorheizzeit | Frist minus geplanter Heizstart |
| Raumtemperatur | Temperatur, mit der die Steuerung rechnet |
| Ventilstellung | Mittel der Heizkörperventile im Raum |
| Auskühlrate | Temperaturverlust in K/h bei 20 K Unterschied nach außen |
| Max. Aufheizrate | K/h bei offenen Ventilen und vollem Puffer |
| Leistungsbedarf | Anteil der Kessel-Dauerleistung bei offenen Ventilen (Attribut kW) |
| Totzeit | Minuten vom Öffnen der Ventile, bis die Wärme am Fühler ankommt |
| Vorhersagefehler | Mittlere Abweichung der 2-Stunden-Vorhersage von der Messung beim Heizen (K); ohne Heizen im Attribut `fehler_ohne_heizen` |
| Modell kalibriert | An, wenn der Fehler 2 h voraus ohne Heizen unter 0,5 K **und** beim Heizen unter 0,75 K liegt; Attribut `fehlt_noch` nennt, was fehlt |
| Heizprotokoll | Letzte Heizvorgänge mit Start, erreicht um, Abweichung zur Frist |
| Komforttemperatur | Zieltemperatur während Terminen (Standard 21 °C) |
| Priorität | 1 = am wichtigsten; entscheidet, wenn die Zeit nicht für alle reicht |
| Automatik | Aus: Thermostate dieses Raums werden nicht gesteuert (auch nicht vom Kalibrierlauf) |

Dazu ein Gerät „Heizungssteuerung“ mit Status (Attribut `plan`), Störung,
Pufferreserve, Pufferkapazität,
Kalibrierung (letzte Auswertung als Attribut), Modellanpassung (mittlerer
Vorhersagefehler, Unsicherheiten je Raum), Empfohlener Testlauf,
Absenktemperatur (14 °C), Anpassungsfenster (30 Tage) und
dem globalen Schalter „Automatik“ (bei neuer Einrichtung aus). In den Optionen der Integration lassen
sich Wetter-Entität, Vorlauf-Sensor (nur ein echter Vorlauf an den
Heizkörpern), Außentemperatur-Sensor,
Duty-Cycle-Sensor, StokerCloud-Anlagenname und die Regeln für die
Zieltemperatur je Termin wählen.

und ein Gerät „Kessel“ mit Temperatur, Warmwasser, Leistung, letzter
Meldung, Status, Dauerleistung und Anlaufzeit.

Lastgewicht, Lastbudget und Vorlauf-Schwelle aus Version 0.2 und
„Vorheizzeit Startwert“ aus 0.5 gibt es nicht mehr; die Entitäten werden
beim Update entfernt. Ab 0.6 werden Entitäts-IDs mit doppeltem Raumnamen
(`sensor.saal_saal_warm_um_prognose`) und die Kessel-IDs
(`sensor.heizungssteuerung_kessel_…` → `sensor.kessel_…`, Vorlauf →
`sensor.kessel_temperatur`) beim Start umbenannt; der Verlauf bleibt erhalten.

Räume werden aus den in Nextcloud angelegten Ressourcen und aus den Terminen
selbst übernommen. Neue Räume erscheinen automatisch. Die Attribute der
Sensoren zeigen den laufenden oder nächsten Termin (`event`, `start`, `end`,
`calendar`).

## Zieltemperatur je Termin

Ohne weitere Angabe gilt im Termin die Komforttemperatur des Raums. Einzelne
Termine können abweichen, die erste passende Angabe gilt:

1. **Temperatur-Tag im Termin** (in Nextcloud „Tags“). Der Tag muss das Wort
   „Temperatur“ enthalten, damit er nicht mit anderen Tags verwechselt wird;
   die Reihenfolge ist frei und „°C“ nicht nötig: `Temperatur 20`,
   `20 °C Temperatur`, `Temperatur Saal 20°C`, `20 Temperatur Saal`. Ohne
   Raum gilt der Wert für alle im Termin als Ressource gebuchten Räume, mit
   Raum nur für diesen; die Angabe für den Raum geht der allgemeinen vor. Ein
   Raum, der im Termin nicht als Ressource gebucht ist, ist nicht erlaubt. Ein
   Wert mit Vorzeichen oder `K` ist relativ zur Komforttemperatur
   (`Temperatur -1 K`). Die Terminbeschreibung wird nicht ausgewertet.
2. **Regeln in den Optionen der Integration** (Geräte & Dienste > Nextcloud
   Raumbelegung > Konfigurieren), eine je Zeile:

   ```
   gottesdienst @ Saal = -1,5 K
   jugend = 20
   ```

   Das Stichwort wird ohne Groß-/Kleinschreibung im Titel und in den Tags
   gesucht, „gottesdienst“ passt also auch auf
   „Abendmahlgottesdienst“ und „Predigtgottesdienst“. `@ Raum` (mehrere mit
   Komma) beschränkt die Regel auf diese Räume. Die erste passende Regel gilt.
3. Sonst die **Komforttemperatur** des Raums.

Laufen mehrere Termine gleichzeitig, gilt der höchste Wert. Unrealistische
Werte zählen nicht: erlaubt sind 15–25 °C, relativ höchstens 5 K. Eine Regel
außerhalb lehnt der Optionsdialog ab. Ein Temperatur-Tag mit Wert außerhalb,
mit nicht gebuchtem oder unbekanntem Raum, ohne Zahl oder mit mehreren Zahlen
wird übergangen (dann gilt Regel oder Komforttemperatur) und unter
„Benachrichtigungen“ gemeldet. Heizt der Plan während eines Termins schon
für den nächsten mit höherem Ziel, gilt der höhere Wert. Welches Ziel gerade
gilt und warum, zeigen die Attribute `zieltemperatur`, `ziel_grund` und
`ziel_hinweis` (übergangene Tags) von „Heizbedarf“ (laufender oder nächster
Termin) und „Geplanter Heizstart“ (Termin, für den geplant wird).

## Verhalten

- Abruf der Termine alle 5 Minuten, Zeitfenster von gestern bis 7 Tage voraus; die Steuerung rechnet jede Minute.
- Serientermine werden von Nextcloud aufgelöst, Ausnahmen einzelner Termine
  sind berücksichtigt.
- Abgesagte Termine und abgelehnte Raumbuchungen zählen nicht.
- Ganztägige Termine zählen nicht.
- Ist Nextcloud nicht erreichbar, plant die Steuerung mit dem letzten Stand
  weiter, höchstens 6 Tage. Danach oder ohne Stand gehen die Heizgruppen an ihr
  Homematic-Profil zurück, bis der Kalender wieder lesbar ist. Alles andere
  läuft weiter. Nach 30 Minuten steht der Ausfall unter „Benachrichtigungen“. Ebenso
  gemeldet werden verspätet warme Räume und ein knappes Funkkontingent.

## E-Mail bei Störung

Die Integration schaltet nur den Sensor; die E-Mail schickt eine Automation.
Voraussetzung ist die Integration „SMTP“ (Geräte & Dienste > Integration
hinzufügen), die je Empfänger eine `notify`-Entität anlegt. Auslöser:

- „Störung“ ist an,
- „Störung“ ist länger als 15 Minuten nicht verfügbar (die Integration selbst
  ist ausgefallen),
- „Störung“ ist wieder aus (Entwarnung).

Fällt Home Assistant selbst, sein Strom oder sein Internet aus, kommt keine
E-Mail. Das kann nur eine Überwachung von außen melden.

## Entfernen

Den Eintrag unter Geräte & Dienste löschen, danach die Integration im
Marketplace entfernen. Zurück bleiben nur die Dateien
`.storage/nextcloud_raumbelegung.<Eintrag>*` (Termine, Einstellungen, gelernte
Werte, Messpunkte); sie können von Hand gelöscht werden.
