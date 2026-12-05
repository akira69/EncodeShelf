"""Generate a synthetic installation next to the disposable Tdarr fixture."""
import argparse
from pathlib import Path
import secrets


def create(base,origin,api):
    if not (base/"exchange/.encodeshelf-location").is_file() or not (base/"media/Movies/Fixture Film (2026)").is_dir():
        raise ValueError("This command requires the generated EncodeShelf movie fixture")
    state=base/"app-state"
    state.mkdir(mode=0o700,exist_ok=True)
    secret=state/"password"
    if not secret.exists():
        secret.write_text(secrets.token_urlsafe(32))
        secret.chmod(0o600)
    config=[f'origin="{origin}"\ndatabase="{state}/library.db"\npassword_file="{secret}"']
    for key,folder,kind in [("movies","Movies","movies"),("shows","Shows","series")]:
        path=base/"media"/folder
        (path/".encodeshelf-location").write_text(key)
        config.append(f'[roots.{key}]\nkind="{kind}"\npath="{path}"\nmount_marker=".encodeshelf-location"\nallow_replace=true')
    for role,folder,worker_path in [("staging","exchange","/exchange"),("scratch","scratch","/cache"),
                                    ("preview","preview",""),("recovery","recovery","")]:
        path=base/folder
        path.mkdir(exist_ok=True)
        marker=path/".encodeshelf-location"
        if not marker.exists():
            marker.write_text(role)
        config.append(f'[locations.{role}]\npath="{path}"\nroles=["{role}"]\nmount_marker=".encodeshelf-location"')
        if worker_path:
            config.append(f'worker_path="{worker_path}"\nworker_id="encodeshelf-fixture-node"\nvolume_id="{role}"')
        if role=="scratch":
            config.append(f'report_file="{base}/exchange/capacity.json"')
    config.append('[selections]\nstaging="staging"\nscratch="scratch"\npreview="preview"\nrecovery="recovery"')
    config.append(f'[services.tdarr]\nurl="{api}"\nlibrary_id="encodeshelf-fixture"')
    target=state/"config.toml"
    target.write_text("\n".join(config)+"\n")
    return target


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("root",type=Path)
    p.add_argument("--origin",default="http://127.0.0.1:18267")
    p.add_argument("--tdarr",default="http://127.0.0.1:18266")
    args=p.parse_args()
    print(create(args.root.resolve(),args.origin,args.tdarr))
