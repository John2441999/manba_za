import json
import unittest

from scrapy.http import Request, TextResponse

from mangaball_zyte.spiders.mangaball import MangaBallSpider
from mangaball_zyte.matching import select
from mangaball_zyte.metadata import title_input


class MemoryStorage:
    def __init__(self):
        self.data = {}

    def put(self, name, key, value):
        self.data.setdefault(name, {})[key] = {**value, "_key": key}

    def get(self, name, key):
        return self.data.get(name, {}).get(key, {})

    def batch(self, name, rows):
        for row in rows:
            self.put(name, row["_key"], row)

    def next_batch(self, name, cursor):
        return [row for key, row in sorted(self.data.get(name, {}).items()) if not cursor or key > cursor][:100]


def response(request, data):
    return TextResponse(request.url, request=request, body=json.dumps(data).encode(), encoding="utf-8")


class SpiderTests(unittest.TestCase):
    def test_metadata_matching_rejects_conflicting_format(self):
        title = title_input({"id": "a" * 24, "url": "https://mangaball.net/title-detail/" + "a" * 24,
                             "details": {"name": "Shared Name", "type": "manhwa", "year": 2021, "author": "Creator"}}, {})
        candidate = {"id": "1", "title": "Shared Name", "aliases": [], "type": "manga", "year": 2021, "authors": "Creator"}
        self.assertEqual(select(title, [candidate])["status"], "unmatched")
        self.assertEqual(select(title, [{**candidate, "type": "manhwa"}])["status"], "matched")

    def test_catalog_resume_and_unnamed_records(self):
        spider = MangaBallSpider(stage="catalog", limit="1")
        spider.store = MemoryStorage()
        spider.state = {"next_page": 457}
        title = "a" * 24
        chapter = "b" * 24
        payload = {"status": "success", "pagination": {"page": 457, "total_pages": 500, "total": 50000},
                   "data": [{"id": title, "recent_chapters": [{"id": chapter, "title_id": title}]}, {"name": "No ID"}]}
        output = list(spider.collect_catalog(response(spider.next_request(), payload)))
        self.assertEqual(output[0]["rejected"], 1)
        self.assertEqual(spider.state["next_page"], 458)
        self.assertIn(title, spider.store.data["catalog"])
        self.assertIn(f"{title}:{chapter}", spider.store.data["chapters"])
        self.assertIn("457:1", spider.store.data["rejected"])

    def test_chapter_and_reader_checkpoints(self):
        storage = MemoryStorage()
        title, chapter = "a" * 24, "b" * 24
        storage.put("catalog", title, {"id": title, "url": f"https://mangaball.net/title-detail/{title}"})
        spider = MangaBallSpider(stage="chapters", limit="1")
        spider.store = storage
        payload = {"status": "success", "data": [{"id": chapter, "title_id": title}]}
        list(spider.collect_record(response(spider.next_request(), payload)))
        self.assertEqual(spider.state["cursor"], title)
        reader = MangaBallSpider(stage="pages", limit="1")
        reader.store = storage
        payload = {"status": "success", "data": {"chapter": {"id": chapter, "title_id": title, "pages": ["https://example.com/1.jpg"]}}}
        list(reader.collect_record(response(reader.next_request(), payload)))
        self.assertEqual(reader.state["cursor"], f"{title}:{chapter}")
        self.assertEqual(storage.data["pages"][f"{title}:{chapter}"]["pages"], ["https://example.com/1.jpg"])
