"""Tests for the craft blueprint payload API."""

# Standard Library
import json
from decimal import Decimal
from unittest.mock import patch

# Django
from django.contrib.auth.models import Permission, User
from django.db import connection
from django.test import RequestFactory, TestCase

# Alliance Auth
from allianceauth.authentication.models import CharacterOwnership
from allianceauth.eveonline.models import EveCharacter

# AA Example App
from indy_hub.models import CharacterSettings, ProductionProject
from indy_hub.services.craft_materials import (
    compute_job_material_quantity,
    is_base_item_material_efficiency_exempt,
)
from indy_hub.views.api import (
    craft_bp_payload,
    craft_structure_jump_distances,
    fuzzwork_price,
    production_project_payload,
    temporary_production_project_payload,
    update_production_project_workspace_state,
    update_temporary_project_workspace_state,
)


class _CursorStub:
    def __init__(self, *, fetchone_result=None, fetchall_result=None):
        self._fetchone_result = fetchone_result
        self._fetchall_result = fetchall_result if fetchall_result is not None else []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql, params=None):
        self.last_query = sql
        self.last_params = params

    def fetchone(self):
        return self._fetchone_result

    def fetchall(self):
        return self._fetchall_result

    def fetchmany(self, size=None):
        # Django's iterator uses a backend-specific end sentinel: [] for
        # SQLite, () for MySQL/MariaDB. A list forever loops on the latter.
        return connection.features.empty_fetchmany_value

    def __iter__(self):
        return iter(self._fetchall_result)

    def close(self):
        return None


class CraftBlueprintPayloadApiTests(TestCase):
    def setUp(self) -> None:
        self.factory = RequestFactory()
        self.user = User.objects.create_user(username="builder", password="secret")
        permission = Permission.objects.get(codename="can_access_indy_hub")
        self.user.user_permissions.add(permission)

    @patch("indy_hub.views.api.set_temporary_project_workspace")
    @patch(
        "indy_hub.views.api.build_temporary_project_payload",
        return_value={"materials_tree": [], "cache_version": 7},
    )
    @patch("indy_hub.views.api.get_temporary_project_workspace")
    @patch("indy_hub.views.api.emit_view_analytics_event")
    def test_temporary_payload_rejects_incompatible_or_pending_saved_cache(
        self,
        _analytics,
        get_workspace,
        build_payload,
        _save_workspace,
    ):
        for version, pending, saved_runs in (
            (5, False, 1),
            (7, True, 1),
            (7, False, 4),
        ):
            with self.subTest(version=version, pending=pending, runs=saved_runs):
                get_workspace.return_value = {
                    "workspace_state": {
                        "runs": saved_runs,
                        "pendingWorkspaceRefresh": pending,
                        "cachedProjectPayload": {
                            "cache_version": version,
                            "num_runs": 1,
                            "materials_tree": [],
                        },
                    }
                }
                request = self.factory.get(
                    "/indy_hub/api/temp-production-projects/test-temp/payload/"
                )
                request.user = self.user
                view = temporary_production_project_payload
                while hasattr(view, "__wrapped__"):
                    view = view.__wrapped__
                response = view(request, "test-temp")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(build_payload.call_count, 1)
                build_payload.reset_mock()

    @patch("indy_hub.views.api.build_project_workspace_payload")
    @patch("indy_hub.views.api.get_object_or_404")
    @patch("indy_hub.views.api.emit_view_analytics_event")
    def test_production_project_payload_requests_full_structure_options(
        self,
        mock_emit_view_analytics_event,
        mock_get_object_or_404,
        mock_build_project_workspace_payload,
    ) -> None:
        mock_emit_view_analytics_event.return_value = None
        mock_get_object_or_404.return_value = object()
        mock_build_project_workspace_payload.return_value = {}

        request = self.factory.get(
            "/indy_hub/api/production-project-payload/test-project/",
            {"include_full_structure_options": "1"},
        )
        request.user = self.user

        view = production_project_payload
        while hasattr(view, "__wrapped__"):
            view = view.__wrapped__

        response = view(request, "test-project")

        self.assertEqual(response.status_code, 200)
        mock_build_project_workspace_payload.assert_called_once()
        self.assertTrue(
            mock_build_project_workspace_payload.call_args.kwargs[
                "include_full_structure_options"
            ]
        )

    @patch("indy_hub.views.api.build_craft_market_fee_profiles")
    @patch("indy_hub.views.api.build_temporary_project_payload")
    @patch("indy_hub.views.api.get_temporary_project_workspace")
    @patch("indy_hub.views.api.emit_view_analytics_event")
    def test_temporary_payload_bypasses_cache_for_full_structure_options(
        self,
        mock_emit_view_analytics_event,
        mock_get_temporary_project_workspace,
        mock_build_temporary_project_payload,
        mock_build_craft_market_fee_profiles,
    ) -> None:
        mock_emit_view_analytics_event.return_value = None
        mock_get_temporary_project_workspace.return_value = {
            "workspace_state": {
                "cached_payload": {"structure_planner": {"summary": {}}}
            }
        }
        mock_build_temporary_project_payload.return_value = {"temp_project_ref": "x"}

        request = self.factory.get(
            "/indy_hub/api/temporary-production-project-payload/test-temp/",
            {"include_full_structure_options": "1"},
        )
        request.user = self.user

        view = temporary_production_project_payload
        while hasattr(view, "__wrapped__"):
            view = view.__wrapped__

        response = view(request, "test-temp")

        self.assertEqual(response.status_code, 200)
        mock_build_temporary_project_payload.assert_called_once()
        self.assertTrue(
            mock_build_temporary_project_payload.call_args.kwargs[
                "include_full_structure_options"
            ]
        )
        mock_build_craft_market_fee_profiles.assert_not_called()

    @patch("indy_hub.views.api.set_temporary_project_workspace")
    @patch("indy_hub.views.api.build_craft_market_fee_profiles")
    @patch("indy_hub.views.api.build_temporary_project_payload")
    @patch(
        "indy_hub.services.production_projects.cached_project_workspace_payload_matches_corp_authorization",
        return_value=False,
    )
    @patch("indy_hub.views.api.get_temporary_project_workspace")
    @patch("indy_hub.views.api.emit_view_analytics_event")
    def test_temporary_payload_rebuilds_revoked_corporation_cache(
        self,
        mock_emit_view_analytics_event,
        mock_get_temporary_project_workspace,
        mock_cache_matches_authorization,
        mock_build_temporary_project_payload,
        mock_build_craft_market_fee_profiles,
        mock_set_temporary_project_workspace,
    ) -> None:
        cached_payload = {
            "cache_version": 7,
            "workspace_state": {"use_corp_blueprints": True},
            "corpBlueprintAuthorizationFingerprint": [2_000_001],
        }
        temp_state = {
            "workspace_state": {
                "use_corp_blueprints": True,
                "cachedProjectPayload": cached_payload,
            }
        }
        fresh_payload = {
            "workspace_state": {"use_corp_blueprints": True},
            "corpBlueprintAuthorizationFingerprint": [],
        }
        mock_get_temporary_project_workspace.return_value = temp_state
        mock_build_temporary_project_payload.return_value = fresh_payload

        request = self.factory.get(
            "/indy_hub/api/temp-production-projects/test-temp/payload/"
        )
        request.user = self.user
        view = temporary_production_project_payload
        while hasattr(view, "__wrapped__"):
            view = view.__wrapped__

        response = view(request, "test-temp")

        self.assertEqual(response.status_code, 200)
        mock_cache_matches_authorization.assert_called_once()
        self.assertEqual(
            mock_cache_matches_authorization.call_args.args[0], cached_payload
        )
        self.assertTrue(
            mock_cache_matches_authorization.call_args.args[1]["use_corp_blueprints"]
        )
        self.assertEqual(
            mock_cache_matches_authorization.call_args.kwargs["user"], self.user
        )
        mock_build_temporary_project_payload.assert_called_once()
        saved_state = mock_set_temporary_project_workspace.call_args.args[1]
        self.assertEqual(
            saved_state["workspace_state"]["cachedProjectPayload"], fresh_payload
        )
        mock_build_craft_market_fee_profiles.assert_not_called()

    @patch("indy_hub.views.api.build_craft_market_fee_profiles")
    @patch("indy_hub.views.api.build_temporary_project_payload")
    @patch(
        "indy_hub.services.production_projects.cached_project_workspace_payload_matches_corp_authorization",
        return_value=True,
    )
    @patch("indy_hub.views.api.get_temporary_project_workspace")
    @patch("indy_hub.views.api.emit_view_analytics_event")
    def test_temporary_payload_refreshes_market_fee_profiles_only_for_cached_payload(
        self,
        mock_emit_view_analytics_event,
        mock_get_temporary_project_workspace,
        mock_cache_matches_authorization,
        mock_build_temporary_project_payload,
        mock_build_craft_market_fee_profiles,
    ) -> None:
        cached_payload = {
            "cache_version": 7,
            "workspace_state": {},
            "market_fee_profiles": {"characters": [{"character_id": 1}]},
        }
        mock_get_temporary_project_workspace.return_value = {
            "workspace_state": {"cachedProjectPayload": cached_payload}
        }
        current_profiles = {"characters": [{"character_id": 2}]}
        mock_build_craft_market_fee_profiles.return_value = current_profiles

        request = self.factory.get(
            "/indy_hub/api/temp-production-projects/test-temp/payload/"
        )
        request.user = self.user
        view = temporary_production_project_payload
        while hasattr(view, "__wrapped__"):
            view = view.__wrapped__

        response = view(request, "test-temp")

        self.assertEqual(response.status_code, 200)
        mock_cache_matches_authorization.assert_called_once()
        mock_build_temporary_project_payload.assert_not_called()
        mock_build_craft_market_fee_profiles.assert_called_once_with(self.user)
        self.assertEqual(
            json.loads(response.content)["market_fee_profiles"], current_profiles
        )

    @patch("indy_hub.views.api.build_craft_time_map")
    @patch("indy_hub.views.api.emit_view_analytics_event")
    @patch("indy_hub.views.api.build_craft_structure_planner")
    @patch("indy_hub.views.api.build_craft_character_advisor")
    def test_payload_queries_only_use_published_sde_rows(
        self,
        mock_build_craft_character_advisor,
        mock_build_structure_planner,
        mock_emit_view_analytics_event,
        mock_build_craft_time_map,
    ) -> None:
        mock_build_structure_planner.return_value = {"items": [], "summary": {}}
        mock_build_craft_character_advisor.return_value = {
            "characters": [],
            "items": {},
            "summary": {
                "characters": 0,
                "eligible_items": 0,
                "blocked_items": 0,
                "missing_skill_data_characters": 0,
            },
        }
        mock_emit_view_analytics_event.return_value = None
        mock_build_craft_time_map.return_value = {}

        request = self.factory.get("/indy_hub/api/craft-bp-payload/1234/", {"runs": 1})
        request.user = self.user

        view = craft_bp_payload
        while hasattr(view, "__wrapped__"):
            view = view.__wrapped__

        stubs = [
            _CursorStub(fetchone_result=(2000, 2)),
            _CursorStub(fetchall_result=[]),
            _CursorStub(fetchone_result=(2,), fetchall_result=[]),
            _CursorStub(fetchall_result=[]),  # UserFavoriteStructure ORM query
        ]

        with patch(
            "indy_hub.views.api.connection.cursor",
            side_effect=iter(stubs),
        ):
            response = view(request, 1234)

        self.assertEqual(response.status_code, 200)
        self.assertIn("COALESCE(blueprint_t.published, 0) = 1", stubs[0].last_query)
        self.assertIn("COALESCE(product_t.published, 0) = 1", stubs[0].last_query)
        self.assertIn("COALESCE(t.published, 0) = 1", stubs[2].last_query)

    @patch("indy_hub.views.api.build_craft_time_map")
    @patch("indy_hub.views.api.emit_view_analytics_event")
    @patch("indy_hub.views.api.build_craft_structure_planner")
    @patch("indy_hub.views.api.build_craft_character_advisor")
    def test_payload_includes_structure_planner_data(
        self,
        mock_build_craft_character_advisor,
        mock_build_structure_planner,
        mock_emit_view_analytics_event,
        mock_build_craft_time_map,
    ) -> None:
        mock_build_structure_planner.return_value = {
            "items": [{"type_id": 2000, "options": [{"structure_id": 99}]}],
            "summary": {"has_structures": True},
        }
        mock_build_craft_character_advisor.return_value = {
            "characters": [],
            "items": {},
            "summary": {
                "characters": 0,
                "eligible_items": 0,
                "blocked_items": 0,
                "missing_skill_data_characters": 0,
            },
        }
        mock_emit_view_analytics_event.return_value = None
        mock_build_craft_time_map.return_value = {
            2000: {
                "type_id": 2000,
                "base_time_seconds": 120,
                "produced_per_cycle": 2,
            }
        }

        request = self.factory.get(
            "/indy_hub/api/craft-bp-payload/1234/",
            {"runs": 3, "me": 10, "te": 20},
        )
        request.user = self.user

        view = craft_bp_payload
        while hasattr(view, "__wrapped__"):
            view = view.__wrapped__

        cursor_sequence = iter(
            [
                _CursorStub(fetchone_result=(2000, 2)),
                _CursorStub(fetchall_result=[]),
                _CursorStub(
                    fetchone_result=(2,), fetchall_result=[(3001, 10), (3002, 1)]
                ),
                _CursorStub(fetchall_result=[]),  # UserFavoriteStructure ORM query
            ]
        )

        with patch(
            "indy_hub.views.api.connection.cursor",
            side_effect=lambda: next(cursor_sequence),
        ):
            response = view(request, 1234)

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)

        self.assertEqual(payload["product_type_id"], 2000)
        self.assertEqual(payload["output_qty_per_run"], 2)
        self.assertEqual(payload["product_output_per_cycle"], 2)
        self.assertEqual(payload["final_product_qty"], 6)
        self.assertEqual(
            payload["recipe_map"]["2000"],
            {
                "produced_per_cycle": 2,
                "inputs_per_cycle": [
                    {"type_id": 3001, "quantity": 9},
                    {"type_id": 3002, "quantity": 1},
                ],
                "inputs_per_cycle_me0": [
                    {"type_id": 3001, "quantity": 10},
                    {"type_id": 3002, "quantity": 1},
                ],
            },
        )
        self.assertEqual(
            payload["structure_planner"],
            mock_build_structure_planner.return_value,
        )
        self.assertEqual(
            payload["production_time_map"],
            {"2000": mock_build_craft_time_map.return_value[2000]},
        )
        self.assertEqual(
            payload["craft_character_advisor"],
            mock_build_craft_character_advisor.return_value,
        )
        mock_build_structure_planner.assert_called_once_with(
            user=self.user,
            product_type_id=2000,
            product_type_name="",
            product_output_per_cycle=2,
            craft_cycles_summary={},
            favorite_structure_ids=frozenset(),
        )
        mock_build_craft_time_map.assert_called_once_with(
            recipe_map={
                2000: {
                    "produced_per_cycle": 2,
                    "inputs_per_cycle": [
                        {"type_id": 3001, "quantity": 9},
                        {"type_id": 3002, "quantity": 1},
                    ],
                    "inputs_per_cycle_me0": [
                        {"type_id": 3001, "quantity": 10},
                        {"type_id": 3002, "quantity": 1},
                    ],
                }
            },
            product_type_id=2000,
            product_type_name="",
            product_output_per_cycle=2,
            root_blueprint_type_id=1234,
        )
        mock_build_craft_character_advisor.assert_called_once()

    def test_compute_job_material_quantity_uses_job_level_rounding(self) -> None:
        self.assertEqual(compute_job_material_quantity(75, 50, 10), 3375)
        self.assertEqual(compute_job_material_quantity(18, 50, 10), 810)

    def test_compute_job_material_quantity_keeps_one_material_per_run(self) -> None:
        self.assertEqual(compute_job_material_quantity(1, 50, 10), 50)
        self.assertEqual(compute_job_material_quantity(1, 60, 3), 60)

    def test_base_item_efficiency_exemption_matches_t1_to_t2_upgrade(self) -> None:
        self.assertTrue(is_base_item_material_efficiency_exempt(2, 6, 1, 6))
        self.assertFalse(is_base_item_material_efficiency_exempt(2, 6, None, 17))
        self.assertFalse(is_base_item_material_efficiency_exempt(1, 6, 1, 6))

    @patch("indy_hub.views.api.build_craft_time_map")
    @patch("indy_hub.views.api.emit_view_analytics_event")
    @patch("indy_hub.views.api.build_craft_structure_planner")
    @patch("indy_hub.views.api.build_craft_character_advisor")
    def test_payload_marks_base_item_inputs_as_material_bonus_exempt(
        self,
        mock_build_craft_character_advisor,
        mock_build_structure_planner,
        mock_emit_view_analytics_event,
        mock_build_craft_time_map,
    ) -> None:
        mock_build_structure_planner.return_value = {"items": [], "summary": {}}
        mock_build_craft_character_advisor.return_value = {
            "characters": [],
            "items": {},
            "summary": {
                "characters": 0,
                "eligible_items": 0,
                "blocked_items": 0,
                "missing_skill_data_characters": 0,
            },
        }
        mock_emit_view_analytics_event.return_value = None
        mock_build_craft_time_map.return_value = {
            3002: {"type_id": 3002, "base_time_seconds": 600}
        }

        request = self.factory.get(
            "/indy_hub/api/craft-bp-payload/1234/",
            {"runs": 50, "me": 10, "te": 20},
        )
        request.user = self.user

        view = craft_bp_payload
        while hasattr(view, "__wrapped__"):
            view = view.__wrapped__

        cursor_sequence = iter(
            [
                _CursorStub(fetchone_result=(2000, 1)),
                _CursorStub(
                    fetchall_result=[
                        (3001, "Regular Material", 75),
                        (3002, "Base Hull", 1),
                    ]
                ),
                _CursorStub(fetchone_result=(2, 6)),
                _CursorStub(fetchone_result=(None, 17)),
                _CursorStub(fetchone_result=None),
                _CursorStub(fetchone_result=(1, 6)),
                _CursorStub(fetchone_result=None),
                _CursorStub(fetchone_result=(1,)),
                _CursorStub(fetchall_result=[(3001, 75), (3002, 1)]),
            ]
        )

        with patch(
            "indy_hub.views.api.connection.cursor",
            side_effect=lambda: next(cursor_sequence),
        ):
            response = view(request, 1234)

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        materials_tree = payload["materials_tree"]
        self.assertEqual(materials_tree[0]["type_id"], 3001)
        self.assertEqual(materials_tree[0]["quantity"], 3375)
        self.assertTrue(materials_tree[0]["material_bonus_applicable"])
        self.assertEqual(materials_tree[0]["base_quantity_per_run"], 75)
        self.assertEqual(materials_tree[0]["job_runs"], 50)
        self.assertEqual(materials_tree[0]["blueprint_material_efficiency"], 10)
        self.assertEqual(materials_tree[1]["type_id"], 3002)
        self.assertEqual(materials_tree[1]["quantity"], 50)
        self.assertFalse(materials_tree[1]["material_bonus_applicable"])
        self.assertEqual(materials_tree[1]["base_quantity_per_run"], 1)
        self.assertEqual(materials_tree[1]["job_runs"], 50)
        self.assertEqual(materials_tree[1]["blueprint_material_efficiency"], 10)
        self.assertEqual(
            payload["production_time_map"],
            {"3002": mock_build_craft_time_map.return_value[3002]},
        )
        self.assertEqual(
            payload["craft_character_advisor"],
            mock_build_craft_character_advisor.return_value,
        )

    @patch("indy_hub.views.api.compute_solar_system_jump_distances")
    @patch("indy_hub.views.api.resolve_solar_system_reference")
    def test_jump_distance_endpoint_returns_origin_and_distances(
        self,
        mock_resolve_solar_system_reference,
        mock_compute_solar_system_jump_distances,
    ) -> None:
        mock_resolve_solar_system_reference.return_value = (30000142, "Jita", "highsec")
        mock_compute_solar_system_jump_distances.return_value = {
            30000142: 0,
            30002187: 4,
            30002510: None,
        }

        request = self.factory.get(
            "/indy_hub/api/craft-structures/jump-distances/",
            {
                "solar_system_name": "Jita",
                "target_system_ids": ["30000142", "30002187", "30002510"],
            },
        )
        request.user = self.user

        view = craft_structure_jump_distances
        while hasattr(view, "__wrapped__"):
            view = view.__wrapped__

        response = view(request)

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertEqual(payload["origin"]["solar_system_id"], 30000142)
        self.assertEqual(payload["origin"]["solar_system_name"], "Jita")
        self.assertEqual(
            payload["distances"],
            [
                {"solar_system_id": 30000142, "jumps": 0},
                {"solar_system_id": 30002187, "jumps": 4},
                {"solar_system_id": 30002510, "jumps": None},
            ],
        )
        mock_resolve_solar_system_reference.assert_called_once_with(
            solar_system_id=None,
            solar_system_name="Jita",
        )
        mock_compute_solar_system_jump_distances.assert_called_once_with(
            30000142,
            [30000142, 30002187, 30002510],
        )

    @patch("indy_hub.views.api.emit_view_analytics_event")
    @patch("indy_hub.services.market_prices.fetch_adjusted_prices")
    def test_fuzzwork_price_can_return_adjusted_prices(
        self,
        mock_fetch_adjusted_prices,
        mock_emit_view_analytics_event,
    ) -> None:
        mock_emit_view_analytics_event.return_value = None
        mock_fetch_adjusted_prices.return_value = {
            34: {
                "adjusted_price": Decimal("4.5"),
                "average_price": Decimal("5.5"),
            }
        }

        request = self.factory.get(
            "/indy_hub/api/fuzzwork-price/",
            {"type_id": "34", "price_source": "adjusted", "full": "1"},
        )
        request.user = self.user

        view = fuzzwork_price
        while hasattr(view, "__wrapped__"):
            view = view.__wrapped__

        response = view(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            json.loads(response.content),
            {
                "34": {
                    "adjusted_price": 4.5,
                    "average_price": 5.5,
                }
            },
        )
        mock_fetch_adjusted_prices.assert_called_once_with(["34"], timeout=10)

    @patch("indy_hub.views.api.resolve_solar_system_reference", return_value=None)
    def test_jump_distance_endpoint_rejects_unknown_origin(
        self,
        mock_resolve_solar_system_reference,
    ) -> None:
        request = self.factory.get(
            "/indy_hub/api/craft-structures/jump-distances/",
            {
                "solar_system_name": "Unknown",
                "target_system_ids": ["30000142"],
            },
        )
        request.user = self.user

        view = craft_structure_jump_distances
        while hasattr(view, "__wrapped__"):
            view = view.__wrapped__

        response = view(request)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            json.loads(response.content), {"error": "solar_system_not_found"}
        )
        mock_resolve_solar_system_reference.assert_called_once()


class UpdateTemporaryProjectWorkspaceStateTests(TestCase):
    def setUp(self) -> None:
        self.factory = RequestFactory()
        self.user = User.objects.create_user(username="builder2", password="secret")
        permission = Permission.objects.get(codename="can_access_indy_hub")
        self.user.user_permissions.add(permission)

    def _call(self, ref, body, user=None):
        request = self.factory.post(
            f"/indy_hub/api/temp-production-projects/{ref}/update-workspace-state/",
            data=json.dumps(body),
            content_type="application/json",
        )
        request.user = user or self.user
        view = update_temporary_project_workspace_state
        while hasattr(view, "__wrapped__"):
            view = view.__wrapped__
        return view(request, ref)

    @patch("indy_hub.views.api.set_temporary_project_workspace")
    @patch("indy_hub.views.api.get_temporary_project_workspace")
    @patch("indy_hub.views.api.emit_view_analytics_event")
    def test_sets_use_corp_blueprints_true(self, mock_emit, mock_get, mock_set):
        mock_emit.return_value = None
        mock_get.return_value = {"user_id": self.user.id, "workspace_state": {}}

        with patch(
            "indy_hub.views.api.app_settings.PERSONAL_PROJECTS_ALLOW_CORP_BP",
            True,
        ):
            response = self._call("abc123", {"use_corp_blueprints": True})

        self.assertEqual(response.status_code, 200)
        saved = mock_set.call_args[0][1]
        self.assertIs(saved["workspace_state"]["use_corp_blueprints"], True)

    @patch("indy_hub.views.api.set_temporary_project_workspace")
    @patch("indy_hub.views.api.get_temporary_project_workspace")
    @patch("indy_hub.views.api.emit_view_analytics_event")
    def test_string_false_does_not_enable_corp_blueprints(
        self, mock_emit, mock_get, mock_set
    ):
        """bool('false') == True; the endpoint must reject truthy strings."""
        mock_emit.return_value = None
        mock_get.return_value = {"user_id": self.user.id, "workspace_state": {}}

        with patch(
            "indy_hub.views.api.app_settings.PERSONAL_PROJECTS_ALLOW_CORP_BP",
            True,
        ):
            response = self._call("abc123", {"use_corp_blueprints": "false"})

        self.assertEqual(response.status_code, 200)
        saved = mock_set.call_args[0][1]
        self.assertIs(saved["workspace_state"]["use_corp_blueprints"], False)

    @patch("indy_hub.views.api.set_temporary_project_workspace")
    @patch("indy_hub.views.api.get_temporary_project_workspace")
    @patch("indy_hub.views.api.emit_view_analytics_event")
    def test_global_setting_blocks_corp_blueprints(self, mock_emit, mock_get, mock_set):
        mock_emit.return_value = None
        mock_get.return_value = {"user_id": self.user.id, "workspace_state": {}}

        with patch(
            "indy_hub.views.api.app_settings.PERSONAL_PROJECTS_ALLOW_CORP_BP",
            False,
        ):
            response = self._call("abc123", {"use_corp_blueprints": True})

        self.assertEqual(response.status_code, 200)
        saved = mock_set.call_args[0][1]
        self.assertIs(saved["workspace_state"]["use_corp_blueprints"], False)

    @patch("indy_hub.views.api.get_temporary_project_workspace")
    @patch("indy_hub.views.api.emit_view_analytics_event")
    def test_returns_404_when_temp_project_not_found(self, mock_emit, mock_get):
        mock_emit.return_value = None
        mock_get.return_value = None

        response = self._call("missing", {"use_corp_blueprints": True})

        self.assertEqual(response.status_code, 404)

    @patch("indy_hub.views.api.set_temporary_project_workspace")
    @patch("indy_hub.views.api.get_temporary_project_workspace")
    @patch("indy_hub.views.api.emit_view_analytics_event")
    def test_strips_cached_payload_on_update(self, mock_emit, mock_get, mock_set):
        """Cached payload must be cleared so the next load rebuilds with new settings."""
        mock_emit.return_value = None
        mock_get.return_value = {
            "user_id": self.user.id,
            "workspace_state": {"cachedProjectPayload": {"some": "data"}, "runs": 5},
        }

        response = self._call("abc123", {"use_corp_blueprints": True})

        self.assertEqual(response.status_code, 200)
        saved = mock_set.call_args[0][1]
        self.assertNotIn("cachedProjectPayload", saved["workspace_state"])
        self.assertEqual(saved["workspace_state"]["runs"], 5)

    @patch("indy_hub.views.api.set_temporary_project_workspace")
    @patch("indy_hub.views.api.get_temporary_project_workspace")
    @patch("indy_hub.views.api.emit_view_analytics_event")
    def test_rejects_non_object_json_payloads(
        self, mock_emit, mock_get, mock_set
    ) -> None:
        mock_get.return_value = {"user_id": self.user.id, "workspace_state": {}}

        for body in (None, [], "use_corp_blueprints"):
            with self.subTest(body=body):
                response = self._call("abc123", body)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    json.loads(response.content),
                    {"error": "JSON body must be an object"},
                )

        mock_set.assert_not_called()


class UpdateProductionProjectWorkspaceStateTests(TestCase):
    def setUp(self) -> None:
        self.factory = RequestFactory()
        self.user = User.objects.create_user(username="builder3", password="secret")
        permission = Permission.objects.get(codename="can_access_indy_hub")
        self.user.user_permissions.add(permission)
        self.project = ProductionProject.objects.create(
            user=self.user,
            name="Saved project",
            workspace_state={
                "runs": 5,
                "use_corp_blueprints": False,
                "cachedProjectPayload": {"materials_tree": []},
            },
        )
        self.character = EveCharacter.objects.create(
            character_id=9_001_002,
            character_name="Workspace Seller",
            corporation_id=2_000_002,
            corporation_name="Workspace Corp",
            corporation_ticker="WORK",
        )
        CharacterOwnership.objects.create(
            user=self.user,
            character=self.character,
            owner_hash="workspace-seller-owner",
        )

    def _call(self, body, *, user=None):
        request = self.factory.post(
            f"/indy_hub/api/production-projects/{self.project.project_ref}/update-workspace-state/",
            data=json.dumps(body),
            content_type="application/json",
        )
        request.user = user or self.user
        view = update_production_project_workspace_state
        while hasattr(view, "__wrapped__"):
            view = view.__wrapped__
        return view(request, self.project.project_ref)

    @patch("indy_hub.views.api.emit_view_analytics_event")
    def test_persists_toggle_without_replacing_other_workspace_state(
        self, mock_emit
    ) -> None:
        with patch(
            "indy_hub.views.api.app_settings.PERSONAL_PROJECTS_ALLOW_CORP_BP",
            True,
        ):
            response = self._call({"use_corp_blueprints": True})

        self.assertEqual(response.status_code, 200)
        self.project.refresh_from_db()
        self.assertIs(self.project.workspace_state["use_corp_blueprints"], True)
        self.assertEqual(self.project.workspace_state["runs"], 5)
        self.assertNotIn("cachedProjectPayload", self.project.workspace_state)

    @patch("indy_hub.views.api.emit_view_analytics_event")
    def test_global_setting_prevents_enabling_corp_blueprints(self, mock_emit) -> None:
        with patch(
            "indy_hub.views.api.app_settings.PERSONAL_PROJECTS_ALLOW_CORP_BP",
            False,
        ):
            response = self._call({"use_corp_blueprints": True})

        self.assertEqual(response.status_code, 200)
        self.project.refresh_from_db()
        self.assertIs(self.project.workspace_state["use_corp_blueprints"], False)

    @patch("indy_hub.views.api.emit_view_analytics_event")
    def test_patches_market_fees_and_persists_character_broker_rate(
        self, mock_emit
    ) -> None:
        response = self._call(
            {
                "marketFees": {
                    "purpose": "market_sale",
                    "sellerCharacterId": self.character.character_id,
                    "brokerFeePercent": 2.4,
                    "safetyTaxPercent": 0.25,
                }
            }
        )

        self.assertEqual(response.status_code, 200)
        self.project.refresh_from_db()
        self.assertEqual(
            self.project.workspace_state["marketFees"],
            {
                "purpose": "market_sale",
                "sellerCharacterId": self.character.character_id,
                "brokerFeePercent": 2.4,
                "safetyTaxPercent": 0.25,
            },
        )
        self.assertEqual(self.project.workspace_state["runs"], 5)
        self.assertIn("cachedProjectPayload", self.project.workspace_state)
        setting = CharacterSettings.objects.get(
            user=self.user,
            character_id=self.character.character_id,
        )
        self.assertEqual(setting.market_broker_fee_percent, Decimal("2.40"))

    @patch("indy_hub.views.api.emit_view_analytics_event")
    def test_patches_personal_use_without_a_seller_or_market_fee_preference(
        self, mock_emit
    ) -> None:
        response = self._call(
            {
                "marketFees": {
                    "purpose": "personal_use",
                    "sellerCharacterId": None,
                    "brokerFeePercent": 2.4,
                    "safetyTaxPercent": 0.25,
                }
            }
        )

        self.assertEqual(response.status_code, 200)
        self.project.refresh_from_db()
        self.assertEqual(
            self.project.workspace_state["marketFees"],
            {
                "purpose": "personal_use",
                "sellerCharacterId": None,
                "brokerFeePercent": 2.4,
                "safetyTaxPercent": 0.25,
            },
        )
        self.assertEqual(self.project.workspace_state["runs"], 5)
        self.assertIn("cachedProjectPayload", self.project.workspace_state)
        self.assertFalse(
            CharacterSettings.objects.filter(
                user=self.user,
                character_id=self.character.character_id,
            ).exists()
        )

    @patch("indy_hub.views.api.emit_view_analytics_event")
    def test_rejects_non_object_json_payloads(self, mock_emit) -> None:
        original_workspace_state = dict(self.project.workspace_state)

        for body in (None, [], "use_corp_blueprints"):
            with self.subTest(body=body):
                response = self._call(body)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    json.loads(response.content),
                    {"error": "JSON body must be an object"},
                )

        self.project.refresh_from_db()
        self.assertEqual(self.project.workspace_state, original_workspace_state)
