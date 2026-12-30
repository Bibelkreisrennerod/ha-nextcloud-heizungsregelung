# Simulationstests

Ohne Home Assistant lauffähig (Python 3.12+). Die „wahre“ Physik eines
Gebäudes steht in `harness.py`; die Integration kennt sie nicht und muss sie
lernen.

| Datei | Prüft |
| --- | --- |
| `test_learn.py [flow\|offset\|offset_blind]` | Lernen aus Auskühlen und drei Kalibrierläufen (mit `flow`: mit Vorlauftemperatur; mit `offset`: zwei Fühler messen 1,5 bzw. 3,5 K zu warm, ihre Offsets werden in vier Schritten nachgestellt und mitgemeldet; `offset_blind`: dieselben Schritte ohne lesbaren Offset), nach Lauf 1, 2 und 3 je eine gemeinsame Anpassung mit Unsicherheiten, gamma, Wärmeaustausch k, geschätzten Türzuständen und empfohlenem nächsten Testlauf; schreibt `learned.json` |
| `test_plan.py [truth]` | Planung eines Sonntags bei 1, −7 und 7 °C; mit `truth` mit den wahren Parametern, sonst mit `learned.json` |
| `test_controller.py auto\|calib\|observe\|history\|upgrade\|restart\|targets` | Steuerung mit nachgebildetem Home Assistant: Sonntag mit Automatik, Kalibrierlauf, Beobachten bei Automatik aus, Lernen aus 3 Tagen Recorder-Historie, Update von 0.6 (alter Stand wird verworfen und neu aus der Historie gelernt; Rückgabewert 1 bei Fehlern), Neustart während Kalibrierlauf und während des Aufheizens, Zieltemperatur je Termin (Regel „gottesdienst @ Saal = -1,5 K“, Temperatur-Tags, Tag für nicht gebuchten Raum wird gemeldet) |
| `test_calibration_time.py` | Kalibrierlauf ohne Zeitgrenze: läuft über 6 h weiter, endet am Ziel oder rechtzeitig vor dem nächsten Termin, eigene Grenze und späteste Uhrzeit gelten; Rückgabewert 1 bei Fehlern |
| `test_rest_restart.py` | Ruhezeit vor einem Kalibrierlauf: kurzer Neustart zählt weiter, lange Pause oder Aufheizen davor nicht; Rückgabewert 1 bei Fehlern |
| `test_archive.py` | Messpunkt-Archiv: Speichern und Lesen (ein Jahr, sechs Räume), Dubletten, Kürzen auf 365 Tage, Übernahme der Liste „rows“ aus 0.7.0, Anpassungsfenster, Ausdünnen langer Fenster, Fenstervergleich an 20 Tagen nachgebildeter Messungen; Rückgabewert 1 bei Fehlern |
| `test_targets.py` | Regeln, Temperatur-Tags (Wort „Temperatur“ Pflicht, Raum nur wenn gebucht, unrealistische Werte), Tags aus CalDAV, Sollwert je Termin im Planer; Rückgabewert 1 bei Fehlern |
| `test_offset.py` | Offset der Thermostate: Lesen aus nachgebildeter Homematic-IP-Bibliothek (Heizkörper- und Wandthermostat, Gruppe ohne Geräteliste), Umrechnen der Messpunkte auf den aktuellen Offset, Vorgeschichte des Learners; Rückgabewert 1 bei Fehlern |
| `test_offline.py` | Betrieb ohne Nextcloud: Start mit bekannten Räumen oder gespeichertem Stand, Messen läuft weiter, Heizgruppen zurück ans Homematic-Profil, Übernahme bei Rückkehr; Rückgabewert 1 bei Fehlern |
| `test_sensor_change.py` | Fühlerwechsel (etwa 3 min): Heizkörperfühler zeigt beim Heizen bis 8 K mehr, dann Wandthermostat und ein Testlauf; Erkennen, Offset je Fühler, Aufheizdauer (21.12.2026: wahr 180 min, getrennt 180, gemischt 100); Rückgabewert 1 bei Fehlern |
| `test_walls.py` | Zwei Wärmespeicher (Luft, Wände) und gemessener Puffer: Anpassung findet die wahren Werte, Archiv alt/neu, Nachtragen der Pufferwerte; Rückgabewert 1 bei Fehlern |
| `test_radiators.py` | Heizkörper als Speicher, Fühler am Heizkörper (Werte aus den Messungen vom 18.–28.12.2026): Vorhersagefehler, Aufheizdauer, Mehranzeige der Fühler, derselbe Testlauf lohnt beim Wiederholen weniger (etwa 2 min); Rückgabewert 1 bei Fehlern |
| `test_unseen.py` | Vorhersagefehler an unbekannten Stunden: Startwert ohne die letzten 3 Tage, danach die Stunden seit der letzten Anpassung, 14-Tage-Mittel, Rückfall auf die Lerndaten, Speichern, Fühlerwechsel (etwa 1 min); Rückgabewert 1 bei Fehlern |
| `test_power.py` | Gemessene Volllast des Kessels: Bestimmung aus dem Archiv, Wirkung auf Aufheizdauer und Testläufe, Neuanpassung bei Änderung (wenige Sekunden) |
| `test_replay.py` | Aufheizphasen nachspielen: Phasen finden, Dauern bekannter und einer unbekannten Phase, Sicherheitsfaktor, Speichern, Empfehlung ab den jetzigen Temperaturen (etwa 1 min) |
| `test_problems.py` | Störungen: Kalender weg, Thermostat weg, Befehle schlagen fehl oder hängen, Sollwert nicht übernommen, Rückgabe wird nachgeholt, Fehler in Raum oder Takt; Rückgabewert 1 bei Fehlern |
| `test_stokercloud.py` | Auswertung einer StokerCloud-Antwort wie vom Kessel der Gemeinde: Kesseltemperatur, Warmwasser-Ist (nicht die Schaltdifferenz), Leistung in kW und Prozent der Nennleistung |

Reihenfolge: erst `test_learn.py`, dann `test_plan.py`.

Seit 0.10 rechnet das Modell mit Heizkörpern als Speicher und Fühlern am
Heizkörper. Das Gebäude in `harness.py` hat noch die einfachere Physik (eine
Trägheit in beide Richtungen); `test_learn.py` prüft damit, dass das Modell auch
dort brauchbar vorhersagt (28.12.2026: 0,1–0,35 K beim Heizen, mit 0.9.4 0,03–0,26 K).
Die Werte für flow, gamma und probe haben dort keine Entsprechung.

Seit 0.6 hat die wahre Physik je Raum gamma (Ventilstellung → Wärme, 0,75–0,9),
Wärmeaustausch mit den Nachbarn (Saal+Küche, Nebenräume) und eine Tür
Saal–Küche, die in zwei Zeitfenstern geschlossen ist; die gemessene
Kesselleistung geht wie von StokerCloud in die Messpunkte ein. Ergebnis
(21.11.2026, nach Lauf 3): gamma auf ±0,05 getroffen, k Saal 0,06/0,08,
Nebenräume 0,15–0,25 wie wahr, Küche 0,33/0,45; Türen „offen“ 81 % (wahr 75 %);
Planung bei 1 und 7 °C für alle Räume pünktlich.

Die wahren Thermostate verhalten sich wie am 19.11.2026 gemessen: jeder
Heizkörper hat eine eigene Höchstöffnung (Saal 48 %, Nebenraum (groß) 83 %),
die Öffnung folgt einer Kennlinie über Soll minus Ist (P-Anteil) plus einem
I-Anteil, und der Stellmotor folgt mit 10 min Verzögerung. Das Modell kennt
davon nur, was es aus den gemeldeten Ventilstellungen lernt. Bei −7 °C reicht
der Kessel in diesem Gebäude nicht für alle Räume; dort ist nur der Saal
(Vorrang 1) rechtzeitig warm, auch mit den wahren Werten.

Offset (22.11.2026, `test_learn.py offset` gegen `offset_blind`): mit gelesenem
Offset trifft die erste Anpassung die Nebenräume wie ohne Verstellung
(a 0,070/0,080, gamma 0,75/0,83, k 0,15/0,20 bei wahr 0,07/0,08, 0,75/0,85,
0,15/0,20); ohne lesbaren Offset werden die Sprünge als Physik gelernt
(Nebenraum klein a 0,015, gamma 1,36; Nebenraum groß k 0,45).
