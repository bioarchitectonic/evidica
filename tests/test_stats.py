"""Statistics-method detector (evidica/stats.py) — offline, deterministic.

Covers the risks called out in the v1.1.0 context §5.5: alias hits map to the
right id, notation variants collapse to one id, single letters never match,
unknown ids are handled, and a real abstract yields the expected method set.
"""
from evidica import stats


def _ids(title="", abstract=""):
    return set(stats.detect(title, abstract))


def test_alias_hit_maps_to_id():
    assert "random-effects" in _ids(abstract="A random-effects meta-analysis was run.")
    assert "eggers-test" in _ids(abstract="Publication bias was assessed with Egger's test.")
    assert "kaplan-meier" in _ids(abstract="Survival was estimated by the Kaplan-Meier method.")


def test_notation_variants_collapse_to_one_id():
    for variant in ("I2 = 75%", "I² was 75%", "an I-squared of 75%", "I squared 75%"):
        assert stats.detect("", variant) == ["i2"], variant


def test_tau_squared_variants():
    for variant in ("tau-squared", "tau squared", "τ² = 0.04", "tau2 reported"):
        assert "tau2" in _ids(abstract=variant), variant


def test_single_letters_never_match():
    # bare r / d / g / Q / t must not summon correlation, Cohen's d, Hedges' g,
    # Cochran's Q or a t-test — this is the whole point of word boundaries.
    assert stats.detect("", "the values of r, d, g, Q and t varied") == []


def test_word_boundary_inside_words():
    # 'NNT' must not fire inside 'announced'; 'OR' is not even an alias (too common)
    assert "nnt" not in _ids(abstract="the results were announced yesterday")
    assert "odds-ratio" not in _ids(abstract="cats or dogs were included")


def test_curly_apostrophe_is_normalised():
    assert "cochran-q" in _ids(abstract="Heterogeneity used Cochran’s Q test.")


def test_unknown_id_and_empty_input():
    assert stats.card("not-a-method") is None
    assert stats.detect("", "") == []
    assert stats.detect(None, None) == []


def test_detect_is_stable_kb_order():
    order = [m["id"] for m in stats.all_cards()]
    got = stats.detect("", "Random-effects model, then Egger's test, and an odds ratio.")
    assert got == sorted(got, key=order.index)


def test_real_abstract_fixture():
    abstract = (
        "We performed a systematic review and random-effects meta-analysis "
        "(DerSimonian-Laird). Between-study heterogeneity was substantial "
        "(I2 = 68%, Cochran's Q p = 0.002, tau-squared = 0.03). Pooled effects "
        "were reported as odds ratios with 95% confidence intervals. "
        "Publication bias was evaluated using funnel plots and Egger's test. "
        "Certainty of evidence was rated with GRADE."
    )
    got = _ids("Effect of intervention: a meta-analysis", abstract)
    assert {"random-effects", "dersimonian-laird", "i2", "cochran-q", "tau2",
            "odds-ratio", "funnel-plot", "eggers-test", "grade"} <= got


def test_every_card_is_complete_and_safe():
    required = {"id", "name", "category", "aliases", "formula",
                "when", "assumptions", "pitfalls", "source"}
    ids = set()
    for c in stats.all_cards():
        assert required <= set(c), f"{c.get('id')} missing fields"
        assert c["id"] not in ids, f"duplicate id {c['id']}"
        ids.add(c["id"])
        for alias in c["aliases"]:
            assert len(alias.strip()) > 1, f"single-char alias in {c['id']}: {alias!r}"


def test_all_cards_are_copies():
    # callers must not be able to mutate the in-memory KB
    stats.all_cards()[0]["name"] = "MUTATED"
    assert stats.all_cards()[0]["name"] != "MUTATED"
