"""The project registry and tracker must use the saved Craft plan."""

# Standard Library
import json

# Third Party
from bs4 import BeautifulSoup

# Django
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

# AA Example App
from indy_hub.models import IndustryJob, ProductionProject
from indy_hub.services.project_progress import normalize_project_progress
from indy_hub.tests.test_smoke import (
    assign_main_character,
    ensure_base_eve_sde_loaded,
    grant_indy_permissions,
)


class ProjectWorkspaceProgressTests(TestCase):
    def setUp(self):
        ensure_base_eve_sde_loaded()
        self.user = User.objects.create_user("craft-member")
        assign_main_character(self.user, character_id=919005)
        grant_indy_permissions(self.user)
        self.client.force_login(self.user)
        self.url = reverse("indy_hub:production_simulations_list")
        self.project = ProductionProject.objects.create(
            user=self.user,
            name="Two fits",
            source_kind=ProductionProject.SourceKind.EFT,
            summary={
                "selected_quantity": 18,
                "selected_items": 2,
                "buy_items": 1,
                "craftable_items": 1,
            },
            workspace_state={"finalOutputQuantities": [{"index": 0, "quantity": 2}]},
        )
        self.hull = self.project.items.create(
            type_id=34317,
            type_name="Confessor",
            quantity_requested=1,
            is_craftable=True,
            inclusion_mode="produce",
            metadata={"fit_group": "first"},
        )
        self.project.items.create(
            type_id=34,
            type_name="Tritanium",
            quantity_requested=17,
            inclusion_mode="buy",
            metadata={"fit_group": "first"},
        )

    def test_import_placeholder_is_a_multiline_eft_example(self):
        response = self.client.get(self.url)
        page = BeautifulSoup(response.content, "html.parser")
        example = page.find(id="productionProjectSourceText")["placeholder"]
        self.assertTrue(example.startswith("[Vedmak, Fleet]\n\n"))
        self.assertTrue(example.endswith("Warp Disruptor II x2"))

    def test_prefetched_registry_and_api_apply_multiplier_once(self):
        response = self.client.get(self.url)
        project = response.context["production_projects"][0]
        self.assertEqual(project.summary["selected_quantity"], 36)
        self.assertEqual(response.context["project_stats"]["selected_quantity"], 36)
        self.assertEqual(project.activity_progress["total_quantity"], 2)
        self.assertEqual(normalize_project_progress(project, {})["total_quantity"], 2)
        result = self.client.get(self.url, {"api": 1}).json()["projects"][0]
        self.assertEqual(result["selected_quantity"], 36)
        self.assertEqual(
            result["activity_progress"]["items"][0]["quantity_requested"], 2
        )
        self.project.refresh_from_db()
        self.assertEqual(self.project.summary["selected_quantity"], 18)
        self.assertEqual(self.project.items.get(pk=self.hull.pk).quantity_requested, 1)

    def test_buy_all_removes_tracking_targets_even_on_post(self):
        self.project.workspace_state.update(
            buyTypeIds=["34317", 34, 35],
            items=[{"type_id": type_id, "mode": "buy"} for type_id in (34317, 34, 35)],
            total_buy_items=3,
            total_prod_items=0,
            total_items=3,
        )
        self.project.save()
        result = self.client.get(self.url, {"api": 1}).json()["projects"][0]
        self.assertEqual(result["activity_progress"]["items"], [])
        self.assertEqual(result["buy_items"], 2)
        self.assertEqual(result["selected_quantity"], 36)
        response = self.client.get(self.url)
        self.assertEqual(response.context["project_stats"]["buy_lines"], 2)
        response = self.client.post(
            reverse(
                "indy_hub:save_production_project_progress",
                args=[self.project.project_ref],
            ),
            data=json.dumps({"completed_ids": [str(self.hull.id)]}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.project.refresh_from_db()
        self.assertEqual(self.project.summary["item_progress"]["completed_ids"], [])
        self.assertEqual(self.project.summary["item_progress"]["total_quantity"], 0)

    def test_multiple_fit_groups_follow_workspace_order_excluding_skipped_items(self):
        self.project.items.create(
            type_id=40,
            type_name="Excluded",
            category_order=-1,
            inclusion_mode="skip",
            metadata={"fit_group": "ignored"},
        )
        self.project.items.create(
            type_id=42,
            type_name="A module",
            quantity_requested=4,
            is_craftable=True,
            metadata={"fit_group": "second"},
        )
        self.project.workspace_state.update(
            finalOutputQuantities=[
                {"index": 0, "quantity": 2},
                {"index": 1, "quantity": 3},
            ],
            buyTypeIds=[34, 35],
        )
        progress = normalize_project_progress(self.project, {})
        self.assertEqual(progress["total_quantity"], 14)
        self.assertEqual(
            sorted(row["quantity_requested"] for row in progress["items"]), [2, 12]
        )

    def test_legacy_modes_restored_without_changing_original_decision(self):
        self.project.workspace_state["items"] = [
            None,
            {"type_id": "34317", "mode": "buy"},
        ]
        self.assertEqual(normalize_project_progress(self.project, {})["total_count"], 0)
        self.project.workspace_state["items"] = [{"typeId": 34317, "mode": "prod"}]
        self.assertEqual(
            normalize_project_progress(self.project, {})["total_quantity"], 2
        )
        self.assertEqual(
            self.project.items.get(pk=self.hull.pk).inclusion_mode, "produce"
        )

    def test_one_delivered_hull_does_not_finish_a_two_fit_project(self):
        IndustryJob.objects.create(
            owner_user=self.user,
            character_id=919005,
            job_id=914005,
            installer_id=919005,
            station_id=60003760,
            activity_id=1,
            blueprint_id=700003,
            blueprint_type_id=34318,
            runs=1,
            product_type_id=34317,
            status="delivered",
            duration=3600,
            start_date=timezone.now(),
            end_date=timezone.now(),
            successful_runs=1,
        )
        progress = normalize_project_progress(
            self.project, {"linked_job_ids_by_item": {str(self.hull.id): ["914005"]}}
        )
        self.assertEqual(progress["completed_quantity"], 1)
        self.assertEqual(progress["completion_percentage"], 50)
        self.assertEqual(progress["completed_count"], 0)

    def test_manual_quantity_is_absolute_and_not_a_fit_multiplier(self):
        self.project.source_kind = ProductionProject.SourceKind.MANUAL
        self.hull.quantity_requested = 3
        self.hull.save()
        self.project.workspace_state = {
            "finalOutputQuantities": [{"index": 0, "quantity": 3}]
        }
        self.assertEqual(
            normalize_project_progress(self.project, {})["total_quantity"], 3
        )

    def test_consumed_stock_reduces_target_without_changing_selected_units(self):
        self.project.workspace_state.update(
            stockAllocations={"34317": 2},
            items=[{"type_id": 34317, "mode": "prod", "stock_applied": 1}],
        )
        self.project.save()
        row = self.client.get(self.url, {"api": 1}).json()["projects"][0]
        self.assertEqual(row["selected_quantity"], 36)
        self.assertEqual(row["activity_progress"]["total_quantity"], 1)
        self.project.workspace_state["items"][0]["stock_applied"] = 0
        self.assertEqual(
            normalize_project_progress(self.project, {})["total_quantity"], 2
        )

    def test_old_allocations_cover_multiple_fit_groups_only_once(self):
        self.project.items.create(
            type_id=34317,
            type_name="Confessor",
            is_craftable=True,
            quantity_requested=3,
            metadata={"fit_group": "more"},
        )
        self.project.workspace_state["stockAllocations"] = {"34317": 4}
        progress = normalize_project_progress(self.project, {})
        self.assertEqual(progress["total_quantity"], 1)
        self.assertEqual(progress["total_count"], 1)
        self.project.workspace_state["stockAllocations"] = {"34317": 5}
        self.assertEqual(normalize_project_progress(self.project, {})["items"], [])

    def test_temporarily_hidden_progress_survives_edit_of_another_output(self):
        other = self.project.items.create(
            type_id=45,
            type_name="Module",
            is_craftable=True,
            quantity_requested=4,
        )
        old = str(self.hull.id)
        self.project.summary["item_progress"] = {
            "in_progress_ids": [old],
            "linked_job_ids_by_item": {old: ["901"]},
        }
        self.project.workspace_state["buyTypeIds"] = [34317]
        self.project.save()
        response = self.client.post(
            reverse(
                "indy_hub:save_production_project_progress",
                args=[self.project.project_ref],
            ),
            data=json.dumps({"completed_ids": [str(other.id), old]}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["progress"]["completed_ids"], [str(other.id)])
        self.assertEqual(response.json()["progress"]["in_progress_ids"], [])
        self.project.refresh_from_db()
        stored = self.project.summary["item_progress"]
        self.assertEqual(stored["in_progress_ids"], [old])
        self.assertEqual(stored["linked_job_ids_by_item"], {old: ["901"]})
        self.project.workspace_state["buyTypeIds"] = []
        self.assertEqual(
            normalize_project_progress(self.project, stored)["in_progress_ids"], [old]
        )
