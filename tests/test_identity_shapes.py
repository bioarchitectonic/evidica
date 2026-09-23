from evidica.identity import normalize_identifiers


def test_normalize_identifiers_accepts_enriched_and_row_shapes():
    enriched = normalize_identifiers(
        {"pmid": ["00123"], "doi": ["https://doi.org/10.1000/ABC"]}
    )
    assert [(item.scheme, item.value) for item in enriched] == [
        ("pmid", "123"),
        ("doi", "10.1000/abc"),
    ]

    row = normalize_identifiers(
        {"scheme": "openalex", "normalized_value": "https://openalex.org/w009"}
    )
    assert [(item.scheme, item.value) for item in row] == [
        ("openalex", "W9")
    ]
