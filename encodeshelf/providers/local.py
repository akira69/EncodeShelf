from pathlib import Path
import re
from xml.etree import ElementTree

from ..files import opened
from . import ART_LIMIT, cache_art


def read(path, limit):
    try:
        with opened(path) as f:
            data = f.read(limit+1)
        if len(data) <= limit:
            return data
    except (ValueError,OSError):
        pass
    return b""


def nfo(path):
    data = read(path, 512 * 1024)
    try:
        text = data.decode("utf-8-sig")
        if not text or "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper() or "\x00" in text:
            return None
        return ElementTree.fromstring(text)
    except (UnicodeDecodeError, ElementTree.ParseError):
        return None


def metadata(settings, root, rel):
    src = root.path / rel
    edition_match = re.search(r"\{edition-([^}]+)\}", rel.stem, re.I)
    stem = re.sub(r"\s*\{edition-[^}]+\}", "", rel.stem, flags=re.I)
    title_year = re.match(r"(.+?)\s*\((\d{4})\)", stem)
    result = dict(title=title_year[1].strip() if title_year else stem, year=int(title_year[2]) if title_year else None,
        show=None, season=None, episode=None, artwork_id=None, edition=edition_match[1] if edition_match else None,
        ids={}, provider="local", provider_item_id=None)
    if root.kind=="series":
        match = re.search(r"(.*?)\bS(\d{1,3})E(\d{1,4})\b(.*)",stem,re.I)
        result["show"] = rel.parts[0] if len(rel.parts)>1 else stem
        if match:
            result.update(show=match[1].strip(" ._-") or result["show"],season=int(match[2]),episode=int(match[3]),
                          title=match[4].strip(" ._-") or stem)
    xml = nfo(src.with_suffix(".nfo"))
    if xml is None and root.kind == "movies":
        xml = nfo(src.parent / "movie.nfo")
    if xml is not None:
        for tag, key in (("title","title"),("showtitle","show"),("edition","edition"),("editiontitle","edition"),
                         ("year","year"),("season","season"),("episode","episode")):
            value = (xml.findtext(tag) or "").strip()
            if value and key in {"year","season","episode"}:
                if value.isascii() and value.isdigit() and len(value)<=4:
                    result[key] = int(value)
            elif value:
                result[key] = value[:512]
        for item in xml.findall("uniqueid"):
            k=(item.get("type") or "").casefold()
            if k in {"imdb","tmdb"} and item.text:
                result["ids"][k]=item.text.strip()[:128]
        if imdb := xml.findtext("imdbid"):
            result["ids"].setdefault("imdb",imdb.strip()[:128])
    for name in (src.stem + "-thumb", src.stem + "-poster","poster","folder"):
        for suffix in (".jpg",".jpeg",".png",".webp"):
            if key := cache_art(settings,read(src.parent / (name+suffix),ART_LIMIT)):
                result["artwork_id"] = key
                return result
    return result
