import re
from urllib.parse import quote


def records(get, kind):
    for section in get("library/sections")["MediaContainer"].get("Directory", []):
        if section.get("type") != ("movie" if kind=="movies" else "show"):
            continue
        route = "library/sections/" + quote(str(section["key"]), safe="") + "/all"
        start = 0
        while True:
            page = get(route, {"type":"1" if kind=="movies" else "4","includeGuids":"1",
                "X-Plex-Container-Start":start,"X-Plex-Container-Size":100})["MediaContainer"]
            rows = page.get("Metadata", [])
            for row in rows:
                ids = {}
                for guid in row.get("Guid", []):
                    issuer, _, value = str(guid.get("id", "")).partition("://")
                    if issuer in {"imdb","tmdb"} and value:
                        ids[issuer] = value
                thumb = row.get("thumb") or ""
                art = thumb.lstrip("/") if re.fullmatch(r"/library/metadata/[\w-]+/thumb(?:/\d+)?", thumb) else None
                item = dict(provider_item_id=str(row["ratingKey"]),title=row.get("title"),year=row.get("year"),
                    ids=ids,edition=row.get("editionTitle"),show=row.get("grandparentTitle"),
                    season=row.get("parentIndex"),episode=row.get("index"),art_route=art)
                for medium in row.get("Media", []):
                    for part in medium.get("Part", []):
                        yield part.get("file"), item
            start += len(rows)
            if not rows or start >= page.get("totalSize", start + int(len(rows)==100)):
                break
