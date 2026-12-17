"""Render the graph as one HTML file that works offline."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def render(graph: dict[str, Any]) -> str:
    # `</` would end the script element early
    data = json.dumps(graph, separators=(",", ":")).replace("</", "<\\/")
    return (Path(__file__).parent / "page.html").read_text().replace("__GRAPH__", data)
