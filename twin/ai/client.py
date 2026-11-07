"""Optional connection to a language model. Without ANTHROPIC_API_KEY the twin uses built-in rules instead."""
import os

MODEL = os.getenv("TWIN_LLM_MODEL", "claude-sonnet-5-5")


def get_client():
    """An Anthropic client if an API key is set and the package is installed, otherwise None."""
    if not os.getenv("ANTHROPIC_API_KEY"):
        return None
    try:
        import anthropic
    except ImportError:
        return None
    return anthropic.Anthropic(timeout=30.0)
