"""Which XBRL concepts carry each figure of each company, by the map that the figures use.

The same concept can be right for one company and wrong for another: profit after preferred
dividends is the only profit that Caterpillar tags, and not the net income of JPMorgan. So no
reader may join ``concept_map`` on the concept alone.
"""

COMPANY_CONCEPTS = """(
SELECT c.id AS company_id, k.key, k.unit_kind, m.concept_id, m.priority
FROM concept_map m JOIN canonical_concept k ON k.id = m.canonical_concept_id
JOIN company c ON c.id = m.scope_company_id OR (c.archetype = m.scope_archetype AND NOT EXISTS (
  SELECT FROM concept_map o WHERE o.snapshot_id = m.snapshot_id AND o.scope_company_id = c.id
    AND o.canonical_concept_id = m.canonical_concept_id))
WHERE m.snapshot_id = (SELECT config_snapshot_id FROM run
  WHERE stage = 'derive' AND status = 'succeeded' ORDER BY id DESC LIMIT 1))"""
"""Priority 1 is the best concept: read with ``ORDER BY priority DESC`` and let it win."""
