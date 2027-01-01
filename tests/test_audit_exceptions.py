"""Ausnahmen in pip-audit sind befristet: Sie gelten nur für die Paketversion, für die sie begründet wurden."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Meldung → (Paket, Version, für die die Ausnahme gilt). Neue Ausnahmen nur mit Begründung im Workflow.
EXCEPTIONS = {"GHSA-rr9w-vmjp-9cg9": ("pillow", "13.0.0")}


def _pins() -> dict[str, str]:
    out = {}
    for line in (ROOT / "requirements.txt").read_text().splitlines():
        m = re.match(r"^([A-Za-z0-9_.\-]+)==([^\s#;]+)", line.strip())
        if m:
            out[m.group(1).lower()] = m.group(2)
    return out


def test_audit_exceptions_expire_with_package_upgrade():
    wf = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    ignored = set(re.findall(r"--ignore-vuln\s+(\S+)", wf))
    assert ignored <= set(EXCEPTIONS), f"Ausnahme ohne Eintrag hier: {ignored - set(EXCEPTIONS)}"
    pins = _pins()
    for vid in ignored:
        pkg, version = EXCEPTIONS[vid]
        assert pins.get(pkg) == version, (
            f"{pkg} ist jetzt {pins.get(pkg)} – die pip-audit-Ausnahme {vid} galt nur für {version}: "
            "Ausnahme im Workflow und hier entfernen")
