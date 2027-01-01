"""Erklaerungen zu den Entitaeten (Attribut "erklaerung", sichtbar beim Antippen)."""

from __future__ import annotations

from typing import Any

EXPLANATIONS: dict[str, str] = {
    # Raum: Einstellungen
    "automatic": (
        "Aus: Die Steuerung lässt die Thermostate dieses Raums in Ruhe, auch beim Kalibrierlauf. "
        "Wirkt nur, wenn die globale Automatik an ist."
    ),
    "comfort": "Zieltemperatur während eines Termins. Der Raum soll sie zu Terminbeginn erreicht haben. Einzelne Termine können abweichen: ein Tag mit dem Wort „Temperatur“ im Termin („Temperatur 20“, „Temperatur Saal 20 °C“; ohne Raum für alle gebuchten Räume) oder eine Regel in den Optionen der Integration (z. B. „gottesdienst @ Saal = -1,5 K“). Erlaubt sind 15–25 °C und nur gebuchte Räume; andere Tags werden übergangen und gemeldet.",
    "priority": (
        "1 = am wichtigsten. Reicht die Kesselleistung nicht für alle, wird der Raum mit der kleineren "
        "Zahl zuerst warm; Räume mit größerer Zahl müssen notfalls warten."
    ),
    # Raum: Zustand und Plan
    "heating_demand": "An, solange die Steuerung einen Sollwert von mindestens 2 °C über der Absenktemperatur vorgibt, oder 1 °C unter der Komforttemperatur, falls das niedriger ist (aufheizen, warm halten, Kalibrierlauf). Heizen über das Homematic-Profil zählt nicht. Attribut „zieltemperatur“: Ziel des laufenden oder nächsten Termins, „ziel_grund“ sagt, woher es kommt (Regel, Angabe im Termin oder Komforttemperatur des Raums).",
    "occupied": "An während eines Termins im Nextcloud-Kalender, der diesen Raum belegt. Unbekannt, solange kein aktueller Kalenderstand vorliegt.",
    "room_temperature": "Gemessene Raumtemperatur, gemittelt über die Heizgruppen des Raums. Misst nur ein Thermostat "
    "am Heizkörper, zeigt es beim Heizen dessen Wärme mit an. „raumluft_geschaetzt“: so warm ist der Raum laut Modell "
    "(Schätzung; genauer misst nur ein Fühler abseits des Heizkörpers).",
    "thermostat_offset": "Am Thermostat eingestellter Temperatur-Offset (Homematic-App), aus Homematic IP Cloud "
    "gelesen. Die angezeigte Raumtemperatur enthält ihn schon. Wird er verstellt, rechnet die "
    "Modellanpassung frühere Messpunkte auf den neuen Offset um; der Verlauf dient beim Lernen aus der "
    "Historie zum Umrechnen. Leer, wenn er sich nicht lesen lässt.",
    "setpoint": "Sollwert, den die Steuerung gerade für diesen Raum vorsieht (Komfort, Vorstufe oder Absenkung).",
    "valve": (
        "Mittlere Öffnung der Heizkörperventile in Prozent, wie die Thermostate sie melden. "
        "Die Attribute zeigen die gelernte Ventilkennlinie: wie weit die Ventile beim Aufheizen öffnen, "
        "abhängig davon, wie weit der Raum unter dem Sollwert liegt."
    ),
    "lead": (
        "Wie viele Minuten vor Terminbeginn das Aufheizen laut Plan beginnt. Der Plan berücksichtigt die "
        "anderen Räume, die Kesselleistung, die Wettervorhersage und den Sicherheitszuschlag. "
        "Leer, solange nichts geplant ist (z. B. Automatik aus). Attribut allein_bestfall_min: wie lange der "
        "Raum jetzt allein bei vollem Puffer bis zur Komforttemperatur bräuchte, ohne Zuschlag."
    ),
    "planned_start": "Zeitpunkt, zu dem laut Plan das Aufheizen beginnt (Vorstufe oder Komfort). Attribut „zieltemperatur“: Ziel des Termins, für den geplant wird.",
    "warm_at": "Zeitpunkt, zu dem der Raum laut Plan die Komforttemperatur erreicht (bis 0,5 K darunter).",
    "protocol": "Die letzten Heizvorgänge: Beginn, wann warm, Vorhersage und Abweichung zur Frist.",
    # Raum: gelernte Werte
    "cooling_rate": (
        "Wie schnell der Raum ohne Heizen auskühlt. Angezeigt in K/h bei 20 K Unterschied zwischen Raum "
        "und draußen. Gerechnet wird mit der Auskühlkonstante in 1/h (= K/h je K Unterschied): bei 0,05 "
        "und 10 K Unterschied kühlt der Raum 0,5 K pro Stunde ab. Zeitkonstante = 1 / Konstante."
    ),
    "heating_rate": (
        "Wie schnell ein voll heißer Heizkörper die Raumluft erwärmt, ohne Abzug des Wärmeverlusts und bei "
        "vollem Puffer. Die Anzeige eines Thermostats am Heizkörper steigt schneller, weil es dessen Wärme "
        "mitmisst (Attribut fuehler_mehr_bei_voller_waerme_k der Raumtemperatur)."
    ),
    "power_demand": (
        "Anteil der Kessel-Dauerleistung, den der Raum zieht, gerechnet je 100 % Ventilstellung. Ziehen alle "
        "offenen Räume zusammen mehr als 100 %, leert sich der Puffer und alle heizen langsamer."
    ),
    "dead_time": (
        "Totzeit: wie lange es nach dem Öffnen der Ventile dauert, bis überhaupt Wärme am Thermometer "
        "ankommt. Attribut traegheit_min: so lange wirkt ein abgesperrter Heizkörper nach (Speicherwirkung von "
        "Wasser und Stahl); beim Öffnen wird er viel schneller warm."
    ),
    "prediction_error": (
        "Vor jeder Modellanpassung (alle 12 h) sagt das bisherige Modell die Stunden seit der letzten Anpassung "
        "voraus, die es noch nicht kennt: alle 30 min 2 Stunden weit, mit den gemessenen Ventilstellungen, "
        "Nachbarräumen und Kesselleistung. Angezeigt ist der Fehler im Mittel der letzten 14 Tage. Gibt es davon "
        "noch zu wenige, gilt der Fehler an den Lerndaten (Attribute „geprueft_…“), der günstiger ausfällt. Angezeigt ist nur der mittlere Fehler in K beim Heizen; der Fehler "
        "ohne Heizen steht in den Attributen. Für „kalibriert“ zählen beide: unter 0,5 K ohne und unter "
        "0,75 K mit Heizen, nach mindestens 24 Vorhersagen ohne und 6 mit Heizen. Ein Raum kann deshalb mit "
        "0,56 K hier nicht kalibriert sein (Fehler ohne Heizen zu groß) und ein anderer mit 0,73 K schon."
    ),
    "calibrated": (
        "An, wenn das Modell den Raum 2 Stunden voraus genau genug trifft, und zwar beides: im Mittel unter "
        "0,5 K ohne Heizen und unter 0,75 K beim Heizen (etwa 10 bis 15 min Zeitfehler), aus mindestens 24 "
        "bzw. 6 Vorhersagen für Stunden, die es noch nicht kannte (siehe Vorhersagefehler). Das Attribut „fehlt_noch“ nennt, welche Bedingung nicht "
        "erfüllt ist. Solange nicht kalibriert, plant die Steuerung vorsichtiger."
    ),
    # Anlage
    "global_automatic": (
        "Hauptschalter. Aus: Die Steuerung gibt alle Heizgruppen an ihr Homematic-Profil zurück, beobachtet "
        "nur und lernt weiter. An: Die Steuerung stellt die Sollwerte nach Kalender und Plan."
    ),
    "global_problem": (
        "An, wenn etwas die Steuerung länger davon abhält zu arbeiten: Kalender nicht lesbar (30 min), "
        "Thermostat nicht erreichbar (30 min), Befehle klappen nicht (15 min) oder werden nicht übernommen (45 min), "
        "Fehler oder Stillstand der Steuerung (10 min). „gruende“ nennt sie. Eine von Hand ausgeschaltete "
        "Automatik ist keine Störung."
    ),
    "setback": "Temperatur, auf die Räume außerhalb von Terminen abgesenkt werden.",
    "fit_window": (
        "Über wie viele Tage Messpunkte die gemeinsame Anpassung rechnet (gespeichert werden bis zu 365 Tage). "
        "Länger heißt: mehr unterschiedliche Wetterlagen und Heizvorgänge, aber auch ältere Gewohnheiten. "
        "Welche Länge am genauesten vorhersagt, zeigt der Fenstervergleich (Attribut fenstervergleich der "
        "Modellanpassung, wöchentlich oder per Dienst fenster_vergleichen)."
    ),
    "global_status": (
        "Was die Steuerung gerade tut: 'Automatik aus' (nur beobachten und lernen), 'n Räume heizen' "
        "(Automatik an) oder der Stand eines Kalibrierlaufs. Fehlt der Kalender, gilt das Homematic-Profil. Das Attribut plan zeigt den aktuellen Heizplan."
    ),
    "global_buffer_reserve": (
        "Geschätzte nutzbare Wärme im Pufferspeicher in Prozent der Pufferkapazität. Aus "
        "Ventilstellungen und Kesselleistung fortgeschrieben und am Fühler im Speicher (Warmwasser) berichtigt: "
        "ist er kalt, ist der Puffer leer."
    ),
    "global_buffer_capacity": (
        "Wie lange der Puffer zusammen mit dem Kessel mehr Leistung liefern kann, als der Kessel allein schafft, "
        "umgerechnet in kWh. Gelernt aus Heizphasen, in denen der Puffer leer lief."
    ),
    "global_boiler_rated": "Höchste in letzter Zeit gemessene Kesselleistung in kW (StokerCloud). Nur zur Anzeige; das Modell rechnet in Anteilen der Nennleistung.",
    "global_boiler_startup": "Wie lange der Kessel nach dem Anfordern braucht, bis er Leistung liefert.",
    "global_calibration": (
        "Stand des Kalibrierlaufs (Dienst kalibrierlauf): 'kein Lauf', 'wartet auf Ruhe' (90 min, bis der Puffer "
        "voll ist) oder 'läuft'. Das Attribut zeigt die letzte Auswertung."
    ),
    "global_model_fit": (
        "Mittlerer Fehler (K), mit dem das Modell bei der letzten Anpassung (alle 12 h) die gemessenen "
        "Raumtemperaturen 30, 60 und 120 min voraus nachgerechnet hat. Unter 0,2 K gut, über 0,5 K stimmt "
        "das Modell noch nicht. Die Attribute zeigen je Raum die Unsicherheit der gelernten Werte, "
        "den Heizkörper (durchfluss_pro_h: groß heißt, schon ein wenig geöffnetes Ventil heizt fast voll; "
        "heizkoerper_auskuehlzeit_h: so lange wirkt er abgesperrt nach; gamma: Krümmung der Ventilkennlinie), "
        "fuehler_mehr_bei_voller_waerme_k (so viel zeigt der Fühler bei heißem Heizkörper mehr an als der Raum "
        "hat; groß bei Thermostaten am Heizkörper, klein bei Wandthermostaten) und den "
        "Wärmeaustausch mit den Nachbarräumen und den Wänden (uebergang_waende_pro_h); "
        "waerme_bei_leerem_puffer: welcher Anteil der Wärme noch ankommt, wenn der Speicherfühler kalt ist; „tueren“: wie "
        "oft die Türen einer Raumgruppe laut Schätzung offen waren; „grenzen“: Werte am Rand des "
        "Rechenbereichs (dann passt das Modell für diesen Raum nicht). „fuehlerwechsel“ je Raum: seit wann ein "
        "anderer Fühler misst und wie die älteren Messwerte zählen (nur Ruhephasen oder umgerechnet)."
    ),
    "global_test_run": (
        "Der Kalibrierlauf, der die Unsicherheit der gelernten Werte am stärksten verkleinern würde, "
        "berechnet für die kälteste Stunde der nächsten 24 h. Informationsgewinn 1,0 heisst: der Bereich "
        "der noch möglichen Werte schrumpft um den Faktor e (2,7). Läufe, bei denen laut Modell nach 24 h nicht "
        "alle Räume warm sind, stehen am Ende. Starten über den Dienst kalibrierlauf "
        "mit den Räumen aus dem Attribut raeume."
    ),
    "global_boiler_state": "Betriebszustand des Kessels: Störung (Alarm gemeldet), aus, heizt (Leistung über 0) oder in Bereitschaft (läuft, Leistung 0). Attribut „code“ ist die Nummer von StokerCloud (z. B. state_7), deren Bedeutung NBE nicht veröffentlicht.",
    "global_boiler_flow": "Kesseltemperatur laut StokerCloud (Wasser im Kessel). Das ist nicht der Vorlauf an den Heizkörpern: dazwischen liegen Puffer und Mischer.",
    "global_boiler_dhw": "Ist-Temperatur des Warmwasserfühlers laut StokerCloud. Er sitzt im Speicher und zeigt, ob der Puffer noch Wärme für die Heizkörper hat (ab 55 °C voll, bei 28 °C leer).",
    "global_boiler_power": "Aktuelle Kesselleistung in Prozent der Nennleistung. StokerCloud meldet kW, umgerechnet mit der Nennleistung des Kessels.",
    "global_boiler_updated": "Zeitpunkt der letzten Meldung des Kessels an StokerCloud.",
}


class Explained:
    """Haengt jeder Entitaet ihre Erklaerung als Attribut "erklaerung" an.

    Unterklassen liefern ihre eigenen Attribute ueber _extra(). Die Erklaerung
    landet nicht im Recorder (sie aendert sich nie).
    """

    _unrecorded_attributes: frozenset[str] = frozenset()

    def __init_subclass__(cls, **kwargs: Any) -> None:
        cls._unrecorded_attributes = frozenset(cls._unrecorded_attributes) | {"erklaerung"}
        super().__init_subclass__(**kwargs)

    def _explanation(self) -> str | None:
        key = getattr(self, "_attr_translation_key", None) or ""
        return EXPLANATIONS.get(key) or EXPLANATIONS.get(key.removeprefix("global_"))

    def _extra(self) -> dict[str, Any] | None:
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        attrs = dict(self._extra() or {})
        text = self._explanation()
        if text:
            attrs["erklaerung"] = text
        return attrs or None
