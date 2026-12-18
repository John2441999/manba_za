"""Import an existing MangaBall_Local checkpoint and records into Scrapy Cloud."""
import argparse
import getpass
import json
import os
from pathlib import Path

from mangaball_zyte.spiders.mangaball import valid_id
from mangaball_zyte.storage import Storage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project_id", type=int)
    parser.add_argument("data", type=Path, help="MangaBall_Local/data directory")
    args = parser.parse_args()
    catalog = json.loads((args.data / "catalog.json").read_text(encoding="utf-8"))
    scan = catalog.get("api_scan", {})
    if not scan:
        raise SystemExit("Local dataset does not have an API checkpoint")
    if not os.environ.get("SH_APIKEY") and not os.environ.get("SHUB_APIKEY"):
        os.environ["SH_APIKEY"] = getpass.getpass("Scrapy Cloud API key: ")
    store = Storage(args.project_id)
    existing = store.get("state", "catalog")
    titles, details, chapters, pages = [], [], [], []

    def flush():
        for name, batch in (("catalog", titles), ("details", details), ("chapters", chapters), ("pages", pages)):
            store.batch(name, batch)
            batch.clear()

    index = dict(catalog["titles"])
    genre_path = args.data / "genre-catalog.json"
    if genre_path.exists():
        index.update(json.loads(genre_path.read_text(encoding="utf-8")).get("titles", {}))
    for count, (identifier, url) in enumerate(index.items(), 1):
        if not valid_id(identifier):
            raise ValueError(f"Invalid local title ID {identifier}")
        path = args.data / "titles" / identifier[:2] / f"{identifier}.json"
        record = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        titles.append({"_key": identifier, "id": identifier, "url": url, "details": record.get("details", {})})
        if record.get("html_generation") is not None:
            details.append({"_key": identifier, "id": identifier, "url": url, "metadata": record.get("metadata", {}),
                            "details": record.get("details", {}), "status": record.get("status", "available")})
        for chapter_id, chapter in record.get("chapters", {}).items():
            if not valid_id(chapter_id):
                raise ValueError(f"Invalid local chapter ID {chapter_id}")
            key = f"{identifier}:{chapter_id}"
            chapters.append({"_key": key, "title_id": identifier, "id": chapter_id, "url": chapter["url"],
                             "details": chapter.get("details", {}), "sources": chapter.get("sources", [])})
            if chapter.get("status") == "done":
                pages.append({**chapter, "_key": key, "id": chapter_id, "title_id": identifier})
        if count % 100 == 0:
            flush()
            print(f"Imported {count}/{len(index)} titles", flush=True)
    flush()
    if not existing or existing.get("next_page", 1) < scan.get("next_page", 1):
        store.put("state", "catalog", {key: scan[key] for key in ("next_page", "complete", "reported_total", "total_pages") if key in scan})
    print(f"Imported {len(index)} title IDs; cloud checkpoint: {store.get('state', 'catalog')}")


if __name__ == "__main__":
    main()
