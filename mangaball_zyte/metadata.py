"""Map titles with the existing MangaDB matching rules and durable provider caches."""
import re
from pathlib import Path

from .matching import COUNTRY_FORMAT, LANGUAGE_FORMAT, Enrichment, external_ids, normal, urls_in
from .providers import Api, names


def title_input(catalog, detail):
    details = {**catalog.get("details", {}), **detail.get("details", {})}
    metadata = dict(detail.get("metadata") or {})
    if details.get("name") and not metadata.get("name"):
        metadata["name"] = details["name"]
    title_names = names(metadata.get("name")) + names(metadata.get("alternateName")) + names(details.get("alternateName"))
    if not title_names or detail.get("status") == "unavailable":
        return None
    source_links = details.get("links") or {}
    links = external_ids(list(urls_in(source_links)))
    if isinstance(source_links, dict):
        for key, provider in (("kitsu", "kitsu"), ("anilist", "anilist"), ("mangabaka", "mangabaka"), ("myanimelist", "myanimelist")):
            identifier = str(source_links.get(key) or "")
            if identifier.isascii() and identifier.isdecimal():
                links.setdefault(provider, identifier)
        dex = str(source_links.get("mangadex") or "")
        if re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", dex, re.I):
            links.setdefault("mangadex", dex.lower())
    language = str(details.get("originalLanguage") or "").lower().split("-")[0]
    regional_type = LANGUAGE_FORMAT.get(language)
    country = metadata.get("countryOfOrigin")
    if not regional_type and isinstance(country, dict):
        regional_type = COUNTRY_FORMAT.get(normal(country.get("name") or ""))
    return dict(id=catalog["id"], source="mangaball", url=catalog["url"], names=list(dict.fromkeys(title_names)),
                type=details.get("type") or regional_type, year=details.get("date_published") or details.get("year") or metadata.get("datePublished"),
                metadata=metadata, details=details, authors=details.get("author") or metadata.get("author"), links=links)


class MetadataMapper:
    def __init__(self, store):
        self.store = store
        self.mapper = Enrichment(Api(), Path("."), {}, self.read_cache, self.write_cache)

    def read_cache(self, path, default):
        if path.parts[0] != "metadata":
            return default
        return self.store.get("provider_cache", ":".join(path.parts)).get("value", default)

    def write_cache(self, path, value):
        self.store.put("provider_cache", ":".join(path.parts), {"value": value})

    def map(self, item):
        detail = self.store.get("details", item["id"])
        title = title_input(item, detail)
        if title is None:
            return {"id": item["id"], "status": "missing_title_metadata"}
        return {"status": "mapped", **self.mapper.map(title)}
