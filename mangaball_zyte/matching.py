"""Conservative provider matching reused from the MangaDB local mapper."""
import hashlib
import re
import unicodedata
from urllib.parse import urljoin

from .providers import ATTRIBUTION, names, summary

PROVIDERS = ("mangabaka", "kitsu", "mangaupdates")


READING_SOURCES = ("mangaball", "weebcentral", "mangadex", "manganato")


MATCH_VERSION = 4


FORMAT = {"manga", "manhwa", "manhua", "novel", "oneshot", "doujinshi", "oel", "comic"}


COUNTRY_FORMAT = {"japan": "manga", "south korea": "manhwa", "china": "manhua"}


LANGUAGE_FORMAT = {"ja": "manga", "ko": "manhwa", "zh": "manhua"}


def clean_title(value):
    text = unicodedata.normalize("NFKC", value).strip()
    text = re.sub(r"^\[(?:a|18\+|adult)\]\s*", "", text, flags=re.I)
    return re.sub(r"\s*\((?:18\+|adult)\)\s*$", "", text, flags=re.I)


def normal(value):
    return " ".join(re.findall(r"[^\W_]+", clean_title(value).casefold()))


def year(value):
    match = re.match(r"(\d{4})", str(value))
    return int(match[1]) if match else None


def author_keys(value):
    if isinstance(value, dict):
        return author_keys(value.get("name") or value.get("title"))
    if isinstance(value, list):
        return set().union(*(author_keys(item) for item in value))
    if not isinstance(value, str):
        return set()
    return {
        " ".join(sorted(normal(item).split()))
        for item in re.split(r"\s*[,;]\s*", value)
        if normal(item)
    }


def signals(title, item):
    query = {normal(name) for name in title["names"]} - {""}
    source_type = normal(title.get("type") or "")
    source_year = year(title.get("year"))
    candidate_names = {normal(name) for name in names(item.get("title")) + item["aliases"]}
    kind = normal(item.get("type") or "")
    candidate_year = year(item.get("year"))
    return {
        "title": bool(query & candidate_names),
        "format": bool(source_type in FORMAT and kind == source_type),
        "format_conflict": source_type in FORMAT and kind in FORMAT and source_type != kind,
        "year": bool(source_year and source_year == candidate_year),
        "year_conflict": bool(source_year and candidate_year and abs(source_year - candidate_year) > 1),
        "author": bool(author_keys(title.get("authors")) & author_keys(item.get("authors"))),
    }


def select(title, candidates):
    exact = {}
    for item in candidates:
        evidence = signals(title, item)
        if not evidence["title"] or evidence["format_conflict"] or evidence["year_conflict"]:
            continue
        exact[item["id"]] = {**item, "evidence": evidence}
    if len(exact) == 1:
        identifier, item = next(iter(exact.items()))
        evidence = item["evidence"]
        if evidence["author"] and evidence["year"] and evidence["format"]:
            return {"status": "matched", "id": identifier, "method": "corroborated_title", "evidence": evidence}
        return {"status": "review", "reason": "insufficient_title_evidence", "candidates": [item]}
    return {"status": "ambiguous" if exact else "unmatched", "candidates": list(exact.values())}


def urls_in(value):
    if isinstance(value, str) and value.startswith(("https://", "http://")):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from urls_in(child)
    elif isinstance(value, list):
        for child in value:
            yield from urls_in(child)


def canonical_id(provider, value):
    value = str(value)
    if provider == "weebcentral":
        return value.upper()
    if provider == "mangadex":
        return value.lower()
    return value


def external_ids(values):
    patterns = {
        "anilist": r"https?://(?:www\.)?anilist\.co/manga/(\d+)(?=[/?#]|$)",
        "kitsu": r"https?://(?:www\.)?kitsu\.(?:app|io)/manga/(\d+)(?=[/?#]|$)",
        "mangabaka": r"https?://(?:www\.)?mangabaka\.org/(\d+)(?=[/?#]|$)",
        "mangaupdates": r"https?://(?:www\.)?mangaupdates\.com/series/([a-z0-9]+)(?=[/?#]|$)",
        "myanimelist": r"https?://(?:www\.)?myanimelist\.net/manga/(\d+)(?=[/?#]|$)",
        "mangadex": r"https?://(?:www\.)?mangadex\.org/title/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(?=[/?#]|$)",
        "comix": r"https?://(?:www\.)?comix\.(?:li|st|ws)/title/([a-z0-9]+)(?=[-/?#]|$)",
        "manganato": r"https?://(?:www\.)?manganato\.gg/manga/([a-z0-9-]+)(?=[/?#]|$)",
        "weebcentral": r"https?://(?:www\.)?weebcentral\.com/series/([a-z0-9]{26})(?=[/?#]|$)",
    }
    found = {}
    for provider, pattern in patterns.items():
        ids = {canonical_id(provider, match[1]) for url in values if (match := re.match(pattern, url, re.I))}
        if len(ids) == 1:
            value = ids.pop()
            if provider == "mangaupdates":
                value = str(int(value, 36))
            found[provider] = value
    return found


def malsync_candidates(payload):
    source_names = {"mangadex": "mangadex", "manganato": "manganato", "weebcentral": "weebcentral",
                    "comick": "comick", "comix": "comix"}
    result = {}
    for name, entries in (payload.get("Sites") or {}).items():
        source = source_names.get(name.lower())
        if not source or not isinstance(entries, dict):
            continue
        result[source] = [{"id": str(identifier), "url": row.get("url")} for identifier, row in entries.items()
                          if isinstance(row, dict)]
    return result


class Enrichment:
    def __init__(self, api, data, overrides, read_json, write_json):
        self.api, self.data, self.overrides = api, data, overrides
        self.malsync_error = None
        self.read_json, self.write_json = read_json, write_json

    def detail(self, provider, identifier):
        if not re.fullmatch(r"[A-Za-z0-9]+", identifier):
            raise ValueError(f"Invalid {provider} ID: {identifier}")
        path = self.data / "metadata" / "providers" / provider / f"{identifier}.json"
        record = self.read_json(path, None)
        if record is None:
            record = self.api.record(provider, identifier)
            if record:
                self.write_json(path, record)
        return record

    def search(self, provider, title):
        # Cache candidate summaries separately from full records and share them across both catalogs.
        result = {}
        queries = {normal(name): clean_title(name) for name in reversed(title["names"])}
        for query in list(reversed(queries.values()))[:3]:
            if not query:
                continue
            key = hashlib.sha256(query.encode()).hexdigest()
            path = self.data / "metadata" / "search" / provider / key[:2] / f"{key}.json"
            items = self.read_json(path, None)
            if items is None:
                items = [summary(provider, row) for row in self.api.search(provider, query)]
                self.write_json(path, items)
            result.update((item["id"], item) for item in items)
        return select(title, result.values())

    def reading_candidates(self, title, result, mal):
        if not mal or not str(mal).isdecimal():
            return {}, None
        path = self.data / "metadata" / "malsync" / f"{mal}.json"
        candidates = self.read_json(path, None)
        if candidates is None:
            if self.malsync_error:
                return {}, self.malsync_error
            try:
                payload = self.api.request(f"https://api.malsync.moe/mal/manga/{mal}", missing=True)
            except (OSError, ValueError, RuntimeError) as error:
                self.malsync_error = str(error)
                print(f"MALSync unavailable for this run: {error}", flush=True)
                return {}, self.malsync_error
            candidates = malsync_candidates(payload or {})
            self.write_json(path, candidates)
        authors = [title.get("authors")] + [
            provider["metadata"].get("authors") for provider in result.values() if provider.get("metadata")
        ]
        evidence_title = {**title, "authors": authors}
        for source, options in candidates.items():
            if source in result or source not in READING_SOURCES:
                continue
            corroborated = set()
            for option in options:
                identifier = option["id"]
                if not re.fullmatch(r"[A-Za-z0-9_.-]+", identifier) or identifier in {".", ".."}:
                    continue
                identifier = canonical_id(source, identifier)
                target = self.read_json(self.data / source / "titles" / identifier[:2] / f"{identifier}.json", {})
                if not target.get("title"):
                    continue
                evidence = signals(evidence_title, {"id": identifier, "title": target["title"],
                                   "aliases": names(target.get("alternateTitles")), "type": target.get("type"),
                                   "year": target.get("year"), "authors": target.get("author")})
                if evidence["title"] and evidence["author"] and not evidence["format_conflict"] and not evidence["year_conflict"]:
                    corroborated.add(target["id"])
            if len(corroborated) == 1:
                result[source] = {"status": "linked", "id": corroborated.pop(), "method": "malsync_corroborated"}
        return candidates, None

    def map(self, title):
        local_key = f"{title['source']}:{title['id']}"
        links = {key: (canonical_id(key, value), "catalog_link") for key, value in title["links"].items()}
        links.update({key: (canonical_id(key, value), "override") for key, value in self.overrides.get(local_key, {}).items()})
        conflicts = []
        if "mangabaka" not in links:
            reverse = {}
            for provider in ("anilist", "kitsu", "mangaupdates"):
                if provider in links and (identifier := self.api.baka_crosswalk(provider, links[provider][0])):
                    reverse[provider] = identifier
            if len(set(reverse.values())) > 1:
                conflicts.append({"provider": "mangabaka", "reverse_ids": reverse})
            elif reverse:
                provider, identifier = next(iter(reverse.items()))
                links["mangabaka"] = (identifier, f"{provider}_crosswalk")
        result = {}
        for provider in PROVIDERS:
            if provider == "mangabaka" and conflicts:
                result[provider] = {"status": "conflict", "reason": "provider_ids_disagree"}
                continue
            known = links.get(provider)
            match = ({"status": "matched", "id": known[0], "method": known[1]}
                     if known else self.search(provider, title))
            result[provider] = match
            if match["status"] != "matched":
                continue
            record = self.detail(provider, match["id"])
            if record is None:
                match["status"] = "unavailable"
                continue
            metadata = summary(provider, record)
            evidence = signals(title, metadata)
            if match["method"] != "override" and (
                evidence["format_conflict"] or evidence["year_conflict"] or
                not (evidence["title"] or evidence["author"])
            ):
                match.update(status="review", reason="provider_record_differs", evidence=evidence,
                             candidate=metadata)
                continue
            match["metadata"] = metadata
            if provider != "mangabaka":
                continue
            projected = {}
            for key, source_key in (("anilist", "anilist"), ("kitsu", "kitsu"), ("mangaupdates", "manga_updates"),
                                    ("myanimelist", "my_anime_list")):
                identifier = ((record.get("source") or {}).get(source_key) or {}).get("id")
                if identifier is not None:
                    if key == "mangaupdates" and isinstance(identifier, str):
                        identifier = int(identifier, 36)
                    projected[key] = str(identifier)
            differences = [
                {"provider": key, "catalog_id": links[key][0], "mangabaka_id": identifier}
                for key, identifier in projected.items() if key in links and links[key][0] != identifier
            ]
            if differences:
                conflicts.extend(differences)
                match.update(status="conflict", reason="provider_ids_disagree")
                continue
            for key, identifier in projected.items():
                links.setdefault(key, (identifier, "mangabaka_crosswalk"))
        ani = links.get("anilist")
        result["anilist"] = ({"status": "linked", "id": ani[0], "method": ani[1],
                              "url": f"https://anilist.co/manga/{ani[0]}"} if ani else {"status": "unmatched"})
        links.setdefault(title["source"], (canonical_id(title["source"], title["id"]), "native_source"))
        for provider in ("myanimelist", *READING_SOURCES):
            if provider in links:
                identifier, method = links[provider]
                result[provider] = {"status": "linked", "id": identifier, "method": method}
        candidates, candidate_error = self.reading_candidates(title, result, links.get("myanimelist", (None,))[0]) if not conflicts else ({}, None)
        return {"match_version": MATCH_VERSION,
                "title": {key: title[key] for key in ("source", "id", "url", "names", "type", "year")},
                "providers": result, "reading_candidates": candidates, "reading_candidates_error": candidate_error,
                "conflicts": conflicts, "attribution": ATTRIBUTION}
