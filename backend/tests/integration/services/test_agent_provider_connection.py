"""Real HTTP requests through the CLI need no provider executable or provider SDK."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from oh_goon.cli import main

_OPENAI_CHAT_REPLY = {
    "choices": [{"finish_reason": "stop", "message": {"content": "hello"}}],
    "model": "reported-server-model",
    "usage": {"prompt_tokens": 0, "completion_tokens": 5, "total_tokens": 5},
}


@pytest.mark.parametrize(
    ("api", "suffix", "reply", "echo_credential"),
    [
        (
            "ollama",
            "/api/chat",
            {
                "done": True,
                "message": {"content": "hello"},
                "model": "reported-server-model",
                "prompt_eval_count": 0,
                "eval_count": 5,
            },
            False,
        ),
        ("openai-chat-completions", "/chat/completions", _OPENAI_CHAT_REPLY, False),
        pytest.param(
            "openai-chat-completions",
            "/chat/completions",
            _OPENAI_CHAT_REPLY,
            True,
            id="credential-in-response-model",
        ),
        (
            "openai-responses",
            "/responses",
            {
                "status": "completed",
                "model": "reported-server-model",
                "usage": {"input_tokens": 0, "output_tokens": 5, "total_tokens": 5},
                "output": [
                    {"type": "message", "content": [{"type": "output_text", "text": "hello"}]}
                ],
            },
            False,
        ),
        (
            "anthropic-messages",
            "/messages",
            {
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "hello"}],
                "model": "reported-server-model",
                "usage": {"input_tokens": 0, "output_tokens": 5},
            },
            False,
        ),
    ],
)
@pytest.mark.parametrize("key_source", ["environment", "file"])
def test_cli_connects_to_explicit_http_endpoint_without_provider_installation(
    tmp_path, monkeypatch, capsys, api, suffix, reply, echo_credential, key_source
):
    observed = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            observed.append((self.path, dict(self.headers), json.loads(body)))
            response = reply
            if echo_credential:
                token = self.headers["Authorization"].removeprefix("Bearer ")
                response = {**reply, "model": f"reported/{token}"}
            payload = json.dumps(response).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever)
    worker.start()
    try:
        monkeypatch.setenv("PATH", "")
        monkeypatch.setenv("HTTP_PROXY", "http://unselected-proxy.invalid:9999")
        monkeypatch.setenv("NO_PROXY", "")
        monkeypatch.setenv("PROVIDER_TEST_KEY", "private-test-key")
        key_reference = 'api_key_env = "PROVIDER_TEST_KEY"'
        if key_source == "file":
            (tmp_path / "api-key").write_text("private-test-key\n")
            monkeypatch.delenv("PROVIDER_TEST_KEY")
            key_reference = 'api_key_file = "api-key"'
        config = tmp_path / "providers.toml"
        config.write_text(f'''version = 1
default_model = "review"
[providers.custom]
api = "{api}"
base_url = "http://127.0.0.1:{server.server_port}/prefix"
{key_reference}
[models.review]
provider = "custom"
model = "server/model:tag"
''')
        assert main(["agent", "providers", "validate", "--config", str(config)]) == 0
        capsys.readouterr()
        assert observed == []
        assert (
            main(
                [
                    "agent",
                    "providers",
                    "request",
                    "--config",
                    str(config),
                    "--prompt",
                    "explicit text",
                    "--json",
                ]
            )
            == 0
        )
        output = capsys.readouterr().out
        assert "private-test-key" not in output
        reply_record = json.loads(output)
        assert reply_record["text"] == "hello"
        reported_model = None if echo_credential else "reported-server-model"
        assert reply_record["response_model"] == reported_model
        usage = reply_record["usage"]["observations"][0]
        assert usage["source"] == api and usage["scope"] == "request"
        assert usage["requested_model"] == "server/model:tag"
        assert usage["reported_model"] == reported_model
        assert usage["input_tokens"] == 0 and usage["output_tokens"] == 5
        assert usage["cost"] is usage["cache_read_tokens"] is None
        assert usage["total_tokens"] == (5 if api.startswith("openai-") else None)
        assert len(observed) == 1
        path, headers, body = observed[0]
        assert path == "/prefix" + suffix
        assert body["model"] == "server/model:tag"
        assert (body["input"] if api == "openai-responses" else body["messages"]) == [
            {"role": "user", "content": "explicit text"}
        ]
        credential = "x-api-key" if api == "anthropic-messages" else "Authorization"
        assert headers[credential] == (
            "private-test-key" if api == "anthropic-messages" else "Bearer private-test-key"
        )
    finally:
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()
    assert not worker.is_alive()
