import pytest

from limitbreak.config import settings
from limitbreak.solvers import captcha

TURNSTILE = {"type": "turnstile", "sitekey": "key", "page_url": "https://example.com"}


@pytest.fixture
def provider(monkeypatch):
    """Configure Kaptra and record what would be sent to it."""
    monkeypatch.setattr(settings, "captcha_provider", "kaptra")
    monkeypatch.setattr(settings, "captcha_api_key", "test-key")
    monkeypatch.setattr(settings, "captcha_proxy", "")
    monkeypatch.setattr(captcha, "POLL_SECONDS", 0)
    sent, replies = [], []

    async def fake_request(url, payload=None):
        sent.append((url, payload))
        return replies.pop(0)

    monkeypatch.setattr(captcha, "_request", fake_request)
    return sent, replies


def processing():
    return {"errorId": 0, "taskId": "t1", "status": "processing"}


def ready(solution):
    return {"errorId": 0, "taskId": "t1", "status": "ready", "solution": solution}


def solve(client, **body):
    return client.post("/v1/solve_captcha", json=body)


def test_turnstile(client, provider):
    sent, replies = provider
    replies += [processing(), processing(), ready({"token": "tok"})]
    reply = solve(client, **TURNSTILE, proxy="http://u:p@203.0.113.5:8080", action="login")

    assert reply.json()["token"] == "tok"
    assert sent[0] == ("https://api.kaptra.ai/createTask", {
        "clientKey": "test-key",
        "task": {
            "type": "AntiTurnstileTask", "websiteURL": "https://example.com",
            "websiteKey": "key", "proxy": "203.0.113.5:8080:u:p", "action": "login",
        },
    })
    assert sent[1][0] == "https://api.kaptra.ai/getTaskResult"
    assert len(sent) == 3


def test_recaptcha_v3(client, provider):
    sent, replies = provider
    replies += [processing(), ready({"gRecaptchaResponse": "g"})]
    reply = solve(client, type="recaptcha_v3", sitekey="key", page_url="https://example.com",
                  proxy="203.0.113.5:8080", action="submit", min_score=0.7, enterprise=True)

    assert reply.json()["token"] == "g"
    task = sent[0][1]["task"]
    assert task["type"] == "ReCaptchaV3Task"
    assert task["pageAction"] == "submit" and task["enterprise"] is True
    assert "minScore" not in task


def test_image_and_grid_need_no_proxy(client, provider):
    sent, replies = provider
    replies += [processing(), ready({"text": "abc123"})]
    assert solve(client, type="image", image="aGk=").json()["token"] == "abc123"
    assert sent[0][1]["task"] == {"type": "ImageToTextTask", "body": "aGk="}

    replies += [processing(), ready({"objects": [1, 2, 5, 6, 8]})]
    reply = solve(client, type="aws_waf_grid", images=["aGk="], question="bag").json()
    assert reply["token"] is None
    assert reply["solution"]["objects"] == [1, 2, 5, 6, 8]


@pytest.mark.parametrize("body", [
    TURNSTILE,
    {**TURNSTILE, "proxy": "socks5://203.0.113.5:1080"},
    {"type": "image"},
    {"type": "hcaptcha", "sitekey": "key", "page_url": "https://example.com"},
])
def test_bad_requests_never_reach_the_provider(client, provider, body):
    sent, _ = provider
    assert solve(client, **body).status_code == 400
    assert sent == []


def test_failed_task_is_reported(client, provider):
    _, replies = provider
    replies += [processing(), {"errorId": 0, "status": "failure",
                               "errorCode": "ERROR_CAPTCHA_UNSOLVABLE"}]
    reply = solve(client, type="image", image="aGk=")
    assert reply.status_code == 502
    assert "ERROR_CAPTCHA_UNSOLVABLE" in reply.json()["detail"]


def test_timeout(client, provider, monkeypatch):
    _, replies = provider
    monkeypatch.setattr(settings, "captcha_timeout", 0)
    replies += [processing()]
    assert solve(client, type="image", image="aGk=").status_code == 504


def test_api_key_is_not_echoed_in_errors():
    with pytest.raises(captcha.CaptchaError) as error:
        captcha._call("http://127.0.0.1:1/in.php?key=SECRET", None)
    assert "SECRET" not in str(error.value)
