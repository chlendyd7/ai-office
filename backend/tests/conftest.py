import pytest


@pytest.fixture(autouse=True)
def _never_touch_the_real_gateway(monkeypatch, tmp_path):
    """Importing the app loads backend/.env into os.environ (real credentials on a dev machine). Tests must not depend
    on, or spend money with, whatever happens to be configured there: strip it for every test. Tests that need a
    gateway pass their own env / a mock transport. A key saved from the screen is written to a temp .env, never backend/.env."""
    for name in ("H_CHAT_API_KEY", "H_CHAT_BASE_URL", "H_CHAT_PROJECT_ID", "H_CHAT_AUTH_PREFIX", "DART_API_KEY",  # the DART key too: no test reaches the real API
                 "LLM_PROVIDER", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_REASONING_EFFORT"):
        monkeypatch.setenv(name, "x")  # so that teardown removes what a test saved to os.environ (a name that was absent is not restored by delenv alone)
        monkeypatch.delenv(name)
    monkeypatch.setattr("aiops.api.app.ENV_FILE", tmp_path / "dot-env-for-tests")
