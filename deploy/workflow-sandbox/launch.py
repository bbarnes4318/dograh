"""Launch or remove a disposable, offline workflow API on the verified host."""

import base64
import hashlib
import io
import json
import os
import secrets
import subprocess
import sys
import tarfile
import time
import zlib

REV = "b7355d6c165542337b5d7b663e431b61eee1d033"
IMAGE = "sha256:eb5e660991018977b08b6445874b01d026302960c792e7a03fb005aaefebba89"
PREFIX = "dograh-lab-b7355d6-"
LABEL = "org.dograh.offline-workflow"
DIR = "/app/api/services/workflow"
BASE = {
    "dto.py": "f95c6c0ddf215d702d840fc78434a8df2b86e45573d21481021bf04df50565db",
    "pipecat_engine.py": "d55b185ae6277961aac1821be3636d96e1c9c8ae1240a9f7f55b2952023fca70",
    "pipecat_engine_callbacks.py": "87f394f48660b84b1d7afbecd2c90daf318cc6a977c552ec8ffd1e689fd5af46",
    "pipecat_engine_context_composer.py": "8a3afe41a7623cba97c9b9ecf6693c3215363334e8a14f8f8e3384570538eabf",
    "pipecat_engine_custom_tools.py": "17f7d0908b7ef7cae8eb969eb25d2add673bd71270346949d0ec84ec69c58795",
}
EXPECTED = {
    "dto.py": "f4b4fd1dedfe472420621ec1bbdbd9b97b0373e3b8f0ce55a403c22bb3d9f90e",
    "pipecat_engine.py": "9e27ae0cca23117471c9d0240ae9a2e1e34cfd373070be7fdbf38344038b78e2",
    "pipecat_engine_callbacks.py": "80ae8f58db72b14504b95ab67ac9ab124ea93b78969a9329b41373d6682531ae",
    "pipecat_engine_context_composer.py": "e7ed083245a670d32d71f3a65bc9f50e5a3f86db42424c82175d61872e30a6d6",
    "pipecat_engine_custom_tools.py": "fcda6deff1555ced1da30f248a5d29e3afc45090c62706449a2c41abf6c6a769",
}
PAYLOAD = None
COMMON = [
    "--pull=never",
    "--no-healthcheck",
    "--restart=no",
    "--cpus=1",
    "--pids-limit=192",
    "--security-opt=no-new-privileges",
    "--log-opt=max-size=5m",
    "--log-opt=max-file=2",
    "--label",
    LABEL + "=" + REV,
]


def command(*args, **kwargs):
    return subprocess.check_output(args, **kwargs).decode().strip()


def docker(*args, **kwargs):
    return command("docker", "--host=unix:///var/run/docker.sock", *args, **kwargs)


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def sources():
    if PAYLOAD:
        return json.loads(zlib.decompress(base64.b64decode(PAYLOAD)))
    return {
        f: subprocess.check_output(
            ["git", "show", REV + ":api/services/workflow/" + f]
        ).decode()
        for f in BASE
    }


def archive(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o444
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def inspect(cid, fmt):
    return docker("inspect", "--type=container", "-f", fmt, cid)


def remove(ids):
    for cid in reversed(ids):
        require(
            inspect(cid, '{{index .Config.Labels "org.dograh.offline-workflow"}}')
            == REV
            and inspect(cid, "{{.Name}}")
            in ["/" + PREFIX + x for x in ("api", "redis", "pg")],
            "Refusing to remove an unrecognized container",
        )
        docker("rm", "-fv", cid)


def wait_for(cid, seconds, *probe):
    for _ in range(seconds):
        if inspect(cid, "{{.State.Running}}") != "true":
            break
        try:
            docker("exec", cid, *probe, stderr=subprocess.DEVNULL, timeout=5)
            return
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            time.sleep(1)
    print(
        docker("logs", "--tail", "15", cid, stderr=subprocess.STDOUT), file=sys.stderr
    )
    raise SystemExit("Isolated service failed its readiness check")


def main():
    require(os.geteuid() == 0, "Use the server root shell")
    require(sys.argv[1:] in (["up"], ["down"]), "Use up or down")
    existing = docker(
        "ps", "-aq", "--no-trunc", "--filter", "label=" + LABEL + "=" + REV
    ).split()
    if sys.argv[1] == "down":
        remove(
            sorted(
                existing,
                key=lambda c: inspect(c, "{{.Name}}").endswith("-pg"),
                reverse=True,
            )
        )
        print("Offline lab removed")
        return
    require(not existing, "Lab already exists. No changes made.")
    require(inspect("dograh-api-1", "{{.Image}}") == IMAGE, "Production image changed")
    pg = inspect("dograh-postgres-1", "{{.Image}}")
    redis = inspect("dograh-redis-1", "{{.Image}}")
    files = sources()
    require(set(files) == set(BASE), "Unexpected files")
    actual = {f: hashlib.sha256(s.encode()).hexdigest() for f, s in files.items()}
    require(actual == EXPECTED, "Patch hash mismatch")
    check = """import hashlib, pathlib, sys, json
for name,digest in json.loads(sys.argv[1]).items():
    path=pathlib.Path('/app/api/services/workflow')/name
    if hashlib.sha256(path.read_bytes()).hexdigest()!=digest: sys.exit('Mismatch '+name)
    compile(path.read_bytes(),str(path),'exec')
"""
    docker(
        "run",
        "--rm",
        "--pull=never",
        "--network=none",
        "--no-healthcheck",
        "--read-only",
        "--cap-drop=ALL",
        "--memory=256m",
        "--cpus=0.5",
        "--entrypoint=/opt/venv/bin/python",
        IMAGE,
        "-IBS",
        "-c",
        check,
        json.dumps(BASE),
    )
    ids = []

    def create(role, *args):
        cid = docker("create", *COMMON, "--name", PREFIX + role, *args)
        ids.append(cid)
        return cid

    try:
        pw = secrets.token_hex(24)
        db = create(
            "pg",
            "--network=none",
            "--memory=768m",
            "--tmpfs=/var/lib/postgresql/data:rw,size=384m",
            "-e",
            "POSTGRES_PASSWORD=" + pw,
            "-e",
            "POSTGRES_DB=lab",
            pg,
            "postgres",
            "-c",
            "listen_addresses=127.0.0.1",
        )
        docker("start", db)
        wait_for(db, 60, "pg_isready", "-h", "127.0.0.1", "-U", "postgres", "-d", "lab")
        net = "--network=container:" + db
        cache = create(
            "redis",
            net,
            "--memory=192m",
            "--tmpfs=/data:rw,size=64m",
            redis,
            "redis-server",
            "--bind",
            "127.0.0.1",
            "--save",
            "",
            "--appendonly",
            "no",
        )
        docker("start", cache)
        wait_for(cache, 30, "redis-cli", "ping")
        env = {
            "DATABASE_URL": "postgresql+asyncpg://postgres:"
            + pw
            + "@127.0.0.1:5432/lab",
            "REDIS_URL": "redis://127.0.0.1:6379/0",
            "ENABLE_AWS_S3": "false",
            "MINIO_ENDPOINT": "127.0.0.1:9000",
            "DEPLOYMENT_MODE": "oss",
            "ENABLE_SIGNUP": "false",
            "OSS_JWT_SECRET": secrets.token_hex(32),
            "PYTHONPYCACHEPREFIX": "/tmp/lab-cache",
            "LOG_TO_FILE": "false",
        }
        boot = (
            check
            + """
import os, subprocess
subprocess.run([sys.executable,'-m','alembic','-c','/app/api/alembic.ini','upgrade','head'],check=True)
os.execv(sys.executable,[sys.executable,'-m','uvicorn','api.app:app','--host','127.0.0.1','--port','8000'])
"""
        )
        api = create(
            "api",
            net,
            "--memory=2g",
            "--cap-drop=ALL",
            "-w",
            "/app",
            *["--env=" + k + "=" + v for k, v in env.items()],
            "--entrypoint=/opt/venv/bin/python",
            IMAGE,
            "-c",
            boot,
            json.dumps(actual),
        )
        docker("cp", "-", (api + ":" + DIR + "/"), input=archive(files))
        docker("start", api)
        wait_for(
            api,
            150,
            "/opt/venv/bin/python",
            "-c",
            "import urllib.request; urllib.request.build_opener(urllib.request.ProxyHandler({})).open('http://127.0.0.1:8000/api/v1/health',timeout=3)",
        )
        require(
            inspect("dograh-api-1", "{{.Image}}") == IMAGE,
            "Production image changed during test",
        )
        print(
            "PASS isolated API healthy, five files verified, no published ports or external network"
        )
    except BaseException:
        remove(ids)
        raise


if __name__ == "__main__":
    main()
