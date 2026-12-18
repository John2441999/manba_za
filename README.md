# MangaBall on Zyte Scrapy Cloud

Scrapy project for the MangaBall catalog, title metadata, chapter releases, reader page URLs and conservative provider matching. Collection records and checkpoints are saved across jobs. The default stage is a short connectivity probe.

## First-time deployment using GitHub

1. Sign in to [Zyte](https://app.zyte.com/) using the account with the GitHub Student Developer Pack benefit.
2. Create a Scrapy Cloud project named `MangaBall` in that organization (the dashboard URL contains its numeric project ID).
3. Open the project's **Code & Deploys** page, then **Repository** and **Connect to GitHub**. Authorize the account `John2441999` and select `John2441999/manba_za`.
4. Select the `main` branch, enable auto-deploy if desired, and click **Deploy Branch**. Wait for the deployment to succeed.
5. Open **Jobs**, click **Run**, select the `mangaball` spider and run it with the default `stage=probe` argument. This makes four MangaBall requests, validates the responses and tests project collection access. Open the job's **Items** and **Logs** tabs to inspect the results. Each endpoint should report `ok: true` and HTTP 200. A 403 is a hosted access failure and needs investigation before proceeding.

[Official GitHub deployment instructions](https://support.zyte.com/support/solutions/articles/22000201935-deploying-a-project-from-a-github-repository)

## Build the database

When the probe passes, start a new job with the arguments below. In the Run dialog, add `stage` and `limit` as spider arguments. First test with `stage=catalog`, `limit=2`. Then run a new job with `limit=0` for unlimited collection. The default `refresh=0` resumes durable checkpoints.

| Stage | Collected data |
| --- | --- |
| `probe` | Connectivity and collection storage test |
| `catalog` | Native title IDs, public URLs, API metadata, recent releases and API page checkpoint |
| `details` | Public title HTML metadata and chapter references |
| `chapters` | Chapter listing API, translations and release IDs |
| `pages` | Ordered reader page URLs and exposed external source references |
| `metadata` | MangaBaka, Kitsu and MangaUpdates mappings, cached provider responses and available AniList links |

Run the full stages in the displayed order, one at a time on the student unit. Each stage stores its own progress after the corresponding records have been written. A failed request pauses that stage at the current page or ID. Run the same stage again to resume. `limit` counts catalog pages or records, with the default `0` meaning unlimited. `refresh=1` resets only the selected stage's checkpoint and is intended for a new update pass. Omit it when resuming. Catalog refresh can discover new IDs before a prior stage's cursor, so rerun downstream stages with `refresh=1` after a completed catalog refresh. Native IDs deduplicate reprocessed records.

The API is the primary catalog and chapter source. Public HTML is used for title details. If the cloud network cannot access those endpoints, the probe and job logs report the access error. Hosted reachability must be confirmed before starting a large run.

## Transfer existing local progress

For a fresh cloud project, first finish the probe and pause your local scraper at a saved checkpoint. From the Git checkout, install the dependencies and use the importer. Replace `123456` with the numeric Zyte project ID.

```powershell
python -m pip install -r requirements.txt scrapy
python import_local.py 123456 ../MangaBall_Local/data
```

The importer prompts for the Scrapy Cloud API key in the terminal and does not save the key in the repository. It writes title/chapter records in batches and advances the catalog checkpoint after all writes succeed. You may rerun it after an interruption. It preserves a more advanced cloud catalog checkpoint. Run `stage=catalog` with `refresh=0` afterward. Avoid running cloud collection jobs during an import.

## Storage and export

Regular (non-expiring cache type) Zyte Collections store the accumulated database. The crawler uses the job's built-in project credentials. There is no API key to configure in the deployed spider. Job Items contain compact progress records and probe results. Full data can be retrieved via the [Collections API](https://docs.zyte.com/scrapy-cloud/reference/http/collections.html).

| Collection | Key |
| --- | --- |
| `mangaball_catalog` | Title ID |
| `mangaball_details` | Title ID |
| `mangaball_chapters` | Title ID and chapter ID |
| `mangaball_html_chapters` | Title ID and chapter ID |
| `mangaball_chapter_lists` | Title ID |
| `mangaball_pages` | Title ID and chapter ID |
| `mangaball_metadata` | Title ID |
| `mangaball_provider_cache` | Provider/cache key |
| `mangaball_state` | Stage name |
| `mangaball_rejected` | Catalog page and row |
| `mangaball_probe` | Endpoint name |

Chapter images are represented by URLs. Provider matching uses the MangaDB evidence rules, including format, year, author, title aliases and published IDs. Uncertain matches remain for review. AniList IDs are linked from other records, consistent with its bulk-collection restrictions. The student's 120-day job data retention applies to job exports. Maintain periodic database backups using the Collections API.

## Local test and alternative deployment

```powershell
python -m pip install -r requirements.txt scrapy shub
python -m unittest discover -s tests -v
python -m scrapy crawl mangaball -a stage=probe -O probe.jl
```

If GitHub connection is unavailable, use `shub login` in the terminal with your Scrapy Cloud API key and `shub deploy 123456` with the correct project ID. The key is distinct from a Zyte API key. The student plan includes one paid Scrapy Cloud unit. No paid Zyte API proxy service is configured by this project.
