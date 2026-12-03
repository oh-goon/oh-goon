from fastapi.testclient import TestClient

from oh_goon.api.app import create_app
from oh_goon.api.local_access import LOCAL_ACCESS_HEADER, LOCAL_ACCESS_STATUS_PATH

TOKEN = "local-access-test-token"


def test_liveness_is_public_but_domain_api_is_fail_closed() -> None:
    app = create_app(local_access_token=TOKEN)
    client = TestClient(app)

    assert client.get("/healthz").status_code == 204

    unauthorized = client.get("/api/does-not-exist")
    assert unauthorized.status_code == 401
    assert unauthorized.json()["code"] == "LOCAL_ACCESS_REQUIRED"

    wrong = client.get("/api/does-not-exist", headers={LOCAL_ACCESS_HEADER: "wrong-token"})
    assert wrong.status_code == 401

    authorized = client.get("/api/does-not-exist", headers={LOCAL_ACCESS_HEADER: TOKEN})
    assert authorized.status_code == 404


def test_browser_session_requires_an_explicit_header_and_issues_no_cookie() -> None:
    app = create_app(local_access_token=TOKEN)
    client = TestClient(app)

    legacy_cookie = {"Cookie": f"oh_goon_local_access={TOKEN}"}
    assert client.get(LOCAL_ACCESS_STATUS_PATH).status_code == 401
    assert client.get(LOCAL_ACCESS_STATUS_PATH, headers=legacy_cookie).status_code == 401
    assert client.get("/api/does-not-exist", headers=legacy_cookie).status_code == 401
    assert (
        client.get(
            LOCAL_ACCESS_STATUS_PATH,
            headers={LOCAL_ACCESS_HEADER: "wrong-token"},
        ).status_code
        == 401
    )

    status = client.get(
        LOCAL_ACCESS_STATUS_PATH,
        headers={LOCAL_ACCESS_HEADER: TOKEN, "Cookie": "oh_goon_local_access=wrong"},
    )
    assert status.status_code == 204
    assert status.headers["cache-control"] == "no-store"
    assert "set-cookie" not in status.headers

    retired_exchange = client.post(LOCAL_ACCESS_STATUS_PATH, headers={LOCAL_ACCESS_HEADER: TOKEN})
    assert retired_exchange.status_code == 405
    assert "set-cookie" not in retired_exchange.headers
