"""Only a complete corporation inventory may replace Material Exchange stock."""

# Standard Library
from datetime import timedelta
from inspect import unwrap
from unittest.mock import patch

# Third Party
from celery.exceptions import Retry

# Django
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

# Alliance Auth
from esi.exceptions import ESIErrorLimitException

# AA Example App
from indy_hub.models import (
    CachedCorporationAsset,
    MaterialExchangeConfig,
    MaterialExchangeStock,
)
from indy_hub.services import asset_cache
from indy_hub.services.esi_client import (
    ESIClientError,
    ESIForbiddenError,
    ESIIncompleteSnapshotError,
    ESITokenError,
    ESIUnmodifiedError,
)
from indy_hub.tasks import material_exchange as tasks
from indy_hub.views.material_exchange import (
    _ensure_buy_stock_refresh_started,
    material_exchange_buy,
    material_exchange_sync_stock,
)


class StockSnapshotTests(TestCase):
    corp = 2000000
    asset = dict(
        item_id=10001,
        location_id=60003760,
        location_flag="CorpSAG1",
        type_id=34,
        quantity=700,
    )

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.old = timezone.now() - timedelta(days=2)
        self.config = MaterialExchangeConfig.objects.create(
            corporation_id=self.corp,
            structure_id=60003760,
            hangar_division=1,
            structure_name="Test Structure",
            is_active=True,
            last_stock_sync=self.old,
        )
        self.stock = MaterialExchangeStock.objects.create(
            config=self.config,
            type_id=34,
            type_name="Tritanium",
            quantity=500,
            last_stock_sync=self.old,
        )
        self.character = self.enterContext(
            patch.object(asset_cache, "_get_character_for_scope", return_value=90000001)
        )
        self.fetch = self.enterContext(
            patch.object(
                asset_cache.shared_client,
                "fetch_corporation_assets",
                return_value=[self.asset],
            )
        )
        self.enterContext(patch.object(asset_cache, "_cache_corp_structure_names"))
        self.enterContext(
            patch.object(tasks, "get_type_name", return_value="Tritanium")
        )
        self.prices = self.enterContext(
            patch.object(tasks, "sync_material_exchange_prices")
        )
        self.progress = tasks._me_buy_stock_refresh_progress_key(self.corp)
        self.version = tasks.me_stock_sync_cache_version_key(self.corp)

    def cached(self, age):
        return CachedCorporationAsset.objects.create(
            corporation_id=self.corp, synced_at=timezone.now() - age, **self.asset
        )

    def assert_preserved(self, error=None):
        self.config.refresh_from_db()
        self.assertEqual(self.config.last_stock_sync, self.old)
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, 500)
        self.assertEqual(self.stock.last_stock_sync, self.old)
        self.prices.assert_not_called()
        self.assertIsNone(cache.get(self.version))
        if error:
            state = cache.get(self.progress)
            self.assertFalse(state["running"])
            self.assertTrue(state["finished"])
            self.assertEqual(state["error"], error)
            self.assertNotIn("last_refresh", state)

    def test_scheduled_refresh_does_not_apply_stale_rows_on_failure(self):
        old = self.cached(timedelta(days=7))
        self.fetch.side_effect = ESIClientError("down", status_code=503)
        with self.assertRaises(ESIClientError):
            tasks._sync_stock_impl()
        self.assert_preserved()
        self.assertTrue(CachedCorporationAsset.objects.filter(pk=old.pk).exists())
        # Read-only callers still have a best-effort fallback.
        assets, missing = asset_cache.get_corp_assets_cached(self.corp)
        self.assertEqual(assets[0]["quantity"], 700)
        self.assertFalse(missing)

    def test_outage_without_assets_honours_retry_after(self):
        self.fetch.side_effect = ESIClientError(
            "down", status_code=503, retry_after=710
        )
        tasks.refresh_material_exchange_buy_stock.run(self.corp)
        self.assert_preserved("esi_down")
        self.fetch.assert_called_once()
        self.assertGreater(
            cache.get(self.progress)["retry_at"], timezone.now().timestamp() + 700
        )
        with patch.object(tasks.refresh_material_exchange_buy_stock, "delay") as send:
            self.assertEqual(
                _ensure_buy_stock_refresh_started(self.config)["error"], "esi_down"
            )
            send.assert_not_called()

    def test_failed_forced_refresh_does_not_apply_even_a_recent_cache(self):
        self.cached(timedelta(minutes=1))
        self.fetch.side_effect = ESIIncompleteSnapshotError("missing page")
        tasks.refresh_material_exchange_buy_stock.run(self.corp)
        self.assert_preserved("incomplete")
        self.fetch.assert_called_once()

    def test_bad_rows_do_not_replace_the_previous_snapshot(self):
        old = self.cached(timedelta(days=7))
        self.fetch.return_value = [self.asset, {"type_id": 35}]
        tasks.refresh_material_exchange_buy_stock.run(self.corp)
        self.assert_preserved("incomplete")
        self.assertEqual(CachedCorporationAsset.objects.get().pk, old.pk)

    def test_missing_token_or_forbidden_access_keeps_stock(self):
        self.character.side_effect = ESITokenError("expired")
        tasks.refresh_material_exchange_buy_stock.run(self.corp)
        self.fetch.assert_not_called()
        self.assert_preserved("scope_missing")
        self.character.side_effect = None
        self.fetch.side_effect = ESIForbiddenError("role missing")
        tasks.refresh_material_exchange_buy_stock.run(self.corp)
        self.assert_preserved("scope_missing")

    def test_cold_304_only_tries_one_recovery_and_never_empties_stock(self):
        self.fetch.side_effect = ESIUnmodifiedError("304")
        tasks.refresh_material_exchange_buy_stock.run(self.corp)
        self.assert_preserved("incomplete")
        self.assertEqual(self.fetch.call_count, 2)
        self.assertTrue(self.fetch.call_args.kwargs["force_refresh"])

    def test_304_does_not_revive_obsolete_inventory(self):
        self.cached(timedelta(days=7))
        self.fetch.side_effect = ESIUnmodifiedError("304")
        tasks.refresh_material_exchange_buy_stock.run(self.corp)
        self.assert_preserved("incomplete")
        self.fetch.assert_called_once()

    def test_304_can_confirm_a_recent_snapshot(self):
        self.cached(timedelta(minutes=1))
        self.fetch.side_effect = ESIUnmodifiedError("304")
        tasks.refresh_material_exchange_buy_stock.run(self.corp)
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, 700)
        self.fetch.assert_called_once()
        self.prices.assert_called_once_with()
        self.assertIsNone(cache.get(self.progress)["error"])

    def test_confirmed_empty_is_authoritative_without_refetching(self):
        self.cached(timedelta(days=7))
        self.fetch.return_value = []
        tasks.refresh_material_exchange_buy_stock.run(self.corp)
        self.fetch.assert_called_once()
        self.assertFalse(CachedCorporationAsset.objects.exists())
        self.assertFalse(MaterialExchangeStock.objects.exists())
        self.config.refresh_from_db()
        self.assertGreater(self.config.last_stock_sync, self.old)
        self.assertEqual(cache.get(self.version), tasks.ME_STOCK_SYNC_CACHE_VERSION)
        self.assertIsNone(cache.get(self.progress)["error"])
        self.prices.assert_called_once_with()

    def test_positive_snapshot_including_containers(self):
        self.fetch.return_value = [
            self.asset,
            dict(
                self.asset,
                item_id=10002,
                location_id=10001,
                location_flag="Unlocked",
                quantity=30,
            ),
            dict(self.asset, item_id=10003, location_flag="CorpSAG2", quantity=100),
        ]
        tasks.refresh_material_exchange_buy_stock.run(self.corp)
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, 730)
        self.fetch.assert_called_once()
        self.prices.assert_called_once_with()

    def test_rate_limit_has_one_delayed_retry_even_when_the_page_reopens(self):
        self.fetch.side_effect = ESIErrorLimitException(reset=43)
        task = tasks.refresh_material_exchange_buy_stock
        with patch.object(task, "apply_async") as publish:
            task.run(self.corp)
            self.assert_preserved("rate_limited")
            self.assertEqual(
                _ensure_buy_stock_refresh_started(self.config)["error"], "rate_limited"
            )
            publish.assert_called_once_with(args=(self.corp,), countdown=43)

    def test_stock_write_failure_rolls_back_and_is_visible(self):
        self.fetch.return_value = [dict(self.asset, type_id=35)]
        with patch.object(
            MaterialExchangeStock.objects,
            "bulk_create",
            side_effect=RuntimeError("write failed"),
        ):
            tasks.refresh_material_exchange_buy_stock.run(self.corp)
        self.assert_preserved("refresh_failed")

    def test_previous_corporation_task_cannot_update_new_configuration(self):
        tasks.refresh_material_exchange_buy_stock.run(self.corp + 1)
        self.fetch.assert_not_called()
        self.assert_preserved()
        self.assertEqual(
            cache.get(tasks._me_buy_stock_refresh_progress_key(self.corp + 1))["error"],
            "refresh_failed",
        )

    def test_scheduled_refresh_reuses_a_single_fresh_inventory(self):
        self.cached(timedelta(minutes=2))
        tasks.sync_material_exchange_stock.run()
        self.fetch.assert_not_called()
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, 700)
        self.prices.assert_called_once_with()

    def test_scheduled_retry_has_a_single_owner_and_uses_esi_delay(self):
        task = tasks.sync_material_exchange_stock
        task.push_request(
            id="test-stock",
            called_directly=False,
            is_eager=False,
            args=(),
            kwargs={},
            retries=0,
        )
        self.addCleanup(task.pop_request)
        for error, delay in [
            (ESIErrorLimitException(reset=15.1), 16),
            (ESIClientError("busy", status_code=503, retry_after=47), 47),
        ]:
            with (
                self.subTest(error=error),
                patch.object(task, "apply_async") as publish,
            ):
                self.fetch.side_effect = error
                with self.assertRaises(Retry):
                    task.run()
                publish.assert_called_once()
                self.assertEqual(publish.call_args.kwargs["countdown"], delay)
                self.assert_preserved()

    def test_settings_changed_while_inventory_was_in_flight(self):
        def changed(**kwargs):
            MaterialExchangeConfig.objects.filter(pk=self.config.pk).update(
                hangar_division=2
            )
            return [self.asset]

        self.fetch.side_effect = changed
        tasks.refresh_material_exchange_buy_stock.run(self.corp)
        self.assert_preserved("refresh_failed")

    def test_failed_buy_refresh_shows_the_stock_date_without_requeueing(self):
        self.config.last_price_sync = timezone.now()
        self.config.save(update_fields=["last_price_sync"])
        self.stock.jita_buy_price = 5
        self.stock.save(update_fields=["jita_buy_price"])
        request = RequestFactory().get(
            reverse("indy_hub:material_exchange_buy"), {"refreshed": "1"}
        )
        request.user = User.objects.create_user(username="customer", is_superuser=True)
        cache.set(self.progress, dict(running=False, finished=True, error="incomplete"))
        with (
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch(
                "indy_hub.views.material_exchange._get_allowed_type_ids_for_config",
                return_value={34},
            ),
            patch(
                "indy_hub.views.material_exchange._get_group_map",
                return_value={34: "Minerals"},
            ),
            patch("indy_hub.views.material_exchange._normalize_stock_type_names"),
            patch(
                "indy_hub.views.material_exchange._ensure_buy_stock_refresh_started"
            ) as schedule,
        ):
            response = unwrap(material_exchange_buy)(request, tokens=[])
        schedule.assert_not_called()
        self.assertContains(
            response, "A complete corporation inventory was unavailable."
        )
        self.assertContains(response, self.old.strftime("%Y-%m-%d %H:%M"))
        self.assertContains(response, 'data-max-qty="500"')
        self.assertNotContains(response, 'id="buyStockRefreshing"')

    def test_manual_refresh_does_not_report_success_on_failure(self):
        request = RequestFactory().post("/")
        self.fetch.side_effect = ESIClientError("unavailable", status_code=503)
        with (
            patch(
                "indy_hub.views.material_exchange._is_material_exchange_enabled",
                return_value=True,
            ),
            patch("indy_hub.views.material_exchange.messages") as messages,
        ):
            unwrap(material_exchange_sync_stock)(request, tokens=[])
        messages.error.assert_called_once()
        messages.success.assert_not_called()
        self.assert_preserved()
