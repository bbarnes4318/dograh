#!/usr/bin/env python3
"""Music workspace operator tool: live discovery, read-only plan, explicit apply.
Run on the existing Dograh host. It never restarts, rebuilds or pulls anything.
"""
import argparse
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
DISCOVERY = """
BEGIN READ ONLY;
SELECT o.id, o.provider_id, c.id AS ari_id, c.provider,
       encode(sha256(convert_to(c.credentials::jsonb::text,'UTF8')),'hex') AS ari_sha,
       COALESCE(c.credentials->>'outbound_carrier','fractel') AS carrier,
       encode(sha256(convert_to(m.value::jsonb::text,'UTF8')),'hex') AS model_sha
FROM organizations o JOIN telephony_configurations c ON c.organization_id=o.id
LEFT JOIN organization_configurations m ON m.organization_id=o.id
  AND m.key='MODEL_CONFIGURATION_V2'
WHERE c.provider='ari' ORDER BY o.id,c.id;
SELECT provider_id, id, selected_organization_id, is_superuser
FROM users WHERE provider_id='hoppwhistle-music';
SELECT state,count(*) FROM workflow_runs WHERE state IN ('initialized','running') GROUP BY state;
SELECT state,count(*) FROM campaigns WHERE state IN ('syncing','running') GROUP BY state;
ROLLBACK;
"""


def key_file(path: Path) -> str:
    """Create a new secret exactly once; never echo it or overwrite it."""
    if not path.is_absolute() or path.parent.stat().st_mode & 0o077:
        raise ValueError("Use an absolute key path in an operator-only (0700) directory")
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd) as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
                raise ValueError("Existing key must be an operator-owned regular 0600 file")
            key = file.read().strip()
        if not re.fullmatch(r"dgr_[A-Za-z0-9_-]{43}", key):
            raise ValueError("Existing key file is not a Music application key")
        return key
    key = "dgr_" + secrets.token_urlsafe(32)
    with os.fdopen(fd, "w") as file:
        file.write(key + "\n")
        file.flush()
        os.fsync(file.fileno())
    return key


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--postgres-container", required=True)
    p.add_argument("--db-user", required=True)
    p.add_argument("--db-name", required=True)
    p.add_argument("mode", choices=["discover", "plan", "apply"])
    p.add_argument("--source-provider")
    p.add_argument("--ari-id", type=int)
    p.add_argument("--ari-sha")
    p.add_argument("--model-sha")
    p.add_argument("--did")
    p.add_argument("--key-file", type=Path)
    p.add_argument("--sipsmart-inventory", type=Path,
                   help="Operator-verified SIPSmart account export: one reserved Music E.164 DID per line")
    p.add_argument("--hopp-postgres-container")
    p.add_argument("--hopp-db-user")
    p.add_argument("--hopp-db-name")
    p.add_argument("--approve-shared-config-and-number", action="store_true")
    args = p.parse_args()
    command = ["docker", "exec", "-i", args.postgres_container, "psql",
               "-X", "-U", args.db_user, "-d", args.db_name, "-v", "ON_ERROR_STOP=1"]
    if args.mode == "discover":
        subprocess.run(command, input=DISCOVERY, text=True, check=True)
        return
    if not (
        args.source_provider and args.source_provider != "org_hoppwhistle-music"
        and args.ari_id and args.ari_id > 0
        and re.fullmatch(r"[a-f0-9]{64}", args.ari_sha or "")
        and re.fullmatch(r"[a-f0-9]{64}", args.model_sha or "")
        and re.fullmatch(r"\+1[2-9][0-9]{9}", args.did or "")
        and args.approve_shared_config_and_number
        and args.sipsmart_inventory and args.hopp_postgres_container
        and args.hopp_db_user and args.hopp_db_name
    ):
        p.error("Approved SIPSmart source, ARI/model fingerprints, reserved Music DID, verified SIPSmart inventory, and live Hoppwhistle DB are required")
    # Only accept a DID in the operator-verified SIPSmart account inventory.
    # The operator must reserve it for Music carrier-side before applying. Never
    # assume all numbers in a shared account are available to Music.
    approved = {line.strip() for line in args.sipsmart_inventory.read_text().splitlines()
                if line.strip()}
    if any(not re.fullmatch(r"\+1[2-9][0-9]{9}", n) for n in approved):
        p.error("SIPSmart inventory must contain only reserved Music E.164 US DIDs, one per line")
    if args.did not in approved:
        p.error("DID is not on the reserved Music SIPSmart inventory")
    # Fail closed against every Hoppwhistle tenant, including SSI, regardless
    # of status or carrier label. No number assignments are modified.
    hopp_command = ["docker", "exec", "-i", args.hopp_postgres_container, "psql",
                    "-X", "-U", args.hopp_db_user, "-d", args.hopp_db_name,
                    "-v", "ON_ERROR_STOP=1", "-v", f"did={args.did}"]
    def check_hopp_inventory():
        subprocess.run(hopp_command, input="""BEGIN READ ONLY;
SET LOCAL lock_timeout = '1s';
SET LOCAL statement_timeout = '15s';
SELECT 1 / ((NOT EXISTS (
    SELECT 1 FROM phone_numbers
    WHERE right(regexp_replace(number, '[^0-9]', '', 'g'), 10) = right(:'did', 10)
    UNION ALL
    SELECT 1 FROM did_routes
    WHERE right(regexp_replace(did, '[^0-9]', '', 'g'), 10) = right(:'did', 10)
    UNION ALL
    SELECT 1 FROM carriers
    WHERE right(regexp_replace("callerIdNumber", '[^0-9]', '', 'g'), 10) = right(:'did', 10)
))::int);
ROLLBACK;
""", text=True, check=True)
    check_hopp_inventory()
    apply = args.mode == "apply"
    # Before issuing an application secret, repeat every preflight as read-only.
    values = {"apply": "false", "source_provider": args.source_provider,
              "ari_id": str(args.ari_id), "ari_sha": args.ari_sha,
              "model_sha": args.model_sha, "did": args.did}
    sql = (ROOT / "scripts/provision_music_workspace.sql").read_text()
    def run():
        flags = [item for k, v in values.items() for item in ("-v", f"{k}={v}")]
        subprocess.run(command + flags, input=sql, text=True, check=True)
    run()
    if apply:
        if args.key_file is None:
            p.error("--key-file is required for apply (new application credential, kept outside git)")
        check_hopp_inventory()
        key = key_file(args.key_file)
        values.update(apply="true", key_hash=hashlib.sha256(key.encode()).hexdigest(), key_prefix=key[:8])
        run()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        # CalledProcessError includes the argv (key hash/prefix); omit it.
        print(f"Music provisioning stopped: {type(exc).__name__}", file=sys.stderr)
        sys.exit(1)

