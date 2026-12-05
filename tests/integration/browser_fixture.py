"""Disposable browser acceptance server. Every media and storage path is temporary."""
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time

import uvicorn
from encodeshelf.api import create_app
from encodeshelf.catalog import scan_root, list_files
from encodeshelf.files import fingerprint
from encodeshelf.config import Service
from tests.conftest import make_site
from tests.test_previews import ready_fixture


def frame_clock(root, exchange):
    source = root / "Frame clock (2026).mkv"
    # Eight black/white stripes embed the source frame number across the center scanline.
    luma = "if(between(Y/H,0.4,0.6),if(bitand(N,pow(2,floor(8*X/W))),220,30),lum(X,Y))"
    subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","testsrc2=s=160x144:r=6:d=30",
                    "-vf",f"geq=lum='{luma}':cb='cb(X,Y)':cr='cr(X,Y)'",
                    "-c:v","libx264","-threads","2","-qp","0","-output_ts_offset","4",str(source)],check=True)
    staged = exchange / "frame-clock-input.mkv"
    candidate = exchange / "frame-clock-result.mkv"
    shutil.copyfile(source, staged)
    subprocess.run(["ffmpeg","-v","error","-i",str(staged),"-c:v","libx265","-x265-params",
                    "pools=1:frame-threads=1:log-level=error","-output_ts_offset","9",str(candidate)],check=True)
    for file, expected in ((source,4),(candidate,9)):
        start = subprocess.check_output(["ffprobe","-v","error","-show_entries","format=start_time",
                                         "-of","csv=p=0",str(file)])
        assert float(start) == expected
    return source,staged,candidate


def serve():
    with tempfile.TemporaryDirectory(prefix="encodeshelf-browser-") as folder:
        root = Path(folder)
        settings, store = make_site(root)
        archive = root / "archive"
        archive.mkdir()
        (archive / ".encodeshelf-location").write_text("archive")
        media = replace(settings.roots["movie"], path=archive)
        locations = dict(settings.locations)
        locations["staging"] = replace(locations["staging"], roles=("preview", "staging"), label="Exchange")
        locations["scratch"] = replace(locations["scratch"], label="Worker SSD")
        series = root / "series"
        series.mkdir()
        (series / ".encodeshelf-location").write_text("series")
        series_root = replace(media, path=series, kind="series")
        settings = replace(settings, origin="http://127.0.0.1:19791", locations=locations,
                           roots={**settings.roots, "archive": media, "series": series_root},
                           services={"tdarr": Service("http://fixture.invalid", "", {}, "isolated")})
        source, staged, candidate = ready_fixture(settings, store)
        clock_source, clock_staged, clock_candidate = frame_clock(source.parent,staged.parent)
        playable = source.with_name("Browser codec pair.m4v")
        subprocess.run(["ffmpeg","-v","error","-i",str(clock_source),"-c","copy","-f","mp4",str(playable)],check=True)
        playable_input = staged.parent / "browser-original.m4v"
        playable_output = staged.parent / "browser-converted.m4v"
        shutil.copyfile(playable, playable_input)
        shutil.copyfile(playable, playable_output)
        for movie in [source, archive / source.name]:
            if movie != source:
                shutil.copyfile(source, movie)
                os.link(movie, root / "retained.mkv")
            movie.with_suffix(".nfo").write_text(
                "<movie><title>Evening Reel</title><year>2024</year><uniqueid type='imdb'>tt9000001</uniqueid></movie>"
            )
            poster = movie.with_name(movie.stem + "-poster.jpg")
            subprocess.run(["ffmpeg", "-v", "error", "-i", str(movie), "-frames:v", "1",
                            "-vf", "crop=100:136,scale=96:144", "-threads", "1", str(poster)], check=True)
        episode = series / "Daylight" / "Season 01" / "Daylight S01E01.mkv"
        episode.parent.mkdir(parents=True)
        shutil.copyfile(source, episode)
        episode.with_suffix(".nfo").write_text(
            "<episodedetails><title>First Light</title><showtitle>Daylight</showtitle>"
            "<season>1</season><episode>1</episode></episodedetails>"
        )
        for title in ("Mirror Lake", "North Window"):
            shutil.copyfile(source, source.with_name(title + " (2025).mkv"))
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(source), "-f", "lavfi", "-i", "sine=d=1",
                        "-map", "0:v:0", "-map", "1:a", "-map", "1:a", "-map", "1:a", "-map", "1:a",
                        "-c:v", "copy", "-c:a", "aac", "-metadata:s:a:0", "language=eng",
                        "-metadata:s:a:1", "language=spa", "-metadata:s:a:2", "language=eng",
                        "-metadata:s:a:2", "title=Director commentary", "-disposition:a:0", "default",
                        str(source.with_name("Language study.mkv"))], check=True)
        for root_id in settings.roots:
            scan_root(settings, store, root_id)
        files = list_files(settings, store)["items"]
        with store.transaction() as db:
            example = json.loads(db.execute("SELECT details FROM jobs WHERE id='test-job'").fetchone()[0])
            film = next(f for f in files if f["path"] == str(clock_source))
            clock = {**example, "root_id":"movie", "title":"Frame clock", "path":str(clock_source),
                     "staged_path":str(clock_staged), "candidate_path":str(clock_candidate),
                     "original":fingerprint(clock_source), "staged_identity":fingerprint(clock_staged),
                     "candidate":fingerprint(clock_candidate)}
            db.execute("INSERT INTO jobs(id,file_id,state,details) VALUES('frame-clock',?,'ready',?)",
                       (film["id"],json.dumps(clock)))
            playable_file = next(f for f in files if f["path"]==str(playable))
            playable_job = {**example, "root_id":"movie", "title":"Browser codec pair", "path":str(playable),
                            "staged_path":str(playable_input), "candidate_path":str(playable_output),
                            "original":fingerprint(playable), "staged_identity":fingerprint(playable_input),
                            "candidate":fingerprint(playable_output), "original_metrics":{"video_codec":"h264"},
                            "candidate_metrics":{"video_codec":"h264"}}
            db.execute("INSERT INTO jobs(id,file_id,state,details) VALUES('browser-codecs',?,'ready',?)",
                       (playable_file["id"],json.dumps(playable_job)))
            for title in ("Evening Reel", "Mirror Lake", "North Window"):
                film = next(f for f in files if f["title"] == title and f["root_id"] == "movie")
                base = {**example, "root_id": "movie", "title": title, "original_metrics": {
                    k: film.get(k) for k in ("width","height","video_codec","video_bitrate","duration","audio_codecs","fps")
                }, "artwork_id": film.get("artwork_id")}
                if title == "Evening Reel":
                    db.execute("UPDATE jobs SET details=? WHERE id='test-job'", (json.dumps(base),))
                    continue
                job_id = title.lower().replace(" ", "-")
                work = staged.parent / job_id
                work.mkdir()
                input_copy, output_copy = work / "input.mkv", work / "result.mkv"
                shutil.copyfile(staged, input_copy)
                shutil.copyfile(candidate, output_copy)
                base.update(path=film["path"], staged_path=str(input_copy), candidate_path=str(output_copy),
                            original=fingerprint(Path(film["path"])), staged_identity=fingerprint(input_copy),
                            candidate=fingerprint(output_copy))
                db.execute("INSERT INTO jobs(id,file_id,state,details) VALUES(?,?,'ready',?)",
                           (job_id,film["id"],json.dumps(base)))

        report = settings.locations["scratch"].report_file
        def refresh_capacity():
            while True:
                work = report.with_suffix(".tmp")
                work.write_text(json.dumps(dict(time=time.time(), worker_id="fixture", volume_id="scratch",
                    worker_path="/scratch", exchanges={"/staging": "staging"}, free_bytes=30 * 2**30)))
                work.replace(report)
                time.sleep(8)
        threading.Thread(target=refresh_capacity, daemon=True).start()

        app = create_app(settings, run_worker=False)
        uvicorn.run(app, host="127.0.0.1", port=19792, log_level="warning")


if __name__ == "__main__":
    serve()
