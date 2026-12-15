"""Sell reservations apply to the selected pilot and survive competing requests."""

# Standard Library
import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch

# Third Party
from bs4 import BeautifulSoup

# Django
from django.contrib.auth.models import User
from django.db import connections
from django.test import Client, TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse

# AA Example App
from indy_hub.models import (
    CachedCharacterAsset,
    MaterialExchangeConfig,
    MaterialExchangeSellOrder,
    MaterialExchangeSellOrderItem,
)
from indy_hub.tests.test_smoke import assign_main_character, grant_indy_permissions
from indy_hub.views import material_exchange as exchange


class SellFixture:
    character_id = 7031001
    location_id = 60003760

    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(username="manual-seller")
        assign_main_character(self.user, character_id=self.character_id)
        grant_indy_permissions(self.user)
        self.client.force_login(self.user)
        self.url = reverse("indy_hub:material_exchange_sell")
        self.config = MaterialExchangeConfig.objects.create(
            corporation_id=2000000,
            structure_id=self.location_id,
            allowed_type_ids_sell=list(range(34, 65)),
        )
        self.add_asset(34, 10)
        self.prices = {
            i: {"buy": Decimal("5"), "sell": Decimal("6")} for i in range(34, 65)
        }
        self.fetch = self.enterContext(
            patch.object(exchange, "_fetch_fuzzwork_prices", return_value=self.prices)
        )
        self.enterContext(
            patch.object(exchange, "get_type_name", side_effect=lambda i: f"Item {i}")
        )
        self.enterContext(patch.object(exchange, "_get_group_map", return_value={}))
        self.enterContext(patch.object(exchange, "batch_cache_type_names"))
        self.enterContext(
            patch.object(exchange, "_get_corp_name_for_hub", return_value="Test")
        )

    def add_asset(self, type_id, quantity, *, character_id=None, location_id=None):
        return CachedCharacterAsset.objects.create(
            user=self.user,
            character_id=character_id or self.character_id,
            location_id=location_id or self.location_id,
            type_id=type_id,
            quantity=quantity,
        )

    def manual(self, qty, **fields):
        return self.client.post(
            self.url,
            {
                "sell_input_mode": "manual",
                "character_id": self.character_id,
                "qty_34": qty,
                **fields,
            },
        )

    def fragment(self, **params):
        response = self.client.get(
            self.url, params, headers={"x-requested-with": "XMLHttpRequest"}
        )
        self.assertEqual(response.status_code, 200)
        return BeautifulSoup(response.json()["html"], "html.parser")


class SellReservationTests(SellFixture, TestCase):
    def test_locale_and_paste_catalog_keep_exact_prices_until_order_rounding(self):
        self.config.sell_markup_percent = Decimal("5")
        self.config.save()
        self.prices[34]["buy"] = Decimal("0.50")
        for language, display in (("en", "0.525"), ("de", "0,525"), ("fr-fr", "0,525")):
            with self.subTest(language=language):
                self.client.cookies["django_language"] = language
                html = self.fragment()
                row = html.select_one("#qty-34").find_parent("tr")
                self.assertEqual(row["data-unit-price"], "0.525")
                self.assertIn(f"{display} ISK", row.get_text())
                prices = json.loads(html.select_one("#sellPasteCatalogData").string)
                self.assertEqual(
                    next(p["unit_price"] for p in prices if p["type_id"] == 34), "0.525"
                )
        self.manual(1)
        item = MaterialExchangeSellOrderItem.objects.get()
        self.assertEqual(item.unit_price, Decimal("0.525"))
        self.assertEqual(item.total_price, Decimal("0.525"))
        self.assertEqual(item.order.total_price, Decimal("1"))
        self.client.post(
            self.url,
            {
                "sell_input_mode": "paste",
                "paste_quantities_json": json.dumps({"34": 1000}),
            },
        )
        pasted = MaterialExchangeSellOrderItem.objects.get(quantity=1000)
        self.assertEqual(pasted.unit_price, Decimal("0.525"))
        self.assertEqual(pasted.order.total_price, Decimal("525"))
        self.assertEqual(
            pasted.order.update_rounded_total_price(save=False), Decimal("525")
        )

    def test_full_reservation_stays_zero_and_repeated_post_is_refused(self):
        self.manual(10)
        html = self.fragment()
        qty = html.select_one("#qty-34")
        self.assertEqual(qty["max"], "0")
        self.assertEqual(qty["data-max"], "0")
        row = qty.find_parent("tr")
        self.assertTrue(qty.has_attr("disabled"))
        self.assertTrue(
            row.select_one('button[data-action="max"]').has_attr("disabled")
        )
        self.assertEqual(row["data-max-qty"], "0")
        self.assertIn("Reserved 10", row.get_text())
        self.assertIn("Max: 0", row.get_text())
        self.assertRedirects(self.manual(10), self.url, fetch_redirect_response=False)
        self.assertEqual(MaterialExchangeSellOrder.objects.count(), 1)
        self.assertEqual(MaterialExchangeSellOrderItem.objects.get().quantity, 10)

    def test_partial_reservation_and_all_or_nothing_validation(self):
        self.add_asset(35, 10)
        self.manual(6)
        self.assertRedirects(
            self.manual(5, qty_35=1), self.url, fetch_redirect_response=False
        )
        self.assertEqual(MaterialExchangeSellOrderItem.objects.count(), 1)
        self.manual(4)
        self.assertCountEqual(
            MaterialExchangeSellOrderItem.objects.values_list("quantity", flat=True),
            [6, 4],
        )

    def test_released_orders_and_other_pilots_do_not_reduce_stock(self):
        self.manual(10)
        MaterialExchangeSellOrder.objects.update(
            status=MaterialExchangeSellOrder.Status.CANCELLED
        )
        alt = self.character_id + 1
        assign_main_character(self.user, character_id=alt)
        self.add_asset(34, 20, character_id=alt)
        self.manual(20, character_id=alt)
        self.manual(10)
        self.assertCountEqual(
            MaterialExchangeSellOrder.objects.filter(status="draft").values_list(
                "character_id", flat=True
            ),
            [self.character_id, alt],
        )

    def test_cannot_pool_characters_locations_or_use_a_stale_ownership(self):
        alt = self.character_id + 1
        assign_main_character(self.user, character_id=alt)
        self.add_asset(34, 20, character_id=alt)
        self.add_asset(34, 50, location_id=self.location_id + 1)
        self.add_asset(34, 20, character_id=alt + 1)
        for character, qty in (
            (self.character_id, 11),
            (alt + 1, 1),
            ("", 1),
            ("bad", 1),
            (0, 1),
            (2**63, 1),
        ):
            with self.subTest(character=character):
                self.assertRedirects(
                    self.manual(qty, character_id=character),
                    self.url,
                    fetch_redirect_response=False,
                )
        self.assertFalse(MaterialExchangeSellOrder.objects.exists())

    def test_line_failure_rolls_back_order_and_reservations(self):
        with patch.object(
            MaterialExchangeSellOrderItem.objects,
            "create",
            side_effect=RuntimeError("write failed"),
        ):
            with self.assertRaisesRegex(RuntimeError, "write failed"):
                self.manual(5)
        self.assertFalse(MaterialExchangeSellOrder.objects.exists())

    def test_paste_keeps_contract_first_flow_without_assets(self):
        CachedCharacterAsset.objects.all().delete()
        with patch.object(
            exchange, "get_user_assets_cached", side_effect=AssertionError
        ):
            self.client.post(
                self.url,
                {
                    "sell_input_mode": "paste",
                    "paste_quantities_json": json.dumps({"35": 7}),
                },
            )
        self.assertEqual(MaterialExchangeSellOrderItem.objects.get().quantity, 7)

    def test_paste_includes_items_outside_the_visible_page(self):
        self.client.post(
            self.url,
            {
                "sell_input_mode": "paste",
                "character_id": self.character_id,
                "qty_34": 1,
                "paste_quantities_json": json.dumps({"34": 2, "64": 7}),
            },
        )
        self.assertCountEqual(
            MaterialExchangeSellOrderItem.objects.values_list("type_id", "quantity"),
            [(34, 2), (64, 7)],
        )

    def test_rows_uses_a_separate_get_form_and_resets_only_the_page(self):
        for type_id in range(35, 65):
            self.add_asset(type_id, 1)
        html = self.fragment(character=self.character_id, page=2, per_page=25)
        sell = html.select_one("#sellForm")
        self.assertIsNone(sell.find("form"))
        self.assertEqual(sell["method"], "post")
        self.assertIsNotNone(sell.select_one("input[name^=qty_]"))
        rows = html.select_one("#sellPerPageSelect")
        pagination = (
            html.find(id=rows["form"])
            if rows.has_attr("form")
            else rows.find_parent("form")
        )
        self.assertEqual(pagination["method"], "get")
        self.assertEqual(
            pagination.select_one("[name=character]")["value"], str(self.character_id)
        )
        self.assertEqual(pagination.select_one("[name=page]")["value"], "1")
        self.assertIsNone(
            pagination.select_one("[name^=qty_], [name=csrfmiddlewaretoken]")
        )
        expanded = self.fragment(per_page=50, character=self.character_id)
        self.assertEqual(len(expanded.select(".qty-input")), 31)
        self.assertIsNotNone(expanded.select_one("#sellPerPageSelect"))
        self.assertIsNone(expanded.select_one("ul.pagination"))
        self.assertFalse(MaterialExchangeSellOrder.objects.exists())


@skipUnlessDBFeature("has_select_for_update")
class ConcurrentSellTests(SellFixture, TransactionTestCase):
    def test_two_simultaneous_sales_cannot_reserve_the_same_stack(self):
        # Both requests see the same cached inventory before either can write.
        ready = Barrier(2, timeout=15)

        def prices(_ids):
            ready.wait()
            return self.prices

        self.fetch.side_effect = prices
        clients = [Client(), Client()]
        for client in clients:
            client.force_login(self.user)

        def submit(client):
            try:
                return client.post(
                    self.url, {"character_id": self.character_id, "qty_34": 10}
                ).url
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            targets = list(pool.map(submit, clients))
        order = MaterialExchangeSellOrder.objects.get()
        self.assertCountEqual(
            targets, [self.url, reverse("indy_hub:sell_order_detail", args=[order.pk])]
        )
        self.assertEqual(order.items.get().quantity, 10)
