# Django
from django.contrib.auth.models import User
from django.test import TestCase

# AA Example App
from indy_hub.models import (
    CachedStructureName,
    MaterialExchangeAcceptedLocation,
    MaterialExchangeConfig,
    MaterialExchangeSellOrder,
    MaterialExchangeSellOrderItem,
)
from indy_hub.utils.material_exchange_contract_check import (
    parse_contract_items,
    parse_isk_amount,
)
from indy_hub.views.material_exchange_orders import _build_contract_check_payload


class MaterialExchangeOrderContractCheckTests(TestCase):
    def setUp(self):
        self.seller = User.objects.create_user(username="contract-check-seller")
        CachedStructureName.objects.create(
            structure_id=60003760,
            name="Primary Structure",
        )
        CachedStructureName.objects.create(
            structure_id=60003761,
            name="Secondary Structure",
        )
        self.config = MaterialExchangeConfig.objects.create(
            corporation_id=123456789,
            structure_id=60003760,
            structure_name="Primary Structure",
            hangar_division=1,
            is_active=True,
        )
        MaterialExchangeAcceptedLocation.objects.create(
            config=self.config,
            structure_id=60003760,
            structure_name="Primary Structure",
            hangar_division=1,
            sort_order=0,
        )
        MaterialExchangeAcceptedLocation.objects.create(
            config=self.config,
            structure_id=60003761,
            structure_name="Secondary Structure",
            hangar_division=2,
            sort_order=1,
        )

        self.order = MaterialExchangeSellOrder.objects.create(
            config=self.config,
            seller=self.seller,
            status=MaterialExchangeSellOrder.Status.DRAFT,
            order_reference="INDY-TEST-REF",
        )
        MaterialExchangeSellOrderItem.objects.create(
            order=self.order,
            type_id=34,
            type_name="Tritanium",
            quantity=100,
            unit_price=5,
            total_price=500,
        )

    def _check(
        self,
        *,
        sale="Tritanium x 100",
        required="",
        location="Primary Structure",
        recipient="Private (Test Corporation)",
        amount="500 ISK",
        opposite="0 ISK",
        side="sell",
    ):
        receive, pay = (amount, opposite) if side == "sell" else (opposite, amount)
        return _build_contract_check_payload(
            order=self.order,
            order_type=side,
            raw_text=(
                "Contract Type\tItem Exchange\n"
                "Description\tINDY-TEST-REF\n"
                f"Availability\t{recipient}\n"
                f"Location\t{location}\n"
                f"I will receive\t{receive}\n"
                f"I will pay\t{pay}\n"
                f"Items For Sale\t{sale}\n"
                f"Items Required\t{required}\n"
            ),
            recipient_name="Test Corporation",
            location_name="Primary Structure",
        )

    def test_amount_comparison_respects_decimals_and_payment_direction(self):
        for side in ("buy", "sell"):
            for value in ("500.00 ISK", "500,00 ISK", "500 ISK"):
                with self.subTest(side=side, amount=value):
                    self.assertTrue(self._check(side=side, amount=value)["ok"])
            for value in ("5.00 ISK", "-500 ISK", "500.01 ISK", "50a0 ISK"):
                with self.subTest(side=side, amount=value):
                    self.assertFalse(self._check(side=side, amount=value)["ok"])
            with self.subTest(side=side):
                self.assertFalse(self._check(side=side, opposite="1 ISK")["ok"])
                self.assertFalse(self._check(side=side, required="Pyerite x 600")["ok"])

    def test_grouped_amounts_and_quantities(self):
        for amount in (
            "1,500.00 ISK",
            "1.500,00 ISK",
            "1 500,00 ISK",
            "1.500 ISK (1,5 Thousand)",
        ):
            with self.subTest(amount=amount):
                self.assertEqual(parse_isk_amount(amount), 1500)
        for qty in ("1,000", "1.000", "1\u202f000"):
            with self.subTest(qty=qty):
                items, _ = parse_contract_items(f"Tritanium x {qty} Pyerite x 1")
                self.assertEqual(items, {"tritanium": 1000, "pyerite": 1})
        self.assertTrue(self._check(sale="Tritanium x 30\nTritanium x 70")["ok"])
        self.assertFalse(self._check(sale="Tritanium x 100 Pyerite x ?")["ok"])

    def test_contract_check_requires_unambiguous_location_and_recipient(self):
        for location in ("", "Primary", "Primary Structure II"):
            with self.subTest(location=location):
                self.assertFalse(self._check(location=location)["ok"])
        self.assertFalse(self._check(recipient="Private (Test Corporation II)")["ok"])

    def test_numeric_type_name_is_not_a_thousands_group(self):
        items, _ = parse_contract_items("Tritanium x 1 000\n100MN Afterburner I x 2")
        self.assertEqual(items, {"tritanium": 1000, "100mn afterburner i": 2})

    def test_contract_check_accepts_any_configured_location_name(self):
        payload = _build_contract_check_payload(
            order=self.order,
            order_type="sell",
            raw_text=(
                "Contract Type\tItem Exchange\n"
                "Description\tINDY-TEST-REF\n"
                "Availability\tTest Corporation\n"
                "Location\tSecondary Structure\n"
                "I will receive\t500 ISK\n"
                "Items For Sale\tTritanium x 100\n"
            ),
            recipient_name="Test Corporation",
            location_name="Primary Structure, Secondary Structure",
            accepted_location_names=["Primary Structure", "Secondary Structure"],
        )

        location_check = next(
            check for check in payload["checks"] if check["key"] == "location"
        )
        self.assertTrue(location_check["passed"])

    def test_contract_check_rejects_unknown_location(self):
        payload = _build_contract_check_payload(
            order=self.order,
            order_type="sell",
            raw_text=(
                "Contract Type\tItem Exchange\n"
                "Description\tINDY-TEST-REF\n"
                "Availability\tTest Corporation\n"
                "Location\tWrong Structure\n"
                "I will receive\t500 ISK\n"
                "Items For Sale\tTritanium x 100\n"
            ),
            recipient_name="Test Corporation",
            location_name="Primary Structure, Secondary Structure",
            accepted_location_names=["Primary Structure", "Secondary Structure"],
        )

        location_check = next(
            check for check in payload["checks"] if check["key"] == "location"
        )
        self.assertFalse(location_check["passed"])

    def test_contract_check_accepts_location_with_additional_suffix_text(self):
        payload = _build_contract_check_payload(
            order=self.order,
            order_type="sell",
            raw_text=(
                "Contract Type\tItem Exchange\n"
                "Description\tINDY-TEST-REF\n"
                "Availability\tTest Corporation\n"
                "Location\tPrimary Structure - Office Folder\n"
                "I will receive\t500 ISK\n"
                "Items For Sale\tTritanium x 100\n"
            ),
            recipient_name="Test Corporation",
            location_name="Primary Structure, Secondary Structure",
            accepted_location_names=["Primary Structure", "Secondary Structure"],
        )

        location_check = next(
            check for check in payload["checks"] if check["key"] == "location"
        )
        self.assertTrue(location_check["passed"])
