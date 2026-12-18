"""Shared MangaBall public HTML and reader-manifest parsing from the local scraper."""
import json
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

BASE = "https://mangaball.net"


API = "https://api.mangaball.net/api/v1"


HOSTS = {"mangaball.net", "mangaball.com"}


FLIGHT = re.compile(r'self\.__next_f\.push\(\[1,\s*("(?:\\.|[^"\\])*")\s*\]\)')


ID = re.compile(r"[0-9a-f]{24}")


DECODER = json.JSONDecoder()


def route(url, kind):
    parsed = urlsplit(urljoin(BASE, url))
    if parsed.scheme != "https" or parsed.netloc not in HOSTS:
        return None
    match = re.fullmatch(rf"/{kind}-detail/([0-9a-f]{{24}})(?:-[^/]+)?/?", parsed.path)
    return (match[1], BASE + parsed.path.rstrip("/")) if match else None


def web_url(value, base=BASE):
    if not isinstance(value, str) or not value.strip() or value.startswith(("$", "#")):
        return None
    url = urljoin(base, value)
    parsed = urlsplit(url)
    return url if parsed.scheme in {"https", "http"} and parsed.hostname else None


class Page(HTMLParser):
    def __init__(self, body):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.next_links = []
        self.images = []
        self.structured = []
        self.in_json = False
        self.feed(body)
        self.flight = "".join(json.loads(match[1]) for match in FLIGHT.finditer(body))

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "a" and attrs.get("href"):
            self.links.append(attrs["href"])
            if attrs.get("title") == "Next Page" or "next" in (attrs.get("rel") or "").split():
                self.next_links.append(attrs["href"])
        elif tag == "img":
            self.images.append(attrs)
        elif tag == "script":
            self.in_json = attrs.get("type") == "application/ld+json"

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_json = False

    def handle_data(self, data):
        if self.in_json:
            try:
                self.structured.append(json.loads(data))
            except ValueError:
                pass

    def fields(self, key):
        for match in re.finditer(rf'"{re.escape(key)}"\s*:\s*', self.flight):
            try:
                yield DECODER.raw_decode(self.flight, match.end())[0]
            except ValueError:
                continue

    def chapters(self):
        for link in self.links:
            result = route(link, "chapter")
            if result:
                yield result


def chapter_entry(record, chapter_id, url=None):
    if chapter_id not in record["chapters"]:
        record.pop("chapters_scanned_generation", None)
    return record["chapters"].setdefault(chapter_id, {
        "url": url or f"{BASE}/chapter-detail/{chapter_id}",
        "details": {},
        "sources": [],
        "pages": [],
        "status": "pending",
    })


def append_unique(items, value):
    if value and value not in items:
        items.append(value)


def merge_chapter_rows(record, title_id, rows):
    for row in rows:
        if not isinstance(row, dict) or row.get("title_id") != title_id:
            continue
        chapter_id = row.get("id") or row.get("_id")
        if not isinstance(chapter_id, str) or not ID.fullmatch(chapter_id):
            continue
        chapter = chapter_entry(record, chapter_id)
        chapter["details"].update({key: value for key, value in row.items() if key not in {"pages", "url"}})
        append_unique(chapter["sources"], web_url(row.get("url")))


def parse_title(record, title_id, url, page):
    metadata = next((
        node for node in page.structured
        if isinstance(node, dict)
        and {"Book", "ComicSeries"}.intersection([node["@type"]] if isinstance(node.get("@type"), str) else node.get("@type") or [])
        and node.get("name")
    ), None)
    details = next((value for value in page.fields("initialTitleData")
                    if isinstance(value, dict) and title_id in (value.get("id"), value.get("_id"))), {})
    if metadata is None:
        raise RuntimeError(f"Missing title metadata at {url}")
    if (details and not details.get("name") and isinstance(metadata["name"], str)
            and metadata["name"].strip().casefold() == "manga"):
        previous_name = record.get("metadata", {}).get("name")
        if isinstance(previous_name, str) and previous_name.strip() and previous_name.casefold() != "manga":
            metadata["name"] = previous_name
        else:
            metadata.pop("name", None)
    record.update(url=url, metadata=metadata, details={**record.get("details", {}), **details})
    for chapter_id, chapter_url in page.chapters():
        chapter_entry(record, chapter_id, chapter_url)
    for batch in page.fields("initialChapters"):
        if not isinstance(batch, list):
            continue
        merge_chapter_rows(record, title_id, batch)


def parse_chapter(record, title_id, chapter_id, chapter, page):
    details = next((
        value["chapter"] for value in page.fields("initialData")
        if isinstance(value, dict) and isinstance(value.get("chapter"), dict)
        and value["chapter"].get("id") == chapter_id
    ), None)
    apply_chapter_details(record, title_id, chapter_id, chapter, details, page.images)


def apply_chapter_details(record, title_id, chapter_id, chapter, details, images=()):
    if not isinstance(details, dict) or details.get("id") != chapter_id or details.get("title_id") != title_id:
        raise RuntimeError(f"Missing or mismatched reader data at {chapter['url']}")
    manifest = details.get("pages")
    if isinstance(manifest, list):
        pages = [web_url(value, chapter["url"]) for value in manifest]
        if any(value is None for value in pages):
            raise RuntimeError(f"Unexpected page manifest at {chapter['url']}")
        chapter["pages"] = pages
        chapter["status"] = "done" if pages else "empty"
    else:
        visible = [
            (int(match[1]), web_url(image.get("src"), chapter["url"]))
            for image in images
            if (match := re.search(r"\bPage (\d+)\b", image.get("alt") or "", re.I))
        ]
        chapter["pages"] = [url for _, url in sorted(visible) if url]
        chapter["status"] = "partial"
    chapter["details"].update({key: value for key, value in details.items() if key not in {"pages", "url"}})
    append_unique(chapter["sources"], web_url(details.get("url")))
    for key in ("prev_chapter", "next_chapter"):
        neighbor = details.get(key)
        neighbor_id = neighbor.get("id") if isinstance(neighbor, dict) else None
        if isinstance(neighbor_id, str) and ID.fullmatch(neighbor_id):
            chapter_entry(record, neighbor_id)
