"""Send the weather and news report by email."""

from main import send_console_report


if __name__ == "__main__":
    raise SystemExit(0 if send_console_report() else 1)
