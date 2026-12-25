import pytest

from finbotagents.agents.analyst_support import research_formatting as fmt
from finbotagents.agents.analyst_support.fundamentals import cash_flow, presentation as fundamentals
from finbotagents.agents.analyst_support.macro import presentation as macro
from finbotagents.agents.analyst_support.market import presentation as market
from finbotagents.agents.analyst_support.news import presentation as news


@pytest.mark.parametrize("contract", [fundamentals, macro, market, news])
def test_invalid_unavailability_paths(contract):
    assert not contract.contract_key(42)
    assert not contract.allowed_unavailable(42)
    assert not contract.allowed_unavailable("[12].")
    result = fmt.render_findings(
        "analyst",
        {"unavailable": {42: "bad", "value": "not_supported_for_instrument"}},
        "partial",
        contract,
    )
    assert "Not applicable" in result and "bad" not in result


def test_sparse_provenance_and_nonidentical_growth_inputs():
    growth = {"revenue": {"value": 10, "source": "A"}, "eps": {"value": 2, "source": "B"}}
    assert fundamentals.prepare({"growth": growth, "profitability": {}})["growth"] == growth
    group = {"invalid": None, "gross_margin_pct": {"revenue": growth["revenue"], "bad": None}}
    result = fundamentals.prepare({"growth": growth, "profitability": {"provenance": group}})
    assert result["profitability"] == {}
    result = fundamentals.prepare({"profitability": {"provenance": group}})
    assert list(result["profitability"]["calculation inputs"].values()) == [growth["revenue"]]


def test_mixed_reference_data_and_nonfinite_numbers():
    assert news.coverage_notes(None) == []
    data = {
        "reference_dates": {"a": "2025"},
        "reference_observations": {"a": [{"date": "2025"}]},
        "flags": [True, False, float("inf"), {"value": 1}],
        "empty": float("nan"),
    }
    text = "\n".join(fmt._render_mapping(data, "test"))
    assert "reference dates" not in text and "yes" in text and "no" in text
    assert "inf" not in text and "nan" not in text
    data["reference_dates"]["a"] = "2024"
    assert "2024" in "\n".join(fmt._render_mapping(data, "test"))
    group = {
        "yoy_pct": 2,
        "reference_observations": {
            "yoy_pct": [None, {"date": "2025", "value_in_observation_unit": float("nan")}]
        },
        "reference_dates": {"yoy_pct": "2024"},
    }
    assert "2024" in "\n".join(macro.render_group("cpi", group))


@pytest.mark.parametrize(
    "before,after,transition",
    [
        (10, 20, None),
        (-2, 2, "negative_to_positive"),
        (2, -2, "positive_to_negative"),
        (0, 3, None),
    ],
)
def test_cash_flow_comparisons(before, after, transition):
    current = {
        "start": "2025-01-01",
        "end": "2025-12-31",
        "filed_on": "2026-02-01",
        "value": after,
        "unit": "USD",
        "tag": "fcf",
        "basis": "reported",
        "source": "SEC",
        "verified_definition": "stable",
    }
    prior = current | {"start": "2024-01-01", "end": "2024-12-31", "value": before}
    group = {"reported_free_cash_flow": current}
    missing = {}
    facts = [current, prior]
    cash_flow._add_reported_fcf_comparison(
        group, {"facts": {"reported_fcf": facts}}, "2026-03-01", missing
    )
    assert group.get("free_cash_flow_transition") == transition
    assert group["reported_free_cash_flow_change"] == after - before
    assert ("reported_free_cash_flow_growth_yoy_pct" in group) == (before > 0)
    assert bool(missing) == (before <= 0)
    facts.append(prior | {"value": before + 1})
    for sparse in (
        {},
        {"reported_free_cash_flow": {"value": 1}},
        {"reported_free_cash_flow": current},
    ):
        cash_flow._add_reported_fcf_comparison(
            sparse, {"facts": {"reported_fcf": facts}}, "2026-03-01", {}
        )
        assert "prior_reported_free_cash_flow" not in sparse
