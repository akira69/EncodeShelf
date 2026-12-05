import pytest
from encodeshelf.config import load_config
from encodeshelf.store import Store

def make_site(tmp_path):
    for name in ["movies", "staging", "scratch", "preview", "recovery", "state"]:
        (tmp_path / name).mkdir()
    (tmp_path / "password").write_text("fixture-only-passphrase")
    roles = ("staging", "scratch", "preview", "recovery")
    config = [f'origin="http://testserver"\ndatabase="{tmp_path}/state/db"\npassword_file="{tmp_path}/password"',
              f'[roots.movie]\npath="{tmp_path}/movies"\nkind="movies"\nallow_replace=true\nmount_marker=".encodeshelf-location"']
    for role in roles:
        (tmp_path / role / ".encodeshelf-location").write_text(role)
        config.append(f'[locations.{role}]\npath="{tmp_path}/{role}"\nlabel="{role}"\nroles=["{role}"]\nmount_marker=".encodeshelf-location"\nreport_file="{tmp_path}/staging/capacity.json"\nworker_id="fixture"\nworker_path="/{role}"\nvolume_id="{role}"')
    config.append("[selections]\n" + "\n".join(f'{role}="{role}"' for role in roles))
    (tmp_path / "movies/.encodeshelf-location").write_text("movie")
    path = tmp_path / "config.toml"
    path.write_text("\n".join(config))
    settings = load_config(path)
    return settings, Store(settings.database)




@pytest.fixture
def site(tmp_path):
    return make_site(tmp_path)
