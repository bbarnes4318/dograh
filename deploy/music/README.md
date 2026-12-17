# Dedicated Music workspace

This provisioning tool is intentionally not clone_workspace.sql: that script
copies customer integrations, external credentials, user settings and every
organization setting. Music starts with no inherited data, workflows, runs,
campaigns, audiences, integrations, DNC records, inbound routes or keys.
It creates an OSS non-superuser, exactly one organization/membership, one
approved model config, one approved sanitized ARI configuration, one explicitly
authorized unused US DID and a newly generated Music application API key.
The carrier is restricted to FracTEL/SIPSmart; Mash's shared SBC caller pool
must not be used without a separate verified Music-specific authorization path.

## Discovery and approval (read only)

Run on the actual Dograh host. Identify the real compose project, database
container, DB user/name, image/branch and local auth provider without printing
secrets. For example `docker compose ps`, `docker ps --format '{{.Names}} {{.Image}}'`,
`nginx -t`. Use actual database values, not a guessed organization ID.

```bash
python3 deploy/music/provision.py --postgres-container <db-container> --db-user <user> --db-name <db> discover
```

Discovery only returns provider IDs, ARI IDs, carrier, SHA-256 fingerprints of
settings and aggregate active call/campaign counts. A fingerprint is not itself
approval: in a secure operator session review the source model config and ARI
account, confirm each field and provider key is explicitly approved for shared
Music use (no proprietary customer endpoint/model/voice or business key).
Confirm the DID belongs to Music or is unused and specifically authorized by
the carrier and Hoppwhistle inventory; attest it is not in any customer's
routing, carrier-side pool, legacy settings or DID assignment. Do not print
secrets in chat, logs, issues, PRs or shell history. The script rejects duplicate
Dograh DID rows and ARI pool/from-number values across existing organizations.
It does not allocate a number with a carrier or move Hoppwhistle inventory.

## Plan, then apply

Substitute the actual approved values from discovery. Keep the application key
outside git in a root/operator-only directory. Plan is a read-only transaction;
apply repeats preflight and commits atomically. If identity or approval is
ambiguous, the command fails. If a schema is incompatible, stop.

```bash
install -d -m 0700 /root/music-voice
python3 deploy/music/provision.py --postgres-container <db-container> --db-user <user> --db-name <db> plan \
  --source-provider <approved-provider-id> --ari-id <approved-id> --ari-sha <sha256> \
  --model-sha <sha256> --did <approved-E164-DID> --approve-shared-config-and-number
# Repeat the same command with "apply" in place of "plan", adding:
# --key-file /root/music-voice/application.key
```

On success use the emitted Music USER and ORGANIZATION IDs in the Hoppwhistle
Music configuration. Rerunning with the same inputs and key file keeps the
same account and key; missing/changed keys, config drift, additional memberships,
conflicting phone numbers or source changes fail rather than overwriting data.
The script has a 3s lock timeout, 30s statement timeout and does not restart
any process. Keep the key file as a protected secret (back up to the operator's
secret store). Only the key hash and short prefix live in the DB. Do not add
it to browser configuration.

The initial concurrency ceiling is one. Inbound routing starts unassigned:
bind the Music-owned number to a Music workflow through the existing routing
UI after creating the agent. When an existing DID owner explicitly approves
sharing, use the existing operator-driven linked-workspaces / shared-numbers
architecture to route calls to the Music agent without copying the number
or altering its ownership; do not create a link automatically. ARI configs
share only the approved app credentials; external PBX, pool, integrations and
source numbers are not copied. Music API credentials cannot change or add
telephony configuration or number inventory; those changes are operator-managed.
The live approved configuration must be deployed with this API guard before
Music voice is enabled.

## Deployment and verification

Review live Dograh image and mounted patch composition (Home Payouts and
NetEnroll deployment references). Do not change shared PUBLIC_HOST, PUBLIC_BASE_URL
or upstream ports, or recreate any process while active calls/campaigns/queued
work exist. Deploy the Music UI and API patch only using the existing runtime
build/mount pattern and approved quiet-window cutover. Full integrated testing
and smoke checks are required. Follow the coordinated Hoppwhistle Music
runbook for TLS/SSO, isolated data, approved test call and non-regression.
`python3 deploy/music/test_provision.py` runs the credential-file regression
tests without a database. The organization route guard has a focused unit test
in `api/tests/test_music_telephony_inventory.py`.

Rollback is disable the Music portal binding and archive only its application
key; retain the Music organization and its records. Do not delete or reassign
any customer number, change global carrier/service keys, or recreate a shared
voice service to roll back Music.

SQL fixture integration test (local empty database only): `psql -X -d music_voice_test -f deploy/music/test_workspace.sql`. It executes the actual plan/apply/rerun SQL with isolated fixture tables; it is not a substitute for integrated tests against the deployed schema.
