"""Batch updates of existing statements must not perform immediate API edits."""

import copy
import sys
import types
from unittest.mock import patch

import pytest


def _install_fake_pywikibot():
    """Use the same module-level fake as the existing Wikibase tests."""
    fake_module = types.ModuleType("pywikibot")

    class FakeItemPage:
        def __init__(self, repo, item_id=None):
            self.repo = repo
            self.item_id = item_id

        def getID(self):
            return self.item_id

    class FakeSite:
        def __init__(self, code, family):
            self.code = code
            self.family = family

        def data_repository(self):
            return "fake-repo"

    fake_module.Site = FakeSite
    fake_module.ItemPage = FakeItemPage
    fake_module.page = types.SimpleNamespace(ItemPage=FakeItemPage)
    fake_module.WbTime = type("WbTime", (), {})
    fake_module.WbQuantity = type("WbQuantity", (), {})
    fake_module.WbMonolingualText = type("WbMonolingualText", (), {})
    fake_module.exceptions = types.SimpleNamespace(OtherPageSaveError=Exception, Error=Exception)
    sys.modules["pywikibot"] = fake_module


_install_fake_pywikibot()
import lod.wikibase as wikibase


PROPERTIES = {
    "P3": "WikibaseItem",
    "P25": "Time",
    "P32": "WikibaseItem",
    "P45": "WikibaseItem",
    "P47": "WikibaseItem",
}


def _snak(prop, value, value_type="string"):
    return {
        "snaktype": "value",
        "property": prop,
        "datavalue": {"value": value, "type": value_type},
    }


def _item_value(qid, include_id=True):
    value = {"entity-type": "item", "numeric-id": int(qid[1:])}
    if include_id:
        value["id"] = qid
    return value


def _time_value(date):
    return {
        "time": f"+{date}T00:00:00Z",
        "timezone": 0,
        "before": 0,
        "after": 0,
        "precision": 11,
        "calendarmodel": "http://www.wikidata.org/entity/Q1985727",
    }


class FakeStatement:
    def __init__(self):
        self.snak = "Q1074$p32"
        self.payload = {
            "id": self.snak,
            "mainsnak": _snak("P32", _item_value("Q647"), "wikibase-entityid"),
            "type": "statement",
            "rank": "preferred",
            "qualifiers": {
                "P25": [_snak("P25", _time_value("1793-01-01"), "time")],
                "P47": [_snak("P47", _item_value("Q1"), "wikibase-entityid")],
            },
            "qualifiers-order": ["P25", "P47"],
            "references": [{
                "snaks": {"P45": [_snak("P45", _item_value("Q136"), "wikibase-entityid")]},
                "snaks-order": ["P45"],
            }],
        }

    def toJSON(self):
        return copy.deepcopy(self.payload)

    def addSource(self, *_args, **_kwargs):
        raise AssertionError("immediate addSource must not be called")

    def addSources(self, *_args, **_kwargs):
        raise AssertionError("immediate addSources must not be called")

    def addQualifier(self, *_args, **_kwargs):
        raise AssertionError("immediate addQualifier must not be called")


@pytest.fixture
def statement():
    return FakeStatement()


@pytest.fixture
def item(statement):
    return types.SimpleNamespace(claims={"P32": [statement]})


@pytest.fixture(autouse=True)
def property_types():
    with patch.object(wikibase, "_ensure_properties", return_value=PROPERTIES), patch.object(
        wikibase, "_wikibase_host", return_value="gotha-wb.daelba.eu"
    ):
        yield


def test_updates_by_object_and_id_share_one_payload_row(item, statement):
    original = statement.toJSON()
    data = {"claims": []}

    wikibase.update_statement_data(
        item, data, statement,
        quals=[("P25", "1793-10-15")], references=[("P45", "Q2182")],
    )
    wikibase.update_statement_data(
        item, data, statement.snak,
        quals=[("P47", "Q2877")], references=[("P45", "Q2182")],
    )

    assert len(data["claims"]) == 1
    row = data["claims"][0]
    assert row["id"] == statement.snak
    assert row["rank"] == "preferred"
    assert row["mainsnak"] == original["mainsnak"]
    assert row["qualifiers"]["P25"][0]["datavalue"]["value"]["time"] == "+1793-10-15T00:00:00Z"
    assert row["qualifiers"]["P47"][0]["datavalue"]["value"]["numeric-id"] == "2877"
    assert len(row["references"]) == 2
    assert statement.toJSON() == original


def test_existing_values_are_a_noop(item, statement):
    data = {"claims": []}
    wikibase.update_statement_data(
        item, data, statement,
        quals=[("P25", "1793-01-01"), ("P47", "Q1")],
        references=[("P45", "Q136")],
    )
    assert data == {"claims": []}


def test_reference_addition_deduplicates_each_snak(item, statement):
    data = {"claims": []}
    for _ in range(2):
        wikibase.update_statement_data(
            item, data, statement,
            references=[("P45", "Q136"), ("P45", "Q2182")],
        )
    assert len(data["claims"]) == 1
    references = data["claims"][0]["references"]
    assert len(references) == 2
    assert references[1]["snaks"]["P45"][0]["datavalue"]["value"]["numeric-id"] == "2182"


def test_statement_update_and_new_claim_form_one_batch(item, statement):
    data = {"claims": []}
    wikibase.update_statement_data(item, data, statement, references=[("P45", "Q2182")])
    wikibase.add_claim(item, data, "P3", "Q711", references=[("P45", "Q2182")])
    assert len(data["claims"]) == 2
    assert data["claims"][0]["id"] == statement.snak
    assert data["claims"][1]["mainsnak"]["property"] == "P3"


def test_invalid_update_does_not_stage_partial_changes(item, statement):
    data = {"claims": []}
    with pytest.raises(wikibase.ValidationError):
        wikibase.update_statement_data(
            item, data, statement,
            quals=[("P25", "1793-10-15"), ("P999", "unknown")],
        )
    assert data == {"claims": []}


def test_unknown_statement_id_is_rejected(item):
    data = {"claims": []}
    with pytest.raises(ValueError, match="not found"):
        wikibase.update_statement_data(item, data, "Q1074$missing", references=[("P45", "Q2182")])
    assert data == {"claims": []}
