#!/usr/bin/env bash
# Update only the three changed prompts in the existing published Claire workflow.
# Run after reviewing/merging the matching Hoppwhistle change.
# No API/UI rebuild, no credentials or tool bindings changed.
set -euo pipefail
cd /opt/dograh-src
REF="${1:-origin/main}"
SOURCE=api/services/integrations/holiday_voices/claire_package/Claire_Browser_Demo_Source.json
BASE=7173006030a9a052b848610824f47e48f796f97a
python3 -c '
import json, subprocess, sys
def prompts(ref):
    raw = subprocess.check_output(["git", "show", ref + ":" + sys.argv[3]])
    nodes = json.loads(raw)["workflow_definition"]["nodes"]
    return {n["id"]: n["data"]["prompt"] for n in nodes if n["id"] in ("global", "checkout", "end")}
print(json.dumps({"old": prompts(sys.argv[1]), "new": prompts(sys.argv[2])}))
' "$BASE" "$REF" "$SOURCE" | docker exec -i -w /app dograh-api-1 python -c '
import asyncio, copy, json, sys
from api.db import db_client

payload = json.load(sys.stdin)
async def main():
    workflow = await db_client.get_workflow(42, organization_id=6)
    if not workflow or workflow.name != "Holiday Voices - Claire (Browser Demo)":
        raise SystemExit("STOP: workflow 42 is not the expected Claire demo.")
    released = workflow.released_definition
    if not released:
        raise SystemExit("STOP: no published workflow.")
    definition = copy.deepcopy(released.workflow_json)
    nodes = {n["id"]: n for n in definition["nodes"]}
    changed = False
    for node_id in ("global", "checkout", "end"):
        old, new = payload["old"][node_id], payload["new"][node_id]
        if old == new or "demo_email_sent" not in new:
            raise SystemExit("STOP: target source lacks the email prompt fix.")
        prompt = nodes[node_id]["data"]["prompt"]
        if new in prompt:
            continue
        if prompt.count(old) != 1:
            raise SystemExit("STOP: customized prompt requires review: " + node_id)
        nodes[node_id]["data"]["prompt"] = prompt.replace(old, new, 1)
        changed = True
    if not changed:
        print("Claire already has the updated prompts.")
        return
    versions = await db_client.get_workflow_versions(42)
    if any(v.status == "draft" for v in versions):
        raise SystemExit("STOP: existing Claire draft; review it before publishing.")
    previous = released.version_number
    await db_client.save_workflow_draft(42, workflow_definition=definition)
    published = await db_client.publish_workflow_draft(42)
    print(f"Claire workflow 42 published as version {published.version_number}; previous version {previous} archived.")
asyncio.run(main())
'
