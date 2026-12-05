"""SQLite-Zugriff (WAL) mit thread-lokalen Verbindungen und einfachen Migrationen."""

from __future__ import annotations

import contextlib
import json
import logging
import sqlite3
import threading
import time
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from app.util import reqtiming

log = logging.getLogger(__name__)

def fallback(what: str, exc: BaseException, *, quiet: bool = False) -> None:
    """Ein Fehler wird bewusst durch einen Ersatzwert abgefangen: sichtbar machen statt still verschlucken.

    ``quiet`` (DEBUG) nur für erwartbare, folgenlose Fälle (z. B. optionale Zusatzinformation).
    """
    log.log(logging.DEBUG if quiet else logging.WARNING, "%s nicht verfügbar, Ersatzwert wird verwendet: %s: %s", what,
            type(exc).__name__, exc)


CACHE_KB = 4000  # SQLite-Seitencache je Verbindung (vorher 8 000): bei bis zu ~30 Threads sonst > 200 MB (Analyse M6)
SLOW_SQL_S = 0.5  # länger dauernde Anweisungen (oder Wartezeit auf die Schreibsperre) werden als Warnung protokolliert
_WRITE_ERRORS = ("readonly", "read-only", "disk i/o", "disk is full", "database or disk is full", "unable to open",
                 "locked", "malformed")

SCHEMA_FILE = Path(__file__).with_name("schema.sql")

# Weitere Migrationen werden hier angehängt: (version, sql)
MIGRATIONS: list[tuple[int, str | None]] = [
    (1, "__schema__"),
    (2, """
CREATE TABLE IF NOT EXISTS yt_channel (
  handle      TEXT PRIMARY KEY,
  channel_id  TEXT,
  title       TEXT,
  subscribers INTEGER,
  status      TEXT NOT NULL,          -- ok | unresolvable | pending
  error       TEXT,
  method      TEXT,                   -- api | page | pinned
  resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_news_channel ON news_item(channel_id);
CREATE INDEX IF NOT EXISTS ix_news_video ON news_item(video_id);
"""),
    (3, """
-- Erkannte Sparpläne (abgeleitet aus dem Import) und geschätzte Ausführungen seit dem Importstand.
CREATE TABLE IF NOT EXISTS plan (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  key           TEXT NOT NULL UNIQUE,       -- Konto|Asset
  account       TEXT NOT NULL,
  asset_id      TEXT NOT NULL,
  freq          TEXT NOT NULL,              -- weekly | biweekly | semimonthly | monthly | bimonthly | quarterly
  days_json     TEXT,                       -- Ausführungstag(e) im Monat
  weekday       INTEGER,                    -- 0 = Montag (wöchentlich/zweiwöchentlich)
  time_local    TEXT,
  date_only     INTEGER NOT NULL DEFAULT 0,
  amount_eur    TEXT NOT NULL,
  fee_eur       TEXT NOT NULL DEFAULT '0',
  qty_decimals  INTEGER NOT NULL DEFAULT 6,
  funding_asset TEXT,
  funding       TEXT NOT NULL DEFAULT 'cash', -- cash (vom Kontoguthaben) | external (Lastschrift)
  weekend_shift INTEGER NOT NULL DEFAULT 1,
  executions    INTEGER NOT NULL DEFAULT 0,
  first_date    TEXT,
  last_date     TEXT,
  next_due      TEXT,
  confidence    TEXT NOT NULL,              -- hoch | mittel | niedrig
  status        TEXT NOT NULL,              -- active | paused | ended
  enabled       INTEGER,                    -- NULL = automatisch nach Sicherheit, 1/0 = Wahl des Nutzers
  user_amount   TEXT,                       -- vom Nutzer geänderte Sparrate
  detected_at   TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tx_estimate (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  plan_key          TEXT NOT NULL,
  tx_id             TEXT NOT NULL UNIQUE,
  due_date          TEXT NOT NULL,          -- planmäßiger Termin (Idempotenz)
  ts_utc            TEXT NOT NULL,
  date_only         INTEGER NOT NULL DEFAULT 0,
  account           TEXT NOT NULL,
  asset_id          TEXT NOT NULL,
  qty               TEXT NOT NULL,
  price_eur         TEXT NOT NULL,
  value_eur         TEXT NOT NULL,
  fee_eur           TEXT NOT NULL DEFAULT '0',
  funding_asset     TEXT,
  funding           TEXT NOT NULL DEFAULT 'cash',
  price_source      TEXT,
  price_final       INTEGER NOT NULL DEFAULT 0,
  status            TEXT NOT NULL,          -- estimated | confirmed | superseded | missing | dismissed
  user_edited       INTEGER NOT NULL DEFAULT 0,
  matched_tx_id     TEXT,
  missing_import_id INTEGER,
  import_id         INTEGER,
  created_at        TEXT NOT NULL,
  updated_at        TEXT NOT NULL,
  confirmed_at      TEXT,
  note              TEXT,
  UNIQUE(plan_key, due_date)
);
CREATE INDEX IF NOT EXISTS ix_tx_estimate_status ON tx_estimate(status);
"""),
    (4, """
-- In der App erfasste Buchungen (manuell, später Synchronisation mit Börsen/Wallets). Anders als Kurse, News
-- oder Snapshots sind das Primärdaten: sie gehen nur über die Sicherungen bzw. den Gesamtexport nicht verloren.
CREATE TABLE IF NOT EXISTS journal_tx (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  tx_id         TEXT NOT NULL UNIQUE,          -- PF-M-000001 (manuell)
  source        TEXT NOT NULL,                 -- manual | später z. B. binance, bitpanda, wallet
  external_id   TEXT,                          -- Kennung in der Quelle (idempotente Synchronisation)
  group_ref     TEXT,                          -- zusammengehörige Buchungen (z. B. Dividende + Quellensteuer)
  status        TEXT NOT NULL DEFAULT 'active',-- active | deleted | replaced (Teilbuchung per Bearbeiten entfernt)
  ts_utc        TEXT NOT NULL,
  date_only     INTEGER NOT NULL DEFAULT 0,
  type          TEXT NOT NULL,
  tag           TEXT,
  from_account  TEXT, from_asset TEXT, from_qty TEXT,
  to_account    TEXT, to_asset TEXT, to_qty TEXT,
  fee_asset     TEXT, fee_qty TEXT, fee_eur TEXT,
  value_eur     TEXT,
  value_source  TEXT,                          -- Herkunft des EUR-Werts (Eingabe, Schlusskurs, Devisenkurs …)
  orig_price    TEXT, orig_ccy TEXT,
  related_asset TEXT,
  note          TEXT,
  form_json     TEXT,                          -- Formulareingaben (zum Bearbeiten)
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL,
  UNIQUE(source, external_id)
);
CREATE INDEX IF NOT EXISTS ix_journal_tx_status ON journal_tx(status);
CREATE TABLE IF NOT EXISTS journal_asset (
  asset_id      TEXT PRIMARY KEY,
  name          TEXT NOT NULL,
  asset_class   TEXT NOT NULL,                 -- security | crypto | fiat
  quote_source  TEXT NOT NULL DEFAULT 'none',  -- yahoo | coingecko | manual | none
  quote_id      TEXT,
  wkn           TEXT,
  isin          TEXT,
  category      TEXT,
  aliases       TEXT,
  note          TEXT,
  extra_json    TEXT,                          -- z. B. {"tax_type": "etf_equity"}
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS journal_log (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  at          TEXT NOT NULL,
  action      TEXT NOT NULL,                   -- create | update | delete | restore | asset_create | asset_update
  ref         TEXT NOT NULL,                   -- tx_id bzw. asset_id
  before_json TEXT,
  after_json  TEXT
);
"""),
    (5, """
-- CSV-Importe (Börsen, Wallets, Steuertools): Datei, Vorschau je Zeile, Zuordnungen, eigene Formate.
CREATE TABLE IF NOT EXISTS csv_batch (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  filename     TEXT NOT NULL,
  file_sha256  TEXT NOT NULL,
  file_size    INTEGER NOT NULL,
  raw_gz       BLOB NOT NULL,                  -- Originaldatei (gzip) – Nachvollziehbarkeit, erneute Analyse
  profile      TEXT NOT NULL,                  -- binance | bitpanda | … | mapping:<id> | unknown
  account      TEXT NOT NULL,
  options_json TEXT,                           -- Zeitzone, Dezimaltrenner, Standardwährung, Stichtag
  status       TEXT NOT NULL,                  -- mapping | preview | partial | committed | reverted
  summary_json TEXT,
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL,
  committed_at TEXT,
  reverted_at  TEXT
);
CREATE TABLE IF NOT EXISTS csv_row (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  batch_id   INTEGER NOT NULL REFERENCES csv_batch(id) ON DELETE CASCADE,
  idx        INTEGER NOT NULL,
  line       INTEGER,
  rec_json   TEXT NOT NULL,                    -- Vorgang laut Datei (Zwischenformat)
  row_json   TEXT,                             -- Buchung im einheitlichen Format
  status     TEXT NOT NULL,     -- new | known | duplicate | before | ignored | invalid | committed | merged
  decision   TEXT,                             -- include | skip (Wahl des Nutzers)
  value_in   TEXT,                             -- eingegebener EUR-Wert
  fee_in     TEXT,                             -- eingegebener EUR-Wert der Gebühr
  pair_ref   TEXT,                             -- Transfer-Gegenbuchung: b:<idx> (Datei) | j:<tx_id> (Journal)
  pair_conf  TEXT,                             -- hoch | mittel
  pair_ok    INTEGER,                          -- NULL = Vorschlag, 1 = bestätigt, 0 = abgelehnt
  messages   TEXT,
  tx_id      TEXT,
  UNIQUE(batch_id, idx)
);
CREATE INDEX IF NOT EXISTS ix_csv_row_batch ON csv_row(batch_id, status);
CREATE TABLE IF NOT EXISTS csv_symbol (
  symbol     TEXT PRIMARY KEY,                 -- Symbol laut Datei (Großbuchstaben, ggf. mit Koinly-ID)
  asset_id   TEXT,                             -- NULL = Zeilen mit diesem Symbol ignorieren
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS csv_account (
  name       TEXT PRIMARY KEY,                 -- Konto/Wallet laut Datei
  account    TEXT NOT NULL,                    -- Konto in Portfolia
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS csv_mapping (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  name       TEXT NOT NULL,
  spec_json  TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
-- journal_tx: Bezug zum CSV-Import, Transfer-Abgleich; Quellkennung nur für nicht zurückgenommene Buchungen
-- eindeutig (nach „Rückgängig“ kann dieselbe Datei erneut importiert werden).
CREATE TABLE journal_tx_v5 (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  tx_id         TEXT NOT NULL UNIQUE,          -- PF-M-… manuell, PF-C-… CSV, PF-T-… abgeglichener Transfer
  source        TEXT NOT NULL,                 -- manual | csv:<profil> | transfer
  external_id   TEXT,                          -- Kennung in der Quelle (idempotenter Import)
  group_ref     TEXT,
  status        TEXT NOT NULL DEFAULT 'active',-- active | deleted | replaced | merged | reverted
  ts_utc        TEXT NOT NULL,
  date_only     INTEGER NOT NULL DEFAULT 0,
  type          TEXT NOT NULL,
  tag           TEXT,
  from_account  TEXT, from_asset TEXT, from_qty TEXT,
  to_account    TEXT, to_asset TEXT, to_qty TEXT,
  fee_asset     TEXT, fee_qty TEXT, fee_eur TEXT,
  value_eur     TEXT,
  value_source  TEXT,
  orig_price    TEXT, orig_ccy TEXT,
  related_asset TEXT,
  note          TEXT,
  form_json     TEXT,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL,
  batch_id      INTEGER,                       -- CSV-Import
  merged_into   TEXT,                          -- status merged: tx_id des Transfers
  pair_refs     TEXT                           -- Transfer: tx_ids der beiden Einzelbuchungen (kommagetrennt)
);
INSERT INTO journal_tx_v5(id, tx_id, source, external_id, group_ref, status, ts_utc, date_only, type, tag,
  from_account, from_asset, from_qty, to_account, to_asset, to_qty, fee_asset, fee_qty, fee_eur, value_eur,
  value_source, orig_price, orig_ccy, related_asset, note, form_json, created_at, updated_at)
SELECT id, tx_id, source, external_id, group_ref, status, ts_utc, date_only, type, tag,
  from_account, from_asset, from_qty, to_account, to_asset, to_qty, fee_asset, fee_qty, fee_eur, value_eur,
  value_source, orig_price, orig_ccy, related_asset, note, form_json, created_at, updated_at FROM journal_tx;
DROP TABLE journal_tx;
ALTER TABLE journal_tx_v5 RENAME TO journal_tx;
CREATE INDEX IF NOT EXISTS ix_journal_tx_status ON journal_tx(status);
CREATE INDEX IF NOT EXISTS ix_journal_tx_batch ON journal_tx(batch_id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_journal_tx_ext ON journal_tx(source, external_id)
  WHERE external_id IS NOT NULL AND status <> 'reverted';
"""),
    (6, """
-- Kursquellen-Zuordnung für Assets ohne Kursquelle (z. B. Token laut Import „none“): gilt über dem Import.
CREATE TABLE IF NOT EXISTS asset_source (
  asset_id        TEXT PRIMARY KEY,
  quote_source    TEXT NOT NULL DEFAULT 'coingecko',
  quote_id        TEXT,                          -- zugeordnete ID (active) bzw. bester Vorschlag
  status          TEXT NOT NULL,                 -- active | suggested | none | rejected
  origin          TEXT NOT NULL,                 -- auto | user
  confidence      TEXT,                          -- hoch | mittel | niedrig
  reason          TEXT,
  candidates_json TEXT,
  checked_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_asset_source_status ON asset_source(status);
"""),
    (7, """
-- Datenquellen: Börsenkonten und öffentliche Wallet-Adressen, synchronisiert über Connectoren. Zugangsdaten
-- werden nie gespeichert – nur der Name einer Umgebungsvariable (credential_ref).
CREATE TABLE IF NOT EXISTS data_source (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  kind              TEXT NOT NULL,                  -- exchange | wallet
  provider          TEXT NOT NULL,                  -- Börse (kraken, …) bzw. Chain (bitcoin, ethereum, …)
  name              TEXT NOT NULL,                  -- frei wählbar
  account           TEXT NOT NULL,                  -- Konto in Portfolia, auf das gebucht wird
  address           TEXT,                           -- öffentliche Adresse / xpub (nur Wallets, normalisiert)
  credential_ref    TEXT,                           -- Umgebungsvariable mit Zugangsdaten (nur der Name)
  enabled           INTEGER NOT NULL DEFAULT 1,
  status            TEXT NOT NULL DEFAULT 'created',-- created | connected | synced | partial | error
  sync_interval_min INTEGER NOT NULL DEFAULT 0,     -- 0 = nur manuell
  auto_commit       INTEGER NOT NULL DEFAULT 0,     -- Abrufe ohne Überschneidung/unvollständige Zeile übernehmen
  last_run_at       TEXT,
  last_success_at   TEXT,
  last_error        TEXT,                           -- bereinigt (ohne Geheimnisse)
  last_error_at     TEXT,
  next_run_at       TEXT,
  cursor_json       TEXT,                           -- Fortsetzungspunkt des Connectors
  note              TEXT,
  created_at        TEXT NOT NULL,
  updated_at        TEXT NOT NULL,
  UNIQUE(kind, provider, address)
);
CREATE INDEX IF NOT EXISTS ix_data_source_due ON data_source(enabled, next_run_at);
CREATE TABLE IF NOT EXISTS data_source_run (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id      INTEGER NOT NULL REFERENCES data_source(id) ON DELETE CASCADE,
  trigger        TEXT NOT NULL,                     -- manual | schedule | check
  started_at     TEXT NOT NULL,
  finished_at    TEXT,
  status         TEXT NOT NULL,                     -- running | ok | partial | error
  events         INTEGER NOT NULL DEFAULT 0,
  rows_new       INTEGER NOT NULL DEFAULT 0,
  rows_known     INTEGER NOT NULL DEFAULT 0,
  rows_overlap   INTEGER NOT NULL DEFAULT 0,
  rows_committed INTEGER NOT NULL DEFAULT 0,
  batch_id       INTEGER,
  message        TEXT
);
CREATE INDEX IF NOT EXISTS ix_data_source_run ON data_source_run(source_id, id);
-- Herkunft je Buchung: stabile externe Ereignis-ID (anbieter:id), Zeile im Ereignis, Blockchain-Hash, Datenquelle.
ALTER TABLE journal_tx ADD COLUMN event_key TEXT;
ALTER TABLE journal_tx ADD COLUMN event_line INTEGER;
ALTER TABLE journal_tx ADD COLUMN tx_hash TEXT;
ALTER TABLE journal_tx ADD COLUMN datasource_id INTEGER;
CREATE INDEX IF NOT EXISTS ix_journal_tx_event ON journal_tx(event_key);
CREATE INDEX IF NOT EXISTS ix_journal_tx_hash ON journal_tx(tx_hash);
-- Stapel: csv (Datei) | sync (Datenquelle); Quelle der Buchungen (NULL = csv:<profil>).
ALTER TABLE csv_batch ADD COLUMN kind TEXT NOT NULL DEFAULT 'csv';
ALTER TABLE csv_batch ADD COLUMN source TEXT;
ALTER TABLE csv_batch ADD COLUMN datasource_id INTEGER;
ALTER TABLE csv_row ADD COLUMN event_key TEXT;
ALTER TABLE csv_row ADD COLUMN event_line INTEGER;
"""),
    (8, """
-- Zugangsdaten einer Datenquelle, verschlüsselt (AES-256-GCM); der Master-Key liegt nie in der Datenbank.
CREATE TABLE IF NOT EXISTS data_source_secret (
  source_id   INTEGER PRIMARY KEY REFERENCES data_source(id) ON DELETE CASCADE,
  kind        TEXT NOT NULL DEFAULT 'api_key',
  ciphertext  BLOB NOT NULL,                      -- PFC1 ‖ Key-ID ‖ Nonce ‖ Chiffrat+Tag
  key_id      TEXT NOT NULL,                      -- Kennung des Master-Keys (kein Rückschluss auf ihn)
  hint        TEXT,                               -- letzte 4 Zeichen zur Wiedererkennung
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
ALTER TABLE data_source ADD COLUMN key_expires_on TEXT;   -- Ablaufdatum laut Anbieter (Angabe des Nutzers)
ALTER TABLE data_source ADD COLUMN last_check_json TEXT;  -- Ergebnis der letzten Verbindungsprüfung je Recht
ALTER TABLE data_source ADD COLUMN coverage_json TEXT;    -- Abdeckung des letzten Abrufs (Zeitraum, Seiten, Grenzen)
ALTER TABLE data_source_run ADD COLUMN rows_unclear INTEGER NOT NULL DEFAULT 0;
ALTER TABLE data_source_run ADD COLUMN rows_ignored INTEGER NOT NULL DEFAULT 0;
ALTER TABLE data_source_run ADD COLUMN detail_json TEXT;
-- Entscheidungen je Anbieter-Ereignis (z. B. „dauerhaft ignorieren“) – unabhängig von Stapel und Datenquelle.
CREATE TABLE IF NOT EXISTS event_decision (
  event_key  TEXT PRIMARY KEY,
  decision   TEXT NOT NULL,                       -- ignore
  reason     TEXT,
  batch_id   INTEGER,
  decided_at TEXT NOT NULL
);
-- Weitere Anbieter-IDs je Buchung (Bitpanda: Operation, Trade, Transaktionen) für den exakten Abgleich.
CREATE TABLE IF NOT EXISTS journal_event_alias (
  key    TEXT NOT NULL,
  tx_id  TEXT NOT NULL,
  PRIMARY KEY (key, tx_id)
);
-- Abgleich kuratierter Import ↔ Journal: Entscheidung je Paar (covered = Import-Buchung gilt | distinct).
CREATE TABLE IF NOT EXISTS journal_import_link (
  journal_tx_id TEXT NOT NULL,
  import_tx_id  TEXT NOT NULL,
  decision      TEXT NOT NULL,
  decided_at    TEXT NOT NULL,
  PRIMARY KEY (journal_tx_id, import_tx_id)
);
-- Stammdaten entfernter Assets/Währungen (z. B. Bitpanda-UUID → Symbol) – spart wiederholte Abrufe.
CREATE TABLE IF NOT EXISTS ds_asset_cache (
  provider   TEXT NOT NULL,
  remote_id  TEXT NOT NULL,
  kind       TEXT NOT NULL,                       -- asset | currency
  symbol     TEXT,
  name       TEXT,
  asset_type TEXT,
  isin       TEXT,
  fetched_at TEXT NOT NULL,
  PRIMARY KEY (provider, remote_id)
);
"""),
    (9, """
-- Änderungen und Löschungen an Buchungen des kuratierten Imports (Overlay – die Import-Datei bleibt unverändert).
CREATE TABLE IF NOT EXISTS tx_override (
  tx_id       TEXT PRIMARY KEY,
  action      TEXT NOT NULL,                      -- edit | delete
  row_json    TEXT,                               -- bearbeitete Buchung (Spalten wie transactions.csv)
  form_json   TEXT,                               -- Formularwerte (Expertenmodus) zum erneuten Bearbeiten
  base_json   TEXT NOT NULL,                      -- Import-Fassung beim Ändern (Hinweis, wenn ein Import sie ändert)
  import_id   INTEGER,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
-- Zusatzdaten eines Portfolia-Exports (Ordner portfolia/ der Import-ZIP): Einstellungen, Zuordnungen, Kurshistorie.
CREATE TABLE IF NOT EXISTS import_extra (
  import_id  INTEGER NOT NULL,
  name       TEXT NOT NULL,
  data       BLOB NOT NULL,
  PRIMARY KEY (import_id, name)
);
"""),
    (10, """
-- Wallets (nur lesend): Gruppe (z. B. „Ledger“), Beobachtungsdaten (öffentliche Adressen bzw. Kontoschlüssel, Anbieter,
-- stabile Kontokennung – nie private Schlüssel), Fortschritt des laufenden/letzten Abrufs.
ALTER TABLE data_source ADD COLUMN wallet_group TEXT;
ALTER TABLE data_source ADD COLUMN watch_json TEXT;
ALTER TABLE data_source ADD COLUMN progress_json TEXT;
-- Beobachtete Bestände laut Anbieter (Plausibilitätsprüfung gegen die Portfolia-Buchungen des Kontos).
CREATE TABLE IF NOT EXISTS ds_balance (
  source_id   INTEGER NOT NULL REFERENCES data_source(id) ON DELETE CASCADE,
  asset_key   TEXT NOT NULL,                      -- Symbol bzw. Token-Schlüssel wie in den Vorgängen (USDC@ETH:0x…)
  qty         TEXT NOT NULL,                      -- exakt (Decimal als Text)
  name        TEXT,
  note        TEXT,
  observed_at TEXT NOT NULL,
  PRIMARY KEY (source_id, asset_key)
);
-- API-Keys je Anbieter (Etherscan, Routescan, Helius …), verschlüsselt wie data_source_secret.
CREATE TABLE IF NOT EXISTS provider_secret (
  provider    TEXT PRIMARY KEY,
  ciphertext  BLOB NOT NULL,
  key_id      TEXT NOT NULL,
  hint        TEXT,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
"""),
    (11, """
-- Herkunft einer Symbol-Zuordnung: NULL = vom Nutzer, 'abgleich' = aus gleicher Blockchain-Transaktion im
-- kuratierten Import bzw. in App-Buchungen abgeleitet (Anzeige, jederzeit löschbar)
ALTER TABLE csv_symbol ADD COLUMN origin TEXT;
"""),
    (12, """
-- Entscheidungen zu Befunden der Diagnose: übernommene Korrektur (fix, mit Vorher-Zustand je Änderung für
-- „Rückgängig“) oder „geprüft, kein Handlungsbedarf“ (dismiss, gilt nur solange die Befunddaten gleich bleiben).
CREATE TABLE IF NOT EXISTS diag_decision (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  finding_id   TEXT NOT NULL,
  kind         TEXT NOT NULL,                     -- Befundart
  title        TEXT NOT NULL,                     -- Titel des Befunds beim Entscheiden
  action       TEXT NOT NULL,                     -- fix | dismiss
  option       TEXT,                              -- gewählte Lösung (fix)
  option_label TEXT,
  params_json  TEXT,
  ops_json     TEXT,                              -- ausgeführte Änderungen mit Vorher-Zustand
  fingerprint  TEXT,                              -- Prüfsumme der Befunddaten beim Entscheiden
  note         TEXT,
  status       TEXT NOT NULL DEFAULT 'active',    -- active | undone
  created_at   TEXT NOT NULL,
  undone_at    TEXT
);
CREATE INDEX IF NOT EXISTS ix_diag_decision_finding ON diag_decision(finding_id, status);
"""),
    (13, """
-- Importprüfung (additiv, bestehende Tabellen und Daten bleiben unverändert):
-- Stapelaktionen mit Vorher-Zustand je Änderung (Protokoll, Rückgängig, Schutz vor doppelter Ausführung).
CREATE TABLE IF NOT EXISTS import_action (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  token        TEXT NOT NULL UNIQUE,              -- aus der Vorschau: dieselbe Aktion wird nie zweimal ausgeführt
  batch_id     INTEGER NOT NULL,                  -- Prüf-Stapel (ohne Fremdschlüssel: Protokoll bleibt)
  action       TEXT NOT NULL,                     -- suggest | link | skip | include | ignore | reset
  label        TEXT NOT NULL,
  params_json  TEXT,                              -- Auswahl und Filter beim Ausführen
  ops_json     TEXT NOT NULL,                     -- ausgeführte Änderungen mit Vorher-Zustand
  summary_json TEXT,                              -- Anzahl je Wirkung, Bestandswirkung
  status       TEXT NOT NULL DEFAULT 'active',    -- active | undone
  created_at   TEXT NOT NULL,
  undone_at    TEXT
);
CREATE INDEX IF NOT EXISTS ix_import_action_batch ON import_action(batch_id, id);
-- Verknüpfte Quelldatensätze je Buchung: derselbe Vorgang aus einer weiteren Quelle, mit seinen Werten und der
-- Bewertung beim Verknüpfen – Herkunft statt Zusammenführung; die Buchung selbst bleibt unverändert.
CREATE TABLE IF NOT EXISTS tx_link (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  tx_id           TEXT NOT NULL,                  -- vorhandene Buchung (Import oder App)
  source          TEXT NOT NULL,                  -- Quelle des Datensatzes (sync:bitpanda, csv:koinly …)
  ext_id          TEXT,                           -- Kennung des Datensatzes in der Quelle
  event_key       TEXT,
  role            TEXT,                           -- same | out | in | part
  batch_id        INTEGER,
  row_idx         INTEGER,
  action_id       INTEGER,
  record_json     TEXT NOT NULL,                  -- Werte der Quelle (Zeit, Art, Beine, Gebühr, EUR-Wert, Hash, IDs)
  assessment_json TEXT,                           -- Abgleich beim Verknüpfen (Ergebnis, Belege, Abweichungen)
  status          TEXT NOT NULL DEFAULT 'active', -- active | undone
  created_at      TEXT NOT NULL,
  undone_at       TEXT
);
CREATE INDEX IF NOT EXISTS ix_tx_link_tx ON tx_link(tx_id, status);
CREATE INDEX IF NOT EXISTS ix_tx_link_src ON tx_link(source, ext_id);
"""),
    (14, """
-- Kursqualität der Historie (additiv): Ersatzanbieter für die Zeit vor dem Fenster des Hauptanbieters (z. B. CoinGecko-
-- Demo: 365 Tage) mit Ergebnis der Identitätsprüfung im Überlappungszeitraum.
ALTER TABLE series_meta ADD COLUMN alt_series TEXT;      -- z. B. yahoo:ADA-EUR
ALTER TABLE series_meta ADD COLUMN alt_status TEXT;      -- ok | rejected | none | error
ALTER TABLE series_meta ADD COLUMN alt_note TEXT;
ALTER TABLE series_meta ADD COLUMN alt_checked_at TEXT;
-- Abschnitte gehaltener Positionen ohne Marktkurs des Hauptanbieters (bei jeder vollständigen Neuberechnung der
-- Historie ersetzt): alternativer Anbieter, fortgeschrieben, Schätzung (Transaktions-/manueller/erster Marktkurs),
-- kein Kurs.
CREATE TABLE IF NOT EXISTS price_gap (
  asset_id    TEXT NOT NULL,
  kind        TEXT NOT NULL,                     -- alt | interp | tx | manual | first | none
  method      TEXT NOT NULL,                     -- Anzeige der Ersatzmethode
  source      TEXT,                              -- Datenquelle (z. B. yahoo:ADA-EUR, Transaktionen)
  date_from   TEXT NOT NULL,
  date_to     TEXT NOT NULL,
  days        INTEGER NOT NULL,                  -- gehaltene Tage im Abschnitt
  computed_at TEXT NOT NULL,
  PRIMARY KEY (asset_id, date_from, kind)
);
"""),
    (15, """
-- Watchlists (mehrere möglich, eine Standardliste) – beobachtete Werte ohne Bestand; Kurse über dieselbe
-- Marktdaten-Ablage wie das Portfolio (quote_latest, price_daily, series_meta).
CREATE TABLE IF NOT EXISTS watchlist (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  name        TEXT NOT NULL,
  position    INTEGER NOT NULL DEFAULT 0,
  is_default  INTEGER NOT NULL DEFAULT 0,
  created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS watchlist_item (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  list_id      INTEGER NOT NULL REFERENCES watchlist(id) ON DELETE CASCADE,
  quote_source TEXT NOT NULL,                     -- coingecko | yahoo
  quote_id     TEXT NOT NULL,                     -- CoinGecko-ID bzw. Yahoo-Symbol
  asset_class  TEXT NOT NULL DEFAULT 'crypto',    -- crypto | security
  asset_id     TEXT,                              -- zugehöriges Portfolio-Asset (falls vorhanden)
  symbol       TEXT,
  name         TEXT,
  position     INTEGER NOT NULL DEFAULT 0,
  note         TEXT,
  added_at     TEXT NOT NULL,
  UNIQUE (list_id, quote_source, quote_id)
);
CREATE INDEX IF NOT EXISTS ix_watchlist_item_list ON watchlist_item(list_id, position);
"""),
    (16, """
-- Steuerdaten je Steuerjahr (externe Steuerberichte, z. B. Blockpit/Koinly/eigene JSON/CSV): genau eine aktive Datei
-- je Jahr (Unique-Index), ersetzte bzw. entfernte Fassungen bleiben zur Nachvollziehbarkeit erhalten.
CREATE TABLE IF NOT EXISTS tax_file (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  tax_year      INTEGER,                           -- NULL, solange das Jahr nicht eindeutig ist (pending)
  filename      TEXT NOT NULL,
  origin        TEXT NOT NULL,                     -- folder | upload
  path          TEXT,                              -- gespeicherte Datei (Ordner bzw. Upload-Ablage)
  sha256        TEXT NOT NULL,
  size          INTEGER NOT NULL,
  format        TEXT NOT NULL,                     -- json | csv
  parser        TEXT NOT NULL,
  status        TEXT NOT NULL,                     -- pending | active | replaced | removed | rejected
  records       INTEGER NOT NULL DEFAULT 0,
  matched       INTEGER NOT NULL DEFAULT 0,
  unmatched     INTEGER NOT NULL DEFAULT 0,
  conflicts     INTEGER NOT NULL DEFAULT 0,
  years_json    TEXT,                              -- erkannte Jahre (Inhalt, Dateiname)
  warnings_json TEXT,
  errors_json   TEXT,
  created_at    TEXT NOT NULL,                     -- erkannt bzw. hochgeladen
  imported_at   TEXT,                              -- aktiviert
  replaced_at   TEXT,
  replaced_by   INTEGER,
  seen_at       TEXT,                              -- Hinweis „neue Steuerdatei erkannt“ gesehen
  note          TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_tax_file_active ON tax_file(tax_year) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS ix_tax_file_sha ON tax_file(sha256);
CREATE TABLE IF NOT EXISTS tax_record (
  id                  INTEGER PRIMARY KEY AUTOINCREMENT,
  file_id             INTEGER NOT NULL REFERENCES tax_file(id) ON DELETE CASCADE,
  line                INTEGER,
  tax_year            INTEGER,
  transaction_id      TEXT,
  external_id         TEXT,
  asset               TEXT,
  quantity            TEXT,                        -- exakt (Decimal als Text)
  acquisition_date    TEXT,
  disposal_date       TEXT,
  acquisition_cost    TEXT,
  disposal_value      TEXT,
  holding_period_days INTEGER,
  taxable             INTEGER,                     -- 1 | 0 | NULL (unbekannt)
  gain_loss           TEXT,
  tax_category        TEXT,
  source              TEXT,
  comment             TEXT,
  match_status        TEXT NOT NULL DEFAULT 'unmatched',  -- matched | unmatched | conflict
  match_tx            TEXT,
  match_method        TEXT,                        -- external_id | transaction_id | heuristic
  match_note          TEXT
);
CREATE INDEX IF NOT EXISTS ix_tax_record_file ON tax_record(file_id, match_status);
-- Ordnerprüfung: bekannte Dateien (kein erneutes Einlesen bei unveränderter Größe/Änderungszeit)
CREATE TABLE IF NOT EXISTS tax_scan (
  path     TEXT PRIMARY KEY,
  size     INTEGER NOT NULL,
  mtime    TEXT NOT NULL,
  sha256   TEXT,
  file_id  INTEGER,
  seen_at  TEXT NOT NULL,
  message  TEXT
);
"""),
    (17, """
-- Ticker-/Token-Änderungen je Asset: Umbenennung (gleiches Asset, neue Kursquelle/Bezeichnung – wirkt als Overlay)
-- bzw. Umstellung auf ein neues Asset (Kapitalmaßnahme „migration“ je Konto als App-Buchungen, IDs in tx_ids_json).
-- Ausgeblendete Hinweise der Erkennung stehen hier mit kind='hint' und status='dismissed'.
CREATE TABLE IF NOT EXISTS asset_change (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  kind             TEXT NOT NULL,                  -- rename | migration | hint
  old_asset        TEXT NOT NULL,
  new_asset        TEXT,                           -- migration: Ziel-Asset
  ratio            TEXT,                           -- neue Menge je bisheriger Einheit (Decimal als Text)
  effective_date   TEXT,
  old_quote        TEXT,                           -- bisherige Kursquelle (source:id) zur Nachvollziehbarkeit
  new_quote_source TEXT,
  new_quote_id     TEXT,
  new_name         TEXT,
  new_ticker       TEXT,
  status           TEXT NOT NULL,                  -- applied | reverted | dismissed
  origin           TEXT NOT NULL,                  -- user | hint
  hint_key         TEXT,
  tx_ids_json      TEXT,
  alias_created    INTEGER NOT NULL DEFAULT 0,     -- Symbol-Zuordnung (csv_symbol) von dieser Änderung angelegt
  asset_created    INTEGER NOT NULL DEFAULT 0,     -- Ziel-Asset von dieser Änderung angelegt
  note             TEXT,
  created_at       TEXT NOT NULL,
  reverted_at      TEXT
);
CREATE INDEX IF NOT EXISTS ix_asset_change_old ON asset_change(old_asset, status);
CREATE UNIQUE INDEX IF NOT EXISTS ux_asset_change_created ON asset_change(kind, old_asset, created_at);
"""),
    (18, """
-- Dokumentimport (M25): hochgeladene Belege (PDF/Bild) mit Herkunft je Feld. Das Original liegt – sofern gespeichert –
-- unter /data/documents/<sha[:2]>/<sha>.<typ>; extrahierter Text (analysis_json) und Original lassen sich löschen,
-- die abgeleiteten Feldbelege (result_json, ohne Volltext) bleiben für die Nachvollziehbarkeit der Buchungen.
CREATE TABLE IF NOT EXISTS document (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  sha256         TEXT NOT NULL UNIQUE,
  filename       TEXT NOT NULL,
  file_type      TEXT NOT NULL,                  -- pdf | png | jpeg | webp
  size           INTEGER NOT NULL,
  pages          INTEGER,
  stored         INTEGER NOT NULL DEFAULT 0,     -- Original lokal gespeichert
  status         TEXT NOT NULL,                  -- queued | analysed | staged | failed
  doc_type       TEXT,
  provider       TEXT,
  ocr            INTEGER NOT NULL DEFAULT 0,
  stack_id       TEXT,                           -- Upload-Stapel
  batch_id       INTEGER,                        -- Prüf-Stapel (csv_batch) der Vorgänge
  analysis_json  TEXT,                           -- Zeilen mit Belegstellen (Volltext; löschbar)
  result_json    TEXT,                           -- Vorgänge, Feldbelege, Recherche-Protokoll (ohne Volltext)
  overrides_json TEXT,                           -- Korrekturen des Nutzers je Vorgang und Feld
  supersedes     INTEGER,                        -- frühere Fassung desselben Belegs (gleiche Kennung, andere Datei)
  error          TEXT,
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL,
  text_deleted_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_document_stack ON document(stack_id);
CREATE TABLE IF NOT EXISTS document_stack (
  id           TEXT PRIMARY KEY,
  status       TEXT NOT NULL,                    -- running | done | failed | cancelled
  options_json TEXT,
  summary_json TEXT,
  created_at   TEXT NOT NULL,
  finished_at  TEXT
);
"""),
    (19, """
-- Referenzbestände (M27): vom Nutzer bestätigte Kontostände zum Stichtag (z. B. Kontoauszug). Reiner Prüfwert für den
-- Soll-Ist-Abgleich der Diagnose – keine Buchung, wirkt nie auf Bestand, Lots oder Steuer. Löschen setzt nur den
-- Status (Nachvollziehbarkeit); fehlt ein Referenzbestand, gilt er als unbekannt, nicht als 0.
CREATE TABLE IF NOT EXISTS reference_balance (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  account     TEXT NOT NULL,
  asset_id    TEXT NOT NULL,
  qty         TEXT NOT NULL,                     -- Decimal als Text (exakt)
  as_of       TEXT NOT NULL,                     -- Stichtag (ISO-Datum, Ende des Tages Ortszeit)
  source      TEXT NOT NULL DEFAULT 'statement', -- statement (Kontoauszug) | api (Anzeige beim Anbieter) | other
  note        TEXT,
  status      TEXT NOT NULL DEFAULT 'active',    -- active | deleted
  created_at  TEXT NOT NULL,
  deleted_at  TEXT
);
CREATE INDEX IF NOT EXISTS ix_reference_balance_pos ON reference_balance(account, asset_id, status);
CREATE UNIQUE INDEX IF NOT EXISTS ux_reference_balance ON reference_balance(account, asset_id, as_of, qty, created_at);
"""),
    (20, """
-- M28 (additiv): Referenzbestand mit exaktem Zeitpunkt und Zeitzone; Entscheidungen der Diagnose mit Prüfsumme der
-- Vorschau (Schutz vor doppelter Ausführung), betroffenen Buchungen, Datenstand und Wirkung.
ALTER TABLE reference_balance ADD COLUMN as_of_ts TEXT;   -- exakter Zeitpunkt (UTC, ISO 8601), optional
ALTER TABLE reference_balance ADD COLUMN tz TEXT;         -- Zeitzone des Belegs/Anbieters (IANA), optional
ALTER TABLE reference_balance ADD COLUMN basis TEXT;      -- booking | value: Buchungs- bzw. Wertstellungstag
ALTER TABLE diag_decision ADD COLUMN token TEXT;          -- Prüfsumme der Vorschau (fix) – je Vorschau nur einmal
ALTER TABLE diag_decision ADD COLUMN tx_ids_json TEXT;    -- betroffene Buchungen
ALTER TABLE diag_decision ADD COLUMN data_version TEXT;   -- Datenstand beim Entscheiden
ALTER TABLE diag_decision ADD COLUMN effects_json TEXT;   -- Wirkung (Bestände, Steuerjahre) laut Vorschau
CREATE UNIQUE INDEX IF NOT EXISTS ux_diag_decision_token ON diag_decision(token) WHERE token IS NOT NULL;
"""),
    (21, """
-- M29 (additiv): Evidenzrecherche der Diagnose. Ein Lauf liest bei einer Datenquelle nur (kein Abrufstand, keine
-- Buchung, kein Prüf-Stapel); die Ergebnisse liegen getrennt in ``diag_research_event`` und sind erst nach einer
-- ausdrücklichen Freigabe ein Importkandidat (Prüf-Stapel) – gebucht wird in einem weiteren, eigenen Schritt.
CREATE TABLE IF NOT EXISTS diag_research (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id   INTEGER NOT NULL,
  account     TEXT,
  asset       TEXT,
  win_from    TEXT,                -- gesuchtes Fenster (UTC, ISO 8601), NULL = ganze Historie
  win_to      TEXT,
  status      TEXT NOT NULL,       -- running | done | partial | cancelled | error
  rounds      INTEGER NOT NULL DEFAULT 0,
  events      INTEGER NOT NULL DEFAULT 0,   -- vom Anbieter geliefert
  staged      INTEGER NOT NULL DEFAULT 0,   -- davon im Fenster und neu abgelegt
  complete    INTEGER NOT NULL DEFAULT 0,   -- Anbieter meldet vollständigen Abruf
  message     TEXT,
  cursor_json TEXT,                -- Fortsetzungspunkt eines abgebrochenen bzw. teilweisen Laufs
  started_at  TEXT NOT NULL,
  finished_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_diag_research_source ON diag_research(source_id, id);
CREATE TABLE IF NOT EXISTS diag_research_event (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id   INTEGER NOT NULL,
  event_key   TEXT NOT NULL,       -- Ereignis-ID des Anbieters (``anbieter:id``) – je Quelle nur einmal
  ts          TEXT NOT NULL,       -- Zeitpunkt des Ereignisses (UTC, ISO 8601)
  run_id      INTEGER,
  lines_json  TEXT NOT NULL,       -- normalisierte Zeilen (Rec) wie im Prüf-Stapel
  status      TEXT NOT NULL DEFAULT 'new',   -- new | staged | dismissed
  batch_id    INTEGER,             -- Prüf-Stapel, in den der Kandidat auf Freigabe gelegt wurde
  created_at  TEXT NOT NULL,
  decided_at  TEXT,
  UNIQUE(source_id, event_key)
);
CREATE INDEX IF NOT EXISTS ix_diag_research_event_ts ON diag_research_event(source_id, status, ts);
"""),
    (22, """
-- Financial Integrity (additiv): Herkunft eines Datei-Stapels (Archiv, Eintrag, Tabellenblatt, Prüfsummen, Format)
-- und Datei-Uploads, die einer Datenquelle zugeordnet sind (beliebige Börse als Dateiquelle).
ALTER TABLE csv_batch ADD COLUMN origin_json TEXT;
CREATE INDEX IF NOT EXISTS ix_csv_batch_sha ON csv_batch(file_sha256);
"""),
    (23, """
-- Asset zusammenführen: Zwillingskennung (alias_asset) wird auf das Haupt-Asset (target_asset) abgebildet – ohne neue
-- Buchung, umkehrbar (status 'reverted'), mit Vorschau-Zusammenfassung als Protokoll.
CREATE TABLE IF NOT EXISTS asset_merge (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  alias_asset   TEXT NOT NULL,
  target_asset  TEXT NOT NULL,
  status        TEXT NOT NULL DEFAULT 'active',   -- active | reverted
  note          TEXT,
  summary_json  TEXT,
  created_at    TEXT NOT NULL,
  reverted_at   TEXT
);
CREATE INDEX IF NOT EXISTS ix_asset_merge_status ON asset_merge(status, alias_asset);
CREATE UNIQUE INDEX IF NOT EXISTS ux_asset_merge_row ON asset_merge(alias_asset, target_asset, created_at);
"""),
    (24, """
-- Dauerhafte Entscheidungsregeln (nur Hinweise/Verdacht, ohne Datenänderung) und Autopilot-Läufe
CREATE TABLE IF NOT EXISTS decision_rule (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  kind            TEXT NOT NULL,
  account         TEXT,
  asset           TEXT,
  max_status      TEXT NOT NULL DEFAULT 'hinweis',  -- hinweis | verdacht
  note            TEXT,
  status          TEXT NOT NULL DEFAULT 'active',   -- active | off
  created_at      TEXT NOT NULL,
  off_at          TEXT,
  applied_count   INTEGER NOT NULL DEFAULT 0,
  last_applied_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_decision_rule_status ON decision_rule(status);
CREATE UNIQUE INDEX IF NOT EXISTS ux_decision_rule_row
  ON decision_rule(kind, COALESCE(account, ''), COALESCE(asset, ''), max_status, created_at);
CREATE TABLE IF NOT EXISTS autopilot_run (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  token         TEXT NOT NULL UNIQUE,
  trigger       TEXT NOT NULL,
  status        TEXT NOT NULL DEFAULT 'ok',   -- ok | error | reverted
  summary_json  TEXT,
  created_at    TEXT NOT NULL,
  reverted_at   TEXT
);
CREATE INDEX IF NOT EXISTS ix_autopilot_run_created ON autopilot_run(created_at);
"""),
    (25, """
-- Konten zusammenführen: dasselbe Konto/Depot unter zwei Namen (Zuordnung, keine Buchung)
CREATE TABLE IF NOT EXISTS account_merge (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  alias_account TEXT NOT NULL,
  target_account TEXT NOT NULL,
  status        TEXT NOT NULL DEFAULT 'active',   -- active | reverted
  note          TEXT,
  summary_json  TEXT,
  created_at    TEXT NOT NULL,
  reverted_at   TEXT
);
CREATE INDEX IF NOT EXISTS ix_account_merge_status ON account_merge(status, alias_account);
CREATE UNIQUE INDEX IF NOT EXISTS ux_account_merge_row ON account_merge(alias_account, target_account, created_at);
"""),
    (26, """
-- Konfliktklärung: Klärungsfälle (Gruppen zusammengehöriger Befunde) mit Dossier/Hypothesen/Frage, Läufe mit
-- Dokumentation (Belege, Kandidaten, Ausschlüsse, Simulation, Entscheidung, Wirkung); Bestandsnachweise erweitern
-- den Referenzbestand (Unterkonto, Umfang, gebundene Mengen, gezielte Anforderung durch einen Klärungsfall)
CREATE TABLE IF NOT EXISTS clarify_case (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  case_key      TEXT NOT NULL UNIQUE,
  kind          TEXT NOT NULL DEFAULT 'group',   -- group | unsupported
  status        TEXT NOT NULL,   -- offen | wartet_bestand | wartet_info | blockiert | umfang | geloest | zurueck
  title         TEXT NOT NULL,
  accounts_json TEXT,
  assets_json   TEXT,
  finding_ids_json TEXT,
  tx_ids_json   TEXT,
  dims_json     TEXT,
  state_json    TEXT,
  evidence_fp   TEXT,
  data_version  TEXT,
  note          TEXT,
  opened_count  INTEGER NOT NULL DEFAULT 1,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL,
  resolved_at   TEXT,
  reopened_at   TEXT
);
CREATE INDEX IF NOT EXISTS ix_clarify_case_status ON clarify_case(status);
CREATE TABLE IF NOT EXISTS clarify_run (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  token         TEXT NOT NULL UNIQUE,
  case_key      TEXT NOT NULL,
  trigger       TEXT NOT NULL,   -- auto | manual | bestand | import | folgelauf
  outcome       TEXT NOT NULL,   -- geloest | wartet | blockiert | umfang | keine_aenderung | fehlgeschlagen
  detail_json   TEXT,
  bulk_id       TEXT,
  decision_ids_json TEXT,
  status        TEXT NOT NULL DEFAULT 'ok',      -- ok | undone
  created_at    TEXT NOT NULL,
  undone_at     TEXT
);
CREATE INDEX IF NOT EXISTS ix_clarify_run_case ON clarify_run(case_key, id);
ALTER TABLE reference_balance ADD COLUMN subaccount TEXT;      -- Unterkonto beim Anbieter (Anzeige/Zuordnung)
ALTER TABLE reference_balance ADD COLUMN scope TEXT;           -- spot | funding | derivatives | combined
ALTER TABLE reference_balance ADD COLUMN qty_locked TEXT;      -- gebundene Menge (Aufträge, Marktplatz, Staking)
ALTER TABLE reference_balance ADD COLUMN qty_margin TEXT;      -- gebundene Margin (Derivate), nur Angabe
ALTER TABLE reference_balance ADD COLUMN qty_pnl TEXT;         -- offenes Ergebnis (Derivate), nur Angabe
ALTER TABLE reference_balance ADD COLUMN members_json TEXT;    -- combined: Konten, die zusammengefasst angezeigt werden
ALTER TABLE reference_balance ADD COLUMN case_key TEXT;        -- für diesen Klärungsfall gezielt erfasst
"""),
    (27, """
-- Konto entfernen: Buchungen eines Kontos ausblenden (Überlagerung nach Buchungskennung, keine Löschung, rückgängig)
CREATE TABLE IF NOT EXISTS account_remove (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  account       TEXT NOT NULL,
  status        TEXT NOT NULL DEFAULT 'active',   -- active | reverted
  tx_ids_json   TEXT NOT NULL,                    -- zum Zeitpunkt des Entfernens ausgeblendete Buchungen
  note          TEXT,
  summary_json  TEXT,
  created_at    TEXT NOT NULL,
  reverted_at   TEXT
);
CREATE INDEX IF NOT EXISTS ix_account_remove_status ON account_remove(status, account);
"""),
    (28, """
-- Kontenverwaltung: selbst angelegte Konten (auch ohne Buchungen) und Stammdaten über dem Import (Broker, Depotgruppe,
-- Notiz). Überlagerung – die Import-Datei bleibt unverändert.
CREATE TABLE IF NOT EXISTS account_meta (
  account      TEXT PRIMARY KEY,
  broker       TEXT,
  depot_group  TEXT,
  note         TEXT,
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL
);
"""),
    (29, """
-- Quellenübernahme (API maßgeblich) je Konto: gestaffelter Vollabruf der Datenquelle (nur lesend), Beweis, Spender
-- (EUR-Werte/Einordnungen aus dem kuratierten Import) und das Protokoll der Übernahme (Korrektur der Diagnose +
-- Stapelaktion), damit sie als Ganzes zurückgenommen werden kann. Vorübergehender Zustand – nicht Teil des Exports.
CREATE TABLE IF NOT EXISTS ds_takeover (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id     INTEGER NOT NULL,
  status        TEXT NOT NULL,       -- fetching | staged | running | applied | undone | failed | discarded
  message       TEXT,
  events_json   TEXT,                -- normalisierte Vorgänge des Vollabrufs (wie im Prüf-Stapel)
  meta_json     TEXT,                -- Abdeckung, beobachtete Bestände, Lücken des Abrufs
  donors_json   TEXT,                -- Spender je Zeile der Quelle (Kennung → EUR-Wert/Einordnung)
  result_json   TEXT,                -- Ergebnis der Übernahme (Zähler, Nachprüfung)
  decision_id   INTEGER,             -- Korrektur der Diagnose (ausgeblendete Buchungen)
  action_id     INTEGER,             -- Stapelaktion (gebuchte Vorgänge der Quelle)
  batch_id      INTEGER,
  created_at    TEXT NOT NULL,
  applied_at    TEXT,
  undone_at     TEXT
);
CREATE INDEX IF NOT EXISTS ix_ds_takeover_source ON ds_takeover(source_id, id);
"""),
    (30, """
-- Bankunterlagen (DKB-Abruf): Einstellungen je Datenquelle, Läufe und Index der abgerufenen Dokumente. Die Dateien
-- liegen im Dokumentenordner (Kategorie/Konto/Datei); der Index verhindert doppelte Abrufe und
-- hält fest, was ausgewertet ist.
-- Kein Passwort in der Datenbank – es wird je Lauf eingegeben und nur im Arbeitsspeicher gehalten.
CREATE TABLE IF NOT EXISTS bank_source (
  source_id    INTEGER PRIMARY KEY,
  username     TEXT,
  folder       TEXT,             -- Unterordner unterhalb des Dokumentenordners
  mfa_device   INTEGER NOT NULL DEFAULT 0,
  evaluate     INTEGER NOT NULL DEFAULT 1,   -- Depot-Abrechnungen nach dem Abruf automatisch auswerten
  updated_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bank_run (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id    INTEGER NOT NULL,
  status       TEXT NOT NULL,    -- running | awaiting_2fa | fetching | evaluating | ok | partial | error | cancelled
  message      TEXT,
  total        INTEGER NOT NULL DEFAULT 0,
  done         INTEGER NOT NULL DEFAULT 0,
  summary_json TEXT,
  started_at   TEXT NOT NULL,
  finished_at  TEXT
);
CREATE INDEX IF NOT EXISTS ix_bank_run_source ON bank_run(source_id, id);
CREATE TABLE IF NOT EXISTS bank_doc (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id    INTEGER NOT NULL,
  doc_id       TEXT NOT NULL,    -- Kennung der Bank
  category     TEXT,
  doctype      TEXT,
  account      TEXT,
  doc_date     TEXT,
  subject      TEXT,
  rel_path     TEXT NOT NULL,    -- relativ zum Ordner der Datenquelle
  sha256       TEXT,
  size         INTEGER,
  checksum_ok  INTEGER,
  status       TEXT NOT NULL DEFAULT 'downloaded',   -- downloaded | evaluated | archived | error
  note         TEXT,
  run_id       INTEGER,
  stack_id     TEXT,             -- Dokumentimport (Auswertung der Depot-Abrechnung)
  fetched_at   TEXT NOT NULL,
  UNIQUE(source_id, doc_id)
);
CREATE INDEX IF NOT EXISTS ix_bank_doc_status ON bank_doc(source_id, status);
"""),
    (31, """
-- Beleg ↔ Buchung (n:m): Eine Buchung hat bis zu mehrere Belege (Abrechnung, Ausführungsanzeige, Auftragsbestätigung,
-- Kosteninformation), ein Beleg gehört zu mehreren Buchungen (Verkauf mit Steuerzeilen, Kapitalmaßnahme, Depotauszug).
-- ``tx_id`` ist die stabile Buchungs-ID (Import-ID bzw. journal_tx.tx_id); ``ref`` die normalisierte Auftragsnummer
-- zum Wiederauflösen, falls sich Import-IDs ändern. Nur Metadaten – der Beleg selbst liegt in ``document``.
CREATE TABLE IF NOT EXISTS tx_document (
  tx_id       TEXT NOT NULL,
  document_id INTEGER NOT NULL REFERENCES document(id) ON DELETE CASCADE,
  role        TEXT NOT NULL,        -- abrechnung | ausfuehrung | order | kosteninformation | kapitalmassnahme |
                                    -- depotauszug | ertrag | beleg
  source      TEXT NOT NULL,        -- auto | amend | manual | backfill
  ref         TEXT,
  created_at  TEXT NOT NULL,
  PRIMARY KEY (tx_id, document_id)
);
CREATE INDEX IF NOT EXISTS ix_tx_document_doc ON tx_document(document_id);
"""),
    (32, """
-- DKB-Dokumentindex: strukturierte Kennungen aus dem Inhalt (Unterart, Bezug auf andere Belege, Auftragsnummer,
-- Seite, Menge/Kurs der Kosteninformation …) als JSON – ohne Personendaten und Beträge, die nicht für die Zuordnung
-- gebraucht werden.
ALTER TABLE bank_doc ADD COLUMN meta TEXT;
"""),
    (33, """
-- News-Intelligence: Artikelinhalt (Stufe B), strukturierte KI-Analyse, Ereignisgruppen, KI-Nutzung, Tagesberichte.
-- Alle Tabellen hängen per ON DELETE CASCADE an news_item: die Aufbewahrungsfrist (retention_days) löscht mit.
CREATE TABLE IF NOT EXISTS news_content (
  item_id       INTEGER PRIMARY KEY REFERENCES news_item(id) ON DELETE CASCADE,
  status        TEXT NOT NULL,          -- pending | success | partial | blocked | failed
  reason        TEXT,                   -- Kurzgrund bei partial/blocked/failed (kein Rohtext der Gegenstelle)
  final_url     TEXT,
  canonical_url TEXT,
  http_status   INTEGER,
  title         TEXT,
  author        TEXT,
  published_at  TEXT,
  lang          TEXT,
  image_url     TEXT,
  content       TEXT,                   -- bereinigter Text, Absätze durch Leerzeile getrennt (kein HTML)
  excerpt       TEXT,
  word_count    INTEGER,
  quality       REAL,
  content_hash  TEXT,
  priority      REAL,
  attempts      INTEGER NOT NULL DEFAULT 0,
  next_attempt  TEXT,
  fetched_at    TEXT,
  created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_news_content_status ON news_content(status, next_attempt);

CREATE TABLE IF NOT EXISTS news_analysis (
  item_id        INTEGER PRIMARY KEY REFERENCES news_item(id) ON DELETE CASCADE,
  input_hash     TEXT NOT NULL,         -- Hash aus Titel, Inhalt/Teaser, Prompt- und Schemaversion
  provider       TEXT NOT NULL,
  model          TEXT NOT NULL,
  prompt_version INTEGER NOT NULL,
  basis          TEXT NOT NULL,         -- fulltext | excerpt | teaser
  category       TEXT,
  scope          TEXT,                  -- asset | sector | market | macro | other
  sentiment      TEXT,                  -- positiv | neutral | negativ | gemischt | unklar
  importance     REAL,
  confidence     REAL,
  summary        TEXT,
  result_json    TEXT NOT NULL,
  input_tokens   INTEGER,
  output_tokens  INTEGER,
  analyzed_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_news_analysis_time ON news_analysis(analyzed_at);

CREATE TABLE IF NOT EXISTS news_event (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  title      TEXT NOT NULL,
  category   TEXT,
  first_seen TEXT NOT NULL,
  last_seen  TEXT NOT NULL,
  n_items    INTEGER NOT NULL DEFAULT 0,
  n_sources  INTEGER NOT NULL DEFAULT 0,
  main_item  INTEGER,
  locked     INTEGER NOT NULL DEFAULT 0   -- 1 = manuell bestätigt/korrigiert: keine automatische Neuzuordnung
);
CREATE INDEX IF NOT EXISTS ix_news_event_seen ON news_event(last_seen);

CREATE TABLE IF NOT EXISTS news_event_item (
  item_id  INTEGER PRIMARY KEY REFERENCES news_item(id) ON DELETE CASCADE,
  event_id INTEGER NOT NULL REFERENCES news_event(id) ON DELETE CASCADE,
  score    REAL NOT NULL,
  method   TEXT NOT NULL,               -- title | entities | llm | manual
  added_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_news_event_item_ev ON news_event_item(event_id);

-- Abgelehnte Zusammenführungen (manuelle Korrektur): dieses Paar wird nie wieder automatisch gruppiert.
CREATE TABLE IF NOT EXISTS news_event_split (
  item_id  INTEGER NOT NULL,
  other_id INTEGER NOT NULL,
  PRIMARY KEY (item_id, other_id)
) WITHOUT ROWID;

-- KI-Nutzung je Tag und Anbieter (Anfragen, tatsächliche Tokens laut Antwort, Fehler, Kontingenttreffer).
-- Tag: Gemini nach Pacific Time (Tageskontingent setzt um Mitternacht Pacific zurück), Claude nach lokaler Zeit.
CREATE TABLE IF NOT EXISTS ai_usage (
  day           TEXT NOT NULL,
  provider      TEXT NOT NULL,
  requests      INTEGER NOT NULL DEFAULT 0,
  input_tokens  INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0,
  errors        INTEGER NOT NULL DEFAULT 0,
  quota_hits    INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, provider)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS news_report (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  day          TEXT NOT NULL,           -- Berichtstag (lokal, Europe/Berlin)
  version      INTEGER NOT NULL,        -- 1 = automatisch erzeugt, höher = manuell neu erzeugt
  provider     TEXT NOT NULL,
  model        TEXT NOT NULL,
  period_from  TEXT NOT NULL,           -- betrachteter Nachrichtenzeitraum (UTC)
  period_to    TEXT NOT NULL,
  content_json TEXT NOT NULL,
  n_items      INTEGER NOT NULL DEFAULT 0,
  created_at   TEXT NOT NULL,
  UNIQUE (day, version)
);
"""),
    (34, """
-- News merken (★): gemerkte Meldungen bleiben dauerhaft (Aufbewahrungsfrist überspringt sie), optional mit Notiz.
ALTER TABLE news_item ADD COLUMN saved_at TEXT;
ALTER TABLE news_item ADD COLUMN note TEXT;
CREATE INDEX IF NOT EXISTS ix_news_saved ON news_item(saved_at);
"""),
    (35, """
-- Transkripte auf Wunsch: Zeitpunkt, zu dem Kernaussagen für ein Video angefordert wurden (Knopf auf der Karte).
ALTER TABLE news_item ADD COLUMN tr_requested_at TEXT;
CREATE INDEX IF NOT EXISTS ix_news_tr_requested ON news_item(tr_requested_at);
"""),
    (36, """
-- Transferentscheidung zu einer bereits gebuchten Gegenbuchung (Journalpartner): Revision des Partners zum Zeitpunkt
-- der Entscheidung. Ändert sich der Partner danach, gilt die Entscheidung nicht mehr (neu bestätigen).
ALTER TABLE csv_row ADD COLUMN pair_rev TEXT;
"""),
    (37, None),  # Schreibrevisionen und Besitzkennungen – siehe _migration_37()
    (38, None),  # Schreibrevisionen für Konto-Zuordnungen und Journal-Assets – siehe _migration_38()
    (39, None),  # Schreibrevisionen für Asset-Änderungen und Sparplan-Buchungen – siehe _migration_39()
    (40, None),  # Stichtag: Eröffnungsstand, Freigaben, Korrekturen – siehe _migration_40()
    (41, """
-- Discovery & Intelligence (0.108.0): eigenständige Research-Daten. Keine Verbindung zu Buchungen, Ledger oder Steuer;
-- bewusst nicht in REV_TABLES (ändern weder Diagnose-Datenstand noch Portfolio-Zwischenspeicher).
CREATE TABLE IF NOT EXISTS disc_company (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  cik          INTEGER,                         -- SEC Central Index Key (US-Emittenten), sonst NULL
  ticker       TEXT NOT NULL,                   -- Haupt-Ticker (Großbuchstaben)
  exchange     TEXT,
  yahoo_symbol TEXT,                            -- Kursreihe yahoo:<Symbol> (gemeinsame Kursablage)
  name         TEXT NOT NULL,
  sector       TEXT,
  industry     TEXT,
  country      TEXT,
  sic          TEXT,
  listed       INTEGER NOT NULL DEFAULT 1,      -- 1 = börsennotiert nachgewiesen
  status       TEXT NOT NULL DEFAULT 'neu',     -- neu | beobachten | zurueckgestellt | verworfen
  origin       TEXT NOT NULL,                   -- news | ki | manuell | sec
  note         TEXT,
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_disc_company_ticker ON disc_company(ticker);
CREATE UNIQUE INDEX IF NOT EXISTS ux_disc_company_cik ON disc_company(cik) WHERE cik IS NOT NULL;
CREATE TABLE IF NOT EXISTS disc_alias (
  kind       TEXT NOT NULL,                     -- name | ticker | former_name
  value_norm TEXT NOT NULL,
  company_id INTEGER NOT NULL REFERENCES disc_company(id) ON DELETE CASCADE,
  value      TEXT NOT NULL,
  PRIMARY KEY (kind, value_norm, company_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS disc_signal (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  company_id   INTEGER NOT NULL REFERENCES disc_company(id) ON DELETE CASCADE,
  kind         TEXT NOT NULL,                   -- nachricht | thema | fundamental | manuell
  title        TEXT NOT NULL,
  detail       TEXT,
  origin       TEXT NOT NULL,                   -- news | sec | ki | manuell
  ref          TEXT,                            -- Ereignis-/Meldungs-ID bzw. SEC-Accession
  url          TEXT,
  source_name  TEXT,
  n_sources    INTEGER NOT NULL DEFAULT 1,      -- verschiedene Quellen desselben Ereignisses (nicht Artikelzahl)
  direction    TEXT,                            -- positiv | negativ | neutral | unklar
  strength     REAL NOT NULL DEFAULT 0,         -- 0..1, Regel siehe docs/DISCOVERY_INTELLIGENCE.md
  published_at TEXT,
  observed_at  TEXT NOT NULL,
  fp           TEXT NOT NULL UNIQUE             -- Dublettenschutz: Unternehmen + Ereignis
);
CREATE INDEX IF NOT EXISTS ix_disc_signal_company ON disc_signal(company_id, observed_at);
CREATE TABLE IF NOT EXISTS disc_fact (
  company_id   INTEGER NOT NULL REFERENCES disc_company(id) ON DELETE CASCADE,
  concept      TEXT NOT NULL,                   -- Portfolia-Kennzahl (revenue, gross_profit …)
  tag          TEXT NOT NULL,                   -- XBRL-Element (us-gaap:Revenues …)
  unit         TEXT NOT NULL,
  period_start TEXT,
  period_end   TEXT NOT NULL,
  fy           INTEGER,
  fp           TEXT,
  form         TEXT,
  value        REAL NOT NULL,
  filed        TEXT NOT NULL,
  accn         TEXT NOT NULL,
  PRIMARY KEY (company_id, concept, period_end, period_start, accn)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS disc_analysis (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  company_id     INTEGER NOT NULL REFERENCES disc_company(id) ON DELETE CASCADE,
  created_at     TEXT NOT NULL,
  calc_version   INTEGER NOT NULL,
  prompt_version INTEGER,
  provider       TEXT,
  model          TEXT,
  trigger        TEXT NOT NULL,                 -- manuell | automatisch | neu
  disruption     REAL,
  quality        REAL,
  garp           REAL,
  nash           REAL,
  valuation      REAL,
  coverage       REAL,
  confidence     REAL,
  input_hash     TEXT NOT NULL,
  result_json    TEXT NOT NULL                  -- vollständiger, reproduzierbarer Bericht (Kriterien, Daten, Quellen)
);
CREATE INDEX IF NOT EXISTS ix_disc_analysis_company ON disc_analysis(company_id, id);
CREATE TABLE IF NOT EXISTS disc_milestone (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  company_id  INTEGER NOT NULL REFERENCES disc_company(id) ON DELETE CASCADE,
  analysis_id INTEGER NOT NULL REFERENCES disc_analysis(id) ON DELETE CASCADE,
  text        TEXT NOT NULL,
  kind        TEXT NOT NULL,                    -- bestaetigt | widerlegt (welche These der Meilenstein prüft)
  metric      TEXT,                             -- maschinell prüfbar: Kennzahl (revenue_growth …)
  op          TEXT,                             -- >= | <=
  threshold   REAL,
  due         TEXT,
  status      TEXT NOT NULL DEFAULT 'offen',    -- offen | erfuellt | verfehlt
  checked_at  TEXT
);
CREATE TABLE IF NOT EXISTS disc_ai_usage (
  day           TEXT PRIMARY KEY,
  calls         INTEGER NOT NULL DEFAULT 0,
  input_tokens  INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS disc_run (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  kind        TEXT NOT NULL,                    -- discovery | refresh | analyse
  started_at  TEXT NOT NULL,
  finished_at TEXT,
  stats_json  TEXT
);
"""),
    (42, """
-- Discovery & Intelligence 2.0 (0.109.0): Tom Nash 125 (Public Reconstruction v1) neben „Portfolia Fundamental v1“
-- (die bisherige 125-Punkte-Methode, Spalte ``nash`` – unverändert, nur eindeutig benannt), KI-Teilanalysen,
-- persistente Jobs, KI-Aufrufprotokoll, Research-Universum und Kandidaten. Weiterhin ohne Bezug zu Buchungen.
ALTER TABLE disc_analysis ADD COLUMN nash125 REAL;
ALTER TABLE disc_analysis ADD COLUMN fundamental_v1 REAL;
ALTER TABLE disc_analysis ADD COLUMN ai_state TEXT;   -- vollstaendig | teilweise | fehlt | ungueltig | budget | aus …
ALTER TABLE disc_analysis ADD COLUMN parts_json TEXT;  -- Zustand je KI-Teil zum Zeitpunkt der Version
ALTER TABLE disc_analysis ADD COLUMN job_id INTEGER;
UPDATE disc_analysis SET fundamental_v1 = nash WHERE fundamental_v1 IS NULL;  -- gleiche Methode, kein Neuberechnen
CREATE TABLE IF NOT EXISTS disc_job (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  kind         TEXT NOT NULL,                   -- ki_discovery | screening | voll | news | analyse | beobachtet
  trigger      TEXT NOT NULL,                   -- manuell | automatisch
  company_id   INTEGER,
  slot         TEXT NOT NULL,                   -- Dublettenschutz: höchstens ein aktiver Job je Slot
  params_json  TEXT,
  status       TEXT NOT NULL,                   -- geplant | laeuft | abgeschlossen | teilweise | uebersprungen |
                                                -- fehlgeschlagen | kontingent | ki_fehlt | unterbrochen
  step         TEXT,
  progress_json TEXT,
  result_json  TEXT,
  error_class  TEXT,
  error        TEXT,
  worker       TEXT,                            -- Prozesskennung (Neustart erkennt verwaiste Jobs)
  created_at   TEXT NOT NULL,
  started_at   TEXT,
  finished_at  TEXT,
  heartbeat_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_disc_job_active ON disc_job(slot) WHERE status IN ('geplant', 'laeuft');
CREATE INDEX IF NOT EXISTS ix_disc_job_company ON disc_job(company_id, id);
CREATE TABLE IF NOT EXISTS disc_ai_call (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id         INTEGER,
  company_id     INTEGER,
  step           TEXT NOT NULL,                 -- bericht | disruption | nash | themen | thesen
  provider       TEXT,
  model          TEXT,
  prompt_version INTEGER,
  input_fp       TEXT,                          -- Fingerabdruck der Eingabe (kein Prompt-Inhalt)
  status         TEXT NOT NULL,                 -- ok | ungueltig | fehler | budget | pausiert | aus
  input_tokens   INTEGER NOT NULL DEFAULT 0,
  output_tokens  INTEGER NOT NULL DEFAULT 0,
  cost_usd       REAL,                          -- nur wenn verlässlich bestimmbar, sonst NULL
  error_class    TEXT,
  error          TEXT,
  result_ref     TEXT,
  started_at     TEXT NOT NULL,
  finished_at    TEXT
);
CREATE INDEX IF NOT EXISTS ix_disc_ai_call_job ON disc_ai_call(job_id);
CREATE INDEX IF NOT EXISTS ix_disc_ai_call_company ON disc_ai_call(company_id, id);
CREATE TABLE IF NOT EXISTS disc_ai_part (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  company_id     INTEGER NOT NULL REFERENCES disc_company(id) ON DELETE CASCADE,
  part           TEXT NOT NULL,                 -- bericht | disruption | nash
  status         TEXT NOT NULL,                 -- ok | ungueltig | fehler | budget | aus | keine_quellen
  input_fp       TEXT,
  prompt_version INTEGER,
  provider       TEXT,
  model          TEXT,
  result_json    TEXT,
  error          TEXT,
  call_id        INTEGER,
  created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_disc_ai_part ON disc_ai_part(company_id, part, id);
CREATE TABLE IF NOT EXISTS disc_universe (
  cik          INTEGER PRIMARY KEY,
  ticker       TEXT NOT NULL,
  name         TEXT NOT NULL,
  exchange     TEXT,
  active       INTEGER NOT NULL DEFAULT 1,      -- 0 = nicht mehr im SEC-Verzeichnis
  size_bucket  TEXT,                            -- gross | mittel | klein | mikro (nach Umsatz)
  filed_seen   TEXT,                            -- jüngste erkannte 10-K/10-Q/20-F-Einreichung (Tagesindex)
  pre_at       TEXT,                            -- Vorauswahl (SEC Frames) zuletzt berechnet
  pre_score    REAL,
  pre_json     TEXT,
  state        TEXT NOT NULL DEFAULT 'offen',   -- offen | vorauswahl | bestaetigt | verworfen | keine_daten | fehler
  reason       TEXT,
  verified_at  TEXT,
  company_id   INTEGER,
  added_at     TEXT NOT NULL,
  updated_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_disc_universe_state ON disc_universe(state, pre_score);
CREATE TABLE IF NOT EXISTS disc_candidate (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id        INTEGER,
  path          TEXT NOT NULL,                  -- ki | wendepunkt | fehlbewertung | news
  theme         TEXT,
  name          TEXT,
  ticker        TEXT,
  cik           INTEGER,
  company_id    INTEGER,
  status        TEXT NOT NULL,                  -- neu | bekannt | verworfen
  reason        TEXT,
  priority      REAL,
  evidence_json TEXT,
  created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_disc_candidate_job ON disc_candidate(job_id);
CREATE INDEX IF NOT EXISTS ix_disc_candidate_company ON disc_candidate(company_id);
"""),
    (43, """
-- Discovery 0.110: gemeinsame Prioritätsskala 0–100 (Screening speicherte bisher Punkte × 10, höchstens 14 Punkte)
-- und Vorwärtstest (Vorschauen und Analysen mit Datum, Kurs und Score – Auswertung nach 12 und 24 Monaten).
UPDATE disc_candidate SET priority = ROUND(MIN(140.0, priority) * 100.0 / 140.0, 1)
 WHERE path = 'wendepunkt' AND priority IS NOT NULL;
CREATE TABLE IF NOT EXISTS disc_forward (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  company_id   INTEGER NOT NULL REFERENCES disc_company(id) ON DELETE CASCADE,
  kind         TEXT NOT NULL,                   -- vorschau (KI-Discovery) | analyse (KI-Analyse per Knopf)
  ref          TEXT,                            -- Job- bzw. Analyse-ID
  day          TEXT NOT NULL,                   -- Stichtag (JJJJ-MM-TT)
  series       TEXT,                            -- Kursreihe (yahoo:<Symbol>)
  price        REAL,                            -- Kurs am Stichtag (Handelswährung)
  ccy          TEXT,
  bench_price  REAL,                            -- S&P 500 (SPY) am Stichtag
  score        REAL,                            -- Portfolia-Score (Punkte) am Stichtag, falls berechnet
  score_open   INTEGER,                         -- 1 = qualitative Kriterien noch offen
  rating       TEXT,                            -- Vorschau: Disruption-Einschätzung (gering | mittel | hoch)
  detail_json  TEXT,
  created_at   TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_disc_forward ON disc_forward(company_id, kind, day);
"""),
    (44, """
-- KI je Modell (0.111): Verbrauch je Tag, Modell und Aufgabe (Aufgaben mit demselben Modell teilen dessen
-- Kontingent); Discovery-Jobs können sichtbar auf ein freies Kontingent warten (Status „wartet“).
CREATE TABLE IF NOT EXISTS ai_model_usage (
  day           TEXT NOT NULL,                  -- Pacific-Tag (Gemini) bzw. lokaler Tag
  model         TEXT NOT NULL,
  task          TEXT NOT NULL,                  -- news | events | report | discovery | video | company
  requests      INTEGER NOT NULL DEFAULT 0,
  input_tokens  INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0,
  errors        INTEGER NOT NULL DEFAULT 0,
  quota_hits    INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, model, task)
) WITHOUT ROWID;
ALTER TABLE disc_job ADD COLUMN wait_until TEXT;
ALTER TABLE disc_job ADD COLUMN wait_reason TEXT;
DROP INDEX IF EXISTS ux_disc_job_active;
CREATE UNIQUE INDEX IF NOT EXISTS ux_disc_job_active ON disc_job(slot) WHERE status IN ('geplant', 'laeuft', 'wartet');
"""),
    (45, """
-- 0.118: nicht abrufbare Vorschaubilder – 24 Stunden lang kein neuer Versuch (Seitenaufrufe holen nie selbst).
CREATE TABLE IF NOT EXISTS img_fail (
  key       TEXT PRIMARY KEY,
  failed_at TEXT NOT NULL,
  tries     INTEGER NOT NULL DEFAULT 1
) WITHOUT ROWID;
"""),
    (46, """
-- 0.119: KI je Bereich – Knopf „Zusammenfassen“ (Anforderung je Meldung) und Herkunft jeder Analyse
-- (top | quote | alle | knopf | community | video), damit die Tagesobergrenze der Top-News zählbar ist.
ALTER TABLE news_item ADD COLUMN ai_requested_at TEXT;
ALTER TABLE news_analysis ADD COLUMN trigger TEXT;
CREATE INDEX IF NOT EXISTS ix_news_analysis_trigger ON news_analysis(trigger, analyzed_at);
"""),
    (47, """
-- 0.122.1: Antwort der KI je Grenzfall-Paar der Ereignisgruppierung – jedes Paar wird höchstens einmal gefragt
-- (vorher bei jedem Lauf alle 20 Minuten erneut, ≈ 110 Anfragen am Tag). Fällt mit der Meldung weg.
CREATE TABLE IF NOT EXISTS news_event_verdict (
  a          INTEGER NOT NULL REFERENCES news_item(id) ON DELETE CASCADE,
  b          INTEGER NOT NULL REFERENCES news_item(id) ON DELETE CASCADE,
  same       INTEGER NOT NULL,
  decided_at TEXT NOT NULL,
  PRIMARY KEY (a, b)
);
CREATE INDEX IF NOT EXISTS ix_news_event_verdict_b ON news_event_verdict(b);
"""),
    (48, """
-- 0.122.2: KI-Fehler nach Art (Kontingent, nicht erreichbar, abgelehnt, sonstige) je Tag, Modell und Aufgabe – mit
-- dem letzten (bereinigten) Fehlertext. Bisher zählte ai_model_usage nur „Fehler“ ohne Art.
CREATE TABLE IF NOT EXISTS ai_error (
  day       TEXT NOT NULL,
  model     TEXT NOT NULL,
  task      TEXT NOT NULL,
  code      TEXT NOT NULL,
  n         INTEGER NOT NULL DEFAULT 0,
  last_text TEXT,
  last_at   TEXT,
  PRIMARY KEY (day, model, task, code)
);
"""),
    (49, """
-- 0.123: Sparpläne selbst anlegen (Steckbrief einer Position) – auch rückwirkend. Herkunft „manual“ wird von der
-- Erkennung nie beendet oder überschrieben; Start/Ende begrenzen die Termine. Löschen nur für angelegte Pläne.
ALTER TABLE plan ADD COLUMN origin TEXT NOT NULL DEFAULT 'detected';
ALTER TABLE plan ADD COLUMN start_date TEXT;
ALTER TABLE plan ADD COLUMN end_date TEXT;
"""),
    (50, """
-- 0.124: Marktlage – öffentliche Makro- und Stimmungsreihen (FRED, alternative.me, DefiLlama, Cboe). ``published``:
-- ab wann der Wert bekannt war (Point-in-time, z. B. BIP ≈ 30 Tage nach Quartalsende). Yahoo-Reihen liegen in
-- price_daily. Enthält nur öffentliche Daten, nie Bestände.
CREATE TABLE IF NOT EXISTS macro_series (
  series     TEXT NOT NULL,
  date       TEXT NOT NULL,
  value      REAL NOT NULL,
  published  TEXT,
  source     TEXT NOT NULL,
  fetched_at TEXT NOT NULL,
  PRIMARY KEY (series, date)
) WITHOUT ROWID;
"""),
    (51, """
-- 0.124.1: Marktlage-Kurse unter eigenem Namen (marktlage:<Symbol>) statt yahoo:<Symbol>, damit sie nie mit der
-- Kursreihe einer gehaltenen Position (z. B. Rückfall-Kurse in EUR) zusammenfallen. Bereits geladene Daten übernehmen;
-- die alten Zeilen räumt der Marktlage-Job auf, sofern keine Position sie nutzt.
INSERT OR IGNORE INTO price_daily(series, date, open, high, low, close, volume, split_factor, ccy, source, fetched_at)
  SELECT 'marktlage:' || substr(series, 7), date, open, high, low, close, volume, split_factor, ccy, source, fetched_at
  FROM price_daily WHERE source = 'yahoo' AND series IN ('yahoo:^NDX', 'yahoo:^GSPC', 'yahoo:BTC-USD', 'yahoo:GC=F',
    'yahoo:DX-Y.NYB', 'yahoo:^VIX', 'yahoo:^VIX3M', 'yahoo:SPY', 'yahoo:TLT', 'yahoo:HYG', 'yahoo:IEF', 'yahoo:RSP');
"""),
]


# Tabellen, deren Inhalt Vorschau, Prüfungen und Übernehmen bestimmt (wie ``actions.data_version``)
REV_TABLES = ("journal_tx", "tx_override", "journal_import_link", "asset_source", "csv_symbol", "imports",
              "reference_balance", "ds_balance", "asset_merge", "account_merge", "account_remove", "account_meta",
              "tx_link", "journal_event_alias", "event_decision",
              "csv_account", "journal_asset",
              "asset_change", "tx_estimate",
              "cutover", "cutover_account", "cutover_correction")  # Importzeilen (``tx``) sind je Import unveränderlich
# seit Migration 38 mit Zähler (0.95.0, N21): Konto-Zuordnungen und Journal-Assets (Anlage, Klasse, Kursquelle)
REV_TABLES_38 = ("csv_account", "journal_asset")
# seit Migration 39 (0.96.0, N21-Rest/N26): Asset-Änderungen (Umbenennung/Umstellung, ohne reine Hinweise) und
# freigegebene Sparplan-Ausführungen (erfasste Buchungen) – mit bedingten Triggern, siehe ``_migration_39``
REV_TABLES_39 = ("asset_change", "tx_estimate")
# seit Migration 40 (0.99.0): Stichtag (Archiv/aktiv), Freigabe je Konto, Stichtag-Korrekturen
REV_TABLES_40 = ("cutover", "cutover_account", "cutover_correction")
# Zähler, die nur die Identität der Portfolio-Zwischenspeicher bestimmen (nicht den fachlichen Datenstand von Vorschau
# und Bestätigung): Sparplan-Schätzungen und Sparpläne ändern sich im Hintergrund, sind aber keine erfassten Buchungen.
CACHE_ONLY_REVS = ("pf:plan", "pf:tx_estimate")
# Eingabegruppen einer Prüf-Stapel-Zeile: Spalten → Versionsspalte (Besitzkennung der letzten Schreiboperation)
INPUT_GROUPS = {"dec": ("decision",), "val": ("value_in",), "fee": ("fee_in",), "pair": ("pair_ok", "pair_rev")}


def _migration_37() -> str:
    """Persistente Schreibrevisionen (0.94.0): je Tabelle ein Zähler, den Trigger in **derselben** Transaktion wie die
    Änderung erhöhen – zuverlässig auch bei gleichem Zeitstempel, gleicher Zeilenzahl und Änderungen ohne
    ``updated_at``. Dazu je Eingabegruppe einer Prüf-Stapel-Zeile eine Versionsspalte: jede inhaltliche Änderung erhält
    eine neue, global eindeutige Kennung (Folge A → B → A und gleichlautende Fremdeingaben bleiben unterscheidbar)."""
    out = ["CREATE TABLE IF NOT EXISTS data_rev (name TEXT PRIMARY KEY, n INTEGER NOT NULL DEFAULT 0);",
           "INSERT OR IGNORE INTO data_rev(name, n) VALUES ('input', 0);",
           "INSERT OR IGNORE INTO data_rev(name, n) VALUES ('settings', 0);"]
    out += _rev_triggers(tuple(t for t in REV_TABLES if t not in REV_TABLES_38 + REV_TABLES_39 + REV_TABLES_40))
    cond = {"INSERT": "NEW.key", "DELETE": "OLD.key", "UPDATE": "NEW.key"}
    for ev, k in cond.items():
        out.append(f"CREATE TRIGGER IF NOT EXISTS rev_settings_{ev.lower()} AFTER {ev} ON settings "
                   f"WHEN {k} LIKE 'ledger.%' OR {k} LIKE 'tax.%' BEGIN "
                   "UPDATE data_rev SET n = n + 1 WHERE name = 'settings'; END;")
    for g, cols in INPUT_GROUPS.items():
        out.append(f"ALTER TABLE csv_row ADD COLUMN ver_{g} INTEGER NOT NULL DEFAULT 0;")
        changed = " OR ".join(f"OLD.{c} IS NOT NEW.{c}" for c in cols)
        # nur wenn der Schreibende keine eigene Kennung gesetzt hat (``set_rows``/``restore_inputs`` setzen sie selbst)
        out.append(f"CREATE TRIGGER IF NOT EXISTS ver_csv_row_{g} AFTER UPDATE OF {', '.join(cols)} ON csv_row "
                   f"WHEN ({changed}) AND NEW.ver_{g} IS OLD.ver_{g} BEGIN "
                   "UPDATE data_rev SET n = n + 1 WHERE name = 'input'; "
                   f"UPDATE csv_row SET ver_{g} = (SELECT n FROM data_rev WHERE name = 'input') "
                   "WHERE id = NEW.id; END;")
    return "\n".join(out)


def _rev_triggers(tables: tuple[str, ...]) -> list[str]:
    out = []
    for t in tables:
        out.append(f"INSERT OR IGNORE INTO data_rev(name, n) VALUES ('{t}', 0);")
        for ev in ("INSERT", "UPDATE", "DELETE"):
            out.append(f"CREATE TRIGGER IF NOT EXISTS rev_{t}_{ev.lower()} AFTER {ev} ON {t} BEGIN "
                       f"UPDATE data_rev SET n = n + 1 WHERE name = '{t}'; END;")
    return out


def _migration_38() -> str:
    """Schreibrevisionen (0.95.0, N21): Konto-Zuordnungen (``csv_account``) und Journal-Assets (``journal_asset``)
    bestimmen Bewertung und Buchung eines Prüf-Stapels bzw. einer Diagnosebuchung mit – jede Änderung bewegt den
    Datenstand (Vorschau-Cache, Bestätigungen) und die Tabellenrevision der Schreibprüfung."""
    return "\n".join(_rev_triggers(REV_TABLES_38))


def _migration_39() -> str:
    """Schreibrevisionen (0.96.0, N21-Rest/N26). Bedingte Trigger, damit nur fachlich wirksame Änderungen den
    Datenstand bewegen:

    * ``asset_change`` – Umbenennungen/Umstellungen ändern Asset-Kennungen erfasster Buchungen; reine Hinweise
      (``kind='hint'``, von der Erkennung angelegt/entfernt) zählen nicht.
    * ``tx_estimate`` – nur freigegebene Sparplan-Ausführungen sind erfasste Buchungen (``status='confirmed'`` vor oder
      nach der Änderung); jede Änderung bewegt zusätzlich den reinen Cache-Zähler ``pf:tx_estimate``.
    * ``plan`` – nur Cache-Zähler ``pf:plan`` (Schätzungen hängen daran, keine erfassten Buchungen).

    Dazu ``csv_input_hist`` (Ausgleichsregel überlappender abgelehnter Einzelaktionen, N27)."""
    out = [f"INSERT OR IGNORE INTO data_rev(name, n) VALUES ('{n}', 0);" for n in (*REV_TABLES_39, *CACHE_ONLY_REVS)]
    # Ausgleichsregel für Eingaben (N27): je Schreibkennung einer Eingabegruppe der Stand davor (Werte und Kennung),
    # in derselben Transaktion wie die Eingabe; ``revoked_at`` gesetzt = von einer abgelehnten Einzelaktion
    # zurückgenommen. Eine spätere Rücknahme, die auf eine widerrufene Kennung zurückführen würde, folgt der Kette.
    out.append("""CREATE TABLE IF NOT EXISTS csv_input_hist (
  row_id      INTEGER NOT NULL REFERENCES csv_row(id) ON DELETE CASCADE,
  grp         TEXT NOT NULL,
  token       INTEGER NOT NULL,
  before_json TEXT NOT NULL,
  before_ver  INTEGER NOT NULL,
  revoked_at  TEXT,
  PRIMARY KEY (row_id, grp, token)
);""")
    cond = {"asset_change": ("NEW.kind <> 'hint'", "OLD.kind <> 'hint'", "NEW.kind <> 'hint' OR OLD.kind <> 'hint'"),
            "tx_estimate": ("NEW.status = 'confirmed'", "OLD.status = 'confirmed'",
                            "NEW.status = 'confirmed' OR OLD.status = 'confirmed'")}
    for t, (ins, dele, upd) in cond.items():
        for ev, w in (("INSERT", ins), ("DELETE", dele), ("UPDATE", upd)):
            out.append(f"CREATE TRIGGER IF NOT EXISTS rev_{t}_{ev.lower()} AFTER {ev} ON {t} WHEN {w} BEGIN "
                       f"UPDATE data_rev SET n = n + 1 WHERE name = '{t}'; END;")
    for t in ("plan", "tx_estimate"):
        for ev in ("INSERT", "UPDATE", "DELETE"):
            out.append(f"CREATE TRIGGER IF NOT EXISTS rev_pf_{t}_{ev.lower()} AFTER {ev} ON {t} BEGIN "
                       f"UPDATE data_rev SET n = n + 1 WHERE name = 'pf:{t}'; END;")
    return "\n".join(out)


class Database:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._local = threading.local()
        self._write_lock = threading.RLock()
        self._count_lock = threading.Lock()
        self._conn_count = 0  # offene Verbindungen (je Thread eine) – Messwert für die Zustandszeile
        # (monotonic, Kurztext) des letzten fehlgeschlagenen Schreibzugriffs (Hinweis „Speichern nicht möglich“)
        self.last_write_error: tuple[float, str] | None = None

    # -- Verbindungen --------------------------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute(f"PRAGMA cache_size=-{CACHE_KB}")  # je Verbindung (eine je Thread)
        with self._count_lock:
            self._conn_count += 1
        return conn

    @property
    def conn_count(self) -> int:
        return self._conn_count

    @property
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = self._connect()
            self._local.conn = c
        return c

    def close_thread_conn(self) -> None:
        c = getattr(self._local, "conn", None)
        if c is not None:
            with contextlib.suppress(Exception):
                c.close()
            with self._count_lock:
                self._conn_count = max(0, self._conn_count - 1)
            self._local.conn = None

    # -- Migration ---------------------------------------------------------------------------
    def migrate(self, target: int | None = None) -> None:
        """Schema auf den neuesten Stand (bzw. bis ``target`` – für Migrationstests) bringen."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        c = self.conn
        current = c.execute("PRAGMA user_version").fetchone()[0]
        for version, sql in MIGRATIONS:
            if version <= current or (target is not None and version > target):
                continue
            script = (SCHEMA_FILE.read_text(encoding="utf-8") if sql == "__schema__" else
                      _migration_37() if version == 37 else _migration_38() if version == 38
                      else _migration_39() if version == 39 else _migration_40() if version == 40
                      else sql or "")
            log.info("DB-Migration auf Version %s", version)
            c.executescript("BEGIN;" + script + f";PRAGMA user_version={version};COMMIT;")
        # Laufende Jobs aus einem vorherigen Prozess sind nicht mehr aktiv.
        c.execute("UPDATE job_status SET running=0 WHERE running=1")

    # -- Helfer -----------------------------------------------------------------------------
    def _slow(self, sql: str, t0: float) -> None:
        dt = time.perf_counter() - t0
        reqtiming.add("db", dt)  # 0.122.2: Datenbankanteil des laufenden Seitenaufrufs (sonst wirkungslos)
        if dt >= SLOW_SQL_S:
            # nur die ersten Zeichen der Anweisung, nie die Parameter (können Eingaben enthalten)
            log.warning("Langsame Datenbankanweisung (%d ms, Thread %s): %s", round(dt * 1000),
                        threading.current_thread().name, " ".join(sql.split())[:120])

    def _write_failed(self, e: sqlite3.Error) -> None:
        text = str(e).lower()
        if any(k in text for k in _WRITE_ERRORS):
            self.last_write_error = (time.monotonic(), str(e)[:80])

    def q(self, sql: str, params: Iterable[Any] | dict = ()) -> list[sqlite3.Row]:
        t0 = time.perf_counter()
        rows = self.conn.execute(sql, params).fetchall()
        self._slow(sql, t0)
        return rows

    def q1(self, sql: str, params: Iterable[Any] | dict = ()) -> sqlite3.Row | None:
        t0 = time.perf_counter()
        row = self.conn.execute(sql, params).fetchone()
        self._slow(sql, t0)
        return row

    def scalar(self, sql: str, params: Iterable[Any] | dict = (), default: Any = None) -> Any:
        t0 = time.perf_counter()
        row = self.conn.execute(sql, params).fetchone()
        self._slow(sql, t0)
        return default if row is None or row[0] is None else row[0]

    def x(self, sql: str, params: Iterable[Any] | dict = ()) -> sqlite3.Cursor:
        self._no_write_in_snapshot()
        t0 = time.perf_counter()
        try:
            with self._write_lock:
                return self.conn.execute(sql, params)
        except sqlite3.OperationalError as e:
            self._write_failed(e)
            raise
        finally:
            self._slow(sql, t0)

    def xmany(self, sql: str, rows: Iterable[Iterable[Any]]) -> None:
        with self._write_lock, self.transaction() as c:
            c.executemany(sql, rows)

    @contextlib.contextmanager
    def snapshot(self) -> Iterator[sqlite3.Connection]:
        """Konsistenter Lesestand (0.95.0, N19): verzögerte Lesetransaktion – im WAL-Modus sehen alle Abfragen dieses
        Threads bis zum Ende denselben Stand, andere Schreiber werden nicht blockiert. Anzeige, Vergleich,
        Revisionen und Eingabestände eines Formulars entstehen so aus *einem* Stand. Schreiben ist darin nicht
        erlaubt (würde den Stand still verlassen bzw. scheitern) – ein Versuch bricht mit einem Fehler ab.
        Innerhalb einer laufenden Transaktion läuft der Block in ihr mit."""
        c = self.conn
        if c.in_transaction:
            yield c
            return
        c.execute("BEGIN DEFERRED")
        self._local.snapshot = True
        try:
            c.execute("SELECT 1 FROM data_rev LIMIT 1").fetchall()  # Lesestand jetzt festlegen
            yield c
        finally:
            self._local.snapshot = False
            c.execute("COMMIT")

    def _no_write_in_snapshot(self) -> None:
        if getattr(self._local, "snapshot", False):
            raise RuntimeError("Interne Annahme verletzt: Schreiben innerhalb eines Lesestands (snapshot)")

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Schreibtransaktion (BEGIN IMMEDIATE). Verschachtelte Aufrufe laufen in der äußeren mit."""
        self._no_write_in_snapshot()
        c = self.conn
        if c.in_transaction:
            yield c
            return
        t0 = time.perf_counter()
        with self._write_lock:
            try:
                c.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as e:
                self._write_failed(e)
                raise
            finally:
                self._slow("BEGIN IMMEDIATE (Wartezeit auf die Schreibsperre)", t0)
            try:
                yield c
            except BaseException:
                c.execute("ROLLBACK")
                raise
            else:
                try:
                    c.execute("COMMIT")
                except sqlite3.OperationalError as e:
                    self._write_failed(e)
                    raise

    # -- app_state ---------------------------------------------------------------------------
    def get_state(self, key: str, default: Any = None) -> Any:
        row = self.q1("SELECT value FROM app_state WHERE key=?", (key,))
        if row is None or row[0] is None:
            return default
        try:
            return json.loads(row[0])
        except (TypeError, ValueError):
            return row[0]

    def set_state(self, key: str, value: Any) -> None:
        self.x(
            "INSERT INTO app_state(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )

    def backup_to(self, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        dst = sqlite3.connect(target)
        try:
            self.conn.backup(dst)
        finally:
            dst.close()


def _migration_40() -> str:
    """Stichtag (0.99.0). ``cutover``: höchstens ein aktiver Stichtag (Buchungen vor ``cutoff`` = Archiv, ab ``cutoff``
    = aktiv); ``cutover_account``: Freigabe des Eröffnungsstands je Konto mit Prüfsumme; ``cutover_correction``:
    Stichtag-Korrekturen (eigene Buchungen mit Beleg bzw. gekennzeichneter Annahme, einzeln rücknehmbar)."""
    out = [
        """CREATE TABLE IF NOT EXISTS cutover (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  cutoff       TEXT NOT NULL,                      -- erster aktiver Tag (ISO-Datum, Ortszeit)
  cutoff_utc   TEXT NOT NULL,                      -- Beginn dieses Tages in UTC (Vergleich mit ts_utc)
  status       TEXT NOT NULL DEFAULT 'active',     -- active | undone
  options_json TEXT NOT NULL,                      -- Rechenweise bei der Freigabe (scope, method, fiat_off)
  fingerprint  TEXT NOT NULL,                      -- Prüfsumme des Eröffnungsstands (alle Konten)
  summary_json TEXT,                               -- Zahlen bei der Freigabe
  checks_json  TEXT,                               -- Pflichtprüfungen bei der Freigabe
  created_at   TEXT NOT NULL,
  undone_at    TEXT
);""",
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_cutover_active ON cutover(status) WHERE status = 'active';",
        """CREATE TABLE IF NOT EXISTS cutover_account (
  cutover_id   INTEGER NOT NULL REFERENCES cutover(id) ON DELETE CASCADE,
  account      TEXT NOT NULL,
  status       TEXT NOT NULL,                      -- belegt | ohne_beleg | abweichung (bei der Freigabe)
  fingerprint  TEXT NOT NULL,                      -- Prüfsumme der Lots/Bestände dieses Kontos
  note         TEXT,
  approved_at  TEXT NOT NULL,
  PRIMARY KEY (cutover_id, account)
);""",
        """CREATE TABLE IF NOT EXISTS cutover_correction (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  cutoff       TEXT NOT NULL,                      -- Stichtag, zu dem die Korrektur gehört
  account      TEXT NOT NULL,
  asset_id     TEXT NOT NULL,
  kind         TEXT NOT NULL,                      -- remove (Abgang ohne Gegenwert) | add (Zugang mit Anschaffung)
  qty          TEXT NOT NULL,
  acq_date     TEXT,                               -- add: Anschaffungsdatum
  cost_eur     TEXT,                               -- add: Anschaffungskosten
  mode         TEXT NOT NULL,                      -- evidence (belegt) | cautious (Annahme: Stichtag, 0 €) | derived
  evidence     TEXT,                               -- Beleg bzw. Begründung
  tx_id        TEXT,                               -- erzeugte Buchung
  status       TEXT NOT NULL DEFAULT 'active',     -- active | undone
  created_at   TEXT NOT NULL,
  undone_at    TEXT
);""",
        "CREATE INDEX IF NOT EXISTS ix_cutover_correction ON cutover_correction(cutoff, status);",
    ]
    out += _rev_triggers(REV_TABLES_40)
    return "\n".join(out)
