#!/usr/bin/env python3
"""Build the ShiftNook public site with release-time configuration."""

from __future__ import annotations

import html
import ipaddress
import os
import re
import shutil
import sys
from html.parser import HTMLParser
from pathlib import Path
from typing import NoReturn
from urllib.parse import unquote, urljoin, urlsplit


ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "site"
OUTPUT = ROOT / "_site"
TOKEN_PATTERN = re.compile(r"__[A-Z0-9_]+__")
EMAIL_PATTERN = re.compile(
    r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+$"
)


def fail(message: str) -> NoReturn:
    print(f"ShiftNook Pages build failed: {message}", file=sys.stderr)
    raise SystemExit(1)


def require_setting(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        fail(f"{name} is required")
    return value


def validate_email(value: str) -> str:
    if not EMAIL_PATTERN.fullmatch(value):
        fail("SUPPORT_EMAIL must be a valid public email address")
    domain = value.rsplit("@", 1)[1].lower()
    if (
        domain in {
            "example.com",
            "example.net",
            "example.org",
            "localhost",
            "your-domain.com",
        }
        or domain.endswith((".example", ".invalid", ".test"))
    ):
        fail("SUPPORT_EMAIL must not use a placeholder domain")
    return value


def validate_site_url(value: str) -> str:
    value = value.rstrip("/")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname:
        fail("SITE_URL must be a public HTTPS URL")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        fail("SITE_URL must not contain credentials, a query, or a fragment")
    host = parsed.hostname.lower().rstrip(".")
    if not re.fullmatch(r"[A-Za-z0-9.-]+", host):
        fail("SITE_URL must use an ASCII hostname")
    try:
        if parsed.port not in (None, 443):
            fail("SITE_URL must use the default HTTPS port")
    except ValueError:
        fail("SITE_URL has an invalid port")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        fail("SITE_URL must use a public hostname, not an IP address")
    if any(segment in (".", "..") for segment in parsed.path.split("/")):
        fail("SITE_URL must not contain relative path segments")
    if (
        "." not in host
        or host in {
            "localhost",
            "example.com",
            "example.net",
            "example.org",
            "account.github.io",
            "username.github.io",
        }
        or host.endswith((".example", ".invalid", ".local", ".test"))
    ):
        fail("SITE_URL must use the final public host, not a placeholder")
    if parsed.path and not re.fullmatch(r"/[A-Za-z0-9._~/-]+", parsed.path):
        fail("SITE_URL contains unsupported path characters")
    return value


def validate_legal_name(value: str) -> str:
    if len(value) < 2 or len(value) > 120:
        fail("LEGAL_NAME must be the independent developer's 2–120 character legal name")
    normalized = re.sub(r"\s+", " ", value).casefold()
    placeholders = (
        "your name",
        "legal name",
        "developer name",
        "shiftnook developer",
        "company name",
        "seller name",
        "your actual",
        "example",
        "待填写",
        "你的名字",
        "公司名称",
    )
    if any(marker in normalized for marker in placeholders) or "<" in value or ">" in value:
        fail("LEGAL_NAME must be the independent developer's real public legal name")
    return value


class Page(HTMLParser):
    """Collect the document structure needed to validate the deployable bundle."""

    def __init__(self, path: Path):
        super().__init__(convert_charrefs=True)
        self.path = path
        self.ids: set[str] = set()
        self.links: list[str] = []
        self.assets: list[str] = []
        self.stack: list[str] = []
        self.h1_count = 0
        self.language = ""
        self.feed(path.read_text(encoding="utf-8"))
        self.close()
        if self.stack:
            fail(f"unclosed HTML tags in {path.relative_to(OUTPUT)}")
        if not self.language:
            fail(f"missing document language in {path.relative_to(OUTPUT)}")
        if path.name != "index.html" or path.parent != OUTPUT:
            if self.h1_count != 1:
                fail(f"expected one h1 in {path.relative_to(OUTPUT)}")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag in {"script", "iframe", "form", "object", "embed"}:
            fail(f"active or embedded content is not allowed: {self.path.name}")
        if any(key.startswith("on") for key in values):
            fail("inline event handlers are not allowed")
        if tag not in {"area", "base", "br", "col", "embed", "hr", "img", "input",
                       "link", "meta", "param", "source", "track", "wbr"}:
            self.stack.append(tag)
        if tag == "html":
            self.language = values.get("lang") or ""
        if tag == "h1":
            self.h1_count += 1
        if identifier := values.get("id"):
            if identifier in self.ids:
                fail(f"duplicate id {identifier} in {self.path.name}")
            self.ids.add(identifier)
        if href := values.get("href"):
            self.links.append(href)
            if tag == "link" and values.get("rel") in {"stylesheet", "icon"}:
                self.assets.append(href)
        if src := values.get("src"):
            self.links.append(src)
            self.assets.append(src)
        if tag == "img" and "alt" not in values:
            fail(f"image without alt text in {self.path.name}")

    def handle_endtag(self, tag: str) -> None:
        if not self.stack or self.stack.pop() != tag:
            fail(f"unbalanced HTML tag {tag} in {self.path.relative_to(OUTPUT)}")


def validate_links(site_url: str) -> None:
    pages = {path.resolve(): Page(path) for path in OUTPUT.rglob("*.html")}
    base = urlsplit(site_url + "/")
    for path, page in pages.items():
        page_url = site_url + "/" + path.relative_to(OUTPUT).as_posix()
        for href in page.links:
            target = urlsplit(urljoin(page_url, href))
            if target.scheme == "mailto" and href not in page.assets:
                continue
            if target.scheme != "https":
                fail(f"unsupported URL in {path.name}: {href}")
            if target.netloc != base.netloc:
                if href in page.assets:
                    fail(f"remote resource in {path.name}: {href}")
                continue
            if not target.path.startswith(base.path):
                fail(f"link escapes site base in {path.name}: {href}")
            relative = unquote(target.path[len(base.path):])
            destination = (OUTPUT / relative).resolve()
            if not destination.is_relative_to(OUTPUT):
                fail(f"link escapes output in {path.name}: {href}")
            if destination.is_dir():
                destination /= "index.html"
            if not destination.is_file():
                fail(f"missing link target in {path.name}: {href}")
            if target.fragment and destination in pages:
                if unquote(target.fragment) not in pages[destination].ids:
                    fail(f"missing anchor in {path.name}: {href}")
    print(f"Validated {len(pages)} HTML pages, local resources and anchors")


def main() -> int:
    if not SOURCE.is_dir():
        fail("site source directory is missing")

    support_email = validate_email(require_setting("SUPPORT_EMAIL"))
    site_url = validate_site_url(require_setting("SITE_URL"))
    legal_name = validate_legal_name(require_setting("LEGAL_NAME"))

    if OUTPUT.is_symlink():
        fail("refusing to replace a symlink at _site")
    if any(path.is_symlink() for path in SOURCE.rglob("*")):
        fail("site source must not contain symlinks")
    if OUTPUT.exists():
        shutil.rmtree(OUTPUT)
    shutil.copytree(SOURCE, OUTPUT)

    replacements = {
        "__SUPPORT_EMAIL__": support_email,
        "__SITE_URL__": site_url,
        "__LEGAL_NAME__": html.escape(legal_name, quote=True),
    }
    text_suffixes = {".html", ".xml", ".txt"}
    for path in OUTPUT.rglob("*"):
        if not path.is_file() or path.suffix not in text_suffixes:
            continue
        content = path.read_text(encoding="utf-8")
        for token, replacement in replacements.items():
            content = content.replace(token, replacement)
        path.write_text(content, encoding="utf-8")

    unresolved: list[str] = []
    for path in OUTPUT.rglob("*"):
        if path.is_file() and path.suffix in text_suffixes:
            match = TOKEN_PATTERN.search(path.read_text(encoding="utf-8"))
            if match:
                unresolved.append(f"{path.relative_to(OUTPUT)} ({match.group(0)})")
    if unresolved:
        fail("unresolved build tokens remain: " + ", ".join(unresolved))

    required = (
        "index.html",
        "support/index.html",
        "privacy/index.html",
        "zh-cn/support/index.html",
        "zh-cn/privacy/index.html",
        "404.html",
        "sitemap.xml",
        "robots.txt",
        "assets/styles.css",
        "assets/shiftnook-logo.svg",
    )
    missing = [item for item in required if not (OUTPUT / item).is_file()]
    if missing:
        fail("missing required output: " + ", ".join(missing))

    insecure = []
    for path in OUTPUT.rglob("*"):
        if path.is_file() and path.suffix in text_suffixes:
            if re.search(r'(?:href|src|<loc>)\s*=?\s*["\']?http://', path.read_text(encoding="utf-8")):
                insecure.append(str(path.relative_to(OUTPUT)))
    if insecure:
        fail("insecure HTTP URL found in: " + ", ".join(insecure))

    validate_links(site_url)
    print(f"Built ShiftNook Pages at {OUTPUT}")
    print(f"Configured base URL (deployment not checked): {site_url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
