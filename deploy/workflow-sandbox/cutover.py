"""Explicit, API-only Compose release for the verified Dograh deployment."""

import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from lab import BASE, DIR, EXPECTED, IMAGE, PREFIX, docker, require, sources

ROOT = Path("/opt/dograh")
LIVE = "dograh-api-1"
LAB = PREFIX + "api"
RELEASE = Path("/opt/dograh-workflow-b7355d6")
OVERLAY = RELEASE / "workflow.json"
FILES = [
    str(ROOT / ("docker-compose" + suffix + ".yaml"))
    for suffix in ("", ".override", ".holiday-voices", ".hoppwhistle-recruiting")
] + [
    "/root/quantum-p0-provision/dograh-api.rollback.json",
    "/root/quantum-p0-provision/dograh-api.activate.json",
    "/root/powerhouse-final-release-20261213T164512Z/dograh-api-1.activate.json",
    "/root/deepseek-release-20261215-002715/api.activate.json",
    "/root/ssi-calls-ulullwbu/api-candidate.json",
]
# Check database state without invoking migrations or returning customer records.
# A text session can stay RUNNING between turns. Only exclude a known
# resting session with a well-formed turn list and no pending work.
RUNS = """
SELECT w.mode, w.state::text,
       CASE WHEN w.created_at IS NULL THEN 'unknown'
            WHEN w.created_at > now()-interval '10 minutes' THEN '<10m'
            WHEN w.created_at > now()-interval '1 hour' THEN '10m-1h'
            WHEN w.created_at > now()-interval '24 hours' THEN '1h-24h'
            ELSE '24h+' END AS age,
       CASE WHEN w.mode = 'textchat'
              AND t.session_data->>'status' IN ('idle','rewound','error')
              AND jsonb_typeof(t.session_data::jsonb->'turns') = 'array'
              AND NOT jsonb_path_exists(t.session_data::jsonb,
                    '$.turns[*] ? (@.status == "pending")')
            THEN 'resting text session'
            WHEN w.mode IN ('ari','telnyx') AND w.state='running'
              AND w.created_at <= now()-interval '24 hours'
            THEN 'requires live checks'
            ELSE 'blocked' END AS decision,
       count(*), array_agg(w.id)
FROM workflow_runs w
LEFT JOIN workflow_run_text_sessions t ON t.workflow_run_id=w.id
WHERE w.is_completed IS NOT TRUE
  AND (w.state='running'
       OR (w.state='initialized' AND (w.created_at IS NULL
           OR w.created_at > now()-interval '1 hour'
           OR t.session_data->>'status'='pending_assistant_turn')))
GROUP BY 1,2,3,4 ORDER BY 1,2,3,4
"""
# Run inside the API container. Never send a devops secret outside loopback.
VOICE_CHECK = """
from collections import Counter
import time
import http.client
import json
import os
from pathlib import Path

def worker_ports():
    count = int(os.getenv("FASTAPI_WORKERS", "1"))
    base = int(os.getenv("UVICORN_BASE_PORT", "8000"))
    if not 1 <= count <= 256 or not 1 <= base <= 65536-count:
        raise SystemExit("Invalid API worker settings")
    return set(range(base, base+count))

def check_workers(maintenance=False):
    ports=worker_ports()
    count=len(ports)
    secret = os.getenv("DOGRAH_DEVOPS_SECRET")
    if secret:
        for port in sorted(ports):
            conn = http.client.HTTPConnection("127.0.0.1",port,timeout=3)
            try:
                conn.request("GET","/api/v1/health/active-calls",
                             headers={"X-Dograh-Devops-Secret":secret})
                res=conn.getresponse()
                if res.status != 200:
                    raise SystemExit("Could not verify API worker activity")
                active=json.loads(res.read()).get("active_calls")
                if type(active) is not int or active != 0:
                    raise SystemExit("API worker busy or unknown")
            finally:
                conn.close()
        print(f"Verified {count} idle API worker(s)")
        return
    if maintenance:
        # Never substitute an operator attestation for a configured counter.
        for port in sorted(ports):
            conn=http.client.HTTPConnection("127.0.0.1",port,timeout=3)
            try:
                conn.request("GET","/api/v1/health/active-calls")
                res=conn.getresponse()
                if res.status!=503 or json.loads(res.read()).get("detail")!="Devops secret is not configured":
                    raise SystemExit(f"Unknown call-counter state (HTTP {res.status}). Cutover blocked.")
            finally:
                conn.close()
        states=socket_counts(ports)
        if set(states)-{"ESTABLISHED","CLOSE_WAIT","FIN_WAIT1","FIN_WAIT2","LAST_ACK","CLOSING"}:
            raise SystemExit("New or unknown API connection state. Retry when idle.")
        print(f"Counter unavailable. Unclassified established sockets: {states['ESTABLISHED']}. Operator verification required.")
        return
    # Without the optional devops endpoint, require idle TCP listeners on
    # every configured worker port. Both ARI and Telnyx use WebSockets.
    wait_for_drain(ports)
    print(f"Verified {count} idle API listener(s) via TCP")

def socket_counts(ports):
    listening=set()
    busy=Counter()
    for filename in ("/proc/net/tcp","/proc/net/tcp6"):
        path=Path(filename)
        if filename.endswith("6") and not path.exists() and not Path("/proc/net/if_inet6").exists():
            continue
        for line in path.read_text().splitlines()[1:]:
            fields=line.split()
            port=int(fields[1].split(":")[-1],16)
            if port not in ports:
                continue
            state,inode=fields[3],fields[9]
            if state=="0A":
                listening.add(port)
            elif state in ("06","07"):
                continue
            elif inode=="0" and state in ("04","05","09","0B"):
                # The application has released the socket. Only the kernel
                # is finishing the FIN handshake. CLOSE_WAIT still blocks.
                continue
            else:
                names={"01":"ESTABLISHED","02":"SYN_SENT","03":"SYN_RECV",
                       "04":"FIN_WAIT1","05":"FIN_WAIT2","08":"CLOSE_WAIT",
                       "09":"LAST_ACK","0B":"CLOSING","0C":"NEW_SYN_RECV"}
                busy[names.get(state,"UNKNOWN")]+=1
    if listening != ports:
        raise SystemExit("Cannot verify all API listeners")
    return busy

def wait_for_drain(ports, timeout=15):
    deadline=time.monotonic()+timeout
    quiet=0
    peak=Counter()
    while True:
        busy=socket_counts(ports)
        peak |= busy
        quiet=0 if busy else quiet+1
        if quiet >= 3:
            return
        if time.monotonic() >= deadline:
            detail=", ".join(f"{k}={v}" for k,v in sorted(peak.items()))
            raise SystemExit(f"No stable idle window on API ports. Peak socket counts: {detail}")
        time.sleep(0.25)

def check_global_slots(client):
    # Do not call the application's cleanup helpers. Only read slot state.
    if next(client.scan_iter(match="workflow_slot_mapping:*",count=256),None) is not None:
        raise SystemExit("Redis still has a workflow call reservation")
    for key in client.scan_iter(match="concurrent_calls:*",count=256):
        if client.zcard(key):
            raise SystemExit("Redis still has a concurrent call reservation")
    print("No global Redis call reservations")

def check_slots(ids,maintenance=False):
    from api.constants import REDIS_URL
    from redis import Redis
    with Redis.from_url(REDIS_URL,socket_timeout=3,socket_connect_timeout=3) as client:
        if maintenance:
            check_global_slots(client)
        for i in range(0,len(ids),256):
            keys=[f"workflow_slot_mapping:{run}" for run in ids[i:i+256]]
            if client.exists(*keys) != 0:
                raise SystemExit("A historical run still owns a call slot")
    print(f"Verified no Redis call slots for {len(ids)} historical records")
"""
DB_CHECK = (
    "runs = "
    + repr(RUNS)
    + "\n"
    + VOICE_CHECK
    + """
import asyncio
import sys
maintenance = sys.argv[1:] == ["maintenance"]
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import create_async_engine
from api.constants import DATABASE_URL
async def check():
    # Drain before querying the database so any work started while waiting
    # is included in the read-only snapshot.
    check_workers(maintenance)
    engine=create_async_engine(DATABASE_URL)
    async with engine.connect() as c:
        await c.exec_driver_sql('SET TRANSACTION READ ONLY')
        await c.exec_driver_sql("SET LOCAL statement_timeout = '5s'")
        heads=ScriptDirectory.from_config(Config('/app/api/alembic.ini')).get_heads()
        db_heads=(await c.exec_driver_sql('SELECT version_num FROM alembic_version')).scalars().all()
        if sorted(heads)!=sorted(db_heads): raise SystemExit('Pending or divergent migrations')
        if (await c.exec_driver_sql("SELECT EXISTS (SELECT 1 FROM campaigns WHERE state IN ('running','syncing'))")).scalar():
            raise SystemExit('Active or unfinished campaigns detected')
        rows=(await c.exec_driver_sql(runs)).all()
        for mode,state,age,decision,count,_ in rows:
            print(f'{decision}: mode={mode} state={state} age={age} count={count}',flush=True)
        if any(row[3]=='blocked' for row in rows):
            raise SystemExit('Unfinished runs require review. No records changed.')
    await engine.dispose()
    ids=[run for row in rows if row[3]=='requires live checks' for run in row[5]]
    if ids or maintenance:
        check_slots(ids,maintenance)
    if maintenance or os.getenv("DOGRAH_DEVOPS_SECRET"):
        check_workers(maintenance)
    else:
        if socket_counts(worker_ports()):
            raise SystemExit("API activity resumed during the database check. Retry when idle.")
asyncio.run(check())
"""
)


def check_database(cid, maintenance=False):
    try:
        report = docker(
            "exec",
            cid,
            "/opt/venv/bin/python",
            "-c",
            DB_CHECK,
            "maintenance" if maintenance else "strict",
            timeout=30,
            stderr=subprocess.STDOUT,
        )
    except subprocess.CalledProcessError as exc:
        print(exc.output.decode(errors="replace").strip(), file=sys.stderr)
        raise SystemExit("Preflight blocked the cutover. API unchanged.") from None
    except subprocess.TimeoutExpired:
        raise SystemExit("Database check timed out. Cutover blocked.") from None
    if report:
        print(report, flush=True)


def info(name):
    return json.loads(docker("inspect", "--type=container", name))[0]


def compose(patched, *args):
    paths = FILES + ([str(OVERLAY)] if patched else [])
    return docker(
        "compose",
        "--project-directory",
        str(ROOT),
        "-p",
        "dograh",
        *[v for f in paths for v in ("-f", f)],
        *args,
    )


def verify_files(container, expected):
    output = docker("exec", container, "sha256sum", *[DIR + "/" + f for f in expected])
    require(
        [line.split()[0] for line in output.splitlines()] == list(expected.values()),
        "Unexpected workflow hashes on " + container,
    )


def stage():
    files = sources()
    require(
        {k: hashlib.sha256(v.encode()).hexdigest() for k, v in files.items()}
        == EXPECTED,
        "Unexpected Git files",
    )
    RELEASE.mkdir(mode=0o700, exist_ok=True)
    require(
        not RELEASE.is_symlink()
        and RELEASE.stat().st_uid == 0
        and RELEASE.stat().st_mode & 0o077 == 0,
        "Unsafe staging directory",
    )
    mounts = [
        {
            "type": "bind",
            "source": str(RELEASE / f),
            "target": DIR + "/" + f,
            "read_only": True,
            "bind": {"create_host_path": False},
        }
        for f in files
    ]
    data = {
        **files,
        OVERLAY.name: json.dumps({"services": {"api": {"volumes": mounts}}}, indent=2),
    }
    for name, content in data.items():
        path = RELEASE / name
        if not path.exists():
            with path.open("x") as h:
                h.write(content)
            path.chmod(0o444)
        require(
            not path.is_symlink() and path.read_bytes() == content.encode(),
            "Staged file mismatch: " + name,
        )


def config_hash(patched):
    line = compose(patched, "config", "--hash", "api").split()
    require(len(line) == 2 and line[0] == "api", "Unable to identify API config hash")
    return line[1]


def check_image():
    cfg = json.loads(compose(False, "config", "--format", "json"))["services"]["api"]
    tag = cfg["image"]
    require(
        docker("image", "inspect", "-f", "{{.Id}}", tag) == IMAGE, "Image tag has moved"
    )
    require(
        cfg.get("scale", 1) == 1 and cfg.get("deploy", {}).get("replicas", 1) == 1,
        "Unexpected replicas",
    )


def validate(live, patched):
    labels = live["Config"]["Labels"]
    paths = FILES + ([str(OVERLAY)] if patched else [])
    require(
        live["Image"] == IMAGE and live["State"]["Health"]["Status"] == "healthy",
        "Unexpected image or unhealthy API",
    )
    for key, value in {
        "project": "dograh",
        "service": "api",
        "project.working_dir": str(ROOT),
        "project.config_files": ",".join(paths),
        "config-hash": config_hash(patched),
    }.items():
        require(
            labels.get("com.docker.compose." + key) == value, "Compose drift: " + key
        )
    verify_files(live["Id"], EXPECTED if patched else BASE)


def idle():
    output = docker(
        "exec",
        "dograh-asterisk",
        "asterisk",
        "-rx",
        "core show channels count",
        timeout=10,
    )
    for kind in ("channels", "calls"):
        require(
            re.findall(r"(?m)^\s*(\d+) active " + kind + r"\s*$", output) == ["0"],
            "Busy or unknown Asterisk " + kind,
        )


def up(patched):
    print(
        "Recreating only the API with",
        "workflow patch" if patched else "original configuration",
        flush=True,
    )
    compose(
        patched,
        "up",
        "-d",
        "--no-deps",
        "--no-build",
        "--pull",
        "never",
        "--force-recreate",
        "--wait",
        "--wait-timeout",
        "180",
        "api",
    )
    validate(info(LIVE), patched)


def confirm_window(action):
    if action == "check":
        print(
            "Read-only maintenance preflight. Established sockets cannot be classified by TCP state alone."
        )
        return
    require(sys.stdin.isatty(), "Maintenance requires interactive confirmation")
    print(
        "API recreation disconnects existing sessions. Confirm all new calls and campaigns are held,"
    )
    print(
        "and you verified zero in-flight calls in Telnyx, all other providers, and browser voice sessions."
    )
    require(
        input("Type DRAINED to proceed or press Enter to stop: ").strip() == "DRAINED",
        "No changes made",
    )


def main(action, maintenance=False):
    require(
        action in ("check", "activate", "rollback") and os.geteuid() == 0,
        "Use check, activate or rollback as root",
    )
    require(
        Path.cwd() == Path("/opt/dograh-isolated-b7355d6"),
        "Unexpected release checkout",
    )
    os.environ.pop("DOCKER_CONTEXT", None)
    for key in (
        "COMPOSE_REMOVE_ORPHANS",
        "COMPOSE_PROFILES",
        "COMPOSE_ENV_FILES",
        "COMPOSE_FILE",
    ):
        os.environ.pop(key, None)
    lock = open("workflow-cutover.lock", "a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    patched = action == "rollback"
    live = info(LIVE)
    validate(live, patched)
    check_image()
    if not patched:
        require(info(LAB)["Image"] == IMAGE, "Lab image changed")
        verify_files(LAB, EXPECTED)
        docker(
            "exec",
            LAB,
            "/opt/venv/bin/python",
            "-c",
            "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health',timeout=4)",
        )
        stage()
    hashes = [config_hash(False), config_hash(True)]
    require(hashes[0] != hashes[1], "Overlay missing")
    diff = docker("diff", live["Id"])
    require(
        not re.search(r"(?m)^[ACD] /app/.*[.](py|sh)$", diff), "Unexpected live changes"
    )
    if maintenance:
        confirm_window(action)
    idle()
    check_database(live["Id"], maintenance)
    print(
        "PASS maintenance checks. Provider drain must be verified separately."
        if maintenance
        else "PASS preflight. API unchanged.",
        flush=True,
    )
    if action == "check":
        return
    for _ in range(3):
        time.sleep(5)
        idle()
        check_database(live["Id"], maintenance)
    require(
        info(LIVE)["Id"] == live["Id"]
        and hashes == [config_hash(False), config_hash(True)],
        "Deployment changed",
    )
    check_image()
    check_database(live["Id"], maintenance)
    idle()
    require(info(LIVE)["Id"] == live["Id"], "API changed during drain")
    try:
        up(not patched)
    except (Exception, SystemExit):
        if not patched:
            current = json.loads(
                docker(
                    "ps",
                    "-a",
                    "--filter",
                    "name=^/dograh-api-1$",
                    "--format",
                    "{{json .}}",
                )
                or "{}"
            )
            if not current or not live["Id"].startswith(current["ID"]):
                if current:
                    obj = info(LIVE)
                    require(
                        obj["Image"] == IMAGE
                        and obj["Config"]["Labels"].get(
                            "com.docker.compose.config-hash"
                        )
                        == hashes[1],
                        "Unexpected API. Rollback stopped.",
                    )
                require(config_hash(False) == hashes[0], "Rollback config changed")
                check_image()
                idle()
                up(False)
                print("Rollback verified. Original API is healthy.", flush=True)
        raise
    print("PASS", action, "API healthy, configuration and five file hashes verified")


if __name__ == "__main__":
    require(sys.argv[2:] in ([], ["--maintenance"]), "Unknown cutover arguments")
    main(sys.argv[1] if len(sys.argv) > 1 else "", sys.argv[2:] == ["--maintenance"])
