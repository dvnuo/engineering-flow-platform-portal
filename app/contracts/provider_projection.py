# Kept self-contained (no imports) so the runtime's projection port can copy
# this module's functions verbatim.
_AI_PLATFORM_ALIASES = {"ai_platform", "ai-platform", "ai platform"}


def normalize_provider_for_portal(value: str | None) -> str:
    # Two supported providers: github_copilot (default) and ai_platform.
    # Anything blank/unknown (incl. copilot aliases and legacy openai/anthropic)
    # falls back to github_copilot.
    raw = (value or "").strip().lower()
    if raw in _AI_PLATFORM_ALIASES:
        return "ai_platform"
    return "github_copilot"


def normalize_model_for_runtime(model: str | None) -> str | None:
    # A bare model id passes through; a ``provider/model`` id keeps its model
    # and gets the provider prefix in the Portal's spelling.
    if not model:
        return None
    model = str(model).strip()
    if "/" in model:
        prefix, rest = model.split("/", 1)
        return f"{normalize_provider_for_portal(prefix)}/{rest}"
    return model
