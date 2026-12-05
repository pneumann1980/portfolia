# ruff: noqa: E501 – Textkatalog: Zeilen umbrechen nach Satzbau, nicht nach Spalte
"""Textbausteine der Marktlage – zentral und leicht anpassbar.

Platzhalter in geschweiften Klammern setzt ``service.py`` ein (immer gerundete Werte mit Einheit, deutsche
Schreibweise). Je Kennzahl: ``STATE`` (Grundtext je Stufe), ``DIR`` (Satz je Richtung über 13 Wochen bzw. 3 Monate),
``UP``/``DOWN`` („Wenn es steigt/fällt …“), ``HELP`` (Infoseite). Keine Aussagen über Ursachen, die nicht aus den Daten
folgen; feste Schwellen nur, wenn sie in docs/MARKTLAGE.md definiert sind.
"""

from __future__ import annotations

DISCLAIMER = "Einordnung des Marktumfelds – keine Anlageberatung und kein Zeitpunktsignal."

TITLE = {
    "impuls": "Finanzbedingungs-Impuls",
    "kurve": "Zinskurve (10 minus 2 Jahre)",
    "netto": "Netto-Liquidität der Fed",
    "m2": "Geldmenge M2",
    "stable": "Stablecoin-Menge",
    "cfnai": "Konjunktur (CFNAI, 3-Monats-Schnitt)",
    "trend": "Trend: Nasdaq 100, S&P 500, Bitcoin",
    "ath": "Abstand zum Allzeithoch",
    "breite": "Marktbreite (gleich- zu größengewichtet)",
    "stimmung": "Stimmung",
    "kanal": "Langfristiger Trendkanal",
    "korrelation": "Wie Bitcoin sich mitbewegt",
}

LAYERS = (("fc", "Finanzbedingungen"), ("liq", "Liquidität"), ("konj", "Konjunktur"), ("markt", "Märkte"))

INTRO = {
    "impuls": "Misst, ob Geld in den letzten sechs Monaten billiger und leichter verfügbar geworden ist. Er reagiert "
              "auf Veränderungen, nicht auf das Niveau.",
    "kurve": "Unterschied zwischen der Rendite 10-jähriger und 2-jähriger US-Staatsanleihen.",
    "netto": "Geld, das die US-Notenbank dem Finanzsystem tatsächlich zur Verfügung stellt: Bilanzsumme minus Konto des "
             "Finanzministeriums minus Reverse Repo.",
    "m2": "Bargeld, Giro- und Sparguthaben in den USA – die breite Geldmenge.",
    "stable": "Stablecoins sind das Geld, das im Kryptomarkt bereitsteht.",
    "cfnai": "Fasst 85 Konjunkturdaten der USA zusammen. 0 heißt: Wachstum im langjährigen Trend.",
    "trend": "Die 200-Tage-Linie ist der Durchschnittskurs der letzten rund zehn Monate und das einfachste Maß für die "
             "Grundrichtung.",
    "ath": "Wie weit ein Markt unter seinem bisherigen Höchststand liegt – und wie tief es früher schon ging.",
    "breite": "Vergleicht den gleichgewichteten S&P 500 (jede Firma zählt gleich) mit dem üblichen, nach Größe "
              "gewichteten.",
    "stimmung": "Wie ängstlich oder gierig Anleger gerade sind – gemessen an Kursen, Schwankungen und Absicherungen.",
    "kanal": "Langfristiger Trend der Kurse und wie weit der Kurs gerade darüber oder darunter liegt.",
    "korrelation": "Ob Bitcoin sich gerade wie Tech-Aktien, wie Gold oder wie der Dollar bewegt.",
}

# ---------------------------------------------------------------------------------------------------------------------
# 1 Finanzbedingungs-Impuls
# ---------------------------------------------------------------------------------------------------------------------
STATE_IMPULS = {
    "deutlich_lockerer": "Geld ist in den letzten sechs Monaten deutlich billiger und leichter verfügbar geworden "
                         "(Impuls {wert}). Das ist klarer Rückenwind.",
    "lockerer": "Geld ist in den letzten sechs Monaten etwas billiger und leichter verfügbar geworden (Impuls {wert}).",
    "unveraendert": "Die Finanzierungsbedingungen haben sich in den letzten sechs Monaten kaum verändert "
                    "(Impuls {wert}).",
    "straffer": "Geld ist in den letzten sechs Monaten etwas teurer und knapper geworden (Impuls {wert}).",
    "deutlich_straffer": "Geld ist in den letzten sechs Monaten deutlich teurer und knapper geworden (Impuls {wert}). "
                         "Das ist spürbarer Gegenwind.",
}
DIR_IMPULS = {
    "steigend": "Seit drei Monaten wird der Impuls besser.",
    "fallend": "Seit drei Monaten wird der Impuls schwächer.",
    "seitwärts": "Seit drei Monaten hat er sich kaum bewegt.",
    "unbekannt": "",
}
UP_IMPULS = ("Steigt der Impuls, werden Kredite und Finanzierung leichter. Das stützt erfahrungsgemäß einige Monate "
             "später Liquidität, Konjunktur und Märkte.")
DOWN_IMPULS = ("Fällt der Impuls, wird Geld teurer und knapper. Das bremst erfahrungsgemäß einige Monate später – "
               "zuerst die Liquidität, dann die Konjunktur.")
IMPULS_PARTS = {"dollar": "der Dollar", "rate": "die 10-jährige Zinsrendite", "oil": "der Ölpreis",
                "spread": "der Kreditaufschlag"}
IMPULS_PART_LABEL = {"dollar": "Dollar", "rate": "Zins 10 J.", "oil": "Öl", "spread": "Kreditaufschlag"}
IMPULS_LEAD = ("Finanzbedingungen laufen Liquidität und Konjunktur erfahrungsgemäß voraus; die Länge des Vorlaufs "
               "schwankt (genannt werden 3 bis 9 Monate).")
IMPULS_EFFECT = {True: "entlastet", False: "bremst"}
NFCI_TEXT = {
    "pos": "Der Vergleichsindex der Chicago Fed (NFCI) liegt bei {wert}: straffer als im langjährigen Durchschnitt.",
    "neg": "Der Vergleichsindex der Chicago Fed (NFCI) liegt bei {wert}: lockerer als im langjährigen Durchschnitt.",
}
NFCI_SIGN = ("Achtung, umgekehrtes Vorzeichen: Beim NFCI bedeutet ein Wert über 0 straffer, beim eigenen Impuls ein "
             "Wert über 0 lockerer. Der NFCI misst zudem das Niveau, der Impuls die Veränderung.")
MIXED = "Signale uneinheitlich: Impuls und NFCI zeigen in verschiedene Richtungen."
TOO_SHORT = "zu wenig Historie (mindestens 5 Jahre)"

# ---------------------------------------------------------------------------------------------------------------------
# 2 Zinskurve
# ---------------------------------------------------------------------------------------------------------------------
STATE_KURVE = {
    "invers": "Kurzfristige Zinsen liegen über langfristigen (Abstand {wert}). Eine solche inverse Kurve galt oft als "
              "Warnsignal für die Konjunktur.",
    "flach": "Lang- und kurzfristige Zinsen liegen nah beieinander (Abstand {wert}). Kredite zu vergeben lohnt sich für "
             "Banken nur mäßig.",
    "normal": "Langfristige Zinsen liegen deutlich über kurzfristigen (Abstand {wert}). Kredite zu vergeben lohnt sich "
              "für Banken – das bringt erfahrungsgemäß mehr Geld ins System.",
}
DIR_KURVE = {
    "steigend": "In den letzten drei Monaten ist die Kurve steiler geworden.",
    "fallend": "In den letzten drei Monaten ist die Kurve flacher geworden.",
    "seitwärts": "In den letzten drei Monaten hat sie sich kaum verändert.",
    "unbekannt": "",
}
UP_KURVE = "Wird die Kurve steiler, lohnt sich Kreditvergabe mehr; mehr Kredit bedeutet mehr Geld im System."
DOWN_KURVE = ("Wird sie flacher oder invers, lohnt sich Kreditvergabe weniger – eine inverse Kurve galt in der "
              "Vergangenheit oft als Warnsignal.")
KURVE_REVERT = ("Die Kurve normalisiert sich nach einer Inversion – in der Vergangenheit lagen solche Phasen oft nahe an "
                "Konjunkturabschwüngen.")

# ---------------------------------------------------------------------------------------------------------------------
# 3–5 Liquidität (gemeinsame Stufenlogik Wachstum × Beschleunigung)
# ---------------------------------------------------------------------------------------------------------------------
STATE_GROWTH = {
    "netto": {
        "waechst_zunehmend": "Die Fed stellt mehr Geld bereit als vor einem Jahr ({wert} zum Vorjahr), und das "
                             "Wachstum nimmt zu.",
        "waechst_langsamer": "Die Fed stellt mehr Geld bereit als vor einem Jahr ({wert} zum Vorjahr), aber das "
                             "Wachstum lässt nach.",
        "schrumpft_weniger": "Die Fed stellt weniger Geld bereit als vor einem Jahr ({wert} zum Vorjahr), der Rückgang "
                             "verlangsamt sich aber.",
        "schrumpft_zunehmend": "Die Fed stellt weniger Geld bereit als vor einem Jahr ({wert} zum Vorjahr), und der "
                               "Rückgang beschleunigt sich.",
    },
    "m2": {
        "waechst_zunehmend": "Die Geldmenge wächst ({wert} zum Vorjahr), und das Tempo nimmt zu.",
        "waechst_langsamer": "Die Geldmenge wächst ({wert} zum Vorjahr), aber langsamer als vor drei Monaten.",
        "schrumpft_weniger": "Die Geldmenge ist kleiner als vor einem Jahr ({wert}), der Rückgang verlangsamt sich.",
        "schrumpft_zunehmend": "Die Geldmenge schrumpft ({wert} zum Vorjahr), und der Rückgang beschleunigt sich.",
    },
    "stable": {
        "waechst_zunehmend": "Es liegen mehr Stablecoins bereit als vor einem Jahr ({wert}), und das Wachstum nimmt zu: "
                             "Neues Geld kommt in den Kryptomarkt.",
        "waechst_langsamer": "Es liegen mehr Stablecoins bereit als vor einem Jahr ({wert}), der Zufluss lässt aber "
                             "nach.",
        "schrumpft_weniger": "Es liegen weniger Stablecoins bereit als vor einem Jahr ({wert}), der Abfluss lässt "
                             "aber nach.",
        "schrumpft_zunehmend": "Die Stablecoin-Menge schrumpft ({wert} zum Vorjahr): Geld fließt aus dem Kryptomarkt "
                               "ab.",
    },
}
DIR_GROWTH = {
    "steigend": "Die Vorjahresrate ist in den letzten drei Monaten gestiegen.",
    "fallend": "Die Vorjahresrate ist in den letzten drei Monaten gesunken.",
    "seitwärts": "Die Vorjahresrate hat sich in den letzten drei Monaten kaum verändert.",
    "unbekannt": "",
}
UP_GROWTH = {
    "netto": "Steigt die Netto-Liquidität, ist mehr Geld im Finanzsystem unterwegs – das stützte in der Vergangenheit "
             "oft Aktien und vor allem Bitcoin.",
    "m2": "Wächst die Geldmenge schneller, entsteht mehr Geld; ein Teil fließt erfahrungsgemäß in Vermögenswerte.",
    "stable": "Wächst die Menge, kommt neues Geld in den Kryptomarkt, das für Käufe bereitsteht.",
}
DOWN_GROWTH = {
    "netto": "Fällt sie, wird dem Finanzsystem Geld entzogen – das war in der Vergangenheit oft Gegenwind für riskante "
             "Anlagen.",
    "m2": "Schrumpft die Geldmenge, steht weniger Geld für Konsum und Anlagen bereit.",
    "stable": "Schrumpft die Menge, fließt Geld aus dem Kryptomarkt ab.",
}
NETTO_LEVEL = "Stand {stand} am {datum}; Beschleunigung {beschl} gegenüber vor 13 Wochen."
M2_LEVEL = "Stand {stand} ({datum}); Beschleunigung {beschl} gegenüber vor 3 Monaten."
STABLE_LEVEL = "Gesamtmenge {stand}; über 90 Tage {chg90}."
EXCESS = {
    "pos": "Überschuss-Geld {wert}: Es entsteht mehr Geld, als die Wirtschaft braucht – das fließt erfahrungsgemäß "
           "eher in Vermögenswerte.",
    "neg": "Überschuss-Geld {wert}: Es entsteht weniger Geld, als die Wirtschaft wächst – für Vermögenswerte bleibt "
           "erfahrungsgemäß weniger übrig.",
}
EXCESS_NOTE = "Überschuss-Geld = Vorjahresrate M2 minus Vorjahresrate des nominalen BIP (BIP ab Veröffentlichung)."

# ---------------------------------------------------------------------------------------------------------------------
# 6 Konjunktur
# ---------------------------------------------------------------------------------------------------------------------
STATE_CFNAI = {
    "ueber_trend": "Die US-Wirtschaft wächst schneller als im langjährigen Durchschnitt (Wert {wert}).",
    "im_trend": "Die US-Wirtschaft wächst etwa im langjährigen Trend (Wert {wert}).",
    "unter_trend": "Die US-Wirtschaft wächst langsamer als im langjährigen Trend (Wert {wert}).",
    "schwach": "Die US-Wirtschaft ist deutlich schwächer als üblich (Wert {wert}).",
}
DIR_CFNAI = {
    "steigend": "In den letzten drei Monaten hat sie an Schwung gewonnen.",
    "fallend": "In den letzten drei Monaten hat sie an Schwung verloren.",
    "seitwärts": "In den letzten drei Monaten hat sich wenig geändert.",
    "unbekannt": "",
}
UP_CFNAI = "Steigt der Wert, wächst die Wirtschaft kräftiger – gut für Unternehmensgewinne."
DOWN_CFNAI = "Fällt er, verliert die Wirtschaft an Schwung; deutlich unter null steigt das Rezessionsrisiko."
CFNAI_RECESSION = ("Nach einer Wachstumsphase ging ein Wert unter −0,70 historisch mit steigender "
                   "Rezessionswahrscheinlichkeit einher.")
CFNAI_RECOVERY = "Nach einem Abschwung deutete ein Wert über +0,20 historisch deutlich auf eine Erholung hin."
CFNAI_INFLATION = ("Spät im Aufschwung ging ein Wert über +0,70 historisch mit steigendem Inflationsrisiko einher.")
CFNAI_NOTE = ("Der CFNAI ersetzt den ISM-Index, der nicht kostenlos verfügbar ist; er erscheint mit etwa drei bis vier "
              "Wochen Verzug.")

# ---------------------------------------------------------------------------------------------------------------------
# 7 Trend, Mayer Multiple, Allzeithoch
# ---------------------------------------------------------------------------------------------------------------------
TREND_NAMES = {"^NDX": "Nasdaq 100", "^GSPC": "S&P 500", "BTC-USD": "Bitcoin"}
STATE_TREND = {
    "aufwaerts": "{name} liegt {abstand} über der steigenden 200-Tage-Linie – die Grundrichtung zeigt nach oben.",
    "unklar": "{name} liegt {abstand} {lage} der 200-Tage-Linie, die {neigung} – die Grundrichtung ist unklar.",
    "abwaerts": "{name} liegt {abstand} unter der fallenden 200-Tage-Linie – die Grundrichtung zeigt nach unten.",
}
UP_TREND = ("Steigt der Kurs über eine steigende 200-Tage-Linie, gilt der Aufwärtstrend als intakt.")
DOWN_TREND = ("Fällt er unter eine fallende Linie, gilt der Trend als abwärts gerichtet; Rücksetzer bis zur Linie sind "
              "in Aufwärtstrends aber häufig.")
MAYER = {
    "guenstig": "Mayer Multiple {wert}: Bitcoin kostet deutlich weniger als im Schnitt der letzten 200 Tage – "
                "historisch eine günstige Zone.",
    "normal": "Mayer Multiple {wert}: Bitcoin liegt im üblichen Bereich um den 200-Tage-Schnitt.",
    "erhitzt": "Mayer Multiple {wert}: Bitcoin liegt deutlich über dem 200-Tage-Schnitt – der Markt ist erhitzt.",
    "ueberhitzt": "Mayer Multiple {wert}: Über 2,4 lag Bitcoin in der Vergangenheit meist nahe an Übertreibungen.",
}
MAYER_NOTE = "Mayer Multiple = Kurs geteilt durch den Durchschnitt der letzten 200 Kalendertage (Schwelle 2,4 nach Trace Mayer)."
ATH_LINE = "{name} liegt {abstand} unter seinem Hoch vom {hoch}; der größte Rückgang seit {seit} betrug {max}."
ATH_TOP = "{name} steht auf oder nahe am Allzeithoch (Stand {hoch}); der größte Rückgang seit {seit} betrug {max}."
UP_ATH = "Ein schrumpfender Abstand heißt: Der Markt holt Verluste auf."
DOWN_ATH = "Ein wachsender Abstand heißt: Der Rückgang vertieft sich."

# ---------------------------------------------------------------------------------------------------------------------
# 8 Marktbreite
# ---------------------------------------------------------------------------------------------------------------------
STATE_BREITE = {
    "breit": "Der Anstieg ist breit getragen: Auch kleinere Firmen halten mit den großen mit (3 Monate {chg3}, "
             "12 Monate {chg12}).",
    "gemischt": "Das Bild ist gemischt: Mal führen die großen Konzerne, mal die breite Masse (3 Monate {chg3}, "
                "12 Monate {chg12}).",
    "schmal": "Der Markt wird von wenigen großen Konzernen getragen; die breite Masse bleibt zurück (3 Monate {chg3}, "
              "12 Monate {chg12}).",
}
UP_BREITE = "Steigt das Verhältnis, ziehen viele Firmen mit – ein breiter Aufschwung gilt als gesünder."
DOWN_BREITE = ("Fällt das Verhältnis, während der Markt steigt, tragen nur wenige große Konzerne den Anstieg; das macht "
               "ihn anfälliger.")

# ---------------------------------------------------------------------------------------------------------------------
# 9 Stimmung
# ---------------------------------------------------------------------------------------------------------------------
STATE_FEAR = {
    "extreme_angst": "{markt}: extreme Angst ({wert}).",
    "angst": "{markt}: Angst ({wert}).",
    "neutral": "{markt}: neutral ({wert}).",
    "gier": "{markt}: Gier ({wert}).",
    "extreme_gier": "{markt}: extreme Gier ({wert}).",
}
FEAR_EXTREME = ("Phasen extremer Angst lagen in der Vergangenheit oft nahe an Tiefpunkten, sind aber kein verlässliches "
                "Kaufsignal – die Angst kann anhalten.")
GREED_EXTREME = ("Phasen extremer Gier lagen in der Vergangenheit oft nahe an Zwischenhochs, sind aber kein "
                 "Verkaufssignal – die Gier kann anhalten.")
FEAR_SELF = "Eigener Nachbau ähnlich bekannter Angst-und-Gier-Indizes; Werte weichen von diesen ab."
FEAR_PART = {
    "momentum": "Momentum (S&P 500 zum 125-Tage-Schnitt)",
    "volatilitaet": "Schwankungsangst (VIX zum 50-Tage-Schnitt, umgekehrt)",
    "haefen": "Sichere Häfen (Aktien gegen Staatsanleihen, 20 Tage)",
    "anleihen": "Risikobereitschaft bei Anleihen (Hochzins gegen sichere Anleihen, 20 Tage)",
    "breite": "Breite (gleich- zu größengewichtet, 125 Tage)",
    "putcall": "Absicherungen (Put/Call-Verhältnis, 5 Tage, umgekehrt)",
}
FEAR_PART_WORD = ((25, "Angst"), (45, "eher Angst"), (55, "neutral"), (75, "eher Gier"), (101, "Gier"))
VIX = {
    "ruhig": "VIX {wert}: ruhig – Anleger erwarten kaum Schwankungen.",
    "normal": "VIX {wert}: normal.",
    "nervoes": "VIX {wert}: nervös – Anleger erwarten stärkere Schwankungen.",
    "stress": "VIX {wert}: Stress – Anleger sichern sich teuer gegen Kursstürze ab.",
}
VIX_RATIO = {
    "entspannt": "VIX-Verhältnis {wert}: entspannt.",
    "angespannt": "VIX-Verhältnis {wert}: angespannt.",
    "akute_angst": "VIX-Verhältnis {wert}: akute Angst (die kurzfristige Schwankungserwartung liegt über der "
                   "mittelfristigen).",
}
UP_FEAR = "Steigt der Wert, werden Anleger zuversichtlicher bis gierig."
DOWN_FEAR = "Fällt er, wächst die Angst; sehr niedrige Werte lagen oft nahe an Tiefpunkten, sind aber kein Kaufsignal."
CRYPTO_SOURCE = "Quelle: alternative.me"

# ---------------------------------------------------------------------------------------------------------------------
# 10 Trendkanal
# ---------------------------------------------------------------------------------------------------------------------
STATE_KANAL = {
    "ausverkauf": "{name} liegt weit unter seinem langfristigen Trend – Zone „Ausverkauf“.",
    "guenstig": "{name} liegt deutlich unter seinem langfristigen Trend – Zone „günstig“.",
    "unter_trend": "{name} liegt etwas unter seinem langfristigen Trend.",
    "ueber_trend": "{name} liegt etwas über seinem langfristigen Trend.",
    "teuer": "{name} liegt deutlich über seinem langfristigen Trend – Zone „teuer“.",
    "ueberhitzung": "{name} liegt weit über seinem langfristigen Trend – Zone „Überhitzung“.",
}
KANAL_RANGE = "Je nach Startjahr {von} bis {bis} σ."
KANAL_NOTE = ("Der Kanal verschiebt sich mit jedem neuen Datenpunkt und sagt nichts darüber, wann sich ein Markt dem "
              "Trend wieder annähert.")
KANAL_BTC = "Bitcoin-Daten ab 17.09.2014 (Beginn der Historie bei Yahoo)."
UP_KANAL = "Entfernt sich der Kurs nach oben vom Trend, wird der Markt teurer im Vergleich zu seiner Geschichte."
DOWN_KANAL = "Fällt er unter den Trend, wird er im Vergleich zur Geschichte günstiger."

# ---------------------------------------------------------------------------------------------------------------------
# 11 Korrelation
# ---------------------------------------------------------------------------------------------------------------------
CORR_NAMES = {"^NDX": "Tech-Aktien (Nasdaq 100)", "GC=F": "Gold", "DX-Y.NYB": "dem Dollar"}
CORR = {
    "^NDX": {
        "stark_mit": "Bitcoin bewegt sich derzeit stark wie Tech-Aktien – fällt der Nasdaq, fällt Bitcoin meist mit. "
                     "Als Absicherung gegen Aktienverluste taugt Bitcoin in dieser Phase nicht.",
        "eher_mit": "Bitcoin läuft eher mit Tech-Aktien mit, aber nicht eng.",
        "eigenstaendig": "Bitcoin bewegt sich derzeit weitgehend unabhängig von Tech-Aktien.",
        "gegenlaeufig": "Bitcoin läuft derzeit eher gegen Tech-Aktien.",
    },
    "GC=F": {
        "stark_mit": "Bitcoin bewegt sich derzeit stark wie Gold.",
        "eher_mit": "Bitcoin läuft eher mit Gold mit.",
        "eigenstaendig": "Bitcoin bewegt sich derzeit unabhängig von Gold – „digitales Gold“ zeigt sich in den Kursen "
                         "gerade nicht.",
        "gegenlaeufig": "Bitcoin läuft derzeit eher gegen Gold.",
    },
    "DX-Y.NYB": {
        "stark_mit": "Bitcoin steigt derzeit meist zusammen mit dem Dollar – ungewöhnlich.",
        "eher_mit": "Bitcoin läuft eher mit dem Dollar mit.",
        "eigenstaendig": "Bitcoin bewegt sich derzeit unabhängig vom Dollar.",
        "gegenlaeufig": "Bitcoin läuft eher gegen den Dollar: Ein stärkerer Dollar ging zuletzt eher mit fallendem "
                        "Bitcoin einher.",
    },
}
CORR_MIXED = "uneinheitlich: Tages- und Wochenrenditen ergeben verschiedene Stufen."
CORR_NOTE = ("Rollierende Korrelation der täglichen Renditen über 90 gemeinsame Handelstage; zur Kontrolle 52 Wochen auf "
             "Wochenbasis.")

# ---------------------------------------------------------------------------------------------------------------------
# Gesamtbild
# ---------------------------------------------------------------------------------------------------------------------
TONE_WORD = {"good": "Rückenwind", "warn": "neutral", "bad": "Gegenwind", "none": "keine Daten"}
TONE_SYMBOL = {"good": "▲", "warn": "●", "bad": "▼", "none": "○"}
LAYER_PHRASE = {
    "fc": {"good": "Rückenwind bei den Finanzbedingungen", "warn": "Finanzbedingungen neutral",
           "bad": "Gegenwind bei den Finanzbedingungen", "none": "Finanzbedingungen ohne Daten"},
    "liq": {"good": "Liquidität wächst", "warn": "Liquidität stagniert", "bad": "Liquidität schrumpft",
            "none": "Liquidität ohne Daten"},
    "konj": {"good": "Konjunktur {wort}", "warn": "Konjunktur {wort}", "bad": "Konjunktur {wort}",
             "none": "Konjunktur ohne Daten"},
    "markt": {"good": "Märkte im Aufwärtstrend", "warn": "Märkte ohne klare Richtung",
              "bad": "Märkte im Abwärtstrend", "none": "Märkte ohne Daten"},
}
MEANING = {
    ("good", "good", "good", "good"): "Alle Ebenen stehen auf Rückenwind. Solche Phasen waren in der Vergangenheit "
                                      "freundlich für Aktien und Krypto – Rücksetzer gibt es trotzdem.",
    ("bad", "bad", "bad", "bad"): "Alle Ebenen zeigen Gegenwind. In solchen Phasen fielen Märkte in der Vergangenheit "
                                  "oft weiter; eine Wende kündigte sich meist zuerst bei den Finanzbedingungen an.",
    ("good", "warn", "warn", "bad"): "Die Finanzbedingungen haben sich gelockert, die Märkte spiegeln das noch nicht. "
                                     "Erfahrungsgemäß folgen Liquidität und Konjunktur mit einigen Monaten Verzug.",
    ("good", "good", "warn", "bad"): "Geld wird leichter verfügbar, die Märkte sind aber noch schwach. Oft folgten "
                                     "die Märkte der Liquidität mit Verzug.",
    ("bad", "warn", "good", "good"): "Die Märkte laufen gut, aber die Finanzbedingungen werden straffer. Das ist ein "
                                     "frühes Warnzeichen: Gegenwind kommt oft erst Monate später an.",
    ("bad", "bad", "good", "good"): "Märkte und Konjunktur laufen noch, Geld wird aber knapper. In der Vergangenheit "
                                    "holte die Liquidität die Märkte oft mit Verzug ein.",
    ("warn", "warn", "good", "good"): "Konjunktur und Märkte sind stark, die Geldseite gibt keinen zusätzlichen "
                                      "Schub. Das Umfeld ist freundlich, aber ohne Rückenwind von der Liquidität.",
    ("bad", "bad", "warn", "bad"): "Straffere Finanzbedingungen und schrumpfende Liquidität belasten die Märkte. "
                                   "Eine Entlastung zeigte sich in der Vergangenheit zuerst beim Impuls.",
}
LAYER_MEANING = {
    "fc": {"good": "Geld ist in den letzten Monaten leichter verfügbar geworden.",
           "warn": "Die Finanzbedingungen geben derzeit keine klare Richtung vor.",
           "bad": "Geld ist teurer und knapper geworden; das wirkt mit Verzug."},
    "liq": {"good": "Die Liquidität wächst.", "warn": "Die Liquidität gibt keinen klaren Schub.",
            "bad": "Die Liquidität schrumpft."},
    "konj": {"good": "Die Wirtschaft wächst ordentlich.", "warn": "Die Wirtschaft wächst langsamer als üblich.",
             "bad": "Die Wirtschaft ist schwach."},
    "markt": {"good": "Die Märkte steigen in der Grundrichtung.", "warn": "Die Märkte haben keine klare Grundrichtung.",
              "bad": "Die Märkte fallen in der Grundrichtung."},
}
WATCH = {
    "fc": "Dreht der Finanzbedingungs-Impuls ins Positive (heute {wert}, Schwelle +0,25), wäre das das erste Zeichen "
          "für Entlastung.",
    "netto": "Wächst die Netto-Liquidität wieder schneller (Beschleunigung heute {wert}), würde die Liquidität drehen.",
    "m2": "Beschleunigt sich das Wachstum der Geldmenge (heute {wert}), würde die Liquidität drehen.",
    "konj": "Steigt der CFNAI-Schnitt über −0,70 bzw. 0 (heute {wert}), würde sich die Konjunktur aufhellen.",
    "markt": "Steigt {name} über seine 200-Tage-Linie (Abstand heute {wert}), würde sich das Marktbild aufhellen.",
    "fc_good": "Fällt der Finanzbedingungs-Impuls unter +0,25 (heute {wert}), wäre das das erste Zeichen für "
               "nachlassenden Rückenwind.",
    "none": "Es fehlen Daten, um eine nächste Wende zu benennen.",
}
STALE = "veraltet – letzter Wert vom {datum}"
PENDING = ("Die angezeigte Stufe bleibt „{alt}“, bis „{neu}“ an drei Beobachtungen in Folge gilt (Schutz gegen "
           "Flackern).")
MISSING = "Quelle derzeit nicht verfügbar – {fehler}"
BAD_SERIES = "Reihe fehlerhaft (Einheit weicht ab) – es wird nicht gerechnet."

POSITIONS_INTRO = ("Zur Orientierung, ob eine Position langfristig steigt oder fällt. Kein Verkaufssignal – Sparpläne "
                   "und Steuern (Haltefristen) bleiben davon unberührt.")
POSITION_TREND = {"aufwaerts": "Aufwärtstrend", "unklar": "unklar", "abwaerts": "Abwärtstrend"}

# ---------------------------------------------------------------------------------------------------------------------
# Infoseite
# ---------------------------------------------------------------------------------------------------------------------
HELP = {
    "kette": ("Die Seite folgt einer Kette, die der Makro-Analyst Raoul Pal verwendet: Finanzbedingungen → Liquidität "
              "→ Konjunktur → Märkte. Wird Geld billiger und leichter verfügbar, steigt mit einigen Monaten Verzug "
              "die Liquidität, danach die Konjunktur – und die Märkte reagieren. Jede Ebene wird als Rückenwind, "
              "neutral oder Gegenwind eingeordnet. Verwendet werden nur kostenlose, öffentliche Daten und offen "
              "dokumentierte Formeln; Indizes kommerzieller Anbieter werden nicht nachgebaut. Die Einordnung beschreibt "
              "das Umfeld und ist keine Anlageberatung. Zustände wechseln erst, wenn die neue Stufe an drei "
              "aufeinanderfolgenden Beobachtungen gilt (gegen Flackern); der Zahlenwert ist tagesaktuell."),
    "impuls": ("Der Finanzbedingungs-Impuls fasst vier Größen zusammen: den breiten US-Dollar, die Rendite 10-jähriger "
               "US-Staatsanleihen, den Ölpreis und den Kreditaufschlag für Unternehmensanleihen (Baa minus 10 Jahre). "
               "Für jede wird die Veränderung über 26 Wochen berechnet und mit ihrer eigenen Geschichte verglichen "
               "(Z-Score über alle bisherigen Wochen, mindestens 5 Jahre). Steigende Werte dieser Größen machen Geld "
               "teurer; deshalb wird das Vorzeichen umgedreht: positiv heißt lockerer. Der Index ist der Mittelwert "
               "der vier. Er misst Veränderungen, nicht das Niveau – ein hoher Zins, der nicht weiter steigt, wirkt "
               "neutral. Zum Vergleich wird der NFCI der Chicago Fed gezeigt (Niveau, über 0 = straffer). Grenze: Der "
               "Vorlauf vor Liquidität und Konjunktur schwankt stark (genannt werden 3 bis 9 Monate)."),
    "kurve": ("Die Zinskurve ist der Abstand zwischen 10- und 2-jähriger US-Rendite. Normal ist eine steigende Kurve: "
              "Wer länger Geld verleiht, bekommt mehr Zins. Banken leihen sich kurzfristig Geld und verleihen es "
              "langfristig; eine steile Kurve macht das lohnend. Liegt die kurzfristige Rendite über der langfristigen "
              "(invers), galt das oft als Warnsignal für eine Rezession. Auffällig ist auch die Phase danach: "
              "Normalisiert sich die Kurve nach einer Inversion, lagen Abschwünge in der Vergangenheit oft nahe. "
              "Grenze: Die Zeitabstände schwankten stark, und nicht jede Inversion führte zu einer Rezession."),
    "netto": ("Netto-Liquidität = Bilanzsumme der Fed minus Konto des US-Finanzministeriums (TGA) minus Reverse Repo. "
              "Alle drei Größen werden am selben Mittwoch gemessen; der Reverse Repo wird von Milliarden in Millionen "
              "umgerechnet. Geld auf dem TGA oder im Reverse Repo liegt bei der Fed und arbeitet nicht im Markt. "
              "Bewertet werden die Vorjahresrate und ihre Beschleunigung gegenüber vor 13 Wochen. Grenze: Die Größe "
              "erklärt Marktphasen nicht allein, und der Zusammenhang war nicht in allen Jahren gleich eng."),
    "m2": ("M2 umfasst Bargeld sowie Giro-, Spar- und Termingelder in den USA. Bewertet werden die Vorjahresrate und ihre "
           "Beschleunigung über drei Monate. Das „Überschuss-Geld“ zieht davon die Vorjahresrate des nominalen BIP ab: "
           "Wächst die Geldmenge schneller als die Wirtschaft, bleibt Geld für Vermögenswerte übrig. Das BIP wird erst "
           "ab seiner Veröffentlichung (rund 30 Tage nach Quartalsende) verwendet. Grenze: M2 ist eine Monatsreihe und "
           "wird nachträglich revidiert."),
    "stable": ("Stablecoins sind an den US-Dollar gekoppelte Kryptowährungen (z. B. USDT, USDC). Sie sind das Geld, mit "
               "dem im Kryptomarkt gekauft wird. Gezeigt wird die Summe aller an den US-Dollar gekoppelten Stablecoins "
               "laut DefiLlama, ihre Veränderung über 90 Tage und zum Vorjahr. Wächst die Menge, kommt neues Geld in "
               "den Markt. Grenze: Ein Teil der Stablecoins dient Zahlungen außerhalb des Handels."),
    "cfnai": ("Der Chicago Fed National Activity Index fasst 85 monatliche Konjunkturdaten zusammen (Produktion, "
              "Arbeitsmarkt, Konsum, Aufträge). 0 bedeutet Wachstum im langjährigen Trend. Verwendet wird der "
              "3-Monats-Durchschnitt, der weniger schwankt. Laut Chicago Fed ging ein Wert unter −0,70 nach einer "
              "Wachstumsphase historisch mit steigender Rezessionswahrscheinlichkeit einher, über +0,20 nach einem "
              "Abschwung mit Erholung. Der CFNAI ersetzt den ISM-Index, der nicht kostenlos verfügbar ist. Grenze: "
              "erscheint mit drei bis vier Wochen Verzug und wird revidiert; verwendet werden Werte erst ab "
              "Veröffentlichung."),
    "trend": ("Die 200-Tage-Linie ist der Durchschnitt der letzten 200 Schlusskurse. Liegt der Kurs über einer steigenden "
              "Linie, spricht man von Aufwärtstrend, unter einer fallenden von Abwärtstrend, sonst ist der Trend "
              "unklar. Die Steigung ist die Veränderung der Linie über 20 Handelstage. Für Bitcoin kommt das Mayer "
              "Multiple dazu (Kurs geteilt durch den 200-Kalendertage-Schnitt): Über 2,4 lag Bitcoin historisch oft "
              "nahe an Übertreibungen, unter 0,8 in günstigen Zonen. Der Abstand zum Allzeithoch zeigt, wie tief ein "
              "Markt unter seinem Höchststand liegt – auch für das eigene Portfolio (zeitgewichtet, ohne Ein- und "
              "Auszahlungen). Grenze: Die Linie reagiert spät und erzeugt in Seitwärtsphasen viele Fehlsignale."),
    "breite": ("Verglichen wird ein Fonds, in dem jede S&P-500-Firma gleich viel zählt (RSP), mit dem üblichen Fonds, "
               "in dem große Firmen mehr zählen (SPY). Steigt das Verhältnis, halten die vielen kleineren Firmen mit; "
               "fällt es, tragen wenige große Konzerne den Markt. Bewertet wird die Lage des Verhältnisses zu seiner "
               "200-Tage-Linie. Dieselbe Regel wie beim Trend: über einer steigenden Linie „breit getragen“, unter einer fallenden "
               "„von wenigen Großen getragen“, sonst „gemischt“. Zusätzlich wird die Veränderung über 3 und 12 Monate "
               "gezeigt. Grenze: Kurse ohne Dividenden; die Daten beginnen 2003."),
    "stimmung": ("Krypto: Fear & Greed Index von alternative.me (0 = extreme Angst, 100 = extreme Gier), mit dessen "
                 "eigener Einstufung. Aktien: eigener Nachbau aus bis zu sechs Bestandteilen – Momentum, "
                 "Schwankungsangst (VIX), sichere Häfen (Aktien gegen Staatsanleihen), Risikobereitschaft bei Anleihen, "
                 "Breite und optional Put/Call-Verhältnis. Jeder Bestandteil wird als Perzentilrang über die letzten "
                 "504 Handelstage ausgedrückt; der Index ist der Mittelwert. Die Stufen (unter 25, 25–45, 45–55, 55–75, "
                 "über 75) sind eine eigene Festlegung. Dazu der VIX (Schwankungserwartung der nächsten 30 Tage) und "
                 "das Verhältnis VIX zu VIX3M. Grenze: Werte weichen von bekannten Indizes ab; extreme Werte sind kein "
                 "Kauf- oder Verkaufssignal."),
    "kanal": ("Der Trendkanal legt eine Linie durch die logarithmierten Wochenkurse: beim Nasdaq 100 gegen die Zeit "
              "(ab 1985), bei Bitcoin gegen den Logarithmus der Tage seit dem ersten Block (ab 17.09.2014, Beginn der "
              "Historie bei Yahoo). Die Abweichung wird in Standardabweichungen (σ) der Abstände zur Linie gemessen "
              "und als Farbband gezeigt. Die Bänder reichen von „Ausverkauf“ (unter −2σ) bis „Überhitzung“ (über +2σ). "
              "Zur Kontrolle wird die Linie mit einem um ein und zwei Jahre späteren Start "
              "neu berechnet; die Spannweite steht neben dem Wert. Grenze: Der Kanal verschiebt sich mit jedem neuen "
              "Datenpunkt und sagt nichts darüber, wann sich ein Markt dem Trend wieder annähert."),
    "korrelation": ("Gemessen wird, wie eng sich Bitcoin mit Tech-Aktien (Nasdaq 100), Gold und dem Dollar-Index "
                    "bewegt: Korrelation der täglichen Log-Renditen über die letzten 90 gemeinsamen Handelstage. Nur "
                    "Tage, an denen beide Reihen einen Schluss haben, zählen; Wochenendbewegungen von Bitcoin fließen "
                    "in den folgenden Handelstag ein. Zur Kontrolle dient die Korrelation der Wochenrenditen über 52 "
                    "Wochen. Werte über +0,5 heißen „läuft stark mit“, unter −0,2 „läuft eher gegenläufig“. Grenze: "
                    "Korrelationen ändern sich schnell und sagen nichts über Ursachen."),
    "vergleich": ("In der Vergleichsansicht lassen sich zwei Reihen übereinanderlegen und gegeneinander verschieben. Die "
                  "Korrelation wird auf der Vorjahresveränderung auf Wochenbasis berechnet, nie auf dem Niveau – "
                  "Niveaus steigen oft gemeinsam, ohne zusammenzuhängen. Der „beste Versatz“ wird über die gesamte "
                  "Historie und je 3-Jahres-Fenster gesucht. Wer lange genug schiebt, findet fast immer einen Versatz, "
                  "der gut aussieht. Aussagekräftig ist nur ein Versatz, der über die Jahre ähnlich bleibt."),
}
COMPARE_HINT = ("Wer lange genug schiebt, findet fast immer einen Versatz, der gut aussieht. Aussagekräftig ist nur ein "
                "Versatz, der über die Jahre ähnlich bleibt.")
