import json
import unittest
from pathlib import Path


CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"
ID_BASE = "https://odessus.invalid/contracts/"
DRAFT = "https://json-schema.org/draft/2020-12/schema"
REQUIRED_OPERATOR_METHODS = {
    "plan.approve",
    "step.accept",
    "step.revert",
    "approval.decide",
    "land.decide",
    "profile.connect",
    "policy.update",
    "router.promote",
}


def _schemas() -> dict[Path, dict]:
    return {
        path: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(CONTRACTS.rglob("*.schema.json"))
    }


def _refs(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str):
                yield value
            else:
                yield from _refs(value)
    elif isinstance(node, list):
        for item in node:
            yield from _refs(item)


def _resolve_pointer(document, pointer: str):
    node = document
    for part in filter(None, pointer.split("/")):
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


def _schema_for_fixture(fixture: Path) -> Path:
    stem = fixture.name.split(".", 1)[0]
    matches = [path for path in CONTRACTS.rglob(f"{stem}.schema.json")]
    if len(matches) != 1:
        raise AssertionError(f"{fixture.name}: expected one schema named {stem}")
    return matches[0]


class ContractStructureTests(unittest.TestCase):
    def test_schemas_declare_draft_id_and_title(self):
        schemas = _schemas()
        self.assertTrue(schemas)
        for path, schema in schemas.items():
            with self.subTest(schema=path.name):
                self.assertEqual(schema.get("$schema"), DRAFT)
                expected_id = ID_BASE + path.relative_to(CONTRACTS).as_posix()
                self.assertEqual(schema.get("$id"), expected_id)
                self.assertTrue(schema.get("title"))

    def test_every_ref_resolves(self):
        for path, schema in _schemas().items():
            for ref in _refs(schema):
                with self.subTest(schema=path.name, ref=ref):
                    target, _, pointer = ref.partition("#")
                    document = (
                        json.loads((path.parent / target).read_text(encoding="utf-8"))
                        if target
                        else schema
                    )
                    _resolve_pointer(document, pointer)

    def test_method_registry_kinds_and_operator_boundary(self):
        registry = json.loads((CONTRACTS / "rpc" / "methods.json").read_text())
        names = [method["name"] for method in registry["methods"]]
        self.assertEqual(len(names), len(set(names)))
        for method in registry["methods"]:
            with self.subTest(method=method["name"]):
                self.assertIn(method["kind"], registry["kinds"])
                schema_ref = method.get("params_schema")
                if schema_ref:
                    self.assertTrue((CONTRACTS / "rpc" / schema_ref).resolve().is_file())
        operator = {
            method["name"]
            for method in registry["methods"]
            if method["kind"] == "operator"
        }
        self.assertTrue(REQUIRED_OPERATOR_METHODS <= operator)

    def test_every_fixture_names_exactly_one_schema(self):
        fixtures = sorted((CONTRACTS / "fixtures").glob("*.json"))
        self.assertTrue(fixtures)
        for fixture in fixtures:
            with self.subTest(fixture=fixture.name):
                _schema_for_fixture(fixture)


class ContractFixtureValidationTests(unittest.TestCase):
    def setUp(self):
        try:
            import jsonschema
            from referencing import Registry, Resource
        except ImportError:
            self.skipTest("jsonschema not installed; run with --with jsonschema")
        resources = [
            (schema["$id"], Resource.from_contents(schema))
            for schema in _schemas().values()
        ]
        self.registry = Registry().with_resources(resources)
        self.jsonschema = jsonschema

    def _validator(self, schema_path: Path):
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        return self.jsonschema.Draft202012Validator(schema, registry=self.registry)

    def test_fixtures_validate(self):
        for fixture in sorted((CONTRACTS / "fixtures").glob("*.json")):
            with self.subTest(fixture=fixture.name):
                validator = self._validator(_schema_for_fixture(fixture))
                errors = list(validator.iter_errors(json.loads(fixture.read_text())))
                self.assertEqual([error.message for error in errors], [])

    def test_agents_cannot_be_routed_to_deferred_backends(self):
        thread = json.loads(
            (CONTRACTS / "fixtures" / "thread.agy-seatbelt.json").read_text()
        )
        validator = self._validator(CONTRACTS / "domain" / "thread.schema.json")
        for target in ("docker", "apple_virtualization", "wasmtime"):
            with self.subTest(target=target):
                self.assertFalse(
                    validator.is_valid({**thread, "execution_target": target})
                )

    def test_land_decision_rejects_unknown_choice(self):
        decision = json.loads(
            (CONTRACTS / "fixtures" / "land-decision.raise-pr.json").read_text()
        )
        validator = self._validator(CONTRACTS / "domain" / "land-decision.schema.json")
        self.assertFalse(validator.is_valid({**decision, "choice": "force_push"}))


if __name__ == "__main__":
    unittest.main()
