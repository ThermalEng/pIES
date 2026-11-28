"""合同测试：校验模板响应的顶层键。"""
import ast
from pathlib import Path


def test_candidate_template_validation_wrapper_is_registered():
    endpoint_name = "validate_template_yaml_endpoint"
    source = Path(__file__).resolve().parents[1] / "iesplan/api/model_templates.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    endpoint = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == endpoint_name
    )
    response = next(
        node.value for node in ast.walk(endpoint)
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Dict)
    )
    actual_keys = frozenset(key.value for key in response.keys)
    assert actual_keys == frozenset({"diagnostics", "valid"}), (
        f"Unexpected public response keys for {endpoint_name}: {sorted(actual_keys)}"
    )
