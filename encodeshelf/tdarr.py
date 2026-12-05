"""Tdarr v2 adapter for the isolated exchange library."""
import httpx


def matching_rows(rows, table, library, alias, after=-1):
    field = "file" if table == "jobs" else "_id"
    exact = [r for r in rows if r.get(field) == alias and
             (r.get("DB") or r.get("originalLibraryFile", {}).get("DB")) == library]
    if table in {"jobs", "staged"}:
        exact = [r for r in exact if r.get("job", {}).get("type") == "transcode"
                 and r["job"].get("start", 0) > after]
        exact.sort(key=lambda r: r["job"]["start"], reverse=True)
    return exact


class Client:
    def __init__(self, service):
        self.service = service

    def call(self, endpoint, data):
        response = httpx.post(f"{self.service.url}/api/v2/{endpoint}", json={"data": data},
                              headers={"x-api-key": self.service.token}, timeout=8)
        response.raise_for_status()
        if endpoint.startswith("client/"):
            value = response.json()
            if not isinstance(value, dict) or not isinstance(value.get("array"), list):
                raise ValueError("Invalid Tdarr table response")
            return value["array"]

    def rows(self, table, library, alias, after=-1, status_table=None):
        rows = self.call("client/" + table, {
            "start": 0, "pageSize": 50,
            "filters": [{"id": "file" if table == "jobs" else "_id", "value": alias}],
            "sorts": [{"id": "start", "desc": True}] if table == "jobs" else [],
            "opts": {"table": status_table} if status_table else {}})
        return matching_rows(rows, table, library, alias, after)

    def scan(self, library, alias):
        self.call("scan-files", {"scanConfig": {"dbID": library, "arrayOrPath": [alias],
                                                "mode": "scanFolderWatcher"}})

    def accept(self, row):
        self.call("transcode-user-verdict", {"obj": row, "verdict": "accept"})

    def retry(self, alias):
        self.call("bulk-update-files", {"fileIds": [alias], "updatedObj": {"TranscodeDecisionMaker": "Queued"}})
