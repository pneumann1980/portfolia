# Marktlage (0.124)

Menüpunkt **Marktlage** (`/marktlage`): Einordnung des Marktumfelds für Aktien und Krypto entlang der Kette
**Finanzbedingungen → Liquidität → Konjunktur → Märkte** (wie sie der Makro-Analyst Raoul Pal verwendet). Jede Zahl
wird regelbasiert in Alltagssprache erklärt. **Keine Anlageberatung und kein Zeitpunktsignal**, keine KI-Aufrufe,
keine Kauf-/Verkaufsempfehlungen. Es werden nur kostenlose, öffentliche Daten und offen dokumentierte Formeln
verwendet; Indizes kommerzieller Anbieter werden nicht nachgebaut.

Code: `app/marktlage/` – `sources.py` (Abruf, Parser, Einheitenprüfung), `calc.py` (Formeln und Stufen, rein),
`phrases.py` (`treiber`, `rang`, `rekord`, `betrag`), `texts.py` (alle Textbausteine), `service.py` (Karten,
Gesamtbild, Cache, Vergleich, eigene Positionen), `module.py` (Routen, Jobs).

## Quellen

| Quelle | Reihen | Abruf | Ablage |
|---|---|---|---|
| FRED (St. Louis Fed) | `DTWEXBGS`, `DGS10`, `DCOILWTICO`, `BAA10Y`, `T10Y2Y`, `NFCI`, `WALCL`, `WDTGAL`, `RRPONTSYD`, `M2SL`, `GDP`, `CFNAI` | täglich 23:15, inkrementell | `macro_series` (`fred:<ID>`) |
| Yahoo Finance | `^NDX`, `^GSPC`, `BTC-USD`, `GC=F`, `DX-Y.NYB`, `^VIX`, `^VIX3M`, `SPY`, `TLT`, `HYG`, `IEF`, `RSP` | täglich 02:30 und werktags 23:45 (nur abgeschlossene Tage); einmalig gesamte Historie | `price_daily` (`marktlage:<Symbol>`) |
| alternative.me | Crypto Fear & Greed (ab 2018, mit Einstufung) | täglich 02:30 | `macro_series` (`fng:crypto`) |
| DefiLlama | an den US-Dollar gekoppelte Stablecoins (`totalCirculatingUSD.peggedUSD`) | täglich 02:30 | `macro_series` (`stable:usd`) |
| Cboe | Total Put/Call (Tageswert der Statistikseite; Archiv bis 04.10.2019) | werktags 23:30; Archiv einmalig | `macro_series` (`cboe:pc_total`) |

* **FRED ohne Schlüssel:** Werte aus `fredgraph.csv?id=<ID>` (leere Werte bzw. „.“ = fehlend), Einheit aus den
  Metadaten der Graph-Schnittstelle (`/graph/api/series/?id=<ID>`). Mit `FRED_API_KEY` die offizielle API
  (`/fred/series`, `/fred/series/observations`). **Einheitenprüfung:** Die erwartete Einheit jeder Reihe ist fest
  hinterlegt (z. B. `RRPONTSYD` = „Billions of US Dollars“, `WALCL` = „Millions of U.S. Dollars“). Weicht die Angabe
  der Quelle ab, wird die Reihe nicht gespeichert, als fehlerhaft markiert und die Karte zeigt „Reihe fehlerhaft“ –
  lieber keine Zahl als eine um Faktor 1000 falsche.
* **Inkrementell:** Tagesreihen bei jedem Lauf; Wochen-, Monats- und Quartalsreihen erst, wenn ein neuer Wert fällig
  sein kann (letzter Beobachtungstag + Frequenz + üblicher Verzug: Monat +14, Quartal +25 Tage). Neu geladen wird ein
  Revisionsfenster (Tag 14, Woche 60, Monat 400, Quartal 800 Tage).
* **Point-in-time:** `published` je Wert. BIP gilt ab **Quartalsende + 30 Tage**, CFNAI ab **Monatsende + 25 Tage**
  (Regel; die exakten historischen Veröffentlichungstage – ALFRED – erfordern einen API-Schlüssel und werden nicht
  verwendet). Übrige Reihen ab dem Beobachtungstag.
* **Bitcoin-Historie** aus Yahoo (ab 17.09.2014), nicht aus CoinGecko (Demo-Plan nur 365 Tage). Yahoo liefert bei
  einem Startdatum vor Datenbeginn nur 30 Tage; der Langzeit-Abruf startet deshalb je Symbol passend.
* **Yahoo-Kurse** wie gehandelt (ohne Dividenden); bei Indizes und Bitcoin unerheblich, bei SPY/TLT/HYG/IEF/RSP fehlen
  Ausschüttungen in den 20-Tage-Renditen (wenige Zehntel Prozent).
* **Cboe:** Der Tageswert steht eingebettet in den Seitendaten (`TOTAL PUT/CALL RATIO`). Die Lücke 07.10.2019 bis
  heute wird nicht automatisch gefüllt; die Einstellung „Put/Call-Lücke nachladen“ (Standard aus) lädt rückwärts,
  höchstens eine Anfrage je 2 s und 400 Tage je Lauf. Fällt das Parsen aus, rechnet der Aktien-Angst-Index ohne diesen
  Bestandteil.
* **Datenschutz:** Anfragen enthalten nur Reihen-IDs bzw. Symbole, nie Bestände, Werte oder Konten
  (`tests/test_privacy.py`). alternative.me wird direkt neben dem Wert genannt (Nutzungsbedingungen).
* **Fehler je Reihe isoliert**, Status in `source_status` (Art `macro`, Anzeige auf der Seite unter „Quellen und
  Abruf“ und in der Quellenübersicht). Jobs laufen auf einem eigenen Ausführungsplatz, damit der einmalige
  Langzeit-Abruf (beim ersten Start nach 90 s) keine Kurs- oder Importjobs blockiert. Im Demo-Modus kein Abruf.

## Texte, Stufen, Hysterese

Jede Karte: Zustand (Wort + Farbe; nie Farbe allein), Wert, Stichtag, Quelle, Richtung über 13 Wochen bzw.
3 Monate (steigend / fallend / seitwärts mit Toleranz je Kennzahl), „Was heißt das gerade?“, „Wenn es steigt …“,
„Wenn es fällt …“, Mini-Chart (5 Jahre; Trendkanal und Allzeithoch-Abstand gesamte Historie). Grün = Rückenwind,
Gelb = neutral/gemischt, Rot = Gegenwind.

* **Schwellen:** `≥`/`≤` gelten für die äußere Stufe (Impuls genau +0,25 = „lockerer“, genau −0,25 = „straffer“). Wo
  der Auftrag „x bis y“ nennt, gehört die untere Grenze zur höheren Stufe (z. B. VIX 15 = „normal“, 20 = „nervös“).
* **Hysterese:** Ein Zustandswechsel wird erst gezeigt, wenn die neue Stufe an **drei aufeinanderfolgenden
  Beobachtungen** gilt (Tag/Woche/Monat je Reihe); bis dahin „Wechsel noch unbestätigt“. Der Rohwert ist
  tagesaktuell.
* **Veraltet:** älter als das Doppelte der üblichen Frequenz inkl. Veröffentlichungsverzug (Tag 4, Woche 12, Monat 60,
  Quartal 125 Tage) → gelb markiert mit Datum.
* **Bausteine** (`phrases.py`): `treiber()` sortiert Bestandteile nach Beitrag (Z-Score), `rang()` = Anteil der
  bisherigen Tage mit gleich niedrigem/hohem Wert, `rekord()` = letztes Datum mit gleich extremem Wert (erst ab
  45 Tagen Abstand erwähnt), `betrag()` = „kaum/leicht/deutlich/stark“ nach festen Schwellen (Prozent 1/5/15,
  Prozentpunkte 0,1/0,5/1,0, Z 0,25/1/2, Index 0,1/0,3/0,7, Punkte 3/10/20).

## Kennzahlen und Formeln

### 1 Finanzbedingungs-Impuls (eigener Index)

Wochenbasis (Freitagsschluss; letzter Wert am oder vor dem Freitag, höchstens 6 Tage alt). Je Komponente die
26-Wochen-Änderung: Dollar `DTWEXBGS` und Öl `DCOILWTICO` als log-Änderung, `DGS10` und `BAA10Y` in %-Punkten.
Je Komponente Z-Score über ein **expandierendes Fenster** (alle bisherigen Wochen, Stichproben-Standardabweichung),
Mindesthistorie **5 Jahre** (260 Wochen); davor „zu wenig Historie“. Vorzeichen umgedreht (steigende Werte machen Geld
teurer) → **positiv = lockerer**. Index = Mittelwert der vier Z-Scores (nur wenn alle vier vorliegen; durch
`DTWEXBGS` ab 2006 beginnt der Index 2011/2012).

Stufen: ≥ +1 „deutlich lockerer“, ≥ +0,25 „lockerer“, > −0,25 „unverändert“, > −1 „straffer“, sonst „deutlich
straffer“. Je Komponente eine Zeile mit Veränderung und Wirkung. **NFCI** als Vergleich (Niveau; > 0 = straffer als
im Durchschnitt – umgekehrtes Vorzeichen, im Text erklärt). „Signale uneinheitlich“, wenn Impuls ≥ +0,25 und NFCI > 0
und steigend oder Impuls ≤ −0,25 und NFCI < 0 und fallend (Richtung über 13 Wochen, Toleranz 0,05).

### 2 Zinskurve `T10Y2Y`

< 0 „invers“, 0 bis 0,5 „flach“, > 0,5 „normal“. War die Kurve in den letzten 24 Monaten invers und ist jetzt > 0:
Hinweis „normalisiert sich nach einer Inversion“.

### 3 Netto-Fed-Liquidität

`WALCL − WDTGAL − RRPONTSYD × 1000` (Mio. USD) je Mittwoch; `WDTGAL` (Mittwochsstand, nicht `WTREGEN`) vom selben
Mittwoch, Reverse Repo vom selben Mittwoch oder dem letzten Tag davor. Vorjahresrate (Wert gegen Wert am oder vor
dem Tag 365 Tage früher), Beschleunigung = Vorjahresrate heute − Vorjahresrate vor 13 Wochen (91 Tage).
Stufen: Rate > 0 und Beschleunigung > 0 „wächst zunehmend“ (grün); > 0 und ≤ 0 „wächst, aber langsamer“ (gelb);
≤ 0 und > 0 „schrumpft, aber weniger“ (gelb); ≤ 0 und ≤ 0 „schrumpft zunehmend“ (rot).

### 4 Geldmenge M2

`M2SL` Vorjahresrate (gegen denselben Monat ein Jahr früher), Beschleunigung über 3 Monate, gleiche Stufenlogik.
**Überschuss-Geld** = M2-Vorjahresrate − Vorjahresrate des nominalen BIP (letzter zum Stichtag veröffentlichter
BIP-Wert gegen denselben Quartalswert ein Jahr früher; bis zum nächsten Wert konstant).

### 5 Stablecoin-Menge

Summe `peggedUSD` je Tag (DefiLlama). Vorjahresrate, Veränderung über 90 Tage, Beschleunigung über 90 Tage; Stufen wie
Kennzahl 3. Im Gesamtbild als Zusatzsatz für Krypto.

### 6 CFNAI, 3-Monats-Durchschnitt

Selbst berechnet aus `CFNAI` (nur drei aufeinanderfolgende Monate, nur veröffentlichte Werte). > +0,20 „über Trend“,
0 bis +0,20 „im Trend“ (beide grün), −0,70 bis 0 „unter Trend“, < −0,70 „schwach“. Textregeln laut Chicago Fed:
< −0,70 nach einer Wachstumsphase (im Vorjahr ein Wert ≥ 0) → steigende Rezessionswahrscheinlichkeit; > +0,20 nach
einer Phase < −0,70 → Erholung; > +0,70 → steigendes Inflationsrisiko.

### 7 Trend, Mayer Multiple, Abstand zum Allzeithoch

200-Tage-Linie = Durchschnitt der letzten 200 Schlusskurse (Handelstage; Bitcoin handelt täglich, also Kalendertage).
Abstand in %, Steigung = Änderung der Linie über 20 Beobachtungen. Über steigender Linie „Aufwärtstrend“, unter
fallender „Abwärtstrend“, sonst „Trend unklar“. **Mayer Multiple** = Kurs ÷ Durchschnitt der letzten 200 Kalendertage
(Lücken mit dem letzten Schluss aufgefüllt): < 0,8 „historisch günstig“, 0,8–1,5 „normal“, 1,5–2,4 „erhitzt“,
> 2,4 „historisch überhitzt“ (2,4 nach Trace Mayer). **Abstand zum Allzeithoch** mit der vorhandenen Funktion
`analytics.performance.drawdown`: aktueller Abstand, Datum des Hochs, Tage seit dem Hoch, größter Rückgang mit Datum;
für das eigene Portfolio auf dem zeitgewichteten Index (TTWROR, ohne Ein-/Auszahlungen) aus den vorhandenen
Snapshots.

### 8 Marktbreite

`RSP ÷ SPY` auf gemeinsamen Handelstagen, 200-Tage-Linie und Steigung wie Kennzahl 7: über steigender Linie „breit
getragen“, unter fallender „von wenigen Großen getragen“, sonst „gemischt“. Dazu Veränderung über 3 und 12 Monate.

### 9 Stimmung

* **Krypto:** alternative.me mit dessen Einstufung (übersetzt), `rang()` und `rekord()` über die gesamte Historie.
* **Aktien-Angst-&-Gier (eigener Nachbau):** je Bestandteil Perzentilrang 0–100 (Anteil der Werte ≤ heute) über die
  letzten 504 Handelstage, hoch = Gier: (a) `^GSPC ÷ 125-Tage-Schnitt − 1`; (b) `^VIX ÷ 50-Tage-Schnitt`, umgekehrt;
  (c) 20-Tage-Rendite `SPY − TLT`; (d) 20-Tage-Rendite `HYG − IEF`; (e) `RSP/SPY` zu seinem 125-Tage-Schnitt;
  (f) optional 5-Tage-Schnitt Put/Call, umgekehrt, nur mit ≥ 252 Werten im Fenster. Index = Mittelwert der
  verfügbaren Bestandteile (mindestens 3; Anzahl wird angezeigt). **Stufen (eigene Festlegung):** < 25 „extreme Angst“,
  25–45 „Angst“, 45–55 „neutral“, 55–75 „Gier“, > 75 „extreme Gier“. Begründung: Bei gleichverteilten Perzentilen liegt
  ein Viertel der Tage unter 25 bzw. über 75; der neutrale Bereich ist schmal gehalten, damit die Mitte nicht dominiert.
* **VIX:** < 15 „ruhig“, 15–20 „normal“, 20–30 „nervös“, > 30 „Stress“ (übliche Faustregeln). **VIX ÷ VIX3M:** < 0,9
  „entspannt“, 0,9–1,0 „angespannt“, > 1,0 „akute Angst“.
* Hinweis bei extremer Angst (Krypto „extreme Angst“, Aktien-Index < 25 oder VIX-Verhältnis > 1) bzw. extremer Gier.

### 10 Langfristiger Trendkanal

Wochenschlüsse. NDX: OLS-Regression ln(Kurs) gegen Jahre seit 01.01.1985 (Daten ab 01.10.1985). BTC: ln(Kurs) gegen
ln(Tage seit 03.01.2009), ab 17.09.2014. Abweichung = letztes Residuum ÷ Standardabweichung der Residuen (σ,
Grundgesamtheit). Robustheit: zusätzlich Start +1 und +2 Jahre; Spannweite der drei Werte. Bänder ≤ −2σ „Ausverkauf“,
−2 bis −1σ „günstig“, −1 bis 0σ „unter Trend“, 0 bis +1σ „über Trend“, +1 bis +2σ „teuer“, ≥ +2σ „Überhitzung“;
Darstellung als Regenbogen auf logarithmischer Skala (log10-Werte, damit die Bänder gestapelt werden können), höchstens
~700 Punkte je Linie.

### 11 Korrelation Bitcoin

Log-Renditen auf Tagen, an denen **beide** Reihen einen Schluss haben (Bewegungen dazwischen fließen in die Rendite des
nächsten gemeinsamen Tages ein), rollierend über 90 gemeinsame Tage (Pearson). Kontrolle: Wochenrenditen
(Freitagsschluss) über 52 Wochen; abweichende Stufe → „uneinheitlich“. > +0,5 „läuft stark mit“, +0,2 bis +0,5 „läuft
eher mit“, −0,2 bis +0,2 „eigenständig“, < −0,2 „läuft eher gegenläufig“.

## Gesamtbild

* Finanzbedingungen = Ton von Kennzahl 1; Liquidität = Kennzahlen 3 und 4 (beide grün → Rückenwind, beide rot →
  Gegenwind, sonst neutral); Konjunktur = Ton von Kennzahl 6; Märkte = Trend von NDX und BTC (beide aufwärts →
  Rückenwind, beide abwärts → Gegenwind, sonst neutral).
* Satz aus den Ebenen-Phrasen plus Stimmung; „Was das bedeutet“ aus einer Tabelle häufiger Konstellationen
  (`texts.MEANING`), sonst aus Finanzbedingungen und Märkten zusammengesetzt.
* **Worauf achten:** oberste Ebene der Kette mit Gegenwind; dort die Kennzahl am nächsten an ihrer nächsten Schwelle
  (Liquidität: kleinere Beschleunigung von Netto-Liquidität/M2; Märkte: kleinerer Abstand von NDX/BTC zur
  200-Tage-Linie). Ohne Gegenwind: der Impuls (frühestes Signal).

## Eigene Positionen

„Deine Positionen im Trend“ (eingeklappt, die zehn größten nach Wert, umschaltbar „alle“): Gewicht, Abstand zur
200-Tage-Linie, Trendwort wie Kennzahl 7; nur mit ≥ 220 Handelstagen Kurshistorie aus der vorhandenen Kursablage
(keine zusätzlichen Abrufe). Keine Ampelfarben, kein Bezug zu Makrodaten, kein Verkaufssignal.

## Vergleichsansicht

`/marktlage/vergleich`: zwei Reihen aus der festen Liste übereinander; „Werte“ (zwei y-Achsen), „auf 100 gesetzt“
(erster sichtbarer Wert = 100), „Veränderung zum Vorjahr“; log-Achse für Preise wählbar. Zeitversatz −52 bis +52 Wochen
(Schritt 1 Woche): Reihe 2 (dicke Linie) im Chart ziehen – die Linie folgt dem Finger bzw. der Maus nach Datum –
oder Knöpfe −1/+1 Woche und „0“. Startansicht: letzte 5 Jahre. Daten werden einmal als JSON geladen (Wochenbasis); Versatz, Normierung und die **Live-Korrelation**
(Vorjahresveränderung beider Reihen, nie Niveaus: Preise und Geldmengen in %, Indizes/Zinsen als Differenz) rechnet der
Browser. **Bester Versatz** (Server, `calc.lag_stability`): höchste Korrelation über die gesamte gemeinsame Historie
und je rollierendem 3-Jahres-Fenster (jährlich verschoben, mindestens 104 Wochen); „stabil“, wenn alle Fenster
höchstens ±9 Wochen (≈ 2 Monate) vom Gesamtwert abweichen. Positiver Versatz: Reihe 2 wird nach vorn geschoben (läuft
sie vorweg, ist die Korrelation dort hoch).

## Darstellung und Betrieb

* Alle Zeit-Charts der Seite sind nach Datum gekoppelt (Zoom/Verschieben gilt für alle), Schnellwahl
  1 J./3 J./5 J./10 J./Max. Seit 0.124.2 ohne Schieberegler: Verschieben durch Ziehen im Chart, Zoomen mit Mausrad
  oder zwei Fingern; senkrechtes Wischen scrollt weiter die Seite (`touch-action: pan-y`). Tooltips per Tippen.
* Cache: Nach jedem Abruf werden Karten und Texte (`app_state['marktlage.cache']`) und die Vergleichsdaten
  (`marktlage.compare`) neu berechnet; die Seite rechnet nicht bei jedem Aufruf. Nur der erste Aufruf nach dem Update
  berechnet einmal, wenn Daten, aber noch kein Cache vorliegen. Ergebnis „bester Versatz“ je Paar bis zum nächsten
  Cache zwischengespeichert.
* Übersicht: eine Zeile mit dem Gesamtbild-Satz (nur aus dem Cache).

## Grenzen

* Makrozusammenhänge sind lose und zeitlich instabil; Vorläufe schwanken. Kein Modell sagt Zeitpunkte vorher.
* Die Point-in-time-Regel für BIP und CFNAI ist eine Näherung; Revisionen werden überschrieben (aktueller Stand).
* Eigener Aktien-Angst-Index, Impuls und Trendkanal sind eigene Konstruktionen; Werte weichen von bekannten Indizes ab.
* Yahoo-Daten sind inoffiziell und können ausfallen; die Seite bleibt dann mit den übrigen Kennzahlen benutzbar.
* Nicht enthalten: Zähler nach DeMark-Art, On-Chain-Kennzahlen, Positionierungsdaten, China-/Globalliquidität,
  Kupfer/Gold, Backtests, KI-Einordnung.

## 0.124.1 – Korrekturen nach Code-Prüfung

| Fund | Korrektur |
|---|---|
| Vergleich: Netto-Liquidität (Mittwoch), M2 und CFNAI (Monatserster) lagen neben dem Freitagsraster – Live-Korrektur und Vorjahresansicht nicht berechenbar | alle Vergleichsreihen serverseitig auf Freitage (Wochenschluss; Monatsreihen gelten bis 45 Tage) |
| Aktien-Angst-Index: Perzentil über die letzten 504 *vorhandenen* Werte – Put/Call verglich heutige Werte mit 2017–2019 | Fenster = letzte 504 **Handelstage**, Lücken bleiben Lücken; 5-Tage-Schnitt nur aus fünf vorhandenen Tagen |
| Klartext nannte die gehaltene (alte) Stufe mit aktuellen Zahlen („über der Linie“, obwohl darunter) | Satz beschreibt immer den aktuellen Wert; Stufenwort bleibt (Hysterese) mit Hinweis „bleibt …, bis … an drei Beobachtungen in Folge gilt“ |
| Gelöschter eigener Sparplan: behaltene Buchungen wurden „fehlt im Import“ und konnten einen neuen erkannten Plan erzeugen | Plan mit behaltenen Buchungen nur ausgeblendet (Status `deleted`), ohne Buchungen entfernt |
| Gekoppeltes Zoomen glich prozentual ab (verschiedene Zeiträume bei unterschiedlich langen Charts) | eigene Kopplung nach Datum; x-Achse je Chart auf den Datenbereich festgelegt |
| Unerwartete Antwortform (alternative.me) brach den Tagesjob ab | jeder Job-Schritt einzeln abgesichert; unerwartete Formen sind Quellenfehler |
| „veraltet“ auf der Trend-Karte nur nach der neuesten Reihe | je Reihe geprüft, ältestes Datum angezeigt |
| Risiko Cboe: Feiertag oder noch nicht veröffentlicht | Seite meldet `optionsData: null` und den letzten Handelstag → dieser wird geladen; gespeichert nur unter dem Datum, das die Seite ausweist; kein Fehlerstatus |
| Risiko gemeinsame Reihen mit Positionen | Marktlage-Kurse unter `marktlage:<Symbol>` (Migration 51 übernimmt vorhandene Daten; alte `yahoo:<Symbol>`-Zeilen werden einmalig entfernt, wenn keine Position und keine Watchlist sie nutzt) |

## 0.124.2 – Darstellung

* Karte: Zustand (Ampel-Badge, Richtung, Wert, Stand, Quelle) → Grafik → Text. Grafiken sind sofort sichtbar
  (kein Aufklappen); „Was heißt das gerade?“, „Wenn es steigt …“ und „Wenn es fällt …“ stehen immer da.
* Stimmung: Krypto- und Aktien-Angst-Index zusätzlich als Tacho (0–100, Zonen extreme Angst/Angst/neutral/Gier/
  extreme Gier wie in den Stufen), darunter die Werte vor 1 Woche, 1 Monat, 1 Jahr (nächster Wert ≤ 7 Tage daneben).
* Charts werden erst beim Hineinscrollen gezeichnet (IntersectionObserver), damit die lange Seite auf dem Handy
  flüssig bleibt.
* Grenze: Ziehen zum Verschieben und Zeitraum-Gesten liegen auf derselben Fläche; im Vergleich verschiebt Ziehen den
  Versatz, der Zeitraum wird dort mit Mausrad/zwei Fingern oder der Schnellwahl geändert.

## 0.124.3 – Korrekturen

* Tachos fehlten nach dem Update auf 0.124.2, bis der nächste Abruf den Cache neu schrieb: Cache-Version erhöht
  (`CACHE_VERSION = 2`), ein älterer Cache wird beim ersten Seitenaufruf einmal neu berechnet.
  Regel: Ändert sich der Inhalt der Karten im Cache, wird die Cache-Version erhöht.
* Zeitraum-Knöpfe stehen als feste Gruppe in einer Zeile; auf schmalen Bildschirmen rückt nur die Beschriftung darüber.

## 0.124.4 – Reihenfolge

Seite baut von „Zustand“ zu „Ursache“ zu „langer Sicht“ auf:

1. **Gesamtbild** (vier Ebenen der Kette, Satz, „Was das bedeutet“, „Worauf achten“)
2. **Jetzt am Markt:** Stimmung (Tachos), Trend, Abstand zum Allzeithoch, Marktbreite
3. **Deine Positionen im Trend** (eingeklappt) – direkt nach dem Marktzustand, gleicher Maßstab
4. **Was dahinter steckt:** 1. Finanzbedingungen → 2. Liquidität → 3. Konjunktur (Reihenfolge der Kette, wirkt mit Verzug)
5. **Langfristig:** Trendkanal, Korrelation Bitcoin

Grenze: Die Stimmung oben zeigt die aktuelle Lage der Anleger, nicht die künftige Richtung; extreme Werte halten oft
an. Der Hinweis „kein verlässliches Kaufsignal“ bleibt auf der Karte.

## 0.124.5 – Aktualität und Gesamtbild

* Zweiter Yahoo-Abruf werktags 23:45 (nach US-Börsenschluss) zusätzlich zu 02:30: der Handelstag steht noch am selben
  Abend da; fällt ein Lauf aus, gibt es eine zweite Gelegenheit.
* Nur abgeschlossene Tage werden gespeichert: Börsenwerte ab 17:15 New Yorker Zeit (Schluss 16:00, Futures-Abrechnung
  17:00), Bitcoin erst nach Ende des UTC-Tages. Ein „Jetzt abrufen“ während des Handels speichert keinen Zwischenstand
  mehr als Schlusskurs.
* „veraltet“ für Börsenkurse (Trend, Breite, Aktien-Angst-Index, Korrelation) schon nach mehr als 4 Tagen statt 8
  (Wochenende plus ein Feiertag bleiben unmarkiert). FRED-Tagesreihen behalten 8 Tage (veröffentlichen mit Verzug).
* Tachos zeigen ihren eigenen Stand und ggf. „veraltet“ – Krypto und Aktien können unterschiedlich aktuell sein.
* Gesamtbild: Ebene und Ampel nebeneinander, eine Zeile je Ebene (ab 720 px zwei Spalten).
* Cache-Version 3.
