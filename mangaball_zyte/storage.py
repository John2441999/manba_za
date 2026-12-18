"""Durable, project-scoped storage using the Scrapy Cloud job credentials."""
import os

from scrapinghub import ScrapinghubClient
from scrapinghub.client.exceptions import NotFound


class Storage:
    def __init__(self, project_id=None):
        project_id = project_id or os.environ.get("SHUB_JOBKEY", "").split("/")[0]
        if not project_id or not str(project_id).isdecimal():
            raise ValueError("Run in Scrapy Cloud or supply a numeric project_id with local credentials")
        self.client = ScrapinghubClient()
        self.collections = self.client.get_project(project_id).collections

    def collection(self, name):
        return self.collections.get_store("mangaball_" + name)

    def get(self, name, key):
        try:
            return self.collection(name).get(key) or {}
        except (KeyError, NotFound):
            return {}

    def put(self, name, key, value):
        self.collection(name).set({**value, "_key": key})

    def batch(self, name, rows):
        collection = self.collection(name)
        for offset in range(0, len(rows), 100):
            collection.set(rows[offset:offset + 100])

    def next_batch(self, name, cursor):
        params = {"count": 100, "meta": ["_key"]}
        if cursor:
            params["startafter"] = cursor
        try:
            return self.collection(name).list(**params)
        except (KeyError, NotFound):
            return []

    def existing_keys(self, name, keys):
        found = set()
        collection = self.collection(name)
        for offset in range(0, len(keys), 100):
            found.update(row["_key"] for row in collection.list(key=keys[offset:offset + 100], meta=["_key"], nodata=True))
        return found
