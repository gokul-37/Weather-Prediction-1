import os
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from io import StringIO
from pathlib import Path
import tempfile
from unittest.mock import ANY, patch

import main


class FetchNewsTests(unittest.TestCase):
    def test_load_env_file_sets_key_without_overriding_process_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            env_path = Path(directory) / ".env"
            env_path.write_text("NEWS_API_KEY=file-secret\n", encoding="utf-8")
            with patch.dict("os.environ", {"NEWS_API_KEY": "process-secret"}):
                main.load_env_file(env_path)
                self.assertEqual(os.environ["NEWS_API_KEY"], "process-secret")

            with patch.dict("os.environ", {}, clear=True):
                main.load_env_file(env_path)
                self.assertEqual(os.environ["NEWS_API_KEY"], "file-secret")

    def test_requests_only_two_news_and_sends_key_in_header(self):
        config = {
            "news": {
                "international_url": "https://newsapi.org/v2/everything",
                "india_url": "https://newsapi.org/v2/top-headlines",
            }
        }
        response = {
            "status": "ok",
            "articles": [{"title": f"Headline {number}"} for number in range(5)],
        }

        with patch("main.fetch_json", return_value=response) as fetch_json:
            articles = main.fetch_news(config, "india", "test-secret")

        self.assertEqual(len(articles), 2)
        request_url = fetch_json.call_args.args[0]
        self.assertIn("pageSize=2", request_url)
        self.assertNotIn("test-secret", request_url)
        self.assertEqual(fetch_json.call_args.kwargs["headers"], {"X-Api-Key": "test-secret"})

    def test_news_api_error_is_reported(self):
        config = {
            "news": {
                "international_url": "https://newsapi.org/v2/everything",
                "india_url": "https://newsapi.org/v2/top-headlines",
            }
        }
        with patch("main.fetch_json", return_value={"status": "error", "message": "invalid API key"}):
            with self.assertRaisesRegex(main.AppError, "invalid API key"):
                main.fetch_news(config, "international", "test-secret")

    def test_india_uses_india_query_when_regional_headlines_are_empty(self):
        config = {
            "news": {
                "international_url": "https://newsapi.org/v2/everything",
                "india_url": "https://newsapi.org/v2/top-headlines",
            }
        }
        fallback_articles = [{"title": f"India story {number}"} for number in range(4)]
        responses = [
            {"status": "ok", "articles": []},
            {"status": "ok", "articles": fallback_articles},
        ]

        with patch("main.fetch_json", side_effect=responses) as fetch_json:
            articles = main.fetch_news(config, "india", "test-secret")

        self.assertEqual(len(articles), 2)
        self.assertIn("country=in", fetch_json.call_args_list[0].args[0])
        self.assertIn("q=India", fetch_json.call_args_list[1].args[0])

    def test_console_report_prints_weather_and_two_news_per_region(self):
        config = {
            "location": {
                "name": "Coimbatore",
                "latitude": 11.0,
                "longitude": 77.0,
                "units": "celsius",
            },
            "news": {"api_key_env": "NEWS_API_KEY"},
        }
        articles = [
            {"title": "Headline one", "source": {"name": "Source"}},
            {"title": "Headline two", "source": {"name": "Source"}},
        ]
        output = StringIO()
        with (
            patch("main.load_config", return_value=config),
            patch.dict("os.environ", {"NEWS_API_KEY": "test-secret"}),
            patch("main.fetch_weather", return_value={"temperature_2m": 22}),
            patch("main.fetch_news", side_effect=[articles, articles]),
            patch("main.send_email_report") as send_email,
            patch("builtins.input", side_effect=["1", "send weather report", "3"]),
            redirect_stdout(output),
        ):
            result = main.main()

        self.assertEqual(result, 0)
        self.assertIn("Weather - Coimbatore", output.getvalue())
        self.assertEqual(output.getvalue().count("Headline one"), 2)
        self.assertEqual(output.getvalue().count("Headline two"), 2)
        send_email.assert_called_once()
        self.assertIn(send_email.call_args.args[1], output.getvalue())

    def test_console_prompts_for_key_when_environment_variable_is_missing(self):
        config = {
            "location": {
                "name": "Coimbatore",
                "latitude": 11.0,
                "longitude": 77.0,
                "units": "celsius",
            },
            "news": {"api_key_env": "NEWS_API_KEY"},
        }
        output = StringIO()
        with (
            patch("main.load_config", return_value=config),
            patch.dict("os.environ", {"NEWS_API_KEY": ""}),
            patch("main.getpass.getpass", return_value="test-secret") as getpass,
            patch("main.fetch_weather", return_value={"temperature_2m": 22}),
            patch("main.fetch_news", return_value=[]),
            patch("main.send_email_report"),
            patch("builtins.input", side_effect=["1", "weather", "3"]),
            redirect_stdout(output),
        ):
            result = main.main()

        self.assertEqual(result, 0)
        getpass.assert_called_once_with("Enter NEWS_API_KEY (input hidden): ")

    def test_email_sends_the_report_to_both_recipients(self):
        config = {
            "location": {"name": "Coimbatore"},
            "email": {
                "sender": "gokulsenthilkumar26@gmail.com",
                "recipients": [
                    "gokulspt40@gmail.com",
                    "gokulsenthilkumar26@gmail.com",
                ],
                "smtp_host": "smtp.gmail.com",
                "smtp_port": 465,
                "password_env": "GMAIL_APP_PASSWORD",
            }
        }
        report_text = "Weather and news report\n"
        with (
            patch.dict("os.environ", {"GMAIL_APP_PASSWORD": "test app password"}),
            patch("main.smtplib.SMTP_SSL") as smtp_ssl,
        ):
            main.send_email_report(config, report_text)

        smtp_ssl.assert_called_once_with(
            "smtp.gmail.com",
            465,
            context=ANY,
            timeout=20,
        )
        server = smtp_ssl.return_value.__enter__.return_value
        server.login.assert_called_once_with(
            "gokulsenthilkumar26@gmail.com",
            "testapppassword",
        )
        message = server.send_message.call_args.args[0]
        self.assertEqual(message["To"], "gokulspt40@gmail.com, gokulsenthilkumar26@gmail.com")
        self.assertIn("Coimbatore", message["Subject"])
        self.assertEqual(message.get_body(preferencelist=("plain",)).get_content(), report_text)
        html_body = message.get_body(preferencelist=("html",)).get_content()
        self.assertIn("<html>", html_body)
        self.assertIn("Weather and News Report", html_body)

    def test_html_report_formats_sections_and_escapes_untrusted_headlines(self):
        report_text = (
            "\nWeather - Coimbatore\n"
            "  Temperature: 27 degrees C\n"
            "  Humidity: 50%\n"
            "\nInternational news (up to 2)\n"
            "  1. <script>alert('x')</script> & headline\n"
            "     News Source - 2026-12-17\n"
            "     A & B description\n"
            "     https://example.com/story\n"
            "\nIndian news (up to 2)\n"
            "  No headlines available.\n"
        )

        rendered = main.build_report_html(report_text)

        self.assertIn("<th", rendered)
        self.assertIn("International News", rendered)
        self.assertIn("Indian News", rendered)
        self.assertIn("&lt;script&gt;", rendered)
        self.assertNotIn("<script>", rendered)
        self.assertIn('href="https://example.com/story"', rendered)
        self.assertIn("No headlines available.", rendered)
        self.assertNotIn("<h1", rendered)
        self.assertNotIn("<h2", rendered)
        self.assertNotIn("<article", rendered)
        self.assertNotIn("<p", rendered)
        self.assertEqual(rendered.count("<table"), rendered.count("</table>"))

    def test_agent_entrypoint_sends_the_generated_report(self):
        config = {"email": {"recipients": ["recipient@example.com"]}}
        report_text = "Weather report\n"
        with (
            patch("main.create_report", return_value=(config, report_text)),
            patch("main.send_email_report") as send_email,
        ):
            result = main.generate_and_send_report()

        self.assertIn("sent", result)
        send_email.assert_called_once_with(config, report_text)

    def test_menu_schedules_one_time_report_after_one_hour(self):
        output = StringIO()
        with (
            patch("builtins.input", side_effect=["2", "3"]),
            patch("main.threading.Timer") as timer,
            redirect_stdout(output),
        ):
            result = main.main()

        self.assertEqual(result, 0)
        timer.assert_called_once_with(3600, main._send_one_hour_later)
        timer.return_value.start.assert_called_once()
        timer.return_value.cancel.assert_called_once()
        self.assertIn("scheduled for 1 hour from now", output.getvalue())

    def test_menu_starts_daily_agent_and_stops_on_exit(self):
        output = StringIO()
        thread_instance = unittest.mock.Mock()
        thread_instance.is_alive.return_value = False
        with (
            patch("builtins.input", side_effect=["7", "3"]),
            patch("main.threading.Thread", return_value=thread_instance) as thread,
            redirect_stdout(output),
        ):
            result = main.main()

        self.assertEqual(result, 0)
        thread.assert_called_once_with(
            target=main._run_daily_agent,
            args=(ANY,),
            name="WeatherEmailAgent",
            daemon=True,
        )
        thread_instance.start.assert_called_once()
        self.assertIn("Weather Agent stopped.", output.getvalue())

    def test_seconds_until_noon_uses_next_local_noon(self):
        before_noon = datetime(2026, 12, 17, 11, 0)
        after_noon = datetime(2026, 12, 17, 13, 0)
        self.assertEqual(main.seconds_until_noon(before_noon), 3600)
        self.assertEqual(main.seconds_until_noon(after_noon), 23 * 60 * 60)


if __name__ == "__main__":
    unittest.main()
