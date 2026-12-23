"""Contract identity, cross-order reuse and completion under competing workers."""

# Standard Library
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

# Django
from django.contrib.auth.models import User
from django.db import connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

# Alliance Auth
from allianceauth.authentication.models import CharacterOwnership

# AA Example App
from indy_hub.models import (
    ESIContract,
    ESIContractItem,
    MaterialExchangeBuyOrder,
    MaterialExchangeBuyOrderItem,
    MaterialExchangeConfig,
    MaterialExchangeSellOrder,
    MaterialExchangeSellOrderItem,
    MaterialExchangeStock,
    MaterialExchangeTransaction,
)
from indy_hub.tasks import material_exchange_contracts as tasks
from indy_hub.tests.test_smoke import assign_main_character


class ContractFixture:
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_user(username="owner")
        self.other = User.objects.create_user(username="other", is_superuser=True)
        self.alt = assign_main_character(self.owner, character_id=90000002)
        self.main = assign_main_character(self.owner, character_id=90000001)
        self.foreign = assign_main_character(self.other, character_id=90000003)
        self.config = MaterialExchangeConfig.objects.create(
            corporation_id=2000000,
            structure_id=60003760,
            structure_name="Test Structure",
            is_active=True,
        )
        for attr, value in (
            ("_get_location_name", "Test Structure"),
            ("_get_character_for_scope", self.main.character_id),
            ("notify_user", None),
            ("_notify_material_exchange_admins", None),
        ):
            self.enterContext(patch.object(tasks, attr, return_value=value))
        self.fetch = self.enterContext(
            patch.object(
                tasks.shared_client,
                "fetch_corporation_contracts",
                return_value=[{"contract_id": 101, "status": "finished"}],
            )
        )

    def order(self, *, buy=False):
        if buy:
            order = MaterialExchangeBuyOrder.objects.create(
                config=self.config, buyer=self.owner
            )
            line = MaterialExchangeBuyOrderItem
        else:
            order = MaterialExchangeSellOrder.objects.create(
                config=self.config,
                seller=self.owner,
                character_id=self.main.character_id,
            )
            line = MaterialExchangeSellOrderItem
        line.objects.create(
            order=order,
            type_id=34,
            type_name="Tritanium",
            quantity=1000,
            unit_price="5.50",
            total_price=5500,
            **({"stock_available_at_creation": 1000} if buy else {}),
        )
        return order

    def contract(self, order, **changes):
        buy = isinstance(order, MaterialExchangeBuyOrder)
        data = dict(
            contract_id=101,
            corporation_id=self.config.corporation_id,
            contract_type="item_exchange",
            issuer_id=self.foreign.character_id if buy else self.alt.character_id,
            issuer_corporation_id=self.config.corporation_id,
            assignee_id=self.alt.character_id if buy else self.config.corporation_id,
            start_location_id=self.config.structure_id,
            end_location_id=self.config.structure_id,
            status="finished",
            price=5500,
            title=order.order_reference,
            date_issued=timezone.now(),
            date_expired=timezone.now() + timedelta(days=1),
        )
        contract = ESIContract.objects.create(**(data | changes))
        ESIContractItem.objects.create(
            contract=contract, record_id=1, type_id=34, quantity=1000, is_included=True
        )
        return contract


class ContractIntegrityTests(ContractFixture, TestCase):
    def test_same_account_alt_without_personal_token_and_repeat_sale(self):
        first = self.order()
        self.contract(first)
        tasks.validate_material_exchange_sell_orders()
        tasks.check_completed_material_exchange_contracts()
        first.refresh_from_db()
        self.assertEqual(first.status, "completed")
        self.assertEqual(first.esi_contract_id, 101)
        second = self.order()
        tasks.validate_material_exchange_sell_orders()
        tasks.check_completed_material_exchange_contracts()
        second.refresh_from_db()
        self.assertIsNone(second.esi_contract_id)
        self.assertIsNone(second.items.get().esi_contract_id)
        self.assertEqual(MaterialExchangeTransaction.objects.count(), 1)
        self.assertEqual(MaterialExchangeStock.objects.get().quantity, 1000)

    def test_same_account_buyer_alt_and_no_reuse_across_directions(self):
        order = self.order(buy=True)
        self.contract(order)
        tasks.validate_material_exchange_buy_orders()
        order.refresh_from_db()
        self.assertEqual(order.status, "validated")
        sell = self.order()
        ESIContract.objects.filter(pk=101).update(
            title=sell.order_reference,
            issuer_id=self.alt.character_id,
            assignee_id=self.config.corporation_id,
        )
        tasks.validate_material_exchange_sell_orders()
        sell.refresh_from_db()
        self.assertIsNone(sell.esi_contract_id)

    def test_finished_sell_wrong_person_recipient_or_amount_requires_review(self):
        order = self.order()
        self.contract(order)
        for changes in [
            {"issuer_id": self.foreign.character_id},
            {"assignee_id": 2000001},
            {"price": 40},
            {"reward": 1},
            {"issuer_id": self.foreign.character_id, "price": 40},
            {"price": 40, "start_location_id": 16, "end_location_id": 16},
        ]:
            with self.subTest(changes=changes):
                ESIContract.objects.filter(pk=101).update(
                    **(
                        dict(
                            issuer_id=self.alt.character_id,
                            assignee_id=self.config.corporation_id,
                            price=5500,
                            reward=0,
                        )
                        | changes
                    )
                )
                with patch.object(
                    tasks, "_get_location_name", return_value="Elsewhere"
                ):
                    tasks.validate_material_exchange_sell_orders()
                tasks.check_completed_material_exchange_contracts()
                order.refresh_from_db()
                self.assertEqual(order.status, "anomaly")
                self.assertIn("admin review", order.notes)
                self.assertIsNone(order.esi_contract_id)
                self.assertFalse(order.items.get().esi_contract_validated)
                self.assertFalse(MaterialExchangeTransaction.objects.exists())
                self.assertFalse(MaterialExchangeStock.objects.exists())

    def test_finished_buy_wrong_parties_or_amount_requires_review(self):
        order = self.order(buy=True)
        self.contract(order)
        for changes in [
            {"issuer_corporation_id": 2000001},
            {"assignee_id": self.foreign.character_id},
            {"price": 40},
            {"reward": 1},
        ]:
            with self.subTest(changes=changes):
                ESIContract.objects.filter(pk=101).update(
                    **(
                        dict(
                            issuer_corporation_id=self.config.corporation_id,
                            assignee_id=self.alt.character_id,
                            price=5500,
                            reward=0,
                        )
                        | changes
                    )
                )
                tasks.validate_material_exchange_buy_orders()
                order.refresh_from_db()
                self.assertIn("review", order.notes.lower())
                self.assertIsNone(order.esi_contract_id)
                self.assertFalse(order.items.get().esi_contract_validated)

    def test_contract_named_for_another_order_is_not_taken_by_near_match(self):
        first = self.order()
        self.contract(first)
        second = self.order()
        tasks.validate_material_exchange_sell_orders()
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.esi_contract_id, 101)
        self.assertIsNone(second.esi_contract_id)

    def test_assignment_cannot_bypass_validation_or_reuse_a_contract(self):
        self.client.force_login(self.other)
        first = self.order()
        second = self.order()
        self.contract(first, price=40)

        def assign(order):
            return self.client.post(
                reverse("indy_hub:material_exchange_assign_contract", args=[order.pk]),
                {"order_type": "sell", "contract_id": "101"},
            )

        self.assertEqual(assign(first).status_code, 302)
        self.assertIsNone(first.items.get().esi_contract_id)
        ESIContract.objects.filter(pk=101).update(price=5500)
        assign(first)
        assign(second)
        first.refresh_from_db()
        self.assertEqual(first.esi_contract_id, 101)
        self.assertEqual(first.items.get().esi_contract_id, 101)
        self.assertFalse(first.items.get().esi_contract_validated)
        self.assertIsNone(second.items.get().esi_contract_id)
        tasks.validate_material_exchange_sell_orders()
        first.refresh_from_db()
        self.assertEqual(first.status, "validated")

    def test_ownership_change_between_validation_and_completion_stops_posting(self):
        order = self.order()
        self.contract(order)
        tasks.validate_material_exchange_sell_orders()
        CharacterOwnership.objects.filter(character=self.alt).update(user=self.other)
        tasks.check_completed_material_exchange_contracts()
        order.refresh_from_db()
        self.assertEqual(order.status, "anomaly")
        self.assertFalse(MaterialExchangeTransaction.objects.exists())

    def test_legacy_duplicates_are_preserved_without_posting(self):
        first = self.order()
        second = self.order()
        self.contract(first)
        MaterialExchangeSellOrder.objects.filter(pk__in=[first.pk, second.pk]).update(
            status="validated", esi_contract_id=101
        )
        tasks.check_completed_material_exchange_contracts()
        self.assertEqual(
            MaterialExchangeSellOrder.objects.filter(esi_contract_id=101).count(), 2
        )
        self.assertFalse(MaterialExchangeTransaction.objects.exists())

    def test_manual_completion_checks_a_preexisting_wrong_link(self):
        self.client.force_login(self.other)
        for buy, view in [
            (False, "material_exchange_verify_payment_sell"),
            (True, "material_exchange_complete_buy"),
        ]:
            with self.subTest(buy=buy):
                order = self.order(buy=buy)
                self.contract(order, contract_id=101 + int(buy), price=40)
                order.status = "validated"
                order.esi_contract_id = 101 + int(buy)
                order.save()
                response = self.client.post(
                    reverse("indy_hub:" + view, args=[order.pk])
                )
                self.assertEqual(response.status_code, 302)
                order.refresh_from_db()
                self.assertEqual(order.status, "validated")
                self.assertFalse(MaterialExchangeTransaction.objects.exists())

    def test_live_price_conflict_cannot_complete_a_previously_validated_buy(self):
        order = self.order(buy=True)
        self.contract(order, status="outstanding")
        tasks.validate_material_exchange_buy_orders()
        self.fetch.return_value = [
            {"contract_id": 101, "status": "finished", "price": 40}
        ]
        tasks.check_completed_material_exchange_contracts()
        order.refresh_from_db()
        self.assertEqual(order.status, "awaiting_validation")
        self.assertIn("review", order.notes)
        self.assertFalse(MaterialExchangeTransaction.objects.exists())

    def test_new_valid_contract_wins_over_wrong_party(self):
        order = self.order()
        self.contract(order, issuer_id=self.foreign.character_id)
        self.contract(order, contract_id=102)
        tasks.validate_material_exchange_sell_orders()
        order.refresh_from_db()
        self.assertEqual(order.esi_contract_id, 102)

    def test_failed_ledger_write_is_retryable(self):
        order = self.order()
        self.contract(order)
        tasks.validate_material_exchange_sell_orders()
        with patch.object(
            tasks,
            "_log_sell_order_transactions",
            side_effect=RuntimeError("test rollback"),
        ):
            with self.assertRaises(RuntimeError):
                tasks.check_completed_material_exchange_contracts.run()
        order.refresh_from_db()
        self.assertEqual(order.status, "validated")
        self.assertFalse(MaterialExchangeTransaction.objects.exists())
        tasks.check_completed_material_exchange_contracts()
        self.assertEqual(MaterialExchangeStock.objects.get().quantity, 1000)


@skipUnlessDBFeature("has_select_for_update")
class ConcurrentContractTests(ContractFixture, TransactionTestCase):
    def test_two_workers_cannot_assign_the_same_finished_contract(self):
        first = self.order()
        second = self.order()
        self.contract(first, title="INDY-TYPO")
        barrier = Barrier(2, timeout=10)
        original = tasks._save_validated_contract

        def save(order):
            barrier.wait()
            return original(order)

        def validate(order):
            try:
                tasks._validate_sell_order_from_db(
                    self.config, order, ESIContract.objects.all()
                )
            finally:
                connections.close_all()

        with (
            patch.object(tasks, "_save_validated_contract", side_effect=save),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            list(pool.map(validate, [first, second]))
        self.assertEqual(
            MaterialExchangeSellOrder.objects.filter(esi_contract_id=101).count(), 1
        )
        self.assertEqual(
            MaterialExchangeSellOrderItem.objects.filter(esi_contract_id=101).count(), 1
        )
        tasks.check_completed_material_exchange_contracts()
        self.assertEqual(MaterialExchangeTransaction.objects.count(), 1)
        self.assertEqual(MaterialExchangeStock.objects.get().quantity, 1000)
