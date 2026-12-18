import asyncio
import json
import os
from collections import deque
from urllib.parse import quote, urlencode

import scrapy
from scrapy.exceptions import CloseSpider

from ..parsing import API, BASE, ID, Page, apply_chapter_details, chapter_entry, parse_title, web_url
from ..metadata import MetadataMapper
from ..storage import Storage


PROBE_TITLE = "68af19db5de09974636abe46"
PROBE_CHAPTER = "6a036d5f6bef62d94a6c19fe"


def valid_id(value):
    return isinstance(value, str) and ID.fullmatch(value) is not None


def catalog_record(row):
    if not isinstance(row, dict):
        return None
    identifier = row.get("id") or row.get("_id")
    if not valid_id(identifier):
        return None
    slug = row.get("slug")
    url = f"{BASE}/title-detail/{identifier}"
    if isinstance(slug, str) and slug:
        url += "-" + quote(slug, safe="-")
    return {"_key": identifier, "id": identifier, "url": url, "details": row}


def chapter_record(title_id, row):
    if not isinstance(row, dict) or row.get("title_id") != title_id:
        return None
    identifier = row.get("id") or row.get("_id")
    if not valid_id(identifier):
        return None
    return {"_key": f"{title_id}:{identifier}", "title_id": title_id, "id": identifier,
            "url": f"{BASE}/chapter-detail/{identifier}", "details": row,
            "sources": [url] if (url := web_url(row.get("url"))) else []}


class MangaBallSpider(scrapy.Spider):
    name = "mangaball"
    allowed_domains = ["mangaball.net", "api.mangaball.net", "mangaball.com"]

    def __init__(self, stage="probe", limit="0", refresh="0", project_id=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if stage not in {"probe", "catalog", "details", "chapters", "pages", "metadata"}:
            raise ValueError("stage must be probe, catalog, details, chapters, pages or metadata")
        self.stage = stage
        self.limit = int(limit)
        if self.limit < 0:
            raise ValueError("limit must be nonnegative")
        self.refresh = str(refresh).lower() in {"1", "true"}
        self.project_id = project_id
        self.processed = 0
        self.store = None
        self.state = {}
        self.pending = deque()

    async def start(self):
        if self.stage == "metadata":
            self.open_storage()
            mapper = MetadataMapper(self.store)
            while not self.state.get("complete") and (not self.limit or self.processed < self.limit):
                if not self.pending:
                    self.pending.extend(self.store.next_batch("catalog", self.state.get("cursor")))
                if not self.pending:
                    self.save_state(complete=True)
                    break
                item = self.pending.popleft()
                try:
                    result = await asyncio.to_thread(mapper.map, item)
                except (ValueError, KeyError, TypeError) as error:
                    result = {"id": item["id"], "status": "review", "error": str(error)}
                except (OSError, RuntimeError) as error:
                    self.pause(str(error))
                self.store.put("metadata", item["id"], result)
                self.save_state(cursor=item["_key"], processed=self.state.get("processed", 0) + 1)
                self.processed += 1
                yield {"stage": "metadata", "id": item["id"], "status": result["status"]}
            return
        for request in self.start_requests():
            yield request

    def open_storage(self):
        self.store = Storage(self.project_id)
        self.state = self.store.get("state", self.stage)
        if self.refresh:
            self.state = {}
            self.store.put("state", self.stage, self.state)

    def start_requests(self):
        if self.stage == "probe":
            if self.project_id or os.environ.get("SHUB_JOBKEY"):
                self.store = Storage(self.project_id)
                self.store.put("state", "probe", {"status": "storage_connected"})
                if self.store.get("state", "probe").get("status") != "storage_connected":
                    raise RuntimeError("Collection write verification failed")
            tasks = [
                ("catalog", API + "/title/recently-updated?page=1&limit=24&adult_mode=all", None),
                ("title", f"{BASE}/title-detail/{PROBE_TITLE}", None),
                ("chapters", API + "/chapter/chapter-listing-by-title-id", {"title_id": PROBE_TITLE, "user_id": "demo_user"}),
                ("reader", API + "/chapter-detail?" + urlencode({"chapter_id": PROBE_CHAPTER, "user_id": "demo_user", "chapter": 0}), None),
            ]
            for label, url, payload in tasks:
                yield self.request(url, self.probe_result, payload, label=label)
            return
        self.open_storage()
        if self.state.get("complete"):
            self.logger.info("%s already complete", self.stage)
            return
        request = self.next_request()
        if request is not None:
            yield request

    def request(self, url, callback, payload=None, **meta):
        kwargs = dict(callback=callback, errback=self.failed,
                      meta={"handle_httpstatus_list": [400, 401, 403, 404, 410, 429, 500, 502, 503, 504], **meta},
                      dont_filter=True)
        if payload is None:
            return scrapy.Request(url, **kwargs)
        return scrapy.Request(url, method="POST", body=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, **kwargs)

    def probe_result(self, response):
        label = response.meta["label"]
        result = {"stage": "probe", "endpoint": label, "http_status": response.status, "ok": False}
        try:
            self.check_response(response)
            if label == "title":
                record = {"chapters": {}}
                parse_title(record, PROBE_TITLE, response.url, Page(response.text))
                result["count"] = len(record["chapters"])
            else:
                data = self.api_data(response)
                result["count"] = len(data["chapter"]["pages"]) if label == "reader" else len(data)
                if label == "catalog":
                    result["pagination"] = response.json()["pagination"]
            result["ok"] = True
        except (ValueError, KeyError, RuntimeError, TypeError) as error:
            result["error"] = str(error)
        if self.store:
            self.store.put("probe", label, result)
        self.logger.info("Probe %s: %s", label, result)
        yield result

    def failed(self, failure):
        if self.stage == "probe":
            result = {"stage": "probe", "endpoint": failure.request.meta["label"], "ok": False,
                      "error": failure.getErrorMessage()}
            if self.store:
                self.store.put("probe", result["endpoint"], result)
            return result
        self.pause(failure.getErrorMessage())

    def check_response(self, response):
        if response.status != 200 or response.headers.get(b"Cf-Mitigated") == b"challenge":
            raise RuntimeError(f"HTTP {response.status} at {response.url}")

    def api_data(self, response):
        self.check_response(response)
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("status") != "success" or "data" not in payload:
            raise RuntimeError("Unexpected MangaBall API response")
        return payload["data"]

    def pause(self, reason):
        self.state["error"] = reason
        self.store.put("state", self.stage, self.state)
        self.logger.error("Paused %s: %s", self.stage, reason)
        raise CloseSpider("mangaball_paused")

    def save_state(self, **changes):
        self.state.update(changes)
        self.state.pop("error", None)
        self.store.put("state", self.stage, self.state)

    def next_request(self):
        if self.limit and self.processed >= self.limit:
            return None
        if self.state.get("complete"):
            return None
        if self.stage == "catalog":
            page = self.state.get("next_page", 1)
            url = API + "/title/recently-updated?" + urlencode({"page": page, "limit": 100, "adult_mode": "all"})
            return self.request(url, self.collect_catalog, page=page)
        if not self.pending:
            source = "chapters" if self.stage == "pages" else "catalog"
            self.pending.extend(self.store.next_batch(source, self.state.get("cursor")))
        if not self.pending:
            self.save_state(complete=True)
            return None
        item = self.pending.popleft()
        if self.stage == "details":
            return self.request(item["url"], self.collect_record, item=item)
        if self.stage == "chapters":
            return self.request(API + "/chapter/chapter-listing-by-title-id", self.collect_record,
                                {"title_id": item["id"], "user_id": "demo_user"}, item=item)
        url = API + "/chapter-detail?" + urlencode({"chapter_id": item["id"], "user_id": "demo_user", "chapter": 0})
        return self.request(url, self.collect_record, item=item)

    def continuation(self):
        self.processed += 1
        next_request = self.next_request()
        if next_request is not None:
            yield next_request

    def collect_catalog(self, response):
        page = response.meta["page"]
        try:
            rows = self.api_data(response)
            pagination = response.json()["pagination"]
            total_pages = pagination["total_pages"]
            if not isinstance(rows, list) or pagination["page"] != page or not isinstance(total_pages, int):
                raise RuntimeError("Invalid catalog pagination")
            if not rows and page <= total_pages:
                raise RuntimeError("Empty nonterminal catalog page")
        except (ValueError, KeyError, RuntimeError, TypeError) as error:
            self.pause(str(error))
        titles, rejected, chapters = {}, [], {}
        for index, row in enumerate(rows):
            record = catalog_record(row)
            if record is None:
                rejected.append({"_key": f"{page}:{index}", "page": page, "row": row})
                continue
            titles[record["id"]] = record
            recent = row.get("recent_chapters")
            for raw in recent if isinstance(recent, list) else []:
                chapter = chapter_record(record["id"], raw)
                if chapter:
                    chapters[chapter["_key"]] = chapter
        self.store.batch("catalog", list(titles.values()))
        self.store.batch("chapters", list(chapters.values()))
        self.store.batch("rejected", rejected)
        self.save_state(next_page=page + 1, complete=page >= total_pages, reported_total=pagination.get("total"), total_pages=total_pages)
        yield {"stage": "catalog", "page": page, "titles": len(titles), "rejected": len(rejected), "next_page": page + 1}
        self.logger.info("Catalog page %d/%d saved", page, total_pages)
        yield from self.continuation()

    def collect_record(self, response):
        item = response.meta["item"]
        key = item["_key"]
        try:
            if response.status in {404, 410}:
                result = {"id": item["id"], "url": item["url"], "status": "unavailable", "http_status": response.status}
            elif self.stage == "details":
                self.check_response(response)
                result = {"id": item["id"], "chapters": {}}
                try:
                    parse_title(result, item["id"], item["url"], Page(response.text))
                except RuntimeError as error:
                    if not str(error).startswith("Missing title metadata at "):
                        raise
                    result["status"] = "metadata_missing"
                    result["error"] = str(error)
                chapters = []
                for identifier, chapter in result.pop("chapters").items():
                    chapters.append({"_key": f"{item['id']}:{identifier}", "id": identifier,
                                     "title_id": item["id"], "url": chapter["url"], "details": chapter["details"], "sources": chapter["sources"]})
                self.store.batch("html_chapters", chapters)
                existing = self.store.existing_keys("chapters", [chapter["_key"] for chapter in chapters])
                self.store.batch("chapters", [chapter for chapter in chapters if chapter["_key"] not in existing])
                result.setdefault("status", "available")
            elif self.stage == "chapters":
                rows = self.api_data(response)
                if not isinstance(rows, list):
                    raise RuntimeError("Invalid chapter listing")
                chapters = [chapter_record(item["id"], row) for row in rows]
                if any(row is None for row in chapters):
                    raise RuntimeError("Invalid or mismatched chapter listing row")
                self.store.batch("chapters", chapters)
                result = {"id": item["id"], "status": "available", "chapter_count": len(chapters)}
            else:
                details = self.api_data(response)["chapter"]
                record = {"chapters": {}}
                chapter = chapter_entry(record, item["id"], item["url"])
                chapter["sources"] = list(dict.fromkeys(item.get("sources", []) +
                                                        self.store.get("html_chapters", key).get("sources", [])))
                apply_chapter_details(record, item["title_id"], item["id"], chapter, details)
                result = {"id": item["id"], "title_id": item["title_id"], **chapter}
        except (ValueError, KeyError, RuntimeError, TypeError) as error:
            self.pause(str(error))
        destination = "chapter_lists" if self.stage == "chapters" else self.stage
        self.store.put(destination, key, result)
        self.save_state(cursor=key, processed=self.state.get("processed", 0) + 1)
        yield {"stage": self.stage, "id": item["id"], "status": result["status"]}
        yield from self.continuation()
