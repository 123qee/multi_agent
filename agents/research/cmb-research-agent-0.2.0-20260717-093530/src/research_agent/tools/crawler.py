from __future__ import annotations

import hashlib
import io
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from dataclasses import dataclass
from html.parser import HTMLParser


class CrawlBlocked(RuntimeError):
    pass


@dataclass(frozen=True)
class CrawlPolicy:
    allowed_hosts: frozenset[str]
    user_agent: str = "cmb-research-agent/0.2 (+policy-research-contact-required)"
    timeout_seconds: float = 15.0
    max_bytes: int = 5_000_000
    min_interval_seconds: float = 1.0
    respect_robots: bool = True
    require_https: bool = True
    allow_subdomains: bool = False
    allow_pdf: bool = False


@dataclass(frozen=True)
class CrawledDocument:
    url: str
    title: str
    text: str
    content_type: str
    retrieved_at_epoch: float
    sha256: str


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title_parts: list[str] = []
        self._ignored_depth = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript", "svg"}:
            self._ignored_depth += 1
        if tag == "title":
            self._in_title = True
        if tag in {"p", "br", "div", "li", "h1", "h2", "h3", "tr"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript", "svg"} and self._ignored_depth:
            self._ignored_depth -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._ignored_depth:
            return
        value = " ".join(data.split())
        if not value:
            return
        self.parts.append(value)
        if self._in_title:
            self.title_parts.append(value)

    def result(self) -> tuple[str, str]:
        title = " ".join(self.title_parts).strip()
        lines = [" ".join(line.split()) for line in "".join(self.parts).splitlines()]
        text = "\n".join(line for line in lines if line)
        return title, text


class PolicyCrawler:
    """Robots-aware crawler for explicitly supplied public policy URLs."""

    def __init__(self, policy: CrawlPolicy) -> None:
        self.policy = policy
        self._last_request: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser] = {}

    def fetch(self, url: str) -> CrawledDocument:
        parsed = urllib.parse.urlparse(url)
        host = (parsed.hostname or "").lower()
        if not self._host_allowed(host):
            raise CrawlBlocked(f"host is not allowlisted: {host}")
        if self.policy.require_https and parsed.scheme.lower() != "https":
            raise CrawlBlocked("HTTPS is required")
        if parsed.username or parsed.password:
            raise CrawlBlocked("credentials in URL are forbidden")
        if self.policy.respect_robots and not self._can_fetch(parsed):
            raise CrawlBlocked("robots.txt disallows this URL")
        self._throttle(host)
        request = urllib.request.Request(
            url,
            headers={
                "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9",
                "User-Agent": self.policy.user_agent,
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(
                request,
                timeout=self.policy.timeout_seconds,
                context=ssl.create_default_context(),
            ) as response:
                final = urllib.parse.urlparse(response.geturl())
                if not self._host_allowed((final.hostname or "").lower()):
                    raise CrawlBlocked("redirect left the host allowlist")
                content_type = response.headers.get_content_type()
                allowed_types = {"text/html", "application/xhtml+xml", "text/plain"}
                if self.policy.allow_pdf:
                    allowed_types.add("application/pdf")
                if content_type not in allowed_types:
                    raise CrawlBlocked(f"unsupported content type: {content_type}")
                raw = response.read(self.policy.max_bytes + 1)
                if len(raw) > self.policy.max_bytes:
                    raise CrawlBlocked("document exceeds maximum size")
                charset = response.headers.get_content_charset() or "utf-8"
        except urllib.error.HTTPError as exc:
            if exc.code in {401, 403, 429}:
                raise CrawlBlocked(f"site refused automated access: HTTP {exc.code}") from exc
            raise
        try:
            decoded = raw.decode(charset, errors="replace")
        except LookupError:
            decoded = raw.decode("utf-8", errors="replace")
        if content_type == "application/pdf":
            title, text = self._pdf_text(raw)
        elif content_type == "text/plain":
            title, text = "", decoded.strip()
        else:
            parser = _TextExtractor()
            parser.feed(decoded)
            title, text = parser.result()
        return CrawledDocument(
            url=urllib.parse.urlunparse(final._replace(query="", fragment="")),
            title=title,
            text=text,
            content_type=content_type,
            retrieved_at_epoch=time.time(),
            sha256=hashlib.sha256(raw).hexdigest(),
        )

    def _host_allowed(self, host: str) -> bool:
        if host in self.policy.allowed_hosts:
            return True
        if not self.policy.allow_subdomains:
            return False
        return any(host.endswith("." + allowed) for allowed in self.policy.allowed_hosts)

    @staticmethod
    def _pdf_text(raw: bytes) -> tuple[str, str]:
        try:
            from pypdf import PdfReader  # type: ignore
        except ImportError as exc:
            raise CrawlBlocked("PDF extraction requires pypdf") from exc
        try:
            reader = PdfReader(io.BytesIO(raw))
            title = str((reader.metadata or {}).get("/Title") or "").strip()
            parts: list[str] = []
            for page in reader.pages[:200]:
                parts.append(page.extract_text() or "")
            text = "\n".join(part.strip() for part in parts if part.strip())
        except Exception as exc:  # pypdf exposes several parser-specific exceptions
            raise CrawlBlocked(f"PDF extraction failed: {type(exc).__name__}") from exc
        if not text:
            raise CrawlBlocked("PDF contains no extractable text")
        return title, text

    def _can_fetch(self, parsed: urllib.parse.ParseResult) -> bool:
        origin = f"{parsed.scheme}://{parsed.netloc}"
        robots = self._robots.get(origin)
        if robots is None:
            robots = urllib.robotparser.RobotFileParser()
            robots_url = origin + "/robots.txt"
            robots.set_url(robots_url)
            try:
                request = urllib.request.Request(
                    robots_url,
                    headers={"User-Agent": self.policy.user_agent, "Accept": "text/plain"},
                )
                with urllib.request.urlopen(
                    request,
                    timeout=self.policy.timeout_seconds,
                    context=ssl.create_default_context(),
                ) as response:
                    raw = response.read(min(self.policy.max_bytes, 1_000_000) + 1)
                    if len(raw) > min(self.policy.max_bytes, 1_000_000):
                        raise CrawlBlocked("robots.txt exceeds maximum size")
                    robots.parse(raw.decode("utf-8", errors="replace").splitlines())
            except urllib.error.HTTPError as exc:
                if exc.code in {404, 410}:
                    robots.allow_all = True
                    robots.modified()
                else:
                    raise CrawlBlocked(f"robots.txt returned HTTP {exc.code}") from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                raise CrawlBlocked("robots.txt could not be verified")
            self._robots[origin] = robots
        return robots.can_fetch(self.policy.user_agent, parsed.geturl())

    def _throttle(self, host: str) -> None:
        now = time.monotonic()
        previous = self._last_request.get(host)
        if previous is not None:
            remaining = self.policy.min_interval_seconds - (now - previous)
            if remaining > 0:
                time.sleep(remaining)
        self._last_request[host] = time.monotonic()
