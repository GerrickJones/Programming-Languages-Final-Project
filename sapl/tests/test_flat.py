"""Flat node-table encoding (condition b's wire format)."""

import json
import random
from pathlib import Path

import pytest

from sapl import ast as A
from sapl.diagnostics import SaplSchemaError
from sapl.flat import flat_schema, flat_to_plan, load_flat_json, plan_to_flat
from sapl.jsonio import load_plan_json
from sapl.parser import parse, parse_file
from tests.test_parser import rand_stmts

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = sorted((ROOT / "examples").glob("*.sapl"))


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_round_trip_examples(path):
    plan = parse_file(path)
    assert flat_to_plan(plan_to_flat(plan)) == plan
    assert load_flat_json(json.dumps(plan_to_flat(plan))) == plan


def test_round_trip_random_plans():
    r = random.Random(7)
    for _ in range(500):
        plan = A.Plan(name="r", permits=[A.Effect(name="READ_FS", scope=r.choice([None, "d/"]))],
                      body=rand_stmts(r, 2, r.randint(0, 4)))
        assert flat_to_plan(json.loads(json.dumps(plan_to_flat(plan)))) == plan


def test_nested_json_loader_also_accepts_node_tables():
    plan = parse_file(EXAMPLES[2])
    assert load_plan_json(json.dumps(plan_to_flat(plan))) == plan


def test_node_order_does_not_matter():
    flat = plan_to_flat(parse_file(EXAMPLES[4]))
    flat["exprs"].reverse()
    flat["stmts"].reverse()
    assert flat_to_plan(flat) == parse_file(EXAMPLES[4])


def test_else_if_and_empty_else():
    src = 'plan "t" permits { } if true { return 1; } else if false { return 2; } return 3;'
    plan = parse(src)
    flat = plan_to_flat(plan)
    assert flat_to_plan(flat) == plan
    assert plan.body[0].else_body[0].else_body is None


def _base():
    return plan_to_flat(parse('plan "t" permits { } let x: int = 1 + 2; return x;'))


def _expect(flat, needle):
    with pytest.raises(SaplSchemaError) as e:
        flat_to_plan(flat)
    assert e.value.diagnostic.error_code == "E_SCHEMA"
    assert needle in e.value.diagnostic.message, e.value.diagnostic.message


def test_unknown_id():
    f = _base()
    f["exprs"][2]["left"] = "e99"
    _expect(f, "unknown expression id 'e99'")


def test_duplicate_id():
    f = _base()
    f["exprs"][1]["id"] = "e1"
    _expect(f, "duplicate id 'e1'")


def test_shared_node():
    f = _base()
    f["exprs"][2]["right"] = f["exprs"][2]["left"]
    _expect(f, "used twice")


def test_cycle():
    f = _base()
    plus = next(n for n in f["exprs"] if n["kind"] == "binop")
    plus["left"] = plus["id"]
    _expect(f, "cycle")


def test_statement_used_as_expression():
    f = _base()
    f["stmts"][0]["value"] = "s2"
    _expect(f, "unknown expression id 's2'")


def test_call_stmt_must_reference_a_call():
    f = plan_to_flat(parse('plan "t" permits { } log("x");'))
    f["exprs"].append({"id": "e9", "kind": "int_lit", "value": 1})
    f["stmts"][0]["call"] = "e9"
    _expect(f, "must reference a 'call'")


def test_missing_field_and_bad_type():
    f = _base()
    del f["exprs"][0]["value"]
    _expect(f, "missing field 'value'")
    f = _base()
    f["stmts"][0]["type"] = "float"
    _expect(f, "unknown type 'float'")


def test_negative_int_lit_rejected():
    f = _base()
    f["exprs"][0]["value"] = -1
    _expect(f, "greater than or equal")


def test_bad_json_text():
    with pytest.raises(SaplSchemaError) as e:
        load_flat_json("not json")
    assert e.value.diagnostic.error_code == "E_BAD_JSON"


def test_schema_is_small_and_reference_free():
    text = json.dumps(flat_schema())
    assert "$ref" not in text and len(text) < 6000
