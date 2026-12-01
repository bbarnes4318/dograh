"""Install the Holiday Voices agents from the server, without an API key.

    python -m api.services.integrations.holiday_voices.cli \\
        --provider-id hoppwhistle-holiday-voices \\
        --base-url https://agents.example.com [--engine-key hvk_...] [--refresh-workflows]
        [--outbound-api-key | --rotate-outbound-api-key]

    # The public website demo (Claire): tools + bound workflow + embed token +
    # the server API key, in a DEDICATED demo organization.
    python -m api.services.integrations.holiday_voices.cli \\
        --provider-id hoppwhistle-holiday-voices-demo \\
        --base-url https://agents.example.com --claire-demo \\
        [--expected-org-id N] [--allowed-domain demo.holidayvoices.help]

Run inside the voice app's API container by Hoppwhistle's
``scripts/holiday-voices-setup.sh``. The organization is the one selected by
the user whose ``provider_id`` the setup script created for the store (the
same row Hoppwhistle's SSO signs in as), so the install can only land in the
store's own workspace. The engine key may also come from ``HV_ENGINE_KEY`` so
it never appears in the process list. Prints the result as JSON.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from dataclasses import asdict


async def _main(args: argparse.Namespace) -> int:
    from sqlalchemy import select

    from api.db import db_client
    from api.db.models import UserModel

    from .installer import (
        HolidayVoicesInstallRequest,
        InstallError,
        install_holiday_voices,
        issue_outbound_api_key,
    )

    async with db_client.async_session() as session:
        user = (
            await session.execute(
                select(UserModel).where(UserModel.provider_id == args.provider_id)
            )
        ).scalar_one_or_none()
    if user is None or not user.selected_organization_id:
        print(
            json.dumps(
                {"error": f"No voice user with provider_id {args.provider_id!r}"}
            ),
            file=sys.stderr,
        )
        return 2
    if getattr(args, "claire_demo", False):
        return await _claire_demo(args, user)
    try:
        request = HolidayVoicesInstallRequest(
            base_url=args.base_url,
            engine_key=args.engine_key or os.environ.get("HV_ENGINE_KEY") or None,
            refresh_workflows=args.refresh_workflows,
            create_workflows=not args.tools_only,
            cost_per_minute_cents=args.cost_per_minute_cents,
        )
        result = await install_holiday_voices(
            request,
            organization_id=int(user.selected_organization_id),
            user_id=int(user.id),
        )
        outbound = None
        if args.outbound_api_key or args.rotate_outbound_api_key:
            outbound = await issue_outbound_api_key(
                organization_id=int(user.selected_organization_id),
                user_id=int(user.id),
                rotate=args.rotate_outbound_api_key,
            )
    except (InstallError, ValueError) as exc:
        print(json.dumps({"error": getattr(exc, "message", str(exc))}), file=sys.stderr)
        return 1
    out = asdict(result)
    if outbound is not None:
        out["outbound_api_key"] = asdict(outbound)
    print(json.dumps(out, indent=2))
    return 0


async def _claire_demo(args: argparse.Namespace, user) -> int:
    from .claire_demo import (
        ClaireDemoInstallRequest,
        install_claire_browser_demo,
        result_as_dict,
    )
    from .installer import InstallError

    try:
        request = ClaireDemoInstallRequest(
            base_url=args.base_url,
            engine_key=args.engine_key or os.environ.get("HV_ENGINE_KEY") or None,
            expected_organization_id=args.expected_org_id,
            allowed_domains=args.allowed_domain or ["demo.holidayvoices.help"],
            max_call_duration_seconds=args.max_call_duration,
            cost_per_minute_cents=args.cost_per_minute_cents,
            rotate_server_api_key=args.rotate_server_api_key,
        )
        result = await install_claire_browser_demo(
            request,
            organization_id=int(user.selected_organization_id),
            user_id=int(user.id),
        )
    except (InstallError, ValueError) as exc:
        print(json.dumps({"error": getattr(exc, "message", str(exc))}), file=sys.stderr)
        return 1
    print(json.dumps(result_as_dict(result), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--provider-id", required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--engine-key")
    parser.add_argument("--refresh-workflows", action="store_true")
    parser.add_argument("--tools-only", action="store_true")
    parser.add_argument("--cost-per-minute-cents", type=float)
    parser.add_argument(
        "--outbound-api-key",
        action="store_true",
        help="Also ensure this organization's API key for Hoppwhistle's outbound calls.",
    )
    parser.add_argument("--rotate-outbound-api-key", action="store_true")
    parser.add_argument(
        "--claire-demo",
        action="store_true",
        help="Install the Claire browser demo (dedicated demo organization only).",
    )
    parser.add_argument("--expected-org-id", type=int)
    parser.add_argument("--allowed-domain", action="append")
    parser.add_argument("--max-call-duration", type=int, default=300)
    parser.add_argument("--rotate-server-api-key", action="store_true")
    return asyncio.run(_main(parser.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
