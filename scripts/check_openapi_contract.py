from __future__ import annotations

from pathlib import Path
from typing import Any, cast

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


def _resolved_parameters(
    operation: dict[str, Any],
    spec: dict[str, Any],
) -> list[dict[str, Any]]:
    parameters: list[dict[str, Any]] = []
    definitions = spec.get("components", {}).get("parameters", {})
    for parameter in operation.get("parameters", []):
        reference = parameter.get("$ref")
        if isinstance(reference, str):
            name = reference.rsplit("/", maxsplit=1)[-1]
            parameter = definitions[name]
        parameters.append(parameter)
    return parameters


def _parameter_schema(parameter: dict[str, Any]) -> dict[str, Any]:
    schema = parameter.get("schema", {})
    variants = schema.get("anyOf")
    if isinstance(variants, list):
        non_null = [variant for variant in variants if variant.get("type") != "null"]
        if len(non_null) == 1:
            return cast(dict[str, Any], non_null[0])
    return cast(dict[str, Any], schema)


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
        contract_parameters = {
            (parameter["in"], parameter["name"]): parameter
            for parameter in _resolved_parameters(contract_operation, spec)
        }
        for parameter in server_operation.get("parameters", []):
            parameter_key = (parameter["in"], parameter["name"])
            contract_parameter = contract_parameters.get(parameter_key)
            if contract_parameter is None:
                raise SystemExit(f"OpenAPI parameter missing for {key}: {parameter_key}")
            if parameter.get("required", False) != contract_parameter.get("required", False):
                raise SystemExit(f"OpenAPI parameter requirement drift for {key}: {parameter_key}")
            server_schema = _parameter_schema(parameter)
            contract_schema = _parameter_schema(contract_parameter)
            for constraint in (
                "type",
                "minimum",
                "maximum",
                "minLength",
                "maxLength",
                "pattern",
                "default",
            ):
                if server_schema.get(constraint) != contract_schema.get(constraint):
                    raise SystemExit(
                        f"OpenAPI parameter schema drift for {key}: {parameter_key} ({constraint})"
                    )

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
