"""Exercise the actual HTTP app, worker, Tdarr and browser-compatible output."""
import argparse
import hashlib
import time
from pathlib import Path

import httpx


def run(base,origin,kind,action,retry_job=None,preset=None,audio="all"):
    if not (base/"media/Movies/Fixture Film (2026)").is_dir():
        raise ValueError("Requires the generated media fixture")
    if action=="recover":
        from tdarr.crash_probe import inject, inspect_and_resume
    with httpx.Client(base_url=origin,headers={"Origin":origin},timeout=90,trust_env=False) as c:
        def post(path,body):
            r=c.post("/api/"+path,json=body)
            r.raise_for_status()
            return r.json() if r.content else None
        post("session",{"password":(base/"app-state/password").read_text()})
        post("library/scan",{})
        files=c.get("/api/library").raise_for_status().json()["items"]
        file=next(f for f in files if f["root_id"]==kind and
                  (action!="recover" or Path(f["path"]).suffix==".mkv"))
        local=Path(file["path"])
        if not local.is_relative_to(base/"media") or not local.is_file():
            raise ValueError("Fixture path mismatch")
        original=hashlib.sha256(local.read_bytes()).hexdigest()
        profile_id = preset or ("mp4" if action=="recover" else "preserve")
        plan=post("encode-plans",{"file_id":file["id"],"profile_id":profile_id,"audio_policy":audio})
        assert plan["eligible"],plan["reason"]
        job=(post(f"jobs/{retry_job}/retry-encode",{}) if retry_job else post("jobs",{"plan_id":plan["id"]}))
        assert job["file_id"]==file["id"] and job["profile_id"]==profile_id
        path=f"jobs/{job['id']}"
        last=None
        for _ in range(180):
            job=c.get("/api/"+path).raise_for_status().json()
            now=(job["state"],job.get("reason"))
            if now!=last:
                print(job["id"],*now,flush=True)
                last=now
            if job["state"]=="ready":
                break
            assert job["state"] not in ("failed","no_savings"),job.get("reason")
            time.sleep(2)
        assert job["state"]=="ready"
        assert job["candidate_metrics"]["video_codec"] == plan["profile"].get("encoding", {}).get("codec", "hevc")
        assert hashlib.sha256(local.read_bytes()).hexdigest()==original
        pair=post(path+"/comparison",{"revision":job["revision"],"mode":"preview"})
        for key in ["original_url","converted_url"]:
            r=c.get(pair[key],headers={"Range":"bytes=0-31"})
            assert r.status_code==206 and b"ftyp" in r.content
        print("Paired comparison served",pair["start_seconds"],pair["end_seconds"],flush=True)
        candidate=hashlib.sha256(Path(job["candidate_path"]).read_bytes()).hexdigest()
        if action in ("replace","recover"):
            confirm=post(path+"/replacement-plan",{"revision":job["revision"]})
            assert confirm["source"]==str(local)
            if audio=="english":
                assert confirm["audio_summary"]==plan["profile"]["audio_summary"]
            if action=="recover":
                assert confirm["destination"]==str(local.with_suffix(".mp4")) and local.suffix==".mkv"
                inject(base,origin)
                inspect_and_resume(base,origin,c,job,original,candidate,confirm["confirmation_id"])
            else:
                result=post(path+"/replace",{"confirmation_id":confirm["confirmation_id"]})
                assert result["state"]=="complete" and result["phase"]=="cleanup_complete",result
                destination=local.with_suffix(plan["target_extension"])
                assert confirm["destination"]==str(destination)
                assert hashlib.sha256(destination.read_bytes()).hexdigest()==candidate
                assert destination==local or not local.exists()
        else:
            assert post(path+"/discard",{})["state"]=="discarded"
            assert hashlib.sha256(local.read_bytes()).hexdigest()==original
        print("Verified",action,"report",job.get("report_id"),"original",job["original"][2],original,
              "converted",job["candidate"][2],candidate,flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("root",type=Path)
    p.add_argument("--origin",default="http://127.0.0.1:18267")
    p.add_argument("--kind",choices=["movies","shows"],default="movies")
    p.add_argument("--action",choices=["replace","discard","recover"],default="replace")
    p.add_argument("--retry-job")
    p.add_argument("--audio", choices=["all", "english"], default="all")
    p.add_argument("--preset", help="Use a playback preset ID, for example plex-hd or uhd60")
    a=p.parse_args()
    if a.action=="recover" and a.preset:
        p.error("The recovery scenario uses its own extension-changing MP4 preset")
    run(a.root.resolve(),a.origin,a.kind,a.action,a.retry_job,a.preset,a.audio)
