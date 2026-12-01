#!/usr/bin/env python3
"""Bind a Claire draft to the actual Dograh tools-only installer response.
Does not install, publish or deploy anything. Requires independently verified
server-side demo-session initialization and sandbox-scoped reporting credentials.
"""

import argparse
import json
import pathlib
import uuid
from urllib.parse import urlparse

ROOT = pathlib.Path(__file__).resolve().parent


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--install-result", required=True, type=pathlib.Path)
    p.add_argument("--expected-org-id", required=True, type=int)
    p.add_argument("--demo-api-base-url", required=True)
    p.add_argument("--confirm-demo-only-context", action="store_true", required=True)
    p.add_argument("--output", required=True, type=pathlib.Path)
    a = p.parse_args()
    result = json.loads(a.install_result.read_text())
    if result.get("organization_id") != a.expected_org_id:
        raise SystemExit(
            "Installer organization does not match verified demo organization"
        )
    url = urlparse(a.demo_api_base_url)
    if (
        url.scheme not in ("http", "https")
        or not url.hostname
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        raise SystemExit("Invalid API base URL")
    base = a.demo_api_base_url.rstrip("/")

    def verified_uuid(value):
        return str(uuid.UUID(str(value)))

    credential = verified_uuid(result["credential_uuid"])
    tools = result["tools"]
    mapping = json.loads((ROOT / "Claire_Demo_Tool_Bindings.json").read_text())
    needed = set().union(*map(set, mapping.values()))
    missing = needed - set(tools)
    if missing:
        raise SystemExit("Missing installed tool UUIDs: " + ", ".join(sorted(missing)))
    ids = {name: verified_uuid(tools[name]) for name in needed}
    if len(set(ids.values())) != len(ids):
        raise SystemExit("Duplicate tool UUIDs in installer output")
    workflow = json.loads((ROOT / "Claire_Browser_Demo_Source.json").read_text())
    nodes = {node["id"]: node for node in workflow["workflow_definition"]["nodes"]}
    for name, assigned in mapping.items():
        nodes[name]["data"]["tool_uuids"] = [ids[tool] for tool in assigned]
    # The regular phone inbound prefetch is not safe for an anonymous browser.
    # The secure embed initialization path must establish hv_session_id/token instead.
    nodes["greeting"]["data"]["pre_call_fetch_enabled"] = False
    nodes["holiday_voices"]["data"].update(
        holiday_voices_enabled=True,
        holiday_voices_base_url=base,
        holiday_voices_credential_uuid=credential,
    )
    a.output.write_text(json.dumps(workflow, indent=2, ensure_ascii=False) + "\n")
    print(
        f"Wrote {a.output} with {len(ids)} distinct installed tool IDs; draft only. No publish or embed activation performed."
    )


if __name__ == "__main__":
    main()
