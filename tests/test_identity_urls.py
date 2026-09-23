from evidica.identity import normalize_identifier


def test_pmc_url_and_europepmc_aliases_normalize():
    pmcid = normalize_identifier(
        "pmcid", "https://pmc.ncbi.nlm.nih.gov/articles/PMC00042/"
    )
    europepmc = normalize_identifier("europepmc_id", "AGR:123")
    assert pmcid.value == "PMC42"
    assert (europepmc.scheme, europepmc.value) == ("europepmc", "AGR:123")
