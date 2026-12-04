"""Pydantic schemas that are not entity types.

Entity types (characters, locations, events, ...) are data, not classes:
their schemas are built from entity_types.yaml by extraction_pipeline/
entity_types.py. What remains here is the fixed `relationships` pass, the
output envelope, and the schemas of the name-grouping and alias-match
passes, which have their own small drivers.
"""
