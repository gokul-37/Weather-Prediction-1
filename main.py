#!/usr/bin/env python3
"""Console weather and news report."""

from __future__ import annotations

import getpass
import html
import json
import os
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from email.message import EmailMessage
from io import StringIO
from pathlib import Path
import smtplib
import ssl
import sys
import threading
from typing import Any, Optional
import urllib.error
import urllib.parse
import urllib.request

import yaml


CONFIG_FILE = Path(__file__).resolve().parent / "config.yaml"
LOCAL_APP_DATA = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
ENV_FILE = LOCAL_APP_DATA / "Weather prediction" / ".env"
WEATHER_URL = "https://api.open-meteo.com/v1/forecast"
USER_AGENT = "WeatherConsole/1.0"
NEWS_LIMIT = 2


class AppError(RuntimeError):
    """Raised when configuration or a data provider cannot serve the report."""


def load_env_file(path: Path = ENV_FILE) -> None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise AppError(f"Could not read {path.name}: {exc}") from exc

    for line_number, line in enumerate(lines, start=1):
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        key, separator, value = entry.partition("=")
        key = key.strip()
        if not separator or not key.isidentifier():
            raise AppError(f"Invalid entry in {path.name} on line {line_number}.")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ.setdefault(key, value)


def load_config(path: Path = CONFIG_FILE) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as config_file:
            config = yaml.safe_load(config_file)
    except (OSError, yaml.YAMLError) as exc:
        raise AppError(f"Could not load {path.name}: {exc}") from exc

    if not isinstance(config, dict):
        raise AppError(f"{path.name} must contain a YAML mapping.")

    try:
        location = config["location"]
        news = config["news"]
        latitude = float(location["latitude"])
        longitude = float(location["longitude"])
        units = str(location["units"]).lower()
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            raise ValueError("latitude or longitude is out of range")
        if units not in {"celsius", "fahrenheit"}:
            raise ValueError("units must be celsius or fahrenheit")
        if not isinstance(news["international_url"], str) or not isinstance(news["india_url"], str):
            raise ValueError("news URLs must be strings")
        key_env = str(news.get("api_key_env", "NEWS_API_KEY")).strip()
        if not key_env:
            raise ValueError("news.api_key_env must not be empty")
    except (KeyError, TypeError, ValueError) as exc:
        raise AppError(f"Invalid configuration in {path.name}: {exc}") from exc

    return config


def fetch_json(url: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
    request_headers = {
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(url, headers=request_headers)

    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise AppError(f"HTTP {exc.code} from {urllib.parse.urlparse(url).netloc}.") from exc
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise AppError(f"Request failed for {urllib.parse.urlparse(url).netloc}: {exc}") from exc

    if not isinstance(payload, dict):
        raise AppError(f"Unexpected response from {urllib.parse.urlparse(url).netloc}.")
    return payload


def fetch_weather(config: dict[str, Any]) -> dict[str, Any]:
    location = config["location"]
    params = {
        "latitude": location["latitude"],
        "longitude": location["longitude"],
        "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m",
        "timezone": "auto",
        "temperature_unit": location["units"],
    }
    url = f"{WEATHER_URL}?{urllib.parse.urlencode(params)}"
    payload = fetch_json(url)
    current = payload.get("current")
    if not isinstance(current, dict):
        raise AppError("Weather provider response did not include current conditions.")
    return current


def fetch_news(config: dict[str, Any], category: str, api_key: str) -> list[dict[str, Any]]:
    news = config["news"]
    if category == "international":
        endpoint = news["international_url"]
        params = {"q": "world", "language": "en", "sortBy": "publishedAt", "pageSize": NEWS_LIMIT}
    elif category == "india":
        endpoint = news["india_url"]
        params = {"country": "in", "category": "general", "pageSize": NEWS_LIMIT}
    else:
        raise ValueError(f"Unsupported news category: {category}")

    headers = {"X-Api-Key": api_key}

    def request_articles(url: str) -> list[dict[str, Any]]:
        payload = fetch_json(url, headers=headers)
        if payload.get("status") != "ok":
            provider_message = str(payload.get("message") or "request was not successful")
            raise AppError(f"NewsAPI {category} request failed: {provider_message}")
        response_articles = payload.get("articles")
        if not isinstance(response_articles, list):
            raise AppError(f"NewsAPI returned an invalid {category} news list.")
        return [article for article in response_articles if isinstance(article, dict)][:NEWS_LIMIT]

    url = f"{endpoint}?{urllib.parse.urlencode(params)}"
    articles = request_articles(url)
    if category == "india" and not articles:
        fallback_params = {
            "q": "India",
            "language": "en",
            "sortBy": "publishedAt",
            "pageSize": NEWS_LIMIT,
        }
        fallback_url = f"{news['international_url']}?{urllib.parse.urlencode(fallback_params)}"
        articles = request_articles(fallback_url)
    return articles


def print_weather(config: dict[str, Any], current: dict[str, Any]) -> None:
    location = config["location"]
    unit = "F" if location["units"] == "fahrenheit" else "C"
    print(f"\nWeather - {location['name']}")
    print(f"  Temperature: {current.get('temperature_2m', 'N/A')} degrees {unit}")
    print(f"  Feels like:  {current.get('apparent_temperature', 'N/A')} degrees {unit}")
    print(f"  Humidity:    {current.get('relative_humidity_2m', 'N/A')}%")
    print(f"  Wind:        {current.get('wind_speed_10m', 'N/A')} km/h")
    print(f"  Updated:     {current.get('time', 'N/A')}")


def print_news(title: str, articles: list[dict[str, Any]]) -> None:
    print(f"\n{title} (up to {NEWS_LIMIT})")
    if not articles:
        print("  No headlines available.")
        return
    for index, article in enumerate(articles, start=1):
        headline = str(article.get("title") or "Untitled")
        source_data = article.get("source")
        source = source_data.get("name", "Unknown source") if isinstance(source_data, dict) else "Unknown source"
        published = str(article.get("publishedAt") or "")
        print(f"  {index}. {headline}")
        print(f"     {source}" + (f" - {published}" if published else ""))
        description = article.get("description")
        if description:
            print(f"     {description}")
        if article.get("url"):
            print(f"     {article['url']}")


def build_report_text(
    config: dict[str, Any],
    current: dict[str, Any],
    international: list[dict[str, Any]],
    india: list[dict[str, Any]],
) -> str:
    output = StringIO()
    with redirect_stdout(output):
        print_weather(config, current)
        print_news("International news", international)
        print_news("Indian news", india)
    return output.getvalue()


def build_report_html(report_text: str) -> str:
    weather_title = "Weather"
    weather_rows: list[tuple[str, str]] = []
    news_sections: list[dict[str, Any]] = []
    current_section = ""
    current_story: Optional[dict[str, Any]] = None

    def finish_story() -> None:
        nonlocal current_story
        if current_story is not None and news_sections:
            news_sections[-1]["stories"].append(current_story)
            current_story = None

    for line in report_text.splitlines():
        content = line.strip()
        if content.startswith("Weather - "):
            finish_story()
            weather_title = content[len("Weather - "):]
            current_section = "weather"
        elif content.startswith("International news"):
            finish_story()
            news_sections.append({"title": "International News", "stories": []})
            current_section = "news"
        elif content.startswith("Indian news"):
            finish_story()
            news_sections.append({"title": "Indian News", "stories": []})
            current_section = "news"
        elif current_section == "weather" and ":" in content:
            label, value = content.split(":", 1)
            weather_rows.append((label.strip(), value.strip()))
        elif current_section == "news":
            if content == "No headlines available.":
                finish_story()
                news_sections[-1]["empty"] = True
            elif ". " in content and content.split(". ", 1)[0].isdigit():
                finish_story()
                _, headline = content.split(". ", 1)
                current_story = {"headline": headline, "details": []}
            elif current_story is not None and content:
                if content.startswith(("https://", "http://")):
                    parsed_url = urllib.parse.urlparse(content)
                    if parsed_url.scheme in {"http", "https"} and parsed_url.netloc:
                        current_story["url"] = content
                elif "source" not in current_story:
                    current_story["source"] = content
                else:
                    current_story["details"].append(content)
    finish_story()

    table_style = "width:100%;border-collapse:collapse;margin:0 0 20px;"
    heading_cell_style = (
        "padding:12px;text-align:left;background:#eaf1f8;color:#0f3b63;"
        "border:1px solid #cbd5e1;font-size:16px;"
    )
    header_cell_style = (
        "padding:9px;text-align:left;background:#f1f5f9;"
        "border:1px solid #cbd5e1;font-size:13px;"
    )
    body_cell_style = "padding:9px;text-align:left;border:1px solid #cbd5e1;vertical-align:top;"
    report_date = datetime.now().astimezone().strftime("%A, %d %B %Y")
    parts = [
        '<!doctype html><html><body style="margin:0;padding:16px;background:#f3f6fb;'
        'font-family:Arial,Helvetica,sans-serif;color:#1f2937;">',
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'style="max-width:720px;margin:0 auto;background:#ffffff;border-collapse:collapse;">',
        '<tr><td style="padding:18px;">',
        f'<table role="presentation" cellpadding="0" cellspacing="0" style="{table_style}">',
        f'<tr><td colspan="2" style="{heading_cell_style}">Weather and News Report</td></tr>',
        f'<tr><th style="{header_cell_style}">Location</th>'
        f'<td style="{body_cell_style}">{html.escape(weather_title)}</td></tr>',
        f'<tr><th style="{header_cell_style}">Report date</th>'
        f'<td style="{body_cell_style}">{html.escape(report_date)}</td></tr>',
        "</table>",
        f'<table role="table" cellpadding="0" cellspacing="0" style="{table_style}">',
        f'<tr><th colspan="2" style="{heading_cell_style}">Current Weather</th></tr>',
    ]
    for label, value in weather_rows:
        parts.append(
            '<tr>'
            f'<th style="{header_cell_style}">{html.escape(label)}</th>'
            f'<td style="{body_cell_style}">{html.escape(value)}</td>'
            '</tr>'
        )
    parts.append("</table>")

    for section in news_sections:
        parts.append(
            f'<table role="table" cellpadding="0" cellspacing="0" style="{table_style}">'
            f'<tr><th colspan="4" style="{heading_cell_style}">'
            f'{html.escape(section["title"])}</th></tr>'
        )
        if section.get("empty") or not section["stories"]:
            parts.append(
                f'<tr><td colspan="4" style="{body_cell_style}">No headlines available.</td></tr>'
            )
        else:
            parts.append(
                f'<tr><th style="{header_cell_style}">#</th>'
                f'<th style="{header_cell_style}">Headline</th>'
                f'<th style="{header_cell_style}">Source / Published</th>'
                f'<th style="{header_cell_style}">Summary</th></tr>'
            )
        for index, story in enumerate(section["stories"], start=1):
            headline = html.escape(story["headline"])
            if story.get("url"):
                safe_url = html.escape(story["url"], quote=True)
                headline = f'<a href="{safe_url}" style="color:#125a9c;">{headline}</a>'
            source = str(story.get("source", ""))
            if " - " in source:
                source_name, published = source.rsplit(" - ", 1)
            else:
                source_name, published = source, ""
            source_cell = html.escape(source_name)
            if published:
                source_cell += f"<br>{html.escape(published)}"
            summary = html.escape(" ".join(story["details"]))
            parts.append(
                f'<tr><td style="{body_cell_style}">{index}</td>'
                f'<td style="{body_cell_style}">{headline}</td>'
                f'<td style="{body_cell_style}">{source_cell}</td>'
                f'<td style="{body_cell_style}">{summary}</td></tr>'
            )
        parts.append("</table>")

    parts.extend([
        f'<table role="presentation" cellpadding="0" cellspacing="0" style="{table_style}">'
        f'<tr><td style="{body_cell_style}">Automated weather and news update.</td></tr>'
        "</table>",
        "</td></tr></table></body></html>",
    ])
    return "".join(parts)


def send_email_report(config: dict[str, Any], report_text: str) -> None:
    email_config = config["email"]
    sender = str(email_config.get("sender", "")).strip()
    recipients = email_config.get("recipients")
    if not sender or "@" not in sender:
        raise AppError("Configure a valid email.sender in config.yaml.")
    if not isinstance(recipients, list) or not recipients:
        raise AppError("Configure at least one email recipient in config.yaml.")
    if any(not isinstance(address, str) or "@" not in address for address in recipients):
        raise AppError("Every email recipient in config.yaml must be a valid email address.")

    password_env = str(email_config.get("password_env", "GMAIL_APP_PASSWORD"))
    password = "".join(os.environ.get(password_env, "").split())
    if not password:
        raise AppError(f"Set {password_env} in the local .env file to send email.")

    host = str(email_config.get("smtp_host", "smtp.gmail.com")).strip()
    try:
        port = int(email_config.get("smtp_port", 465))
        message = EmailMessage()
        location = str(config.get("location", {}).get("name", "")).strip()
        subject = "Weather and News Report"
        if location:
            subject += f" - {location}"
        subject += f" - {datetime.now().strftime('%Y-%m-%d')}"
        message["Subject"] = subject
        message["From"] = sender
        message["To"] = ", ".join(recipients)
        message.set_content(report_text)
        message.add_alternative(build_report_html(report_text), subtype="html")
        with smtplib.SMTP_SSL(
            host,
            port,
            context=ssl.create_default_context(),
            timeout=20,
        ) as server:
            server.login(sender, password)
            server.send_message(message)
    except (OSError, smtplib.SMTPException, ValueError) as exc:
        raise AppError(f"Email delivery failed via {host}: {exc}") from exc


def create_report(prompt_for_missing_key: bool = False) -> tuple[dict[str, Any], str]:
    load_env_file()
    config = load_config()
    key_env = config["news"].get("api_key_env", "NEWS_API_KEY")
    api_key = os.environ.get(key_env, "").strip()
    if not api_key and prompt_for_missing_key:
        try:
            api_key = getpass.getpass(f"Enter {key_env} (input hidden): ").strip()
        except EOFError:
            api_key = ""
    if not api_key:
        raise AppError(f"Set {key_env} in the local .env file to fetch news.")

    current = fetch_weather(config)
    international = fetch_news(config, "international", api_key)
    india = fetch_news(config, "india", api_key)
    return config, build_report_text(config, current, international, india)


def generate_and_send_report() -> str:
    config, report_text = create_report()
    send_email_report(config, report_text)
    return "Weather and news report sent to the configured email recipients."


def send_console_report(prompt_for_missing_key: bool = False) -> bool:
    try:
        config, report_text = create_report(prompt_for_missing_key=prompt_for_missing_key)
        print(report_text, end="")
        send_email_report(config, report_text)
    except AppError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return False
    print("Email report sent successfully.")
    return True


def seconds_until_noon(now: Optional[datetime] = None) -> float:
    current = now or datetime.now()
    next_noon = current.replace(hour=12, minute=0, second=0, microsecond=0)
    if next_noon <= current:
        next_noon += timedelta(days=1)
    return (next_noon - current).total_seconds()


def _run_daily_agent(stop_event: threading.Event) -> None:
    print("Autonomous email agent is running; reports are sent daily at 12:00 PM local time.")
    while not stop_event.wait(seconds_until_noon()):
        send_console_report()


def _send_one_hour_later() -> None:
    send_console_report()


def _print_menu() -> None:
    print("\n" + "=" * 34)
    print("          AI WEATHER AGENT")
    print("=" * 34)
    print("1. Enter natural-language instruction")
    print("2. Schedule a one-time report in 1 hour")
    print("7. Start autonomous email agent (daily at 12:00 PM)")
    print("3. Exit")


def main() -> int:
    stop_event = threading.Event()
    autonomous_thread: Optional[threading.Thread] = None
    scheduled_reports: list[threading.Timer] = []

    while True:
        _print_menu()
        try:
            option = input("\nSelect an option: ").strip()
        except EOFError:
            option = "3"

        if option == "1":
            instruction = input("Enter your instruction: ").strip().lower()
            if any(topic in instruction for topic in ("weather", "forecast", "news")):
                send_console_report(prompt_for_missing_key=True)
            else:
                print("Please ask for a weather, forecast, or news report.")
        elif option == "2":
            timer = threading.Timer(60 * 60, _send_one_hour_later)
            timer.daemon = True
            timer.start()
            scheduled_reports.append(timer)
            print("A one-time weather and news email is scheduled for 1 hour from now.")
            print("Keep this window open; choosing Exit cancels pending reports.")
        elif option == "7":
            if autonomous_thread is not None and autonomous_thread.is_alive():
                print("The autonomous email agent is already running.")
            else:
                stop_event.clear()
                autonomous_thread = threading.Thread(
                    target=_run_daily_agent,
                    args=(stop_event,),
                    name="WeatherEmailAgent",
                    daemon=True,
                )
                autonomous_thread.start()
        elif option == "3":
            stop_event.set()
            for timer in scheduled_reports:
                timer.cancel()
            print("Weather Agent stopped.")
            return 0
        else:
            print("Invalid option. Choose 1, 2, 7, or 3.")


if __name__ == "__main__":
    raise SystemExit(main())
