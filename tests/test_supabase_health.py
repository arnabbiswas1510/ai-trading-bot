"""Offline source-health contracts: synthetic credentials, no production requests."""
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

from research.intraday_reporting_delivery import Issues, operational_issue_body
from scripts import check_supabase_health as health


ENV = {
    "SUPABASE_URL": "https://synthetic-source.invalid",
    "SUPABASE_KEY": "synthetic-source-key",
    "GITHUB_REPOSITORY": "example/repo",
    "GITHUB_TOKEN": "synthetic-github-key",
    "TELEGRAM_BOT_TOKEN": "synthetic-telegram-key",
    "TELEGRAM_CHAT_IDS": "first,second",
}
PRIVATE = "private-synthetic-endpoint/key/account-response"


def response(status=200, data=None):
    return Mock(status_code=status, json=Mock(return_value=[] if data is None else data))


class HTTP:
    def __init__(self, source=None, github_error=False, telegram_errors=()):
        self.get = Mock(return_value=response() if source is None else source)
        self.github_error = github_error
        self.telegram_errors = telegram_errors
        self.issues = []
        self.github_calls = []
        self.telegram_calls = []

    def request(self, method, url, **kwargs):
        self.github_calls.append((method, url, kwargs))
        assert url.startswith("https://api.github.com/")
        if self.github_error:
            raise requests.ConnectionError(PRIVATE)
        if method == "GET":
            return response(data=self.issues)
        assert method == "POST"
        issue = {"number": len(self.issues) + 1, **kwargs["json"]}
        self.issues.append(issue)
        return response(201, issue)

    def post(self, url, **kwargs):
        self.telegram_calls.append((url, kwargs))
        assert url.startswith("https://api.telegram.org/")
        if kwargs["json"]["chat_id"] in self.telegram_errors:
            raise requests.Timeout(PRIVATE)
        return response(data={"ok": True})


@pytest.mark.parametrize("data", [[], [{"ticker": "SYNTHETIC"}]])
def test_authenticated_minimal_read_accepts_empty_table(data, capsys):
    http = HTTP(response(data=data))
    assert health.main([], ENV, http=http) == 0
    http.get.assert_called_once_with(
        ENV["SUPABASE_URL"] + "/rest/v1/portfolio_positions",
        headers={"apikey": ENV["SUPABASE_KEY"], "Authorization": "Bearer " + ENV["SUPABASE_KEY"]},
        params={"select": "ticker", "limit": 1}, timeout=(5, 15), allow_redirects=False)
    assert http.github_calls == http.telegram_calls == []
    assert "SYNTHETIC" not in capsys.readouterr().out


@pytest.mark.parametrize("problem,category,retries", [
    (requests.Timeout(PRIVATE), "timeout", 3),
    (requests.ConnectionError("DNS: " + PRIVATE), "connection", 3),
    (requests.exceptions.SSLError(PRIVATE), "tls", 1),
    (requests.exceptions.InvalidHeader(PRIVATE), "request", 1),
    (401, "authentication", 1),
    (403, "authentication", 1),
    (429, "service-unavailable", 3),
    (503, "service-unavailable", 3),
    (302, "unexpected-status", 1),
    (404, "unexpected-status", 1),
    (204, "unexpected-status", 1),
])
def test_safe_categories_and_bounded_retries(problem, category, retries, capsys):
    http = HTTP()
    if isinstance(problem, Exception):
        http.get.side_effect = problem
    else:
        http.get.return_value = response(problem, {"private": PRIVATE})
    sleep = Mock()
    assert health.main([], ENV, http=http, sleep=sleep) == 1
    assert http.get.call_count == retries
    assert [call.args[0] for call in sleep.call_args_list] == ([2, 4] if retries == 3 else [])
    output = capsys.readouterr()
    assert category in output.err
    assert PRIVATE not in output.out + output.err
    assert all(value not in output.out + output.err for value in ENV.values())


def test_transient_failure_then_success_stops_retrying():
    http = HTTP()
    http.get.side_effect = [requests.Timeout(PRIVATE), response(503), response()]
    sleep = Mock()
    assert health.main(["--notify"], ENV, http=http, sleep=sleep) == 0
    assert http.get.call_count == 3
    assert sleep.call_count == 2
    assert http.github_calls == http.telegram_calls == []


@pytest.mark.parametrize("data", [
    {}, {"error": PRIVATE}, [PRIVATE], [None], [{}], [{"ticker": None}],
    [{"ticker": 1}], [{"ticker": ""}], [{"ticker": " "}],
    [{"ticker": "SYNTHETIC", "shares": PRIVATE}], [{"ticker": "X"}] * 2,
])
def test_malformed_success_response_fails_without_exposing_rows(data, capsys):
    http = HTTP(response(data=data))
    assert health.main([], ENV, http=http) == 1
    assert http.get.call_count == 1
    output = capsys.readouterr()
    assert "invalid-response" in output.err
    assert PRIVATE not in output.out + output.err


def test_non_json_success_is_sanitized(capsys):
    result = response()
    result.json.side_effect = ValueError(PRIVATE)
    assert health.main([], ENV, http=HTTP(result)) == 1
    output = capsys.readouterr()
    assert "invalid-response" in output.err
    assert PRIVATE not in output.out + output.err


@pytest.mark.parametrize("override", [
    {"SUPABASE_URL": ""}, {"SUPABASE_KEY": ""}, {"SUPABASE_KEY": "@bws"},
    {"SUPABASE_KEY": "unsafe\nheader"}, {"SUPABASE_URL": "http://synthetic.invalid"},
    {"SUPABASE_KEY": "non-ascii-\u2603"}, {"SUPABASE_KEY": "embedded whitespace"},
    {"SUPABASE_URL": "https://synthetic.invalid/ "},
    {"SUPABASE_URL": "https://user:password@synthetic.invalid"},
    {"SUPABASE_URL": "https://synthetic.invalid?private=value"},
    {"SUPABASE_URL": "https://synthetic.invalid/path"},
    {"SUPABASE_URL": "https://synthetic.invalid:bad"},
    {"SUPABASE_URL": "https://[malformed"},
])
def test_missing_or_unsafe_configuration_never_requests_source(override, capsys):
    http = HTTP()
    assert health.main([], {**ENV, **override}, http=http) == 1
    http.get.assert_not_called()
    assert "configuration" in capsys.readouterr().err


@pytest.mark.parametrize("github_error,telegram_errors", [
    (False, ()), (True, ()), (False, ("first",)), (True, ("first", "second")),
])
def test_alert_destinations_independent_and_failed_check_stays_failed(
        github_error, telegram_errors, capsys):
    http = HTTP(response(401), github_error, telegram_errors)
    assert health.main(["--notify"], ENV, http=http) == 1
    assert http.github_calls
    assert [kwargs["json"]["chat_id"] for _, kwargs in http.telegram_calls] == ["first", "second"]
    output = capsys.readouterr()
    assert PRIVATE not in output.out + output.err
    if github_error:
        assert "GitHub alert failed" in output.err
    if telegram_errors:
        assert "Telegram delivery was not acknowledged" in output.err
    for issue in http.issues:
        assert issue["body"] == operational_issue_body(health.INCIDENT)
        assert all(value not in issue["body"] for value in ENV.values())


def test_open_issue_reused_and_success_does_not_close_or_notify():
    http = HTTP(response(401))
    for _ in range(2):
        assert health.main(["--notify"], ENV, http=http) == 1
    assert len(http.issues) == 1
    assert len(http.telegram_calls) == 4
    before = len(http.github_calls)
    http.get.return_value = response()
    assert health.main(["--notify"], ENV, http=http) == 0
    assert len(http.github_calls) == before
    assert len(http.issues) == 1
    assert len(http.telegram_calls) == 4


def test_issue_template_never_uses_caller_body():
    http = HTTP()
    Issues("example/repo", "synthetic-github-key", http).ensure(health.INCIDENT, PRIVATE)
    assert PRIVATE not in http.issues[0]["body"]
    assert http.issues[0]["title"].startswith("Supabase source health needs attention")
    assert "not proof of an inactivity pause" in http.issues[0]["body"]


def test_bws_source_failure_still_loads_telegram_independently(capsys):
    http, requested = HTTP(), []

    def loader(env, *, required):
        requested.append(required)
        if required == health.SOURCE_SECRETS:
            raise health.BootstrapError(PRIVATE)
        return {name: ENV[name] for name in required}

    env = {name: ENV[name] for name in ("GITHUB_TOKEN", "GITHUB_REPOSITORY")}
    assert health.main(["--bws", "--notify"], env, http=http, loader=loader) == 1
    assert requested == [health.SOURCE_SECRETS, health.TELEGRAM_SECRETS]
    http.get.assert_not_called()
    assert len(http.issues) == 1
    assert len(http.telegram_calls) == 2
    assert PRIVATE not in capsys.readouterr().err


def test_missing_bws_token_uses_github_even_without_any_provider_credentials(capsys):
    http = HTTP()
    env = {name: ENV[name] for name in ("GITHUB_TOKEN", "GITHUB_REPOSITORY")}
    assert health.main(["--bws", "--notify"], env, http=http) == 1
    http.get.assert_not_called()
    assert len(http.issues) == 1
    assert http.telegram_calls == []
    assert "Telegram credentials unavailable" in capsys.readouterr().err


def test_bws_success_only_requests_source_credentials_and_ignores_mode():
    requested, http = [], HTTP()

    def loader(env, *, required):
        requested.append(required)
        return {name: ENV[name] for name in required}

    env = {"RESEARCH_STORAGE_BACKEND": "local", "TRADING_RUNTIME_MODE": "observe"}
    assert health.main(["--bws", "--notify"], env, http=http, loader=loader) == 0
    assert requested == [health.SOURCE_SECRETS]
    http.get.assert_called_once()


@pytest.mark.parametrize("chat_ids", ["", " ", ",,"])
def test_missing_telegram_recipients_do_not_suppress_github(chat_ids, capsys):
    http = HTTP(response(401))
    assert health.main(["--notify"], {**ENV, "TELEGRAM_CHAT_IDS": chat_ids}, http=http) == 1
    assert len(http.issues) == 1
    assert "Telegram credentials unavailable" in capsys.readouterr().err


def test_workflow_is_daily_unconditional_and_has_independent_bootstrap_fallback():
    root = Path(__file__).resolve().parents[1]
    text = (root / ".github/workflows/supabase_health.yml").read_text()
    check, fallback = text.split("  failure-alert:\n")
    assert "cron: '17 11 * * *'" in check
    assert "workflow_dispatch:" in check and "ref: main" in check
    assert "if:" not in check and "needs:" not in check
    assert "issues: write" in check and "contents: read" in check
    assert "cancel-in-progress: false" in check
    assert "python -m scripts.check_supabase_health --bws --notify" in check
    assert "requests==2.32.3" in check
    assert "bws-v2.1.0/bws-x86_64-unknown-linux-gnu-2.1.0.zip" in check
    assert "ba8233c3a4aee5d43e3c73bbd04d99e9bc5aba13bbbfd06d89b073abe732b860" in check
    assert check.index("sha256sum --check") < check.index("unzip")
    assert "needs: check" in fallback
    assert "always() && needs.check.result != 'success'" in fallback
    assert "actions/github-script@v7" in fallback
    assert "[intraday-research:live-source-database]" in fallback
    assert "state: 'open'" in fallback and "!issue.pull_request" in fallback
    assert "issue.title.includes(marker)" in fallback and "catch (_)" in fallback
    assert "core.setFailed(" in fallback
    for forbidden in ("RESEARCH_STORAGE_BACKEND", "TRADING_RUNTIME_MODE", "continue-on-error",
                      "INTRADAY_SUPABASE_KEY", "SUPABASE_KEY", "TELEGRAM_BOT_TOKEN"):
        assert forbidden not in text
    for forbidden in ("checkout@", "setup-python@", "pip install", "BWS_ACCESS_TOKEN", "secrets."):
        assert forbidden not in fallback
