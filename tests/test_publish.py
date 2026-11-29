import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "publish.sh"
DEST = "host:/srv/podcast/abc/"

FAKE_RSYNC = """#!/bin/bash
python3 -c 'import json,sys; print(json.dumps(sys.argv[1:]))' "$@" >> "$RSYNC_LOG"
[ -e "$RSYNC_FAIL" ] && exit 23
exit 0
"""


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    (home / ".config" / "articles2pod").mkdir(parents=True)
    (home / ".config" / "articles2pod" / "publish.env").write_text(f"PODCAST_DEST={DEST}\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    rsync = bin_dir / "rsync"
    rsync.write_text(FAKE_RSYNC)
    rsync.chmod(0o755)
    work = tmp_path / "work"
    for name in ("podcast", "other"):
        (work / name).mkdir(parents=True)
        for f in ("feed.xml", "a.mp3", "episodes.json"):
            (work / name / f).write_text("x")
    return {
        "home": home,
        "work": work,
        "log": tmp_path / "rsync.log",
        "fail": tmp_path / "fail",
        "env": {
            **os.environ,
            "HOME": str(home),
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "RSYNC_LOG": str(tmp_path / "rsync.log"),
            "RSYNC_FAIL": str(tmp_path / "fail"),
        },
    }


def run(e, *args):
    return subprocess.run(
        ["bash", str(SCRIPT), *args], cwd=e["work"], env=e["env"], capture_output=True, text=True
    )


def calls(e):
    if not e["log"].exists():
        return []
    return [json.loads(line) for line in e["log"].read_text().splitlines()]


@pytest.mark.parametrize("args,out", [((), "podcast"), (("other",), "other")])
def test_two_calls_feed_last(env, args, out):
    r = run(env, *args)
    assert r.returncode == 0, r.stderr
    assert calls(env) == [
        # only MP3s: a stray file in the output directory must not become public
        ["-a", "--mkpath", "--include", "*.mp3", "--exclude", "*", f"{out}/", DEST],
        ["-a", f"{out}/feed.xml", DEST],
    ]
    assert f"published: {DEST}" in r.stdout


def test_missing_config(env):
    (env["home"] / ".config" / "articles2pod" / "publish.env").unlink()
    r = run(env)
    assert r.returncode != 0
    assert "publish.sh: missing" in r.stderr
    assert calls(env) == []


def test_missing_dest(env):
    (env["home"] / ".config" / "articles2pod" / "publish.env").write_text("PODCAST_BASE_URL=x\n")
    r = run(env)
    assert r.returncode != 0
    assert "PODCAST_DEST" in r.stderr
    assert calls(env) == []


def test_missing_feed(env):
    (env["work"] / "podcast" / "feed.xml").unlink()
    r = run(env)
    assert r.returncode != 0
    assert "nothing to publish" in r.stderr
    assert calls(env) == []


def test_first_rsync_fails_no_second_call(env):
    env["fail"].write_text("")
    r = run(env)
    assert r.returncode != 0
    assert len(calls(env)) == 1


def fake_ffmpeg(fail):
    def run(cmd, check):
        Path(cmd[-1]).write_bytes(b"partial mp3")  # ffmpeg writes its output path, the last argument
        if fail:
            raise subprocess.CalledProcessError(1, cmd)
    return run


def test_failed_mp3_encode_leaves_no_file_under_the_final_name(tmp_path, monkeypatch):
    import articles2pod
    monkeypatch.setattr(articles2pod.subprocess, "run", fake_ffmpeg(fail=True))
    mp3 = tmp_path / "abc.mp3"
    with pytest.raises(subprocess.CalledProcessError):
        articles2pod.write_mp3(articles2pod.np.zeros(10, dtype="float32"), mp3, "T")
    assert not mp3.exists()


def test_mp3_encode_moves_the_file_into_place(tmp_path, monkeypatch):
    import articles2pod
    monkeypatch.setattr(articles2pod.subprocess, "run", fake_ffmpeg(fail=False))
    mp3 = tmp_path / "abc.mp3"
    articles2pod.write_mp3(articles2pod.np.zeros(10, dtype="float32"), mp3, "T")
    assert mp3.read_bytes() == b"partial mp3"
    assert [p.name for p in tmp_path.iterdir()] == ["abc.mp3"]


def test_make_run_passes_a_multi_word_tag_as_one_argument():
    root = SCRIPT.parent
    out = subprocess.run(["make", "-n", "-C", str(root), "run", "TAG=long reads"],
                         capture_output=True, text=True, check=True).stdout
    assert '--instapaper "long reads" --out podcast ' in out


def test_make_run_quotes_the_config_path_for_a_home_with_spaces():
    root = SCRIPT.parent
    out = subprocess.run(["make", "-n", "-C", str(root), "run", "HOME=/home/a b"],
                         capture_output=True, text=True, check=True).stdout
    assert '. "/home/a b/.config/articles2pod/publish.env"' in out
    assert 'cat "/home/a b/.config/articles2pod/token"' in out


def test_make_run_checks_podcast_dest_before_converting():
    root = SCRIPT.parent
    out = subprocess.run(["make", "-n", "-C", str(root), "run"],
                         capture_output=True, text=True, check=True).stdout
    assert out.index("PODCAST_DEST:?") < out.index("uv run articles2pod.py")


def test_make_run_ignores_an_inherited_podcast_dest(tmp_path):
    config = tmp_path / ".config" / "articles2pod"
    config.mkdir(parents=True)
    (config / "publish.env").write_text("PODCAST_BASE_URL=https://example.com/pod\n")
    env = {**os.environ, "HOME": str(tmp_path), "PODCAST_DEST": "host:/inherited/"}
    r = subprocess.run(["make", "-C", str(SCRIPT.parent), "run"], env=env, capture_output=True, text=True)
    assert r.returncode != 0
    assert "PODCAST_DEST" in r.stderr and "articles2pod.py" not in r.stderr
