"""Verify corporation role decisions with synthetic, shared ESI grants."""

# Standard Library
from datetime import timedelta
from unittest.mock import patch

# Django
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

# Alliance Auth
from allianceauth.authentication.models import CharacterOwnership
from allianceauth.eveonline.models import EveCharacter
from esi.models import Token

# AA Example App
from indy_hub import authorization
from indy_hub.app_settings import ROLE_SNAPSHOT_STALE_HOURS
from indy_hub.models import CharacterRoles
from indy_hub.services import asset_cache, industry_structure_sync
from indy_hub.services.esi_client import (
    ESITokenError,
    ESIUnmodifiedError,
    shared_client,
)
from indy_hub.tasks.industry import get_character_corporation_roles
from indy_hub.tests.core.test_shared_token_lifecycle import TokenFixture
from indy_hub.views.material_exchange_config import _find_director_character


class CorporationRoleEligibilityTests(TokenFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.other = User.objects.create_user("previous-role-owner")
        self.cid = self.character.character_id
        self.corp = self.character.corporation_id
        self.scopes = [
            authorization.CORP_ROLES_SCOPE,
            authorization.CORP_STRUCTURES_SCOPE,
            authorization.CORP_ASSETS_SCOPE,
            authorization.STRUCTURE_SCOPE,
        ]
        self.grant = self.token(self.scopes)
        self.role = self.snapshot(["Director"])
        self.user.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="indy_hub",
                codename="can_manage_material_hub",
            )
        )
        self.user.profile.main_character = self.character
        self.user.profile.save()
        self.client.force_login(self.user)

    def invalidate(self, reason):
        changes = {
            "owner_user": self.user,
            "corporation_id": self.corp,
            "last_updated": timezone.now(),
        }
        if reason == "stale":
            changes["last_updated"] -= timedelta(hours=ROLE_SNAPSHOT_STALE_HOURS)
        elif reason == "owner":
            changes["owner_user"] = self.other
        elif reason == "corporation":
            changes["corporation_id"] = self.corp + 1
        elif reason == "unassigned":
            changes["corporation_id"] = None
        CharacterRoles.objects.filter(pk=self.role.pk).update(**changes)
        return changes["last_updated"]

    def test_asset_refresh_rejects_unverified_roles_without_replaying_304(self):
        self.token(self.scopes)
        for reason in ("stale", "owner", "corporation", "unassigned"):
            with (
                self.subTest(reason=reason),
                patch.object(
                    shared_client,
                    "fetch_character_corporation_roles",
                    side_effect=ESIUnmodifiedError("304"),
                ) as fetch,
                patch(
                    "indy_hub.tasks.material_exchange.refresh_corp_assets_cached.delay"
                ) as publish,
            ):
                previous = self.invalidate(reason)
                publish.return_value.id = "synthetic-task"
                response = self.client.post(
                    reverse("indy_hub:material_exchange_refresh_corp_assets"),
                    {"corporation_id": self.corp},
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 400, response.get("Location"))
                self.assertFalse(response.json()["success"])
                publish.assert_not_called()
                fetch.assert_called_once()
                self.assertTrue(fetch.call_args.kwargs["force_refresh"])
                self.assertEqual(
                    fetch.call_args.kwargs["token_obj"].user_id, self.user.pk
                )
                self.role.refresh_from_db()
                self.assertEqual(self.role.last_updated, previous)
                self.assertEqual(Token.objects.filter(character_id=self.cid).count(), 2)

    def test_industry_requires_full_response_then_uses_fresh_role(self):
        with patch.object(
            shared_client,
            "fetch_character_corporation_roles",
            side_effect=[ESIUnmodifiedError("304"), {"roles": ["Factory_Manager"]}],
        ) as fetch:
            previous = self.invalidate("stale")
            self.assertEqual(get_character_corporation_roles(self.cid), set())
            self.role.refresh_from_db()
            self.assertEqual(self.role.last_updated, previous)
            self.assertEqual(
                get_character_corporation_roles(self.cid), {"FACTORY_MANAGER"}
            )
            self.assertEqual(
                get_character_corporation_roles(self.cid), {"FACTORY_MANAGER"}
            )
            self.assertEqual(fetch.call_count, 2)
            for call in fetch.call_args_list:
                self.assertTrue(call.kwargs["force_refresh"])
                self.assertEqual(call.kwargs["token_obj"].pk, self.grant.pk)

    def test_material_uses_only_global_director_and_renews_a_stale_snapshot_once(self):
        with patch.object(
            shared_client,
            "fetch_character_corporation_roles",
            return_value={"roles": [], "roles_at_hq": ["Director"]},
        ) as fetch:
            self.assertEqual(_find_director_character(self.user, self.corp), self.cid)
            fetch.assert_not_called()
            previous = self.invalidate("stale")
            self.assertIsNone(_find_director_character(self.user, self.corp))
            self.assertIsNone(_find_director_character(self.user, self.corp))
            fetch.assert_called_once_with(
                self.cid, force_refresh=True, token_obj=self.grant
            )
            self.role.refresh_from_db()
            self.assertGreater(self.role.last_updated, previous)
            self.assertEqual(self.role.roles, [])

    def test_structure_targets_require_fresh_current_roles_and_the_grants_owner(self):
        with patch.object(shared_client, "fetch_character_corporation_roles") as fetch:
            targets = industry_structure_sync.get_available_structure_sync_targets
            select = industry_structure_sync._get_character_for_scope
            self.assertEqual([row["character_id"] for row in targets()], [self.cid])
            self.assertEqual(select(self.corp), self.cid)
            for reason in ("stale", "owner", "corporation", "unassigned"):
                with self.subTest(reason=reason):
                    self.invalidate(reason)
                    self.assertEqual(targets(), [])
                    with self.assertRaises(ESITokenError):
                        select(self.corp)
            self.snapshot(["Station_Manager"])
            Token.objects.filter(pk=self.grant.pk).update(user=self.other)
            self.assertEqual(targets(), [])
            with self.assertRaises(ESITokenError):
                select(self.corp)
            fetch.assert_not_called()

    def test_asset_director_fallback_uses_only_fresh_current_roles_without_esi_renewal(
        self,
    ):
        with (
            patch.object(shared_client, "fetch_character_corporation_roles") as roles,
            patch.object(asset_cache, "_cache_corp_structure_names", return_value={}),
            patch.object(
                shared_client, "fetch_structure_name", return_value="Station"
            ) as fetch,
        ):
            for index, reason in enumerate(
                ("stale", "owner", "corporation", "unassigned", "valid")
            ):
                with self.subTest(reason=reason):
                    self.invalidate(reason)
                    structure = 1020000000000 + index
                    fetch.reset_mock()
                    asset_cache.resolve_structure_names(
                        [structure], user=self.user, corporation_id=self.corp
                    )
                    if reason == "valid":
                        fetch.assert_called_once_with(structure, self.cid)
                    else:
                        fetch.assert_not_called()
            roles.assert_not_called()

    def test_transferred_character_does_not_use_former_owners_grant_or_roles(self):
        CharacterOwnership.objects.filter(character=self.character).update(
            user=self.other
        )
        with patch.object(
            shared_client,
            "fetch_character_corporation_roles",
            return_value={"roles": ["Director"]},
        ) as fetch:
            self.assertIsNone(_find_director_character(self.user, self.corp))
            self.assertEqual(
                industry_structure_sync.get_available_structure_sync_targets(), []
            )
            self.assertEqual(get_character_corporation_roles(self.cid), set())
            fetch.assert_not_called()
            self.assertTrue(Token.objects.filter(pk=self.grant.pk).exists())

    def test_owner_change_during_refresh_discards_role_response(self):
        previous = self.invalidate("stale")

        def transfer(*args, **kwargs):
            CharacterOwnership.objects.filter(character=self.character).update(
                user=self.other
            )
            return {"roles": ["Director"]}

        with patch.object(
            shared_client, "fetch_character_corporation_roles", side_effect=transfer
        ):
            self.assertEqual(get_character_corporation_roles(self.cid), set())
        self.role.refresh_from_db()
        self.assertEqual(self.role.last_updated, previous)
        self.assertEqual(self.role.owner_user_id, self.user.pk)

    def test_valid_material_refresh_recovers_from_a_missing_snapshot(self):
        self.role.delete()
        with patch.object(
            shared_client,
            "fetch_character_corporation_roles",
            return_value={"roles": ["Director"]},
        ) as fetch:
            self.assertEqual(_find_director_character(self.user, self.corp), self.cid)
            self.assertEqual(_find_director_character(self.user, self.corp), self.cid)
            fetch.assert_called_once_with(
                self.cid, force_refresh=True, token_obj=self.grant
            )

    def test_material_tries_another_owned_character_after_304_then_reuses_its_roles(
        self,
    ):
        self.invalidate("stale")
        additional = EveCharacter.objects.create(
            character_id=self.cid + 1,
            character_name="Additional Pilot",
            corporation_id=self.corp,
            corporation_name=self.character.corporation_name,
            corporation_ticker=self.character.corporation_ticker,
        )
        CharacterOwnership.objects.create(
            character=additional, user=self.user, owner_hash="additional-owner"
        )
        fallback = Token.objects.create(
            user=self.user,
            character_id=additional.character_id,
            character_name=additional.character_name,
            character_owner_hash="additional-owner",
            token_type="character",
            access_token="synthetic-additional-access",
            refresh_token="synthetic-additional-refresh",
        )
        fallback.scopes.set(self.grant.scopes.all())
        Token.objects.filter(pk=fallback.pk).update(
            created=timezone.now() - timedelta(minutes=1)
        )
        with patch.object(
            shared_client,
            "fetch_character_corporation_roles",
            side_effect=[ESIUnmodifiedError("304"), {"roles": ["Director"]}],
        ) as fetch:
            for _ in range(2):
                self.assertEqual(
                    _find_director_character(self.user, self.corp),
                    additional.character_id,
                )
            self.assertEqual(
                [call.kwargs["token_obj"].pk for call in fetch.call_args_list],
                [self.grant.pk, fallback.pk],
            )

    def test_personal_structure_fallback_uses_own_director_without_requiring_corp_id(
        self,
    ):
        structure_id = 1020000000009
        with (
            patch.object(shared_client, "fetch_character_corporation_roles") as roles,
            patch.object(
                shared_client, "fetch_structure_name", return_value="Personal location"
            ) as fetch,
        ):
            names = asset_cache.resolve_structure_names([structure_id], user=self.user)
            self.assertEqual(names[structure_id], "Personal location")
            fetch.assert_called_once_with(structure_id, self.cid)
            # Personal resolution has no corporation context for a local role.
            CharacterRoles.objects.filter(pk=self.role.pk).update(
                roles=[], roles_at_hq=["Director"]
            )
            fetch.reset_mock()
            asset_cache.resolve_structure_names([structure_id + 1], user=self.user)
            fetch.assert_not_called()
            roles.assert_not_called()
