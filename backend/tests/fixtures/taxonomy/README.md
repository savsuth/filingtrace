# Offline taxonomy fixtures

Hand-written schemas and linkbases for the taxonomy readers (`weekly_intel.extract.schema`,
`linkbase`, `dimension_defaults`). No test that uses them needs network access.

- Every file starts with the banner
  `<!-- SYNTHETIC fixture for weekly-intel tests. Hand-written; not SEC data. -->`.
- `standard-mini.xsd` reuses the us-gaap namespace URI, so locators resolve to familiar
  names. It is not FASB content and must not be cited as evidence about the taxonomy.
- `set/` holds the taxonomy-set suite for `weekly_intel.extract.taxonomy_set`: an
  entry-point extension schema and the documents it references, including missing,
  mismatched, cyclic, ambiguous and unsupported cases. Its expectations are written by
  hand in `tests/unit/test_taxonomy_set.py`.
- Every file is listed in `manifest.yaml` with its sha256, and the tests check that list,
  the hashes and the banner.
- Expected results are written by hand in `tests/unit/test_taxonomy_schema.py` and
  `tests/unit/test_taxonomy_linkbase.py`.

Real taxonomy files (from spike B) go under `sec/` with their source URL and retrieval date,
and only after the SEC contact is configured. None exist yet.
