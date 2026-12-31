"""Step 12: the Streamlit pages render and talk to the gateway (streamlit's AppTest, no browser)."""
import importlib.util
import os
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "services" / "frontend" / "app"
pytestmark = pytest.mark.skipif(importlib.util.find_spec("streamlit") is None, reason="pip install streamlit")


@pytest.fixture(autouse=True)
def on_path(monkeypatch):
    monkeypatch.syspath_prepend(str(APP))
    monkeypatch.setenv("GATEWAY_URL", os.getenv("GATEWAY", "http://127.0.0.1:8000"))
    sys.modules.pop("api", None)


def test_login_and_ask():
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_file(str(APP / "app.py"), default_timeout=60)
    at.run()
    for b in at.sidebar.get("form_submit_button"):
        b.click()                                  # the form is pre-filled with alice / pass
    at.run()
    assert not at.exception and at.header[0].value.startswith("Research")
    at.chat_input[0].set_value("What is the status of RECO-2 and open bugs?").run()
    assert not at.exception and len(at.chat_message) == 2


@pytest.mark.parametrize("user,page,header", [("rita", "1_Reviews.py", "Answers waiting for review"),
                                              ("adam", "2_Observability.py", "Tenant overview")])
def test_role_pages(user, page, header):
    import api
    from streamlit.testing.v1 import AppTest
    r = api.login("acme-motors", user, "pass")
    at = AppTest.from_file(str(APP / "pages" / page), default_timeout=60)
    at.session_state["token"], at.session_state["roles"] = r["access_token"], r["roles"]
    at.run()
    assert not at.exception and at.header[0].value == header