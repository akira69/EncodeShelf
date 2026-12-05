from urllib.parse import quote


def records(get, kind):
    start = 0
    while True:
        page = get("Items", {"Recursive":"true","IncludeItemTypes":"Movie" if kind=="movies" else "Episode",
            "Fields":"Path,MediaSources,ProviderIds","StartIndex":start,"Limit":100})
        rows = page["Items"]
        for row in rows:
            key = str(row["Id"])
            sources = row.get("MediaSources") or [{"Path":row.get("Path")}]
            for source in sources:
                art = None
                if tag := (row.get("ImageTags") or {}).get("Primary"):
                    art = f"Items/{quote(key,safe='')}/Images/Primary?tag={quote(str(tag),safe='')}&maxWidth=480"
                yield source.get("Path"), dict(provider_item_id=key,title=row.get("Name"),
                    year=row.get("ProductionYear"),show=row.get("SeriesName"),season=row.get("ParentIndexNumber"),
                    episode=row.get("IndexNumber"),edition=row.get("EditionTitle"),art_route=art,
                    ids={k.lower():str(v) for k,v in (row.get("ProviderIds") or {}).items()
                         if v and k.lower() in {"imdb","tmdb"}})
        start += len(rows)
        if not rows or start >= page.get("TotalRecordCount", start + int(len(rows)==100)):
            return
