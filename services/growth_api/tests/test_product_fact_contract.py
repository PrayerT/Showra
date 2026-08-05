import json
import uuid
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import ValidationError

SCHEMA_PATH = (
    Path(__file__).resolve().parents[3]
    / "packages"
    / "contracts"
    / "schemas"
    / "product-fact-snapshot.v1.schema.json"
)


def valid_snapshot():
    return {
        "contract_version": "1.0",
        "supplier_id": str(uuid.uuid4()),
        "snapshot_id": str(uuid.uuid4()),
        "generated_at": "2026-08-05T00:00:00Z",
        "products": [
            {
                "product_id": str(uuid.uuid4()),
                "name": "还原铁粉",
                "facts": [
                    {
                        "key": "iron_content",
                        "value": 98,
                        "unit": "%",
                        "epistemic_type": "VERIFIED_FACT",
                        "evidence_ids": [str(uuid.uuid4())],
                    }
                ],
            }
        ],
    }


def validator():
    schema = json.loads(SCHEMA_PATH.read_text())
    return Draft202012Validator(schema, format_checker=FormatChecker())


def test_valid_product_fact_snapshot_matches_contract():
    validator().validate(valid_snapshot())


def test_verified_fact_requires_evidence():
    snapshot = valid_snapshot()
    snapshot["products"][0]["facts"][0]["evidence_ids"] = []

    with pytest.raises(ValidationError):
        validator().validate(snapshot)
