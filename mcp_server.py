"""MCP tool that lets Copilot request the weather and news email."""

from mcp.server.fastmcp import FastMCP

import main


server = FastMCP("weather-mail-agent")


@server.tool()
def send_weather_report() -> str:
    """Fetch weather and two news sections, then email the full report."""
    return main.generate_and_send_report()


if __name__ == "__main__":
    server.run(transport="stdio")
