#!/bin/sh
# Check edgartools inside a built backend image, with no network, as the runtime user
# (uid 10001): configure_edgartools succeeds with a test identity and no database lock,
# writes its data only under WI_EDGAR_DATA_DIR (/data/edgar), installs the SEC gate, and
# the gate refuses an edgartools request without the lock, a non-SEC host and the
# placeholder identity; a synthetic XBRL instance still parses offline. No SEC request is
# possible: the container has no network and every request is refused before sending.
# Usage: deploy/verify-edgar.sh IMAGE
set -eu
image=$1
docker run --rm -i --network none --user 10001 "$image" python - <<'PY'
import os
import tempfile
from pathlib import Path

from weekly_intel.collect.edgar_setup import assert_edgartools_gated, configure_edgartools
from weekly_intel.collect.sec import (
    PLACEHOLDER,
    DisallowedHostError,
    IdentityError,
    SecGateway,
    SecIdentity,
    SecLockNotHeldError,
    UnheldLock,
)
from weekly_intel.settings import load_settings

try:
    SecIdentity.parse(PLACEHOLDER)
except IdentityError:
    pass
else:
    raise AssertionError("the placeholder identity was accepted")

settings = load_settings({**os.environ, "WI_DATABASE_URL": "postgresql+psycopg://unused/x"})
data_dir = settings.edgar_data_dir
assert data_dir == Path("/data/edgar"), data_dir
gateway = SecGateway(SecIdentity.parse("weekly-intel-image-check ci@weekly-intel.test"), UnheldLock())
configure_edgartools(gateway, data_dir, documents_dir=settings.documents_dir)
assert_edgartools_gated(gateway)
assert sorted(p.name for p in data_dir.iterdir()) == [".migrations", "_tcache"], list(data_dir.iterdir())
assert not (Path.home() / ".edgar").exists(), "edgartools wrote to ~/.edgar"
assert list(settings.documents_dir.iterdir()) == [], "edgartools wrote to the document store"

from edgar import httprequests

for url, expected in (
    ("https://www.sec.gov/cgi-bin/browse-edgar", SecLockNotHeldError),
    ("https://example.test/x", DisallowedHostError),
):
    try:
        httprequests.get_with_retry(url)
    except expected:
        pass
    else:
        raise AssertionError(f"{url} was not refused with {expected.__name__}")
assert gateway.ledger.sent() == [], gateway.ledger.sent()
assert [r.reason for r in gateway.ledger.refusals()] == ["lock_not_held", "disallowed_host"]

INSTANCE = """<?xml version="1.0" encoding="UTF-8"?>
<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
  xmlns:us-gaap="http://fasb.org/us-gaap/2024" xmlns:iso4217="http://www.xbrl.org/2003/iso4217">
  <xbrli:context id="c1"><xbrli:entity>
    <xbrli:identifier scheme="http://www.sec.gov/CIK">0000000001</xbrli:identifier>
  </xbrli:entity><xbrli:period><xbrli:startDate>2025-01-01</xbrli:startDate>
  <xbrli:endDate>2025-03-31</xbrli:endDate></xbrli:period></xbrli:context>
  <xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
  <us-gaap:Revenues contextRef="c1" unitRef="usd" decimals="-6">1000000000</us-gaap:Revenues>
</xbrli:xbrl>
"""
from edgar.xbrl import XBRL

with tempfile.TemporaryDirectory() as scratch:
    instance = Path(scratch, "instance.xml")
    instance.write_text(INSTANCE, encoding="utf-8")
    facts = XBRL.from_files(instance_file=instance).facts.to_dataframe()
values = set(facts[facts["concept"].str.contains("Revenues")]["value"].astype(str))
assert values == {"1000000000"}, values
assert gateway.ledger.sent() == [], "parsing sent a request"
print("edgartools gated and offline: ok")
PY
