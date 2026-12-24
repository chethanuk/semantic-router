"""Verify the private route recommendations in the exported recipe page."""

import os
from html.parser import HTMLParser
from http import HTTPStatus
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit

import yaml

SITE = Path(__file__).resolve().parents[1]
ROUTES = {"private", "private-hard"}


class DefinitionLists(HTMLParser):
    def __init__(self):
        super().__init__()
        self.lists = []
        self.current = None
        self.term = None
        self.field = None

    def handle_starttag(self, tag, attrs):
        if tag == "dl":
            self.current = {}
            self.term = None
        elif self.current is not None and tag in {"dt", "dd"}:
            self.field = []

    def handle_data(self, data):
        if self.field is not None:
            self.field.append(data)

    def handle_endtag(self, tag):
        if tag == "dl" and self.current is not None:
            self.lists.append(self.current)
            self.current = None
        elif tag in {"dt", "dd"} and self.field is not None:
            text = " ".join("".join(self.field).split())
            if tag == "dt":
                self.term = text
                self.current.setdefault(text, [])
            elif self.term is not None:
                self.current[self.term].append(text)
            self.field = None


def artifact(path):
    origin = os.environ.get("RECIPES_SITE_ORIGIN")
    if not origin:
        out = Path(os.environ.get("RECIPES_SITE_OUT", SITE / "out"))
        return (out / path).read_text(encoding="utf-8")
    address = urlsplit(origin)
    assert address.scheme == "http" and address.hostname in {"127.0.0.1", "::1"}
    connection = HTTPConnection(address.hostname, address.port, timeout=10)
    try:
        connection.request("GET", f"/{path}")
        response = connection.getresponse()
        assert response.status == HTTPStatus.OK, path
        return response.read().decode("utf-8")
    finally:
        connection.close()


def test_private_recipe_renders_both_recommended_destinations():
    page = DefinitionLists()
    page.feed(artifact("r/private-assistant/index.html"))
    panels = [terms for terms in page.lists if ROUTES.issubset(terms)]
    assert len(panels) == 1, "recipe page must render one list for both private routes"

    config = yaml.safe_load(artifact("configs/private-assistant.yaml"))
    decisions = {
        decision["name"]: decision for decision in config["recipes"][0]["decisions"]
    }
    for route in sorted(ROUTES):
        primary, fallback = decisions[route]["modelRefs"][:2]
        for role, model, rendered in zip(
            ("Primary", "Fallback"), (primary, fallback), panels[0][route], strict=True
        ):
            assert rendered.startswith(f"{role}: ")
            destination = rendered.removeprefix(f"{role}: ").split(maxsplit=1)[0]
            assert destination.rsplit("/", 1)[-1].casefold() == (
                model["model"].rsplit("/", 1)[-1].casefold()
            )
            assert "vLLM" in rendered
            assert "only if you run it locally" in rendered
