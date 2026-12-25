from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from backend.main import app

ROOT = Path(__file__).resolve().parents[1]
METHODS = {"get", "post", "put", "patch", "delete"}


def _operations(paths: dict[str, Any], *, strip_api_prefix: bool) -> dict[tuple[str, str], Any]:
    operations: dict[tuple[str, str], Any] = {}
    for path, path_item in paths.items():
        normalized_path = path.removeprefix("/api") if strip_api_prefix else path
        for method, operation in path_item.items():
            if method.lower() in METHODS:
                operations[(normalized_path, method.lower())] = operation
    return operations


def _schema_ref(response: dict[str, Any]) -> str | None:
    schema = response.get("content", {}).get("application/json", {}).get("schema", {})
    reference = schema.get("$ref")
    return reference if isinstance(reference, str) else None


def main() -> None:
    spec = yaml.safe_load((ROOT / "lib/api-spec/openapi.yaml").read_text(encoding="utf-8"))
    declared = _operations(spec["paths"], strip_api_prefix=False)
    implemented = _operations(app.openapi()["paths"], strip_api_prefix=True)

    if declared.keys() != implemented.keys():
        missing = sorted(implemented.keys() - declared.keys())
        extra = sorted(declared.keys() - implemented.keys())
        raise SystemExit(f"OpenAPI route drift; missing={missing}, extra={extra}")

    for key, server_operation in implemented.items():
        contract_operation = declared[key]
        server_body = server_operation.get("requestBody")
        contract_body = contract_operation.get("requestBody")
        server_body_ref = (
            server_body.get("content", {}).get("application/json", {}).get("schema", {}).get("$ref")
            if server_body
            else None
        )
        contract_body_ref = (
            contract_body.get("content", {})
            .get("application/json", {})
            .get("schema", {})
            .get("$ref")
            if contract_body
            else None
        )
        if server_body_ref != contract_body_ref:
            raise SystemExit(f"OpenAPI request-body drift for {key}")

        server_success = {
            str(status)
            for status in server_operation.get("responses", {})
            if str(status).startswith("2")
        }
        contract_success = {
            str(status)
            for status in contract_operation.get("responses", {})
            if str(status).startswith("2")
        }
        if server_success != contract_success:
            raise SystemExit(f"OpenAPI success-status drift for {key}")

        for status in server_success:
            server_response = server_operation["responses"][status]
            contract_response = contract_operation["responses"][status]
            server_ref = _schema_ref(server_response)
            contract_ref = _schema_ref(contract_response)
            if server_ref and contract_ref and server_ref != contract_ref:
                raise SystemExit(f"OpenAPI response-schema drift for {key} ({status})")

    print(f"OpenAPI contract matches FastAPI routes ({len(implemented)} operations)")


if __name__ == "__main__":
    main()
