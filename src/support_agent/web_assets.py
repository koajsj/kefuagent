"""Verify the formal Vite entry against the files served at /assets/."""

import os
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

REACT_WEB = Path(__file__).with_name("web-react")
RESOURCE_LINKS = {"icon", "stylesheet", "modulepreload", "preload", "manifest"}


class ReactAssetsError(RuntimeError):
    pass


class ReactEntry(HTMLParser):
    def __init__(self):
        super().__init__()
        self.roots = 0
        self.module_scripts = 0
        self.resources = []

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if attrs.get("id") == "root":
            self.roots += 1
        if tag == "script" and "src" in attrs:
            self.resources.append(attrs["src"])
            if attrs.get("type") == "module":
                self.module_scripts += 1
        if tag == "link" and RESOURCE_LINKS.intersection((attrs.get("rel") or "").split()):
            self.resources.append(attrs.get("href"))


def validate_react_assets(root: Path = REACT_WEB):
    entry = ReactEntry()
    try:
        root = root.resolve()
        index = (root / "index.html").resolve()
        if not index.is_relative_to(root):
            raise ReactAssetsError("React index.html must be inside the formal Web package")
        entry.feed(index.read_text(encoding="utf-8"))
        entry.close()
    except FileNotFoundError:
        raise ReactAssetsError("Formal React index.html is missing") from None
    except (OSError, UnicodeError, ValueError):
        raise ReactAssetsError("Formal React index.html cannot be read") from None
    if entry.roots != 1 or not entry.module_scripts:
        raise ReactAssetsError("Formal React entry requires one root and a module script")

    assets = root / "assets"
    for resource in entry.resources:
        try:
            url = urlsplit(resource or "")
            path = unquote(url.path)
            if url.scheme or url.netloc or not path.startswith("/assets/"):
                raise ReactAssetsError("Formal React entry must reference local /assets/ files")
            target = (root / path.lstrip("/")).resolve()
            if not target.is_relative_to(assets) or not target.is_file():
                raise ReactAssetsError("Formal React entry references a missing local asset")
            if not os.access(target, os.R_OK):
                raise ReactAssetsError("Formal React entry references an unreadable local asset")
        except (OSError, ValueError):
            raise ReactAssetsError("Formal React entry references an invalid local asset") from None
