"""Buyer and builder copy workspaces must describe the same negotiation."""

# Standard Library
from decimal import Decimal
from unittest.mock import patch

# Django
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

# AA Example App
from indy_hub.models import (
    Blueprint,
    BlueprintCopyOffer,
    BlueprintCopyRequest,
    CharacterSettings,
)
from indy_hub.tests.test_smoke import (
    assign_main_character,
    ensure_base_eve_sde_loaded,
    grant_indy_permissions,
)


class CopyRequestStatusTests(TestCase):
    def setUp(self):
        ensure_base_eve_sde_loaded()
        self.buyer = User.objects.create_user("copies-buyer")
        self.builder = User.objects.create_user("copies-builder")
        for cid, user in enumerate((self.buyer, self.builder), start=919001):
            assign_main_character(user, character_id=cid)
            grant_indy_permissions(user)
        CharacterSettings.objects.create(
            user=self.builder,
            character_id=0,
            allow_copy_requests=True,
            copy_sharing_scope=CharacterSettings.SCOPE_CORPORATION,
        )
        Blueprint.objects.create(
            owner_user=self.builder,
            character_id=919002,
            item_id=9050001,
            blueprint_id=9050002,
            type_id=605001,
            location_id=60003760,
            location_flag="hangar",
            quantity=-1,
            time_efficiency=12,
            material_efficiency=8,
            runs=0,
            character_name="Builder",
            type_name="Duplicated Widget Blueprint",
        )
        self.request = BlueprintCopyRequest.objects.create(
            requested_by=self.buyer,
            type_id=605001,
            material_efficiency=8,
            time_efficiency=12,
            copies_requested=2,
            runs_requested=3,
        )
        self.client.force_login(self.buyer)
        self.mine = reverse("indy_hub:bp_copy_my_requests")
        self.fulfill = reverse("indy_hub:bp_copy_fulfill_requests")

    def proposal(self, role):
        return BlueprintCopyOffer.objects.create(
            request=self.request,
            owner=self.builder,
            status="conditional",
            proposed_by_role=role,
            proposed_amount=Decimal("125000"),
            accepted_by_buyer=role == "buyer",
            accepted_by_seller=role == "seller",
            source_scope="personal",
        )

    def test_delivery_is_archived_once_and_excluded_from_active_count(self):
        delivered = BlueprintCopyRequest.objects.create(
            requested_by=self.buyer,
            type_id=605001,
            material_efficiency=8,
            time_efficiency=12,
            copies_requested=3,
            runs_requested=2,
            fulfilled=True,
            fulfilled_by=self.builder,
            delivered=True,
        )
        page = self.client.get(self.mine)
        self.assertEqual(page.context["metrics"]["total"], 2)
        self.assertEqual(page.context["metrics"]["delivered"], 1)
        self.assertEqual(
            [r["id"] for r in page.context["history_requests"]], [delivered.pk]
        )
        self.assertEqual(
            [r["id"] for r in page.context["my_requests"]], [self.request.pk]
        )
        self.assertContains(page, "1 active")
        self.assertContains(page, "1 closed")
        self.assertNotContains(page, f'data-fulfill-panel="{delivered.pk}"')

    def test_builder_proposal_is_actionable_for_buyer_and_pending_for_builder(self):
        offer = self.proposal("seller")
        chat = reverse("indy_hub:bp_chat_history", args=[offer.ensure_chat().pk])
        buyer = self.client.get(self.mine).context["my_requests"][0]
        self.assertEqual(buyer["status_key"], "waiting_on_you")
        self.assertIn("Builder proposed 125,000 ISK", buyer["status_hint"])
        self.assertEqual(buyer["pending_offer_count"], 1)
        self.assertEqual(
            self.client.get(chat).json()["chat"]["decision"]["status_label"],
            buyer["status_hint"],
        )
        self.client.force_login(self.builder)
        builder = self.client.get(self.fulfill).context["requests"][0]
        self.assertEqual(builder["status_key"], "waiting_on_buyer")
        self.assertIn("You proposed 125,000 ISK", builder["status_hint"])
        self.assertEqual(
            self.client.get(chat).json()["chat"]["decision"]["status_label"],
            builder["status_hint"],
        )

    def test_buyer_counteroffer_is_presented_as_a_proposal_on_both_sides(self):
        offer = self.proposal("buyer")
        chat = reverse("indy_hub:bp_chat_history", args=[offer.ensure_chat().pk])
        buyer = self.client.get(self.mine).context["my_requests"][0]
        self.assertEqual(buyer["status_key"], "waiting_on_builder")
        self.assertIn("You proposed 125,000 ISK", buyer["status_hint"])
        self.assertEqual(
            self.client.get(chat).json()["chat"]["decision"]["status_label"],
            buyer["status_hint"],
        )
        self.client.force_login(self.builder)
        builder = self.client.get(self.fulfill).context["requests"][0]
        self.assertEqual(builder["status_key"], "waiting_on_you")
        self.assertIn("Buyer proposed 125,000 ISK", builder["status_hint"])
        self.assertEqual(
            self.client.get(chat).json()["chat"]["decision"]["status_label"],
            builder["status_hint"],
        )

    def test_metric_filters_include_the_correct_side_of_a_pending_proposal(self):
        offer = self.proposal("seller")
        for role, metric in (("seller", "action_required"), ("buyer", "open")):
            with self.subTest(role=role):
                offer.proposed_by_role = role
                offer.accepted_by_seller = role == "seller"
                offer.accepted_by_buyer = role == "buyer"
                offer.save()
                page = self.client.get(self.mine, {"status": metric})
                self.assertEqual(page.context["metrics"][metric], 1)
                self.assertEqual(
                    [r["id"] for r in page.context["my_requests"]], [self.request.pk]
                )

    def test_builder_accepting_counteroffer_does_not_credit_buyer_with_acceptance(self):
        offer = self.proposal("buyer")
        offer.status = "accepted"
        offer.accepted_by_seller = True
        offer.save()
        self.request.fulfilled = True
        self.request.fulfilled_by = self.builder
        self.request.save()
        self.client.force_login(self.builder)
        builder = self.client.get(self.fulfill).context["requests"][0]
        self.assertEqual(builder["status_key"], "ready_to_deliver")
        self.assertNotIn("Buyer accepted your offer", builder["status_hint"])

    @patch("indy_hub.views.industry.notify_user")
    def test_confirming_a_counteroffer_notifies_both_parties_of_agreement(self, notify):
        offer = self.proposal("buyer")
        self.client.force_login(self.builder)
        response = self.client.post(
            reverse("indy_hub:bp_chat_decide", args=[offer.ensure_chat().pk]),
            {"decision": "accept", "viewer_role": "seller"},
            headers={"accept": "application/json"},
        )
        self.assertEqual(response.json(), {"status": "accepted"})
        notices = {call.args[0]: call for call in notify.call_args_list}
        self.assertEqual(set(notices), {self.builder, self.buyer})
        for user, other, path in (
            (self.builder, self.buyer, self.fulfill),
            (self.buyer, self.builder, self.mine),
        ):
            notice = notices[user]
            self.assertEqual(notice.args[1], "Conditional offer confirmed")
            self.assertIn(other.username, notice.args[2])
            self.assertIn("125,000 ISK", notice.args[2])
            self.assertNotIn("accepted your offer", notice.args[2])
            self.assertTrue(notice.kwargs["link"].endswith(path))
