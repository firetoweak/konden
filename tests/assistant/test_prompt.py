from konden.assistant.context.prompt import DEFAULT_ASSISTANT_PROMPT, environment_prompt


def test_prompt_only_describes_available_session_capabilities(tmp_path):
    prompt = DEFAULT_ASSISTANT_PROMPT + environment_prompt(tmp_path, personal_tools=tmp_path / "tools")
    assert "Konden" in prompt
    assert 'load_management_tools(domain="mcp")' in prompt and "list_mcp_servers" in prompt
    assert "不要猜测配置路径" in prompt and "凭据由用户在审批卡填写" in prompt
    assert str(tmp_path) in prompt
    assert "当前账号有权访问的其他位置" in prompt
    assert "send_message" in prompt and "rest" in prompt
    for removed in ("start_subtask", "finish_subtask", "list_colleagues", "send_group_message"):
        assert removed not in prompt
