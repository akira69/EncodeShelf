"""Configure the dedicated synthetic library on the loopback Compose fixture."""

import json
import os
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

API = f'http://127.0.0.1:{int(os.environ.get("FIXTURE_API_PORT", "18266"))}/api/v2/'
LIBRARY = "encodeshelf-fixture"
NODE = "encodeshelf-fixture-node"
PLUGIN = "Tdarr_Plugin_encodeshelf_HEVC"
http = build_opener(ProxyHandler({}))


def request(endpoint, data=None):
    body = json.dumps(data).encode() if data is not None else None
    req = Request(API + endpoint, data=body, headers={"Content-Type": "application/json"})
    with http.open(req, timeout=10) as response:
        payload = response.read()
        return json.loads(payload) if "application/json" in response.headers.get("Content-Type", "") else payload.decode()


def crud(collection, mode, **fields):
    return request("cruddb", {"data": {"collection": collection, "mode": mode, **fields}})


def main():
    for _ in range(60):
        try:
            nodes = request("get-nodes")
            if any(node["nodeName"] == NODE for node in nodes.values()):
                break
        except (URLError, ConnectionError):
            pass
        time.sleep(2)
    else:
        raise SystemExit("The synthetic worker did not register within two minutes.")

    libraries = crud("LibrarySettingsJSONDB", "getAll")
    if any(lib["_id"] != LIBRARY for lib in libraries) or len(nodes) != 1:
        raise SystemExit("Expected a fixture with one worker and only its dedicated library.")

    library = dict(
        _id=LIBRARY, name="EncodeShelf synthetic fixtures", priority=0, createdAt=int(time.time()*1000),
        folder="/exchange/input", output="/exchange/output", cache="/cache/tdarr",
        folderToFolderConversion=True, folderToFolderConversionDeleteSource=False,
        folderToFolderRecordHistory=True, copyIfConditionsMet=False, container=".mkv",
        containerFilter="mkv,mp4", foldersToIgnore="", foldersToIgnoreCaseInsensitive=False,
        folderWatching=False, scheduledScanFindNew=False, scanOnStart=False, scanButtons=True,
        folderWatchScanInterval=30, scannerThreadCount=1, processLibrary=True,
        processTranscodes=True, processHealthChecks=False, holdNewFiles=False,
        processPluginsSequentially=True, filterResolutionsSkip="", filterCodecsSkip="",
        filterContainersSkip="", filterHardlinked=False, exifToolScan=False, mediaInfoScan=False,
        decisionMaker={"settingsPlugin": True, "settingsFlows": False, "settingsVideo": False,
                       "settingsAudio": False},
        pluginIDs=[{"_id": "encodeshelf", "id": PLUGIN, "source": "Local", "priority": 0,
                    "checked": True, "InputsDB": {}}],
        schedule=[{"_id": f"{day}:{hour:02}-{(hour + 1) % 24:02}", "checked": True}
                  for day in ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
                  for hour in range(24)],
    )
    crud("SettingsGlobalJSONDB", "update", docID="globalsettings",
         obj={"autoAcceptTranscodes": False, "autoUpdateServer": False,
              "autoUpdateNodes": False, "pluginAutoUpdate": False})
    crud("LibrarySettingsJSONDB", "update" if libraries else "insert", docID=LIBRARY, obj=library)
    observed = crud("LibrarySettingsJSONDB", "getById", docID=LIBRARY)
    for key in ("folder", "cache", "output", "pluginIDs", "folderWatching", "processTranscodes"):
        if observed[key] != library[key]:
            raise RuntimeError(f"Tdarr did not apply library setting {key}")
    request("sync-plugins", {})
    print(f'{request("status")["version"]} · {LIBRARY} · {NODE} ({next(iter(nodes))})')


if __name__ == "__main__":
    main()
