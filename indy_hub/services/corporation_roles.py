"""Eligibility checks shared by corporation role consumers."""

# Standard Library
from datetime import timedelta

# Django
from django.db.models import Exists, OuterRef

# Alliance Auth
from allianceauth.authentication.models import CharacterOwnership
from allianceauth.services.hooks import get_extension_logger
from esi.models import Token

# AA Example App
from indy_hub.app_settings import ROLE_SNAPSHOT_STALE_HOURS
from indy_hub.models import CharacterRoles
from indy_hub.services.esi_client import shared_client
from indy_hub.services.industry_task_helpers import extract_role_payload
from indy_hub.utils.db_retry import update_or_create_with_mysql_retry

logger = get_extension_logger(__name__)


def fresh_role_snapshots(*, now, stale_hours=ROLE_SNAPSHOT_STALE_HOURS):
    """Fresh roles must still belong to the current owner and corporation."""
    current_ownership = CharacterOwnership.objects.filter(
        user_id=OuterRef("owner_user_id"),
        character__character_id=OuterRef("character_id"),
        character__corporation_id=OuterRef("corporation_id"),
    )
    return CharacterRoles.objects.filter(
        Exists(current_ownership),
        last_updated__gt=now - timedelta(hours=stale_hours),
    )


def refresh_role_snapshot(token: Token, corporation_id: int) -> CharacterRoles | None:
    """Require a full response for the caller's current, scoped grant."""
    payload = shared_client.fetch_character_corporation_roles(
        token.character_id, force_refresh=True, token_obj=token
    )
    if not isinstance(payload, dict) or not isinstance(payload.get("roles"), list):
        return None
    # An owner or corporation transition during the request invalidates the response.
    if not CharacterOwnership.objects.filter(
        user_id=token.user_id,
        character__character_id=token.character_id,
        character__corporation_id=corporation_id,
    ).exists():
        return None
    snapshot, _ = update_or_create_with_mysql_retry(
        CharacterRoles,
        lookup={"character_id": token.character_id},
        defaults={
            "owner_user_id": token.user_id,
            "corporation_id": corporation_id,
            **extract_role_payload(payload),
        },
        logger=logger,
    )
    return snapshot
