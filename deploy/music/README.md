# Music — SIPSmart only

This is a separate Music org/account, not a customer clone. The SQL permits
only an explicitly approved live ARI configuration whose outbound carrier is
SIPSmart, plus an approved model configuration (fingerprint from live
discovery). It copies only allowlisted ARI account fields, one reserved Music
DID, and the approved model configuration. No customer data, integrations,
external credentials, DNC, pools, number links, agents or calls are copied.

**No shared Dograh API/UI image, compose service, carrier account, worker, Redis,
MinIO or PostgreSQL process is rebuilt, recreated or restarted.** The UI
changes on this branch are supplied solely to a separately built Music UI image.
Do not merge/deploy the branch through normal shared-runtime automation.

## Read-only discovery

Run on the existing host, from a checked-out copy of this exact reviewed
branch, not from the production compose directory. Use actual DB identities,
and verify the current images and container health. Never dump secrets.

    python3 deploy/music/provision.py --postgres-container DB --db-user USER --db-name NAME discover

The December 17 discovery identified config 17 as SIPSmart, but do not hardcode
it. Match the live provider ID/carrier/ARI/model fingerprints; securely review
the source model credential and account fields for explicit shared-use
approval. If the runtime or schema changed, stop.

Reserve an unused DID explicitly for Music in the SIPSmart carrier account.
Prepare an operator-maintained plain text file containing only reserved Music
DIDs in US E.164 format, one per line. A list of numbers merely owned by the
carrier account is not sufficient. Check SSI and all other customer inventory,
including carrier-side routing; no existing number can be transferred or
shared by this procedure. The provisioner fails closed if the DID is listed
in **any** Hoppwhistle phone_numbers or did_routes row, or fixed caller ID
on a Hoppwhistle carriers row, or in another Dograh organization's
phone number rows or legacy from_numbers/pool_numbers. The two databases cannot
be committed atomically together, so the carrier reservation and operator
exclusive allocation window are mandatory. No shared numbers or linked
workspaces are configured; existing routing is untouched.

## Plan and apply

Use the actual live values and both database identities. The Hoppwhistle
database is queried read-only; no writes are performed there.

    python3 deploy/music/provision.py --postgres-container DOGRAH_DB --db-user USER --db-name NAME plan \
      --hopp-postgres-container HOPP_DB --hopp-db-user HOPP_USER --hopp-db-name HOPP_NAME \
      --source-provider APPROVED_PROVIDER --ari-id APPROVED_ID --ari-sha LIVE_SHA \
      --model-sha LIVE_MODEL_SHA --did RESERVED_E164 --sipsmart-inventory /root/music-voice/reserved-dids.txt \
      --approve-shared-config-and-number

Repeat with apply and --key-file /root/music-voice/application.key, only
after approving the dry run. Create the key directory 0700 beforehand. The
application key is generated once (0600); reruns must use the same file.
Postgres commits only new Music rows and a new application key (hash only).
The advisory lock and unique identity constraints serialize Music provisioning;
ordinary row/constraint contention has a short 3s lock timeout. No shared
table write lock is taken and no other customer rows are updated. Drift or unknown schema stops rather than overwrites.

Use emitted Music user, organization and config IDs in the isolated
Hoppwhistle Music deployment. Calling initially stays disabled in the
Music gateway. The workspace has a concurrency limit of one; carrier and
number inventory are operator-managed. Never issue the engine key to a browser
or configure it in another app. For a future number assignment, validate
carrier authorization and both inventories again. The Hoppwhistle gateway
is the only new application-facing path; it denies carrier, model and API-key
writes. Do not distribute the internal engine key or expose the gateway
directly to the public.

## Tests and rollback

Run python3 deploy/music/test_provision.py. The SQL fixture (empty isolated
music_voice_test DB only) exercises plan/apply/rerun using SIPSmart.
Build the separate UI image off production from this reviewed tree and test
API compatibility with the exact active runtime before routing traffic.
Follow Hoppwhistle deploy/dograh/music/README.md for standalone deployment,
negative organization tests, one authorized test call and regression checks.

Do not delete the Music org/history during rollback. Remove Music-only proxy
routes and stop only the Music project. Revoke only the Music application key
if necessary. Do not restart or roll back a shared service.
