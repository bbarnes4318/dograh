from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from api.routes.organization import _require_operator_managed_music_telephony


def test_music_cannot_change_approved_telephony_inventory():
    with pytest.raises(HTTPException) as error:
        _require_operator_managed_music_telephony(
            SimpleNamespace(provider_id="hoppwhistle-music")
        )
    assert error.value.status_code == 403


@pytest.mark.parametrize("provider_id", ["insurance", "hoppwhistle-home-payouts", "holiday-voices"])
def test_other_workspace_inventory_unchanged(provider_id):
    _require_operator_managed_music_telephony(SimpleNamespace(provider_id=provider_id))
