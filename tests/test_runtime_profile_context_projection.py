from app.services.runtime_profile_context_projection import (
    DEFAULT_LLM_REQUEST_TIMEOUT_MS,
    build_runtime_profile_context_config,
)


def test_runtime_profile_context_config_uses_default_llm_timeout():
    projected = build_runtime_profile_context_config(
        {
            "llm": {
                "provider": "github_copilot",
                "model": "gpt-6-luna",
                "reasoning_effort": "max",
                "max_context_tokens": 1_000_000,
                "timeout_ms": 10000,
            }
        },
    )

    assert projected["llm"]["provider"] == "github_copilot"
    assert projected["llm"]["model"] == "gpt-6-luna"
    assert projected["llm"]["reasoning_effort"] == "max"
    assert "max_context_tokens" not in projected["llm"]
    assert projected["max_context_tokens"] == 1_000_000
    assert projected["llm"]["timeout_ms"] == DEFAULT_LLM_REQUEST_TIMEOUT_MS


def test_runtime_profile_context_config_keeps_the_portal_spelling_of_the_provider():
    # A provider alias is normalized to the Portal's own spelling and the model
    # id is left alone; nothing is rewritten into another form for the runtime.
    projected = build_runtime_profile_context_config(
        {"llm": {"provider": "github-copilot", "model": "gpt-6-luna"}},
    )

    assert projected["llm"]["provider"] == "github_copilot"
    assert projected["llm"]["model"] == "gpt-6-luna"


def test_runtime_profile_context_config_projects_the_step_limit():
    # The Model provider's Max steps per message leaves the llm block and
    # becomes the loop cap the runtime reads (max_iterations).
    projected = build_runtime_profile_context_config(
        {"llm": {"provider": "github_copilot", "model": "gpt-6-luna", "max_steps": 60}},
    )
    assert "max_steps" not in projected["llm"]
    assert projected["max_iterations"] == 60

    # No limit stored: nothing projected, so the runtime keeps its own default.
    projected = build_runtime_profile_context_config(
        {"llm": {"provider": "github_copilot", "model": "gpt-6-luna"}}
    )
    assert "max_iterations" not in projected
