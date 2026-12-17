"""用 MCP 自己发布的输出契约验证成功响应，覆盖摘要、局部选择和完整展开。"""

import json

from jsonschema import Draft202012Validator

OUTPUT_TOOLS = set(
    """list_projects get_project list_enabled_devices list_available_plugins
    list_finance_profiles list_project_datasets upload_dataset_version update_project_draft
    get_draft_command_schema validate_project list_project_tasks submit_task get_task_result
    get_task_result_series""".split()
)


def output_validators(tools):
    schemas = {tool["name"]: tool["outputSchema"] for tool in tools if "outputSchema" in tool}
    assert set(schemas) == OUTPUT_TOOLS
    for schema in schemas.values():
        assert schema["type"] == "object"
        Draft202012Validator.check_schema(schema)
    return {name: Draft202012Validator(schema) for name, schema in schemas.items()}


def assert_mcp_output(client, post, token, name, result):
    if result.get("isError") or name not in OUTPUT_TOOLS:
        return
    if not hasattr(client, "output_validators"):
        response = post(client, {"jsonrpc": "2.0", "id": 0, "method": "tools/list"}, token=token)
        client.output_validators = output_validators(response.json()["result"]["tools"])
    content = result["structuredContent"]
    assert content == json.loads(result["content"][0]["text"]), name
    validator = client.output_validators[name]
    errors = [f"{err.json_path}: {err.message}" for err in validator.iter_errors(content)]
    assert not errors, (name, errors)
