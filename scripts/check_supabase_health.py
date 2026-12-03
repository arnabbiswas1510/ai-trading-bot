"""Read-only live-source health check; alerts never depend on database writes."""
import argparse
import os
import sys
import time
from urllib.parse import urlsplit

import requests

from research.intraday_reporting_delivery import Issues, ReportingError, Telegram
from scripts.run_intraday_reporting_bws import BootstrapError, load_credentials, valid_secret


SOURCE_SECRETS = ("SUPABASE_URL", "SUPABASE_KEY")
TELEGRAM_SECRETS = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_IDS")
INCIDENT = "live-source-database"
ATTEMPTS = 3


class HealthError(RuntimeError):
    """Fixed diagnostic categories only; never include private transport details."""


def check_source(env, *, http=requests, sleep=time.sleep):
    url, key = (env.get(name, "") for name in SOURCE_SECRETS)
    if not valid_secret(url) or not valid_secret(key):
        raise HealthError("configuration")
    if not key.isascii() or any(char.isspace() for char in key + url):
        raise HealthError("configuration")
    try:
        parsed = urlsplit(url)
        valid_url = (parsed.scheme == "https" and parsed.hostname and not parsed.username
                     and not parsed.password and parsed.path in ("", "/")
                     and not parsed.query and not parsed.fragment and parsed.port in (None, 443))
    except ValueError:
        valid_url = False
    if not valid_url:
        raise HealthError("configuration")

    for attempt in range(ATTEMPTS):
        retry = True
        try:
            response = http.get(
                url.rstrip("/") + "/rest/v1/portfolio_positions",
                headers={"apikey": key, "Authorization": "Bearer " + key},
                params={"select": "ticker", "limit": 1}, timeout=(5, 15),
                allow_redirects=False,
            )
        except requests.exceptions.SSLError:
            category, retry = "tls", False
        except requests.exceptions.Timeout:
            category = "timeout"
        except requests.exceptions.ConnectionError:
            category = "connection"
        except requests.exceptions.RequestException:
            category, retry = "request", False
        else:
            status = response.status_code
            if status == 200:
                try:
                    rows = response.json()
                except ValueError:
                    raise HealthError("invalid-response") from None
                if (not isinstance(rows, list) or len(rows) > 1
                        or any(not isinstance(row, dict) or set(row) != {"ticker"}
                               or not isinstance(row["ticker"], str) or not row["ticker"].strip()
                               for row in rows)):
                    raise HealthError("invalid-response")
                return
            if status in (401, 403):
                category, retry = "authentication", False
            elif status == 429 or 500 <= status < 600:
                category = "service-unavailable"
            else:
                category, retry = "unexpected-status", False
        if not retry or attempt == ATTEMPTS - 1:
            raise HealthError(category) from None
        sleep(2 * (attempt + 1))


def notify_failure(env, *, bws=False, http=requests, loader=load_credentials):
    """Attempt GitHub and each Telegram recipient independently, without a store."""
    failed = False
    try:
        Issues(env.get("GITHUB_REPOSITORY", ""), env.get("GITHUB_TOKEN", ""), http).ensure(
            INCIDENT, "")
    except ReportingError:
        print("::error::Supabase health GitHub alert failed; check Actions permissions/connectivity.",
              file=sys.stderr)
        failed = True

    try:
        credentials = loader(env, required=TELEGRAM_SECRETS) if bws else env
        if any(not valid_secret(credentials.get(name, "")) for name in TELEGRAM_SECRETS):
            raise BootstrapError("Telegram configuration missing")
        telegram = Telegram(credentials["TELEGRAM_BOT_TOKEN"],
                            credentials["TELEGRAM_CHAT_IDS"].split(","), http)
        if not telegram.recipients:
            raise BootstrapError("Telegram recipients missing")
    except BootstrapError:
        print("::error::Supabase health Telegram credentials unavailable; check Bitwarden/configuration.",
              file=sys.stderr)
        return False
    for recipient in telegram.recipients:
        try:
            telegram.send(
                recipient,
                "Supabase live-source health check FAILED or could not start. "
                "Review the Daily Supabase Source Health workflow and its open operational issue. "
                "No trading settings were changed; repair the source or monitor and rerun the check.",
            )
        except ReportingError:
            print("::error::Supabase health Telegram delivery was not acknowledged.",
                  file=sys.stderr)
            failed = True
    return not failed


def main(argv=None, env=None, *, http=requests, sleep=time.sleep, loader=load_credentials):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bws", action="store_true", help="Load existing credentials from Bitwarden")
    parser.add_argument("--notify", action="store_true", help="Alert GitHub and Telegram on failure")
    args = parser.parse_args(argv)
    env = dict(os.environ if env is None else env)
    try:
        credentials = loader(env, required=SOURCE_SECRETS) if args.bws else env
        check_source(credentials, http=http, sleep=sleep)
    except BootstrapError:
        print("::error::Supabase health credential bootstrap failed; check Bitwarden access/configuration.",
              file=sys.stderr)
    except HealthError as exc:
        print(f"::error::Supabase live-source health check failed ({exc}).", file=sys.stderr)
    else:
        print("Supabase live-source authenticated read succeeded (empty table allowed).")
        return 0
    if args.notify:
        notify_failure(env, bws=args.bws, http=http, loader=loader)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
