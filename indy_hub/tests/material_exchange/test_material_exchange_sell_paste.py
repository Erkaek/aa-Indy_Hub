"""Tests for the Material Exchange sell paste-import flow."""

# Standard Library
import json
import re
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

# Django
from django.contrib.auth.models import Permission, User
from django.contrib.messages import get_messages
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.cache import cache
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

# Alliance Auth
from allianceauth.authentication.models import CharacterOwnership, UserProfile
from allianceauth.eveonline.models import EveCharacter

# AA Example App
from indy_hub.models import (
    CachedCharacterAsset,
    MaterialExchangeConfig,
    MaterialExchangeSellOrder,
)
from indy_hub.services.material_exchange_assets import (
    SELL_ASSETS_REFRESH_PROGRESS_TTL_SECONDS,
    material_exchange_sell_assets_progress_key,
)
from indy_hub.views.material_exchange import (
    _build_sell_paste_catalog,
    material_exchange_sell,
    material_exchange_sell_assets_refresh_start,
    material_exchange_sell_resolve_paste_items,
)


def assign_main_character(user: User, *, character_id: int) -> EveCharacter:
    character, _ = EveCharacter.objects.get_or_create(
        character_id=character_id,
        defaults={
            "character_name": f"Pilot {character_id}",
            "corporation_id": 2_000_000,
            "corporation_name": "Test Corp",
            "corporation_ticker": "TEST",
        },
    )
    CharacterOwnership.objects.update_or_create(
        user=user,
        character=character,
        defaults={"owner_hash": f"hash-{character_id}-{user.id}"},
    )
    profile, _ = UserProfile.objects.get_or_create(user=user)
    profile.main_character = character
    profile.save(update_fields=["main_character"])
    return character


def grant_indy_permissions(user: User, *codenames: str) -> None:
    required = {"can_access_indy_hub"}
    required.update(codenames)
    permissions = Permission.objects.filter(codename__in=required)
    found = {perm.codename: perm for perm in permissions}
    missing = required - found.keys()
    if missing:
        raise AssertionError(f"Missing permissions: {sorted(missing)}")
    user.user_permissions.add(*found.values())


class MaterialExchangeSellPasteTests(TestCase):
    def setUp(self) -> None:
        self.factory = RequestFactory()
        self.user = User.objects.create_user("sellpaste", password="secret123")
        self.character = assign_main_character(self.user, character_id=7_021_001)
        grant_indy_permissions(self.user)
        self.config = MaterialExchangeConfig.objects.create(
            corporation_id=self.character.corporation_id,
            structure_id=60_003_760,
            structure_name="C-N4OD - Fountain of Life",
            sell_markup_percent=Decimal("5.00"),
            sell_markup_base="buy",
            is_active=True,
            last_stock_sync=timezone.now(),
        )

        self.view = material_exchange_sell
        while hasattr(self.view, "__wrapped__"):
            self.view = self.view.__wrapped__

    def _prepare_request(self, request):
        if (
            request.method == "GET"
            and request.path == reverse("indy_hub:material_exchange_sell")
            and request.headers.get("X-Requested-With") != "XMLHttpRequest"
        ):
            query = request.GET.copy()
            query["load_data"] = "1"
            request.GET = query
        request.user = self.user
        middleware = SessionMiddleware(lambda req: None)
        middleware.process_request(request)
        request.session.save()
        setattr(request, "_messages", FallbackStorage(request))
        return request

    def test_post_creates_sell_order_from_paste_quantities_json(self) -> None:
        request = self._prepare_request(
            self.factory.post(
                reverse("indy_hub:material_exchange_sell"),
                {
                    "sell_input_mode": "paste",
                    "paste_quantities_json": json.dumps({"34": 4}),
                    "character_id": str(self.character.character_id),
                    "order_reference": "INDY-PASTE-0001",
                },
            )
        )

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_config",
                return_value=self.config,
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_user_assets_for_structure",
                return_value=({34: 10}, False),
            ),
            patch(
                "indy_hub.views.material_exchange._get_allowed_type_ids_for_config",
                return_value={34},
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_fuzzwork_prices",
                return_value={34: {"buy": Decimal("5.00"), "sell": Decimal("6.00")}},
            ),
            patch(
                "indy_hub.views.material_exchange.get_type_name",
                return_value="Tritanium",
            ),
        ):
            response = self.view(request, tokens=[])

        self.assertEqual(response.status_code, 302)

        order = MaterialExchangeSellOrder.objects.get(order_reference="INDY-PASTE-0001")
        self.assertEqual(order.status, MaterialExchangeSellOrder.Status.DRAFT)
        self.assertEqual(order.character_id, self.character.character_id)
        self.assertEqual(order.rounded_total_price, Decimal("21"))
        self.assertEqual(order.items.count(), 1)

        order_item = order.items.get()
        self.assertEqual(order_item.type_id, 34)
        self.assertEqual(order_item.type_name, "Tritanium")
        self.assertEqual(order_item.quantity, 4)
        self.assertEqual(order_item.unit_price, Decimal("5.25"))
        self.assertEqual(order_item.total_price, Decimal("21.00"))
        self.assertEqual(
            response.headers["Location"],
            reverse("indy_hub:sell_order_detail", args=[order.id]),
        )

    def test_post_rejects_line_total_that_exceeds_database_precision(self) -> None:
        self.config.sell_price_overrides = {"34": "999999999999999999.99"}
        request = self._prepare_request(
            self.factory.post(
                reverse("indy_hub:material_exchange_sell"),
                {
                    "sell_input_mode": "paste",
                    "paste_quantities_json": json.dumps({"34": 2}),
                    "order_reference": "INDY-PASTE-OVERFLOW",
                },
            )
        )

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_config",
                return_value=self.config,
            ),
            patch(
                "indy_hub.views.material_exchange._get_allowed_type_ids_for_config",
                return_value={34},
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_fuzzwork_prices",
                return_value={},
            ),
            patch(
                "indy_hub.views.material_exchange.get_type_name",
                return_value="Tritanium",
            ),
        ):
            response = self.view(request, tokens=[])

        self.assertEqual(response.status_code, 302)
        self.assertFalse(MaterialExchangeSellOrder.objects.exists())
        self.assertIn(
            "Tritanium has a line total that is too large.",
            [str(message) for message in get_messages(request)],
        )

    def test_post_rejects_aggregate_payout_that_exceeds_database_precision(
        self,
    ) -> None:
        type_ids = set(range(1000, 1101))
        self.config.sell_price_overrides = {
            str(type_id): "999999999999999999.99" for type_id in type_ids
        }
        request = self._prepare_request(
            self.factory.post(
                reverse("indy_hub:material_exchange_sell"),
                {
                    "sell_input_mode": "paste",
                    "paste_quantities_json": json.dumps(
                        {str(type_id): 1 for type_id in type_ids}
                    ),
                    "order_reference": "INDY-PASTE-TOTAL-OVERFLOW",
                },
            )
        )

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_config",
                return_value=self.config,
            ),
            patch(
                "indy_hub.views.material_exchange._get_allowed_type_ids_for_config",
                return_value=type_ids,
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_fuzzwork_prices",
                return_value={},
            ),
            patch(
                "indy_hub.views.material_exchange.get_type_name",
                side_effect=lambda type_id: f"Item {type_id}",
            ),
        ):
            response = self.view(request, tokens=[])

        self.assertEqual(response.status_code, 302)
        self.assertFalse(MaterialExchangeSellOrder.objects.exists())
        self.assertIn(
            "The total payout is too large. Split these items into smaller orders.",
            [str(message) for message in get_messages(request)],
        )

    def test_post_rejects_quantity_that_exceeds_database_range(self) -> None:
        self.config.sell_price_overrides = {"34": "0.01"}
        request = self._prepare_request(
            self.factory.post(
                reverse("indy_hub:material_exchange_sell"),
                {
                    "sell_input_mode": "paste",
                    "paste_quantities_json": json.dumps(
                        {"34": 9_223_372_036_854_775_808}
                    ),
                    "order_reference": "INDY-PASTE-QUANTITY-OVERFLOW",
                },
            )
        )

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_config",
                return_value=self.config,
            ),
            patch(
                "indy_hub.views.material_exchange._get_allowed_type_ids_for_config",
                return_value={34},
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_fuzzwork_prices",
                return_value={},
            ),
            patch(
                "indy_hub.views.material_exchange.get_type_name",
                return_value="Tritanium",
            ),
        ):
            response = self.view(request, tokens=[])

        self.assertEqual(response.status_code, 302)
        self.assertFalse(MaterialExchangeSellOrder.objects.exists())
        self.assertIn(
            "Tritanium has a quantity that is too large.",
            [str(message) for message in get_messages(request)],
        )

    def test_post_creates_sell_order_from_paste_even_when_item_is_not_on_selected_character(
        self,
    ) -> None:
        request = self._prepare_request(
            self.factory.post(
                reverse("indy_hub:material_exchange_sell"),
                {
                    "sell_input_mode": "paste",
                    "paste_quantities_json": json.dumps({"36": 7}),
                    "order_reference": "INDY-PASTE-0002",
                },
            )
        )

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_config",
                return_value=self.config,
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_user_assets_for_structure",
                return_value=({34: 10}, False),
            ),
            patch(
                "indy_hub.views.material_exchange._get_allowed_type_ids_for_config",
                return_value={34, 36},
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_fuzzwork_prices",
                return_value={36: {"buy": Decimal("7.00"), "sell": Decimal("8.00")}},
            ),
            patch(
                "indy_hub.views.material_exchange.get_type_name",
                return_value="Large Skill Injector",
            ),
        ):
            response = self.view(request, tokens=[])

        self.assertEqual(response.status_code, 302)

        order = MaterialExchangeSellOrder.objects.get(order_reference="INDY-PASTE-0002")
        self.assertEqual(order.status, MaterialExchangeSellOrder.Status.DRAFT)
        self.assertEqual(order.rounded_total_price, Decimal("52"))
        self.assertEqual(order.items.count(), 1)

        order_item = order.items.get()
        self.assertEqual(order_item.type_id, 36)
        self.assertEqual(order_item.type_name, "Large Skill Injector")
        self.assertEqual(order_item.quantity, 7)
        self.assertEqual(order_item.unit_price, Decimal("7.35"))
        self.assertEqual(order_item.total_price, Decimal("51.45"))
        self.assertEqual(
            response.headers["Location"],
            reverse("indy_hub:sell_order_detail", args=[order.id]),
        )

    def test_post_creates_sell_order_from_paste_without_assets_scope(self) -> None:
        request = self._prepare_request(
            self.factory.post(
                reverse("indy_hub:material_exchange_sell"),
                {
                    "sell_input_mode": "paste",
                    "paste_quantities_json": json.dumps({"34": 4}),
                    "order_reference": "INDY-PASTE-NOSCOPE",
                },
            )
        )

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_config",
                return_value=self.config,
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_user_assets_for_structure",
                side_effect=AssertionError("paste mode should not require assets"),
            ),
            patch(
                "indy_hub.views.material_exchange._get_allowed_type_ids_for_config",
                return_value={34},
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_fuzzwork_prices",
                return_value={34: {"buy": Decimal("5.00"), "sell": Decimal("6.00")}},
            ),
            patch(
                "indy_hub.views.material_exchange.get_type_name",
                return_value="Tritanium",
            ),
        ):
            response = self.view(request)

        self.assertEqual(response.status_code, 302)
        order = MaterialExchangeSellOrder.objects.get(
            order_reference="INDY-PASTE-NOSCOPE"
        )
        self.assertEqual(order.status, MaterialExchangeSellOrder.Status.DRAFT)
        self.assertEqual(order.items.count(), 1)

    def test_get_sell_page_renders_without_assets_scope_for_paste_mode(self) -> None:
        self.client.force_login(self.user)

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._ensure_sell_assets_refresh_started",
                return_value={
                    "running": False,
                    "finished": True,
                    "error": "missing_assets_scope",
                },
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_user_assets_for_structure_data",
                return_value=({}, {}, True),
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_user_assets_for_structure",
                return_value=({}, True),
            ),
        ):
            response = self.client.get(
                reverse("indy_hub:material_exchange_sell"), {"load_data": "1"}
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Paste import")
        self.assertContains(response, "Create Sell Order")
        self.assertContains(response, "Assets update")

    def test_get_stale_assets_does_not_auto_start_refresh(self) -> None:
        stale_time = timezone.now() - timedelta(hours=2)
        request = self._prepare_request(
            self.factory.get(reverse("indy_hub:material_exchange_sell"))
        )
        CachedCharacterAsset.objects.create(
            user=self.user,
            character_id=self.character.character_id,
            location_id=self.config.structure_id,
            type_id=34,
            quantity=5,
            synced_at=stale_time,
        )

        captured: dict[str, object] = {}

        def fake_render(_request, _template_name, context):
            captured["context"] = context
            return HttpResponse("ok")

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_config",
                return_value=self.config,
            ),
            patch(
                "indy_hub.views.material_exchange._ensure_sell_assets_refresh_started"
            ) as ensure_refresh_started,
            patch(
                "indy_hub.views.material_exchange._fetch_user_assets_for_structure_data",
                return_value=({}, {}, False),
            ),
            patch(
                "indy_hub.views.material_exchange.render",
                side_effect=fake_render,
            ),
        ):
            response = self.view(request)

        self.assertEqual(response.status_code, 200)
        ensure_refresh_started.assert_not_called()
        self.assertTrue(captured["context"]["sell_assets_stale"])

    def test_manual_assets_refresh_start_endpoint_starts_refresh(self) -> None:
        request = self._prepare_request(
            self.factory.post(
                reverse("indy_hub:material_exchange_sell_assets_refresh_start"),
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        )

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._ensure_sell_assets_refresh_started",
                return_value={"running": True, "finished": False, "error": None},
            ) as ensure_refresh_started,
        ):
            response = material_exchange_sell_assets_refresh_start(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            json.loads(response.content),
            {"running": True, "finished": False, "error": None},
        )
        ensure_refresh_started.assert_called_once_with(self.user)

    def test_post_shows_specific_error_when_paste_mode_has_no_accepted_items(
        self,
    ) -> None:
        request = self._prepare_request(
            self.factory.post(
                reverse("indy_hub:material_exchange_sell"),
                {
                    "sell_input_mode": "paste",
                    "paste_quantities_json": "{}",
                },
            )
        )

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_config",
                return_value=self.config,
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_user_assets_for_structure",
                return_value=({34: 10}, False),
            ),
            patch(
                "indy_hub.views.material_exchange._get_allowed_type_ids_for_config",
                return_value={34},
            ),
        ):
            response = self.view(request, tokens=[])

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.headers["Location"], reverse("indy_hub:material_exchange_sell")
        )
        self.assertFalse(MaterialExchangeSellOrder.objects.exists())
        self.assertIn(
            "Paste a list containing at least one accepted item.",
            [str(message) for message in get_messages(request)],
        )

    def test_get_builds_paste_catalog_with_accepted_and_rejected_items(self) -> None:
        request = self._prepare_request(
            self.factory.get(reverse("indy_hub:material_exchange_sell"))
        )
        captured: dict[str, object] = {}

        def fake_render(_request, _template_name, context):
            captured["context"] = context
            return HttpResponse("ok")

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_config",
                return_value=self.config,
            ),
            patch(
                "indy_hub.views.material_exchange._ensure_sell_assets_refresh_started",
                return_value={"running": False, "finished": True, "error": None},
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_user_assets_for_structure_data",
                return_value=(
                    {34: 10, 35: 5},
                    {self.character.character_id: {34: 10, 35: 5}},
                    False,
                ),
            ),
            patch(
                "indy_hub.views.material_exchange._get_allowed_type_ids_for_config",
                return_value={34},
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_fuzzwork_prices",
                return_value={34: {"buy": Decimal("5.00"), "sell": Decimal("6.00")}},
            ),
            patch(
                "indy_hub.views.material_exchange.get_type_name",
                side_effect=lambda type_id: {34: "Tritanium", 35: "Unrefined Goo"}[
                    type_id
                ],
            ),
            patch(
                "indy_hub.views.material_exchange._get_group_map",
                return_value={34: "Minerals", 35: "Gas Clouds"},
            ),
            patch("indy_hub.views.material_exchange.batch_cache_type_names"),
            patch(
                "indy_hub.views.material_exchange.render",
                side_effect=fake_render,
            ),
        ):
            response = self.view(request, tokens=[])

        self.assertEqual(response.status_code, 200)
        context = captured["context"]
        self.assertEqual(len(context["materials"]), 1)
        self.assertEqual(context["materials"][0]["type_name"], "Tritanium")

        catalog = {entry["type_name"]: entry for entry in context["sell_paste_catalog"]}
        self.assertEqual(catalog["Tritanium"]["status"], "accepted")
        self.assertEqual(catalog["Tritanium"]["available_qty"], 10)
        self.assertEqual(catalog["Tritanium"]["unit_price"], "5.25")
        self.assertEqual(catalog["Unrefined Goo"]["status"], "rejected")
        self.assertEqual(catalog["Unrefined Goo"]["reason"], "not_bought")

        rendered = render_to_string(
            "indy_hub/material_exchange/includes/sell_page_content.html",
            context,
            request=request,
        )
        match = re.search(
            r'<script id="sellPasteCatalogData" type="application/json">(.*?)</script>',
            rendered,
            re.S,
        )
        self.assertIsNotNone(match)
        rendered_catalog = json.loads(match.group(1))
        self.assertIsInstance(rendered_catalog, list)
        self.assertGreater(len(rendered_catalog), 0)
        self.assertIn("Tritanium", {entry["type_name"] for entry in rendered_catalog})

    def test_get_manual_sell_materials_are_paginated(self) -> None:
        request = self._prepare_request(
            self.factory.get(
                reverse("indy_hub:material_exchange_sell"),
                {"per_page": "25", "page": "2"},
            )
        )
        captured: dict[str, object] = {}

        asset_quantities = {type_id: 10 for type_id in range(1000, 1031)}
        price_payload = {
            type_id: {"buy": Decimal("5.00"), "sell": Decimal("6.00")}
            for type_id in asset_quantities
        }

        def fake_render(_request, _template_name, context):
            captured["context"] = context
            return HttpResponse("ok")

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_config",
                return_value=self.config,
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_user_assets_for_structure_data",
                return_value=(
                    asset_quantities,
                    {self.character.character_id: asset_quantities},
                    False,
                ),
            ),
            patch(
                "indy_hub.views.material_exchange._get_allowed_type_ids_for_config",
                return_value=set(asset_quantities.keys()),
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_fuzzwork_prices",
                return_value=price_payload,
            ),
            patch(
                "indy_hub.views.material_exchange.get_type_name",
                side_effect=lambda type_id: f"Item {type_id}",
            ),
            patch(
                "indy_hub.views.material_exchange._get_group_map",
                return_value={type_id: "Minerals" for type_id in asset_quantities},
            ),
            patch("indy_hub.views.material_exchange.batch_cache_type_names"),
            patch(
                "indy_hub.views.material_exchange.render",
                side_effect=fake_render,
            ),
        ):
            response = self.view(request)

        self.assertEqual(response.status_code, 200)
        context = captured["context"]
        self.assertTrue(context["sell_is_paginated"])
        self.assertEqual(context["sell_page_obj"].paginator.count, 31)
        self.assertEqual(context["sell_page_obj"].number, 2)
        self.assertEqual(len(context["materials"]), 6)

    def test_get_marks_known_item_on_other_character_as_accepted_with_warning(
        self,
    ) -> None:
        request = self._prepare_request(
            self.factory.get(
                reverse("indy_hub:material_exchange_sell"),
                {"character": str(self.character.character_id)},
            )
        )
        captured: dict[str, object] = {}

        other_character_id = self.character.character_id + 1

        def fake_render(_request, _template_name, context):
            captured["context"] = context
            return HttpResponse("ok")

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_config",
                return_value=self.config,
            ),
            patch(
                "indy_hub.views.material_exchange._ensure_sell_assets_refresh_started",
                return_value={"running": False, "finished": True, "error": None},
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_user_assets_for_structure_data",
                return_value=(
                    {34: 10, 36: 3, 35: 5, 37: 8},
                    {
                        self.character.character_id: {34: 10, 35: 5, 37: 8},
                        other_character_id: {36: 3},
                    },
                    False,
                ),
            ),
            patch(
                "indy_hub.views.material_exchange._get_allowed_type_ids_for_config",
                return_value={34, 36, 37},
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_fuzzwork_prices",
                return_value={
                    34: {"buy": Decimal("5.00"), "sell": Decimal("6.00")},
                    36: {"buy": Decimal("7.00"), "sell": Decimal("8.00")},
                    37: {"buy": Decimal("9.00"), "sell": Decimal("0")},
                },
            ),
            patch(
                "indy_hub.views.material_exchange.get_type_name",
                side_effect=lambda type_id: {
                    34: "Tritanium",
                    35: "Unrefined Goo",
                    36: "Large Skill Injector",
                    37: "Compressed Bitumens",
                }[type_id],
            ),
            patch(
                "indy_hub.views.material_exchange._get_group_map",
                return_value={
                    34: "Minerals",
                    35: "Gas Clouds",
                    36: "Skill Injectors",
                    37: "Moon Ore",
                },
            ),
            patch(
                "indy_hub.views.material_exchange._resolve_user_character_names_map",
                return_value={
                    self.character.character_id: self.character.character_name,
                    other_character_id: f"Pilot {other_character_id}",
                },
            ),
            patch("indy_hub.views.material_exchange.batch_cache_type_names"),
            patch(
                "indy_hub.views.material_exchange.render",
                side_effect=fake_render,
            ),
        ):
            response = self.view(request, tokens=[])

        self.assertEqual(response.status_code, 200)
        context = captured["context"]
        catalog = {entry["type_name"]: entry for entry in context["sell_paste_catalog"]}

        self.assertEqual(catalog["Tritanium"]["status"], "accepted")
        self.assertEqual(catalog["Large Skill Injector"]["status"], "accepted")
        self.assertEqual(catalog["Large Skill Injector"]["reason"], "not_on_character")
        self.assertEqual(catalog["Large Skill Injector"]["available_qty"], 0)
        self.assertEqual(catalog["Large Skill Injector"]["total_available_qty"], 3)
        self.assertFalse(catalog["Large Skill Injector"]["enforce_available_qty"])
        self.assertEqual(catalog["Unrefined Goo"]["status"], "rejected")
        self.assertEqual(catalog["Unrefined Goo"]["reason"], "not_bought")
        self.assertEqual(catalog["Compressed Bitumens"]["status"], "rejected")
        self.assertEqual(catalog["Compressed Bitumens"]["reason"], "no_reliable_price")

    def test_paste_catalog_keeps_accepted_visible_items(self) -> None:
        with (
            patch(
                "indy_hub.views.material_exchange.get_type_name",
                side_effect=lambda type_id: {34: "Tritanium", 35: "Pyerite"}[type_id],
            ),
            patch(
                "indy_hub.views.material_exchange._get_group_map",
                return_value={34: "Minerals", 35: "Minerals"},
            ),
            patch("indy_hub.views.material_exchange.batch_cache_type_names"),
        ):
            catalog = {
                entry["type_name"]: entry
                for entry in _build_sell_paste_catalog(
                    raw_assets_by_type={35: 5},
                    selected_raw_assets_by_type={34: 10, 35: 5},
                    accepted_by_type_id={
                        34: {
                            "type_id": 34,
                            "type_name": "Tritanium",
                            "group_name": "Minerals",
                            "buy_price_from_member": Decimal("5.25"),
                        }
                    },
                )
            }

        self.assertEqual(catalog["Tritanium"]["status"], "accepted")
        self.assertEqual(catalog["Tritanium"]["name_key"], "tritanium")
        self.assertEqual(catalog["Tritanium"]["available_qty"], 10)

    def test_resolve_paste_items_finds_accepted_item_from_sde(self) -> None:
        request = self._prepare_request(
            self.factory.post(
                reverse("indy_hub:material_exchange_sell_resolve_paste_items"),
                data=json.dumps(
                    {
                        "names": ["tritanium"],
                        "character_id": self.character.character_id,
                    }
                ),
                content_type="application/json",
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        )

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_config",
                return_value=self.config,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_location_ids",
                return_value=[self.config.structure_id],
            ),
            patch(
                "indy_hub.views.material_exchange._resolve_sde_item_types_by_name",
                return_value={
                    "tritanium": {
                        "type_id": 34,
                        "type_name": "Tritanium",
                        "group_name": "Minerals",
                    }
                },
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_user_assets_for_structure_data",
                return_value=(
                    {34: 2_500},
                    {self.character.character_id: {34: 2_500}},
                    False,
                ),
            ),
            patch(
                "indy_hub.views.material_exchange._get_allowed_type_ids_for_config",
                return_value={34},
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_fuzzwork_prices",
                return_value={34: {"buy": Decimal("5.00"), "sell": Decimal("6.00")}},
            ),
        ):
            response = material_exchange_sell_resolve_paste_items(request)

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        tritanium = payload["items"]["tritanium"]
        self.assertTrue(tritanium["found"])
        self.assertEqual(tritanium["item"]["status"], "accepted")
        self.assertEqual(tritanium["item"]["type_name"], "Tritanium")
        self.assertEqual(tritanium["item"]["available_qty"], 2_500)
        self.assertEqual(tritanium["item"]["unit_price"], "5.25")

    def test_resolve_paste_items_rejects_hub_item_with_unreliable_market_price(
        self,
    ) -> None:
        request = self._prepare_request(
            self.factory.post(
                reverse("indy_hub:material_exchange_sell_resolve_paste_items"),
                data=json.dumps(
                    {
                        "names": ["Azariel"],
                        "character_id": self.character.character_id,
                    }
                ),
                content_type="application/json",
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        )

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_config",
                return_value=self.config,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_location_ids",
                return_value=[self.config.structure_id],
            ),
            patch(
                "indy_hub.views.material_exchange._resolve_sde_item_types_by_name",
                return_value={
                    "azariel": {
                        "type_id": 900001,
                        "type_name": "Azariel",
                        "group_name": "Ships",
                    }
                },
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_user_assets_for_structure_data",
                return_value=({}, {}, False),
            ),
            patch(
                "indy_hub.views.material_exchange._get_allowed_type_ids_for_config",
                return_value={900001},
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_fuzzwork_prices",
                return_value={
                    900001: {"buy": Decimal("54890000"), "sell": Decimal("0")}
                },
            ),
        ):
            response = material_exchange_sell_resolve_paste_items(request)

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        azariel = payload["items"]["azariel"]
        self.assertTrue(azariel["found"])
        self.assertEqual(azariel["item"]["status"], "rejected")
        self.assertEqual(azariel["item"]["reason"], "no_reliable_price")
        self.assertTrue(azariel["item"]["enforce_available_qty"])

    def _resolve_sparse_market_test_item(
        self,
        *,
        jita_buy: Decimal,
        jita_sell: Decimal,
        configured_price: Decimal | None = None,
    ) -> dict:
        type_id = 28617
        self.config.sell_price_overrides = (
            {str(type_id): format(configured_price, ".2f")}
            if configured_price is not None
            else {}
        )
        request = self._prepare_request(
            self.factory.post(
                reverse("indy_hub:material_exchange_sell_resolve_paste_items"),
                data=json.dumps(
                    {
                        "names": ["Banidine"],
                        "character_id": self.character.character_id,
                    }
                ),
                content_type="application/json",
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        )

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_config",
                return_value=self.config,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_location_ids",
                return_value=[self.config.structure_id],
            ),
            patch(
                "indy_hub.views.material_exchange._resolve_sde_item_types_by_name",
                return_value={
                    "banidine": {
                        "type_id": type_id,
                        "type_name": "Banidine",
                        "group_name": "Ores",
                    }
                },
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_user_assets_for_structure_data",
                return_value=(
                    {type_id: 100},
                    {self.character.character_id: {type_id: 100}},
                    False,
                ),
            ),
            patch(
                "indy_hub.views.material_exchange._get_allowed_type_ids_for_config",
                return_value={type_id},
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_fuzzwork_prices",
                return_value={type_id: {"buy": jita_buy, "sell": jita_sell}},
            ),
        ):
            response = material_exchange_sell_resolve_paste_items(request)

        self.assertEqual(response.status_code, 200)
        return json.loads(response.content)["items"]["banidine"]["item"]

    def test_resolve_paste_items_preserves_fractional_markup(self) -> None:
        item = self._resolve_sparse_market_test_item(
            jita_buy=Decimal("0.50"), jita_sell=Decimal("1")
        )
        self.assertEqual(item["unit_price"], "0.525")

    def test_resolve_paste_items_rejects_missing_buy_price(self) -> None:
        item = self._resolve_sparse_market_test_item(
            jita_buy=Decimal("0"),
            jita_sell=Decimal("50"),
        )

        self.assertEqual(item["status"], "rejected")
        self.assertEqual(item["reason"], "no_reliable_price")

    def test_resolve_paste_items_accepts_fixed_price_without_market_sides(
        self,
    ) -> None:
        item = self._resolve_sparse_market_test_item(
            jita_buy=Decimal("0"),
            jita_sell=Decimal("0"),
            configured_price=Decimal("42.50"),
        )

        self.assertEqual(item["status"], "accepted")
        self.assertEqual(item["unit_price"], "42.50")

    def test_resolve_paste_items_keeps_db_found_item_out_of_unknown(self) -> None:
        request = self._prepare_request(
            self.factory.post(
                reverse("indy_hub:material_exchange_sell_resolve_paste_items"),
                data=json.dumps({"names": ["Tritanium"]}),
                content_type="application/json",
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        )

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_config",
                return_value=self.config,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_location_ids",
                return_value=[self.config.structure_id],
            ),
            patch(
                "indy_hub.views.material_exchange._resolve_sde_item_types_by_name",
                return_value={
                    "tritanium": {
                        "type_id": 34,
                        "type_name": "Tritanium",
                        "group_name": "Minerals",
                    }
                },
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_user_assets_for_structure_data",
                return_value=({}, {}, False),
            ),
            patch(
                "indy_hub.views.material_exchange._get_allowed_type_ids_for_config",
                return_value=set(),
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_fuzzwork_prices",
            ) as fetch_prices,
        ):
            response = material_exchange_sell_resolve_paste_items(request)

        self.assertEqual(response.status_code, 200)
        fetch_prices.assert_not_called()
        payload = json.loads(response.content)
        tritanium = payload["items"]["tritanium"]
        self.assertTrue(tritanium["found"])
        self.assertEqual(tritanium["item"]["status"], "rejected")
        self.assertEqual(tritanium["item"]["reason"], "not_bought")

    def test_resolve_paste_items_marks_only_db_misses_unknown(self) -> None:
        request = self._prepare_request(
            self.factory.post(
                reverse("indy_hub:material_exchange_sell_resolve_paste_items"),
                data=json.dumps({"names": ["Definitely Not An Eve Item"]}),
                content_type="application/json",
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        )

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_config",
                return_value=self.config,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_location_ids",
                return_value=[self.config.structure_id],
            ),
            patch(
                "indy_hub.views.material_exchange._resolve_sde_item_types_by_name",
                return_value={},
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_user_assets_for_structure_data",
                return_value=({}, {}, False),
            ),
            patch(
                "indy_hub.views.material_exchange._get_allowed_type_ids_for_config",
                return_value={34},
            ),
        ):
            response = material_exchange_sell_resolve_paste_items(request)

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        missing = payload["items"]["definitely not an eve item"]
        self.assertFalse(missing["found"])

    def test_resolve_paste_items_ignores_invalid_utf8_body(self) -> None:
        request = self._prepare_request(
            self.factory.generic(
                "POST",
                reverse("indy_hub:material_exchange_sell_resolve_paste_items"),
                data=b"\xff\xfe\x00",
                content_type="application/json",
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        )

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_config",
                return_value=self.config,
            ),
            patch(
                "indy_hub.views.material_exchange._resolve_sde_item_types_by_name",
            ) as resolve_names,
            patch(
                "indy_hub.views.material_exchange._fetch_user_assets_for_structure_data",
                return_value=({}, {}, False),
            ),
            patch(
                "indy_hub.views.material_exchange._get_allowed_type_ids_for_config",
                return_value={34},
            ),
        ):
            response = material_exchange_sell_resolve_paste_items(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content), {"items": {}})
        resolve_names.assert_called_once_with([])

    def test_get_ajax_character_switch_returns_fragment_html(self) -> None:
        other_character = assign_main_character(
            self.user, character_id=self.character.character_id + 1
        )
        request = self._prepare_request(
            self.factory.get(
                reverse("indy_hub:material_exchange_sell"),
                {"character": str(other_character.character_id)},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        )

        with (
            patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._get_material_exchange_config",
                return_value=self.config,
            ),
            patch(
                "indy_hub.views.material_exchange._ensure_sell_assets_refresh_started",
                return_value={"running": False, "finished": True, "error": None},
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_user_assets_for_structure_data",
                return_value=(
                    {34: 10, 35: 2},
                    {
                        self.character.character_id: {34: 10},
                        other_character.character_id: {35: 2},
                    },
                    False,
                ),
            ),
            patch(
                "indy_hub.views.material_exchange._get_allowed_type_ids_for_config",
                return_value={34, 35},
            ),
            patch(
                "indy_hub.views.material_exchange._fetch_fuzzwork_prices",
                return_value={
                    34: {"buy": Decimal("5.00"), "sell": Decimal("6.00")},
                    35: {"buy": Decimal("7.00"), "sell": Decimal("8.00")},
                },
            ),
            patch(
                "indy_hub.views.material_exchange.get_type_name",
                side_effect=lambda type_id: {34: "Tritanium", 35: "Pyerite"}[type_id],
            ),
            patch(
                "indy_hub.views.material_exchange._get_group_map",
                return_value={34: "Minerals", 35: "Minerals"},
            ),
            patch("indy_hub.views.material_exchange.batch_cache_type_names"),
            patch(
                "indy_hub.views.material_exchange._get_corp_name_for_hub",
                return_value="Test Corp",
            ),
            patch(
                "indy_hub.views.material_exchange._build_nav_context",
                return_value={},
            ),
            patch(
                "indy_hub.views.material_exchange.build_nav_context",
                return_value={},
            ),
        ):
            response = self.view(request, tokens=[])

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertIn('id="sellCharacterSelect"', payload["html"])
        self.assertIn("Pyerite", payload["html"])
        self.assertNotIn('<div class="page-header mb-4">', payload["html"])

    def test_get_does_not_restart_recent_finished_asset_refresh(self) -> None:
        request = self._prepare_request(
            self.factory.get(reverse("indy_hub:material_exchange_sell"))
        )
        progress_key = material_exchange_sell_assets_progress_key(self.user.id)
        now_ts = timezone.now().timestamp()
        cache.set(
            progress_key,
            {
                "running": False,
                "finished": True,
                "error": "no_assets_fetched",
                "total": 1,
                "done": 1,
                "failed": 0,
                "started_at": now_ts - 30,
                "last_progress_at": now_ts,
            },
            SELL_ASSETS_REFRESH_PROGRESS_TTL_SECONDS,
        )

        def fake_render(_request, _template_name, context):
            return HttpResponse("ok")

        try:
            with (
                patch("indy_hub.views.material_exchange.emit_view_analytics_event"),
                patch(
                    "indy_hub.views.material_exchange._is_material_exchange_enabled",
                    return_value=True,
                ),
                patch(
                    "indy_hub.views.material_exchange._get_material_exchange_config",
                    return_value=self.config,
                ),
                patch(
                    "indy_hub.views.material_exchange._ensure_sell_assets_refresh_started"
                ) as ensure_refresh_started,
                patch(
                    "indy_hub.views.material_exchange._fetch_user_assets_for_structure_data",
                    return_value=({}, {}, False),
                ),
                patch(
                    "indy_hub.views.material_exchange.render",
                    side_effect=fake_render,
                ),
            ):
                response = self.view(request, tokens=[])
        finally:
            cache.delete(progress_key)

        self.assertEqual(response.status_code, 200)
        ensure_refresh_started.assert_not_called()
