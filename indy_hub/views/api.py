# API views and external services
"""
API views and external service integrations for the Indy Hub module.
These views handle API calls, external data fetching, and service integrations.
"""

# Standard Library
import json
import re
from datetime import timedelta
from decimal import Decimal
from math import ceil, isfinite

# Django
from django.contrib.auth.decorators import login_required
from django.db import connection, transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_http_methods

# Alliance Auth
from allianceauth.services.hooks import get_extension_logger

from .. import app_settings
from ..decorators import indy_hub_access_required, indy_hub_permission_required

# Local
from ..models import (
    IndustryStructure,
    ProductionProject,
    ProductionProjectItem,
    UserFavoriteStructure,
)
from ..services.craft_materials import (
    compute_job_material_quantity,
    is_base_item_material_efficiency_exempt,
)
from ..services.craft_structures import (
    build_craft_structure_planner,
    compute_solar_system_jump_distances,
)
from ..services.craft_times import build_craft_time_map
from ..services.industry_constants import get_craft_calculation_parameters
from ..services.industry_skills import build_craft_character_advisor
from ..services.industry_structures import resolve_solar_system_reference
from ..services.market_fees import (
    build_craft_market_fee_profiles,
    persist_craft_market_fee_preference,
    sanitize_craft_market_fees,
)
from ..services.production_projects import (
    PROJECT_WORKSPACE_PAYLOAD_CACHE_KEY,
    PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_KEY,
    PROJECT_WORKSPACE_SDE_SIGNATURE_KEY,
    build_project_import_preview,
    build_project_workspace_payload,
    build_temporary_project_payload,
    build_temporary_project_workspace_state,
    cached_project_workspace_payload_matches_state,
    create_project_from_entries,
    create_temporary_project_workspace,
    delete_temporary_project_workspace,
    get_cached_project_workspace_payload,
    get_project_workspace_scoped_sde_signature,
    get_project_workspace_sde_signature,
    get_temporary_project_workspace,
    normalize_production_project_ref,
    parse_project_final_output_quantity_overrides,
    parse_project_me_te_overrides,
    project_workspace_preserves_recipe,
    refresh_project_payload_industry_rules,
    set_temporary_project_workspace,
    strip_project_workspace_cache,
)
from ..services.project_progress import (
    normalize_project_progress,
    update_project_summary_progress,
)
from ..utils.analytics import emit_view_analytics_event
from ..utils.menu_badge import get_cached_menu_badge_count

logger = get_extension_logger(__name__)

SKILL_CACHE_TTL = timedelta(hours=1)


def _to_serializable(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: _to_serializable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_serializable(item) for item in value]
    return value


def _sanitize_production_workspace_state(
    *,
    project,
    data: dict[str, object],
) -> dict[str, object]:
    def sanitize_list(value):
        return value if isinstance(value, list) else []

    def sanitize_dict(value):
        return value if isinstance(value, dict) else {}

    def sanitize_final_output_quantities(value):
        if not isinstance(value, list):
            return []
        normalized = []
        for raw_entry in value:
            if not isinstance(raw_entry, dict):
                continue
            try:
                output_index = int(raw_entry.get("index") or 0)
                quantity = max(1, int(raw_entry.get("quantity") or 0))
            except (TypeError, ValueError):
                continue
            normalized.append(
                {
                    "index": output_index,
                    "typeId": int(raw_entry.get("typeId") or 0) or None,
                    "quantity": quantity,
                }
            )
        return normalized

    def sanitize_positive_float(value):
        if isinstance(value, bool):
            return 0.0
        try:
            num = float(value or 0)
        except (TypeError, ValueError, OverflowError):
            return 0.0
        if not isfinite(num):
            return 0.0
        return max(0.0, num)

    def sanitize_extra_cost_rows(value):
        if not isinstance(value, list):
            return []
        normalized = []
        for raw_entry in value:
            if not isinstance(raw_entry, dict):
                continue
            name = str(raw_entry.get("name") or "").strip()
            row_type = (
                "revenue"
                if str(raw_entry.get("type") or "").strip().lower() == "revenue"
                else "expense"
            )
            quantity = sanitize_positive_float(raw_entry.get("quantity"))
            unit_price = sanitize_positive_float(raw_entry.get("unitPrice"))
            if not name and quantity <= 0 and unit_price <= 0:
                continue
            normalized.append(
                {
                    "name": name,
                    "type": row_type,
                    "quantity": quantity,
                    "unitPrice": unit_price,
                }
            )
        return normalized

    existing_workspace_state = strip_project_workspace_cache(
        getattr(project, "workspace_state", None)
    )

    # Older clients omit these fields. Explicit empty collections clear them.
    location_filters = sanitize_list(
        data.get(
            "stockLocationFilters", existing_workspace_state.get("stockLocationFilters")
        )
    )
    revenue_overrides = sanitize_dict(
        data.get(
            "outputGroupRevenueOverrides",
            existing_workspace_state.get("outputGroupRevenueOverrides"),
        )
    )

    simulation_name = str(
        data.get("simulationName") or data.get("simulation_name") or ""
    ).strip()
    active_blueprint_tab = str(
        data.get("activeBlueprintTab") or data.get("active_tab") or "materials"
    )
    blueprint_type_id = int(
        data.get("blueprint_type_id")
        or existing_workspace_state.get("blueprint_type_id")
        or 0
    )
    blueprint_name = str(
        data.get("blueprint_name")
        or existing_workspace_state.get("blueprint_name")
        or ""
    )
    raw_corp = (
        data.get("use_corp_blueprints")
        if "use_corp_blueprints" in data
        else existing_workspace_state.get("use_corp_blueprints", False)
    )
    # Explicit parse: reject truthy strings like "false" or "0"
    use_corp_blueprints = bool(
        app_settings.PERSONAL_PROJECTS_ALLOW_CORP_BP
        and (raw_corp is True or raw_corp == 1)
    )

    return {
        "blueprint_type_id": blueprint_type_id,
        "blueprint_name": blueprint_name,
        "runs": max(1, int(data.get("runs") or 1)),
        "simulation_name": simulation_name,
        "simulationName": simulation_name,
        "active_tab": active_blueprint_tab,
        "activeBlueprintTab": active_blueprint_tab,
        "use_corp_blueprints": use_corp_blueprints,
        "buyTypeIds": sanitize_list(data.get("buyTypeIds")),
        "stockAllocations": sanitize_dict(data.get("stockAllocations")),
        "stockLocationFilters": list(
            dict.fromkeys(
                key.strip()
                for key in location_filters
                if isinstance(key, str)
                and re.fullmatch(r"(?:id:[1-9][0-9]*|name:.*)", key.strip())
            )
        ),
        "outputGroupRevenueOverrides": {
            key.strip(): amount
            for key, value in revenue_overrides.items()
            if isinstance(key, str)
            and re.fullmatch(
                r"output-group-(?:(?:standalone|default)-)?[0-9]+", key.strip()
            )
            and (amount := sanitize_positive_float(value)) > 0
        },
        "manualPrices": sanitize_list(data.get("manualPrices")),
        "decisionBuyTolerance": str(data.get("decisionBuyTolerance") or ""),
        "revenueMode": (
            "total"
            if str(data.get("revenueMode") or "").strip().lower() == "total"
            else "per_unit"
        ),
        "revenueTotalOverride": sanitize_positive_float(
            data.get("revenueTotalOverride")
        ),
        "meTeConfig": sanitize_dict(data.get("meTeConfig")),
        "copyRequests": sanitize_list(data.get("copyRequests")),
        "extraCostRows": sanitize_extra_cost_rows(data.get("extraCostRows")),
        "marketFees": sanitize_craft_market_fees(
            project.user,
            data.get("marketFees"),
        ),
        "finalOutputQuantities": sanitize_final_output_quantities(
            data.get("finalOutputQuantities")
        ),
        "structure": sanitize_dict(data.get("structure")),
        "fuzzworkPrices": sanitize_dict(
            data.get("fuzzworkPrices") or data.get("fuzzwork_prices")
        ),
        "pendingWorkspaceRefresh": False,
        "pendingWorkspaceSourceTab": "",
        "items": sanitize_list(data.get("items")),
        "blueprint_efficiencies": sanitize_list(data.get("blueprint_efficiencies")),
        "custom_prices": sanitize_list(data.get("custom_prices")),
        "estimated_cost": float(data.get("estimated_cost") or 0),
        "estimated_revenue": float(data.get("estimated_revenue") or 0),
        "estimated_profit": float(data.get("estimated_profit") or 0),
        "total_items": int(data.get("total_items") or 0),
        "total_buy_items": int(data.get("total_buy_items") or 0),
        "total_prod_items": int(data.get("total_prod_items") or 0),
    }


@transaction.atomic
def _apply_workspace_state_to_project(
    project, workspace_state: dict[str, object], *, refresh_recipe: bool = False
) -> None:
    previous_state = dict(project.workspace_state or {})
    previous_workspace = strip_project_workspace_cache(previous_state)
    saved_payload = None
    if not refresh_recipe:
        saved_payload, _sde_has_changed = get_cached_project_workspace_payload(project)
        if saved_payload is not None and not project_workspace_preserves_recipe(
            saved_payload, previous_workspace, workspace_state
        ):
            saved_payload = None
    persist_craft_market_fee_preference(
        project.user,
        workspace_state.get("marketFees"),
    )
    selected_items = list(
        project.items.filter(is_selected=True)
        .exclude(inclusion_mode=ProductionProjectItem.InclusionMode.SKIP)
        .order_by("category_order", "id")
    )
    final_output_quantities = workspace_state.get("finalOutputQuantities") or []
    if (
        final_output_quantities
        and project.source_kind == ProductionProject.SourceKind.EFT
    ):
        workspace_state["runs"] = 1
    elif final_output_quantities:
        items_to_update: list[ProductionProjectItem] = []
        for raw_entry in final_output_quantities:
            try:
                output_index = int(raw_entry.get("index") or 0)
                quantity = max(1, int(raw_entry.get("quantity") or 0))
            except (TypeError, ValueError):
                continue
            if 0 <= output_index < len(selected_items):
                project_item = selected_items[output_index]
                if project_item.quantity_requested != quantity:
                    project_item.quantity_requested = quantity
                    items_to_update.append(project_item)
        if items_to_update:
            ProductionProjectItem.objects.bulk_update(
                items_to_update,
                ["quantity_requested"],
            )
        workspace_state["runs"] = 1

    new_name = workspace_state["simulation_name"]
    update_fields = ["workspace_state", "updated_at"]
    project.workspace_state = workspace_state
    if new_name:
        project.name = new_name[:255]
        update_fields.append("name")
    project.save(update_fields=update_fields)

    if saved_payload is not None:
        # Stock, prices, decisions and structure edits do not replace recipes
        # with newer SDE data. Refresh only derived bonuses for the new choices.
        server_cached_payload = refresh_project_payload_industry_rules(
            saved_payload, workspace_state, user=project.user, force=True
        )
        server_cached_payload["workspace_state"] = strip_project_workspace_cache(
            workspace_state
        )
        server_cached_payload["num_runs"] = int(workspace_state.get("runs") or 1)
    else:
        server_cached_payload = build_project_workspace_payload(
            project,
            skill_cache_ttl=SKILL_CACHE_TTL,
            include_full_structure_options=False,
        )
    workspace_state[PROJECT_WORKSPACE_PAYLOAD_CACHE_KEY] = _to_serializable(
        server_cached_payload
    )
    if saved_payload is not None:
        for key in (
            PROJECT_WORKSPACE_SDE_SIGNATURE_KEY,
            PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_KEY,
        ):
            if key in previous_state:
                workspace_state[key] = previous_state[key]
    else:
        workspace_state[PROJECT_WORKSPACE_SDE_SIGNATURE_KEY] = (
            get_project_workspace_sde_signature()
        )
        workspace_state[PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_KEY] = (
            get_project_workspace_scoped_sde_signature(server_cached_payload)
        )
    project.workspace_state = workspace_state
    project.save(update_fields=["workspace_state", "updated_at"])


@indy_hub_access_required
@indy_hub_permission_required("can_access_indy_hub")
@login_required
@require_http_methods(["POST"])
def production_project_import_preview(request):
    emit_view_analytics_event(
        view_name="api.production_project_import_preview", request=request
    )

    try:
        data = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON data"}, status=400)

    source_text = str(data.get("source_text") or "").strip()
    source_kind = str(data.get("source_kind") or "").strip() or None
    if not source_text:
        return JsonResponse({"error": "source_text is required"}, status=400)

    preview = build_project_import_preview(source_text, preferred_kind=source_kind)
    return JsonResponse({"success": True, **_to_serializable(preview)})


@indy_hub_access_required
@indy_hub_permission_required("can_access_indy_hub")
@login_required
@require_http_methods(["POST"])
def create_production_project(request):
    emit_view_analytics_event(
        view_name="api.create_production_project", request=request
    )

    try:
        data = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON data"}, status=400)

    source_text = str(data.get("source_text") or "")
    source_kind = str(data.get("source_kind") or "manual").strip() or "manual"
    source_name = str(data.get("source_name") or "").strip()
    project_name = str(data.get("name") or source_name or "").strip()
    requested_status = str(data.get("status") or ProductionProject.Status.DRAFT)
    include_non_craftable_as_buy = bool(data.get("include_non_craftable_as_buy"))
    raw_items = data.get("items") or []
    raw_fit_quantities = data.get("fit_quantities") or []

    if requested_status not in ProductionProject.Status.values:
        requested_status = ProductionProject.Status.DRAFT

    if not isinstance(raw_items, list) or not raw_items:
        return JsonResponse({"error": "items is required"}, status=400)

    selected_entries = []
    for raw_item in raw_items:
        if not isinstance(raw_item, dict):
            continue
        if not raw_item.get("type_name"):
            continue
        if raw_item.get("resolved") is False:
            continue

        is_craftable = bool(raw_item.get("is_craftable"))
        inclusion_mode = str(raw_item.get("inclusion_mode") or "produce")
        if not is_craftable:
            if include_non_craftable_as_buy:
                inclusion_mode = "buy"
            elif inclusion_mode != "buy":
                continue

        selected_entries.append(
            {
                **raw_item,
                "quantity": max(1, int(raw_item.get("quantity") or 1)),
                "inclusion_mode": inclusion_mode,
            }
        )

    if not selected_entries:
        return JsonResponse(
            {"error": "No valid selected items were provided"},
            status=400,
        )

    initial_workspace_state = build_temporary_project_workspace_state(
        source_kind=source_kind,
        source_name=project_name or source_name or "New production project",
        fit_quantities=raw_fit_quantities,
    )
    temp_project_ref = create_temporary_project_workspace(
        user=request.user,
        name=project_name or source_name or "New production project",
        status=requested_status,
        source_kind=source_kind,
        source_text=source_text,
        source_name=source_name,
        selected_entries=selected_entries,
        workspace_state=initial_workspace_state,
        notes=str(data.get("notes") or ""),
    )

    return JsonResponse(
        {
            "success": True,
            "temp_project_ref": temp_project_ref,
            "project_name": project_name or source_name or "New production project",
            "redirect_url": request.build_absolute_uri(
                reverse("indy_hub:craft_temp_project", args=[temp_project_ref])
            ),
        }
    )


@indy_hub_access_required
@indy_hub_permission_required("can_access_indy_hub")
@login_required
@require_http_methods(["GET"])
def temporary_production_project_payload(request, temp_project_ref: str):
    emit_view_analytics_event(
        view_name="api.temporary_production_project_payload",
        request=request,
    )

    temp_state = get_temporary_project_workspace(request.user, temp_project_ref)
    if not temp_state:
        return JsonResponse({"error": "Temporary craft table not found"}, status=404)

    if "runs" in request.GET:
        try:
            runs_override = max(1, int(request.GET.get("runs") or 1))
        except (TypeError, ValueError):
            runs_override = 1
    else:
        runs_override = None

    me_te_overrides = parse_project_me_te_overrides(request.GET)
    final_output_quantity_overrides = parse_project_final_output_quantity_overrides(
        request.GET
    )
    include_full_structure_options = str(
        request.GET.get("include_full_structure_options", "")
    ).strip().lower() in {"1", "true", "yes"}
    use_cached_payload = (
        runs_override is None
        and not me_te_overrides
        and not final_output_quantity_overrides
    )

    payload = None
    payload_loaded_from_cache = False
    if use_cached_payload:
        cached_payload = (temp_state.get("workspace_state") or {}).get(
            PROJECT_WORKSPACE_PAYLOAD_CACHE_KEY
        )
        if isinstance(
            cached_payload, dict
        ) and cached_project_workspace_payload_matches_state(
            cached_payload,
            temp_state.get("workspace_state"),
            user=request.user,
        ):
            payload = refresh_project_payload_industry_rules(
                cached_payload,
                temp_state.get("workspace_state"),
                user=request.user,
                force=include_full_structure_options,
                include_full_structure_options=include_full_structure_options,
            )
            payload_loaded_from_cache = True

    if payload is None:
        payload = build_temporary_project_payload(
            user=request.user,
            temp_project_ref=temp_project_ref,
            temp_state=temp_state,
            skill_cache_ttl=SKILL_CACHE_TTL,
            me_te_overrides=me_te_overrides,
            final_output_quantity_overrides=final_output_quantity_overrides,
            runs_override=runs_override,
            include_full_structure_options=include_full_structure_options,
        )
        if use_cached_payload:
            cached_state = dict(temp_state)
            cached_workspace_state = strip_project_workspace_cache(
                cached_state.get("workspace_state")
            )
            cached_workspace_state[PROJECT_WORKSPACE_PAYLOAD_CACHE_KEY] = payload
            cached_state["workspace_state"] = cached_workspace_state
            set_temporary_project_workspace(temp_project_ref, cached_state)

    payload["temp_project_ref"] = str(temp_project_ref or "")
    payload["project_ref"] = str(payload.get("project_ref") or temp_project_ref or "")
    payload["is_temporary_project"] = True
    if payload_loaded_from_cache:
        payload["market_fee_profiles"] = build_craft_market_fee_profiles(request.user)
    persisted_workspace_state = strip_project_workspace_cache(
        temp_state.get("workspace_state")
    )
    payload_workspace_state = dict(payload.get("workspace_state") or {})
    if isinstance(persisted_workspace_state.get("marketFees"), dict):
        payload_workspace_state["marketFees"] = persisted_workspace_state["marketFees"]
    payload["workspace_state"] = payload_workspace_state
    return JsonResponse(_to_serializable(payload))


@indy_hub_access_required
@indy_hub_permission_required("can_access_indy_hub")
@login_required
@require_http_methods(["POST"])
def save_temporary_production_project_workspace(request, temp_project_ref: str):
    emit_view_analytics_event(
        view_name="api.save_temporary_production_project_workspace",
        request=request,
    )

    temp_state = get_temporary_project_workspace(request.user, temp_project_ref)
    if not temp_state:
        return JsonResponse({"error": "Temporary craft table not found"}, status=404)

    try:
        data = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON data"}, status=400)

    project = create_project_from_entries(
        user=request.user,
        name=str(
            temp_state.get("name")
            or temp_state.get("source_name")
            or "New production project"
        ),
        status=str(temp_state.get("status") or ProductionProject.Status.DRAFT),
        source_kind=str(
            temp_state.get("source_kind") or ProductionProject.SourceKind.MANUAL
        ),
        source_text=str(temp_state.get("source_text") or ""),
        source_name=str(temp_state.get("source_name") or ""),
        selected_entries=temp_state.get("selected_entries") or [],
        notes=str(temp_state.get("notes") or ""),
    )

    workspace_state = _sanitize_production_workspace_state(project=project, data=data)
    _apply_workspace_state_to_project(project, workspace_state)
    delete_temporary_project_workspace(temp_project_ref)

    return JsonResponse(
        {
            "success": True,
            "project_ref": project.project_ref,
            "project_name": project.name,
            "redirect_url": request.build_absolute_uri(
                reverse("indy_hub:craft_project", args=[project.project_ref])
            ),
            "message": "Production project workspace saved successfully",
        }
    )


@indy_hub_access_required
@indy_hub_permission_required("can_access_indy_hub")
@login_required
@require_http_methods(["POST"])
def update_temporary_project_workspace_state(request, temp_project_ref: str):
    """Patch specific fields in a temporary project workspace_state cache entry."""
    emit_view_analytics_event(
        view_name="api.update_temporary_project_workspace_state",
        request=request,
    )

    temp_state = get_temporary_project_workspace(request.user, temp_project_ref)
    if not temp_state:
        return JsonResponse({"error": "Temporary craft table not found"}, status=404)

    try:
        data = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON data"}, status=400)
    if not isinstance(data, dict):
        return JsonResponse({"error": "JSON body must be an object"}, status=400)

    # Corp BP visibility changes invalidate the material payload. Market fee
    # edits do not, so keep that expensive cache intact for fee-only patches.
    existing_workspace_state = dict(temp_state.get("workspace_state") or {})
    workspace_state = (
        strip_project_workspace_cache(existing_workspace_state)
        if "use_corp_blueprints" in data
        else existing_workspace_state
    )
    if "use_corp_blueprints" in data:
        raw = data["use_corp_blueprints"]
        workspace_state["use_corp_blueprints"] = bool(
            app_settings.PERSONAL_PROJECTS_ALLOW_CORP_BP and (raw is True or raw == 1)
        )
    if "marketFees" in data:
        market_fees = sanitize_craft_market_fees(request.user, data["marketFees"])
        if market_fees:
            workspace_state["marketFees"] = market_fees
            persist_craft_market_fee_preference(request.user, market_fees)
    temp_state["workspace_state"] = workspace_state
    set_temporary_project_workspace(temp_project_ref, temp_state)

    return JsonResponse(
        {
            "success": True,
            "message": "Temporary project workspace state updated successfully",
        }
    )


@indy_hub_access_required
@indy_hub_permission_required("can_access_indy_hub")
@login_required
@require_http_methods(["POST"])
def update_production_project_workspace_state(request, project_ref: str):
    """Patch fields that must take effect before reloading a saved project."""
    emit_view_analytics_event(
        view_name="api.update_production_project_workspace_state",
        request=request,
    )

    try:
        normalized_project_ref = normalize_production_project_ref(project_ref)
    except ValueError:
        return JsonResponse(
            {"error": "Invalid production project reference"}, status=400
        )

    project = get_object_or_404(
        ProductionProject,
        project_ref=normalized_project_ref,
        user=request.user,
    )

    try:
        data = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON data"}, status=400)
    if not isinstance(data, dict):
        return JsonResponse({"error": "JSON body must be an object"}, status=400)

    existing_workspace_state = dict(project.workspace_state or {})
    workspace_state = (
        strip_project_workspace_cache(existing_workspace_state)
        if "use_corp_blueprints" in data
        else existing_workspace_state
    )
    if "use_corp_blueprints" in data:
        raw = data["use_corp_blueprints"]
        workspace_state["use_corp_blueprints"] = bool(
            app_settings.PERSONAL_PROJECTS_ALLOW_CORP_BP and (raw is True or raw == 1)
        )
    if "marketFees" in data:
        market_fees = sanitize_craft_market_fees(request.user, data["marketFees"])
        if market_fees:
            workspace_state["marketFees"] = market_fees
            persist_craft_market_fee_preference(request.user, market_fees)
    project.workspace_state = workspace_state
    project.save(update_fields=["workspace_state", "updated_at"])

    return JsonResponse(
        {
            "success": True,
            "message": "Production project workspace state updated successfully",
        }
    )


@indy_hub_access_required
@indy_hub_permission_required("can_access_indy_hub")
@login_required
@require_http_methods(["GET"])
def production_project_payload(request, project_ref: str):
    emit_view_analytics_event(
        view_name="api.production_project_payload", request=request
    )

    try:
        normalized_project_ref = normalize_production_project_ref(project_ref)
    except ValueError:
        normalized_project_ref = ""

    project = get_object_or_404(
        ProductionProject.objects.prefetch_related("items"),
        project_ref=normalized_project_ref,
        user=request.user,
    )
    if "runs" in request.GET:
        try:
            runs_override = max(1, int(request.GET.get("runs") or 1))
        except (TypeError, ValueError):
            runs_override = 1
    else:
        runs_override = None

    include_full_structure_options = str(
        request.GET.get("include_full_structure_options", "")
    ).strip().lower() in {"1", "true", "yes"}

    me_te_overrides = parse_project_me_te_overrides(request.GET)
    final_output_overrides = parse_project_final_output_quantity_overrides(request.GET)
    refresh_recipe = str(request.GET.get("refresh_sde") or "").lower() in {
        "1",
        "true",
        "yes",
    }
    payload = None
    if (
        runs_override is None
        and not me_te_overrides
        and not final_output_overrides
        and not refresh_recipe
        and getattr(project, "workspace_state", None)
    ):
        payload, _sde_has_changed = get_cached_project_workspace_payload(project)
        if payload is not None:
            payload = refresh_project_payload_industry_rules(
                payload,
                project.workspace_state,
                user=request.user,
                force=include_full_structure_options,
                include_full_structure_options=include_full_structure_options,
            )
    if payload is None:
        payload = build_project_workspace_payload(
            project,
            skill_cache_ttl=SKILL_CACHE_TTL,
            me_te_overrides=me_te_overrides,
            final_output_quantity_overrides=final_output_overrides,
            runs_override=runs_override,
            include_full_structure_options=include_full_structure_options,
        )
    return JsonResponse(_to_serializable(payload))


@indy_hub_access_required
@indy_hub_permission_required("can_access_indy_hub")
@login_required
@require_http_methods(["POST"])
def save_production_project_workspace(request, project_ref: str):
    emit_view_analytics_event(
        view_name="api.save_production_project_workspace", request=request
    )

    try:
        normalized_project_ref = normalize_production_project_ref(project_ref)
    except ValueError:
        return JsonResponse(
            {"error": "Invalid production project reference"}, status=400
        )

    project = get_object_or_404(
        ProductionProject,
        project_ref=normalized_project_ref,
        user=request.user,
    )

    try:
        data = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON data"}, status=400)
    workspace_state = _sanitize_production_workspace_state(project=project, data=data)
    _apply_workspace_state_to_project(
        project, workspace_state, refresh_recipe=data.get("refresh_sde") is True
    )

    return JsonResponse(
        {
            "success": True,
            "project_ref": project.project_ref,
            "project_name": project.name,
            "message": "Production project workspace saved successfully",
        }
    )


@indy_hub_access_required
@indy_hub_permission_required("can_access_indy_hub")
@login_required
@require_http_methods(["POST"])
def rename_production_project(request, project_ref: str):
    """Rename a production project from the workspace header pencil control."""
    emit_view_analytics_event(
        view_name="api.rename_production_project", request=request
    )

    try:
        normalized_project_ref = normalize_production_project_ref(project_ref)
    except ValueError:
        return JsonResponse(
            {"error": "Invalid production project reference"}, status=400
        )

    project = get_object_or_404(
        ProductionProject,
        project_ref=normalized_project_ref,
        user=request.user,
    )

    try:
        data = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON data"}, status=400)

    new_name = str(data.get("name") or "").strip()
    if not new_name:
        return JsonResponse({"error": "Name must not be empty"}, status=400)
    new_name = new_name[:255]

    project.name = new_name
    update_fields = ["name", "updated_at"]

    workspace_state = project.workspace_state
    if isinstance(workspace_state, dict):
        workspace_state = dict(workspace_state)
        workspace_state["simulation_name"] = new_name
        workspace_state["simulationName"] = new_name
        project.workspace_state = workspace_state
        update_fields.append("workspace_state")

    project.save(update_fields=update_fields)

    return JsonResponse(
        {
            "success": True,
            "project_ref": project.project_ref,
            "name": project.name,
        }
    )


@indy_hub_access_required
@indy_hub_permission_required("can_access_indy_hub")
@login_required
@require_http_methods(["POST"])
def set_production_project_status(request, project_ref: str):
    """Update the status of a production project (draft / saved / archived)."""
    emit_view_analytics_event(
        view_name="api.set_production_project_status", request=request
    )

    try:
        normalized_project_ref = normalize_production_project_ref(project_ref)
    except ValueError:
        return JsonResponse(
            {"error": "Invalid production project reference"}, status=400
        )

    project = get_object_or_404(
        ProductionProject,
        project_ref=normalized_project_ref,
        user=request.user,
    )

    try:
        data = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON data"}, status=400)

    new_status = str(data.get("status") or "").strip().lower()
    if new_status not in ProductionProject.Status.values:
        return JsonResponse({"error": "Invalid status"}, status=400)

    if project.status != new_status:
        project.status = new_status
        project.save(update_fields=["status", "updated_at"])

    return JsonResponse(
        {
            "success": True,
            "project_ref": project.project_ref,
            "status": project.status,
            "status_label": project.get_status_display(),
        }
    )


@indy_hub_access_required
@indy_hub_permission_required("can_access_indy_hub")
@login_required
@require_http_methods(["POST"])
def save_production_project_progress(request, project_ref: str):
    emit_view_analytics_event(
        view_name="api.save_production_project_progress", request=request
    )

    try:
        normalized_project_ref = normalize_production_project_ref(project_ref)
    except ValueError:
        return JsonResponse(
            {"error": "Invalid production project reference"}, status=400
        )

    project = get_object_or_404(
        ProductionProject,
        project_ref=normalized_project_ref,
        user=request.user,
    )

    try:
        data = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON data"}, status=400)

    in_progress_ids = data.get("in_progress_ids") or []
    completed_ids = data.get("completed_ids") or []
    linked_job_ids_by_item = data.get("linked_job_ids_by_item") or {}
    if (
        not isinstance(in_progress_ids, list)
        or not isinstance(completed_ids, list)
        or not isinstance(linked_job_ids_by_item, dict)
    ):
        return JsonResponse(
            {
                "error": "in_progress_ids and completed_ids must be lists and linked_job_ids_by_item must be an object"
            },
            status=400,
        )

    normalized_linked_job_ids_by_item: dict[str, list[str]] = {}
    for item_id, job_ids in linked_job_ids_by_item.items():
        if not isinstance(job_ids, list):
            return JsonResponse(
                {"error": "linked_job_ids_by_item values must be lists"},
                status=400,
            )
        normalized_linked_job_ids_by_item[str(item_id)] = [
            str(job_id) for job_id in job_ids if str(job_id)
        ]

    project.summary = update_project_summary_progress(
        project.summary,
        project,
        in_progress_ids=[str(activity_id) for activity_id in in_progress_ids],
        completed_ids=[str(activity_id) for activity_id in completed_ids],
        linked_job_ids_by_item=normalized_linked_job_ids_by_item,
    )
    project.save(update_fields=["summary", "updated_at"])

    return JsonResponse(
        {
            "success": True,
            "project_ref": project.project_ref,
            "progress": _to_serializable(
                normalize_project_progress(
                    project, (project.summary or {}).get("item_progress")
                )
            ),
        }
    )


@login_required
@require_http_methods(["GET"])
def menu_badge_count(request):
    """Return current Indy Hub menu badge count for live menu update."""
    if not request.user.has_perm("indy_hub.can_access_indy_hub"):
        return JsonResponse({"count": 0}, status=403)

    count = get_cached_menu_badge_count(int(request.user.id))
    return JsonResponse({"count": int(count or 0)})


@indy_hub_access_required
@indy_hub_permission_required("can_access_indy_hub")
@login_required
@require_http_methods(["GET"])
def craft_bp_payload(request, type_id: int):
    """Return the craft blueprint payload as JSON for a given number of runs.

    This is used by the V2 UI to simulate profitability across multiple run counts
    while allowing buy/prod decisions to change with cycle rounding effects.
    """
    emit_view_analytics_event(view_name="api.craft_bp_payload", request=request)

    debug_enabled = str(request.GET.get("indy_debug", "")).strip() in {
        "1",
        "true",
        "yes",
    } or str(request.GET.get("debug", "")).strip() in {"1", "true", "yes"}

    try:
        num_runs = max(1, int(request.GET.get("runs", 1)))
    except (TypeError, ValueError):
        num_runs = 1

    try:
        me = int(request.GET.get("me", 0) or 0)
    except (TypeError, ValueError):
        me = 0
    try:
        te = int(request.GET.get("te", 0) or 0)
    except (TypeError, ValueError):
        te = 0

    # Parse per-blueprint ME/TE overrides: me_<bpTypeId>, te_<bpTypeId>
    me_te_configs: dict[int, dict[str, int]] = {}
    for key, value in request.GET.items():
        if not value:
            continue
        if key.startswith("me_"):
            try:
                bp_type_id = int(key.replace("me_", ""))
                me_value = int(value)
                me_te_configs.setdefault(bp_type_id, {})["me"] = me_value
            except (ValueError, TypeError):
                continue
        elif key.startswith("te_"):
            try:
                bp_type_id = int(key.replace("te_", ""))
                te_value = int(value)
                me_te_configs.setdefault(bp_type_id, {})["te"] = te_value
            except (ValueError, TypeError):
                continue

    # Final product and output qty per run.
    with connection.cursor() as cursor:
        cursor.execute(
            """
                        SELECT p.item_type_id, p.quantity
                        FROM eve_sde_blueprintactivityproduct p
                        JOIN eve_sde_blueprintactivity ba ON ba.id = p.blueprint_activity_id
                        JOIN eve_sde_itemtype blueprint_t ON blueprint_t.id = ba.blueprint_item_type_id
                        JOIN eve_sde_itemtype product_t ON product_t.id = p.item_type_id
                        WHERE ba.blueprint_item_type_id = %s
                            AND ba.activity IN ('manufacturing', 'reaction')
                            AND COALESCE(blueprint_t.published, 0) = 1
                            AND COALESCE(product_t.published, 0) = 1
            LIMIT 1
            """,
            [type_id],
        )
        product_row = cursor.fetchone()

    product_type_id = product_row[0] if product_row else None
    output_qty_per_run = product_row[1] if product_row and len(product_row) > 1 else 1
    final_product_qty = (output_qty_per_run or 1) * num_runs

    debug_info: dict[str, object] = {}
    if debug_enabled:
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                                        SELECT COUNT(*)
                                        FROM eve_sde_blueprintactivitymaterial m
                                        JOIN eve_sde_blueprintactivity ba ON ba.id = m.blueprint_activity_id
                                        JOIN eve_sde_itemtype t ON t.id = m.item_type_id
                                        WHERE ba.blueprint_item_type_id = %s
                                            AND ba.activity IN ('manufacturing', 'reaction')
                                            AND COALESCE(t.published, 0) = 1
                    """,
                    [type_id],
                )
                mats_count = int(cursor.fetchone()[0])
            debug_info = {
                "db_vendor": connection.vendor,
                "requested_type_id": int(type_id),
                "num_runs": int(num_runs),
                "me": int(me),
                "te": int(te),
                "me_te_configs_count": int(len(me_te_configs)),
                "product_row_found": bool(product_row),
                "product_type_id": int(product_type_id) if product_type_id else None,
                "output_qty_per_run": int(output_qty_per_run or 1),
                "top_level_material_rows": mats_count,
            }
        except Exception as e:
            debug_info = {
                "debug_error": f"{type(e).__name__}: {str(e)}",
            }

    # Exact per-cycle recipes for craftable items (keyed by product type_id).
    # We expose both the currently configured input quantities and the raw ME 0
    # quantities because industry install cost uses the unmodified job inputs.
    recipe_map: dict[int, dict[str, object]] = {}
    recipe_cache: dict[tuple[int, int], dict[str, object]] = {}
    blueprint_product_type_cache: dict[int, int | None] = {}
    type_meta_cache: dict[int, tuple[int | None, int | None]] = {}

    if type_id:
        blueprint_product_type_cache[int(type_id)] = (
            int(product_type_id) if product_type_id else None
        )

    def get_blueprint_product_type_id(blueprint_type_id: int) -> int | None:
        blueprint_type_id = int(blueprint_type_id or 0)
        if blueprint_type_id in blueprint_product_type_cache:
            return blueprint_product_type_cache[blueprint_type_id]

        with connection.cursor() as lookup_cursor:
            lookup_cursor.execute(
                """
                SELECT p.item_type_id
                                FROM eve_sde_blueprintactivityproduct p
                                JOIN eve_sde_blueprintactivity ba ON ba.id = p.blueprint_activity_id
                                JOIN eve_sde_itemtype blueprint_t ON blueprint_t.id = ba.blueprint_item_type_id
                                JOIN eve_sde_itemtype product_t ON product_t.id = p.item_type_id
                                WHERE ba.blueprint_item_type_id = %s
                                    AND ba.activity IN ('manufacturing', 'reaction')
                                    AND COALESCE(blueprint_t.published, 0) = 1
                                    AND COALESCE(product_t.published, 0) = 1
                LIMIT 1
                """,
                [blueprint_type_id],
            )
            row = lookup_cursor.fetchone()

        resolved = int(row[0]) if row and row[0] else None
        blueprint_product_type_cache[blueprint_type_id] = resolved
        return resolved

    def get_type_meta(type_id_value: int) -> tuple[int | None, int | None]:
        numeric_type_id = int(type_id_value or 0)
        if not numeric_type_id:
            return (None, None)
        if numeric_type_id in type_meta_cache:
            return type_meta_cache[numeric_type_id]

        with connection.cursor() as meta_cursor:
            meta_cursor.execute(
                """
                SELECT t.meta_group_id_raw, g.category_id
                FROM eve_sde_itemtype t
                LEFT JOIN eve_sde_itemgroup g ON t.group_id = g.id
                WHERE t.id = %s AND COALESCE(t.published, 0) = 1
                LIMIT 1
                """,
                [numeric_type_id],
            )
            row = meta_cursor.fetchone()

        meta_group_id = int(row[0]) if row and row[0] is not None else None
        category_id = int(row[1]) if row and row[1] is not None else None
        type_meta_cache[numeric_type_id] = (meta_group_id, category_id)
        return type_meta_cache[numeric_type_id]

    def material_efficiency_applies(
        blueprint_type_id: int, material_type_id: int
    ) -> bool:
        product_type_id_for_blueprint = get_blueprint_product_type_id(blueprint_type_id)
        if not product_type_id_for_blueprint:
            return True

        parent_meta_group_id, parent_category_id = get_type_meta(
            product_type_id_for_blueprint
        )
        material_meta_group_id, material_category_id = get_type_meta(material_type_id)
        return not is_base_item_material_efficiency_exempt(
            parent_meta_group_id,
            parent_category_id,
            material_meta_group_id,
            material_category_id,
        )

    def build_recipe_entry(
        blueprint_type_id: int, blueprint_me: int = 0
    ) -> dict[str, object]:
        cache_key = (int(blueprint_type_id), int(blueprint_me))
        if cache_key in recipe_cache:
            return recipe_cache[cache_key]

        with connection.cursor() as recipe_cursor:
            recipe_cursor.execute(
                """
                                SELECT p.quantity
                                FROM eve_sde_blueprintactivityproduct p
                                JOIN eve_sde_blueprintactivity ba ON ba.id = p.blueprint_activity_id
                                JOIN eve_sde_itemtype blueprint_t ON blueprint_t.id = ba.blueprint_item_type_id
                                JOIN eve_sde_itemtype product_t ON product_t.id = p.item_type_id
                                WHERE ba.blueprint_item_type_id = %s
                                    AND ba.activity IN ('manufacturing', 'reaction')
                                    AND COALESCE(blueprint_t.published, 0) = 1
                                    AND COALESCE(product_t.published, 0) = 1
                LIMIT 1
                """,
                [blueprint_type_id],
            )
            output_row = recipe_cursor.fetchone()
            produced_per_cycle = int((output_row[0] if output_row else 1) or 1)

            recipe_cursor.execute(
                """
                                SELECT m.item_type_id, m.quantity
                                FROM eve_sde_blueprintactivitymaterial m
                                JOIN eve_sde_blueprintactivity ba ON ba.id = m.blueprint_activity_id
                                JOIN eve_sde_itemtype t ON t.id = m.item_type_id
                                WHERE ba.blueprint_item_type_id = %s
                                    AND ba.activity IN ('manufacturing', 'reaction')
                                    AND COALESCE(t.published, 0) = 1
                """,
                [blueprint_type_id],
            )
            adjusted_inputs = []
            me0_inputs = []
            for mat_type_id, base_qty_per_cycle in recipe_cursor.fetchall():
                raw_qty_per_cycle = int(base_qty_per_cycle or 0)
                if raw_qty_per_cycle <= 0:
                    continue
                adjusted_qty_per_cycle = ceil(
                    raw_qty_per_cycle * (100 - int(blueprint_me or 0)) / 100
                )
                if adjusted_qty_per_cycle > 0:
                    adjusted_inputs.append(
                        {
                            "type_id": int(mat_type_id),
                            "quantity": int(adjusted_qty_per_cycle),
                        }
                    )
                me0_inputs.append(
                    {
                        "type_id": int(mat_type_id),
                        "quantity": int(raw_qty_per_cycle),
                    }
                )

        recipe_cache[cache_key] = {
            "produced_per_cycle": produced_per_cycle,
            "inputs_per_cycle": adjusted_inputs,
            "inputs_per_cycle_me0": me0_inputs,
        }
        return recipe_cache[cache_key]

    def get_materials_tree(
        bp_id,
        runs,
        blueprint_me=0,
        depth=0,
        max_depth=10,
        seen=None,
        me_te_map=None,
    ):
        if seen is None:
            seen = set()
        if me_te_map is None:
            me_te_map = {}
        if depth > max_depth or bp_id in seen:
            return []
        seen.add(bp_id)

        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT m.item_type_id, t.name, m.quantity
                FROM eve_sde_blueprintactivitymaterial m
                JOIN eve_sde_blueprintactivity ba ON ba.id = m.blueprint_activity_id
                JOIN eve_sde_itemtype t ON m.item_type_id = t.id
                                WHERE ba.blueprint_item_type_id = %s
                                    AND ba.activity IN ('manufacturing', 'reaction')
                                    AND COALESCE(t.published, 0) = 1
                """,
                [bp_id],
            )

            mats = []
            for row in cursor.fetchall():
                material_type_id = int(row[0])
                apply_material_efficiency = material_efficiency_applies(
                    bp_id, material_type_id
                )
                qty = compute_job_material_quantity(
                    row[2],
                    runs,
                    blueprint_me,
                    apply_material_efficiency=apply_material_efficiency,
                )
                mat = {
                    "type_id": material_type_id,
                    "type_name": row[1],
                    "quantity": qty,
                    "material_bonus_applicable": apply_material_efficiency,
                    "base_quantity_per_run": int(row[2] or 0),
                    "job_runs": runs,
                    "blueprint_material_efficiency": blueprint_me,
                    "cycles": None,
                    "produced_per_cycle": None,
                    "total_produced": None,
                    "surplus": None,
                }

                # If craftable, compute cycles + recurse.
                with connection.cursor() as sub_cursor:
                    sub_cursor.execute(
                        """
                                                SELECT ba.blueprint_item_type_id
                                                FROM eve_sde_blueprintactivityproduct p
                                                JOIN eve_sde_blueprintactivity ba ON ba.id = p.blueprint_activity_id
                                                JOIN eve_sde_itemtype blueprint_t ON blueprint_t.id = ba.blueprint_item_type_id
                                                JOIN eve_sde_itemtype product_t ON product_t.id = p.item_type_id
                                                WHERE p.item_type_id = %s
                                                    AND ba.activity IN ('manufacturing', 'reaction')
                                                    AND COALESCE(blueprint_t.published, 0) = 1
                                                    AND COALESCE(product_t.published, 0) = 1
                        LIMIT 1
                        """,
                        [mat["type_id"]],
                    )
                    sub_bp_row = sub_cursor.fetchone()

                    if sub_bp_row:
                        sub_bp_id = sub_bp_row[0]
                        sub_cursor.execute(
                            """
                                                        SELECT p.quantity
                                                        FROM eve_sde_blueprintactivityproduct p
                                                        JOIN eve_sde_blueprintactivity ba ON ba.id = p.blueprint_activity_id
                                                        JOIN eve_sde_itemtype blueprint_t ON blueprint_t.id = ba.blueprint_item_type_id
                                                        JOIN eve_sde_itemtype product_t ON product_t.id = p.item_type_id
                                                        WHERE ba.blueprint_item_type_id = %s
                                                            AND ba.activity IN ('manufacturing', 'reaction')
                                                            AND COALESCE(blueprint_t.published, 0) = 1
                                                            AND COALESCE(product_t.published, 0) = 1
                            LIMIT 1
                            """,
                            [sub_bp_id],
                        )
                        prod_qty_row = sub_cursor.fetchone()
                        output_qty = prod_qty_row[0] if prod_qty_row else 1
                        cycles = ceil(mat["quantity"] / output_qty)
                        total_produced = cycles * output_qty
                        surplus = total_produced - mat["quantity"]
                        mat["cycles"] = cycles
                        mat["produced_per_cycle"] = output_qty
                        mat["total_produced"] = total_produced
                        mat["surplus"] = surplus

                        sub_bp_config = (me_te_map or {}).get(sub_bp_id, {})
                        sub_bp_me = sub_bp_config.get("me", 0)

                        # Key recipe map by produced item type_id (not blueprint id)
                        produced_type_id = int(mat["type_id"])
                        if produced_type_id not in recipe_map:
                            recipe_map[produced_type_id] = build_recipe_entry(
                                int(sub_bp_id),
                                int(sub_bp_me or 0),
                            )

                        mat["sub_materials"] = get_materials_tree(
                            sub_bp_id,
                            cycles,
                            sub_bp_me,
                            depth + 1,
                            max_depth,
                            seen.copy(),
                            me_te_map,
                        )
                    else:
                        mat["sub_materials"] = []

                mats.append(mat)
            return mats

    materials_tree = get_materials_tree(type_id, num_runs, me, me_te_map=me_te_configs)

    if product_type_id:
        recipe_map.setdefault(
            int(product_type_id),
            build_recipe_entry(int(type_id), int(me or 0)),
        )

    production_time_map = build_craft_time_map(
        recipe_map=recipe_map,
        product_type_id=product_type_id,
        product_type_name="",
        product_output_per_cycle=output_qty_per_run,
        root_blueprint_type_id=type_id,
    )
    craft_character_advisor = build_craft_character_advisor(
        user=request.user,
        production_time_map=production_time_map,
        skill_cache_ttl=SKILL_CACHE_TTL,
    )

    payload = {
        "type_id": type_id,
        "calculation_parameters": get_craft_calculation_parameters(),
        "bp_type_id": type_id,
        "num_runs": num_runs,
        "me": me,
        "te": te,
        "product_type_id": product_type_id,
        "output_qty_per_run": output_qty_per_run,
        "product_output_per_cycle": output_qty_per_run,
        "final_product_qty": final_product_qty,
        "materials_tree": _to_serializable(materials_tree),
        "recipe_map": _to_serializable(recipe_map),
        "production_time_map": _to_serializable(production_time_map),
        "craft_character_advisor": _to_serializable(craft_character_advisor),
        "structure_planner": _to_serializable(
            build_craft_structure_planner(
                user=request.user,
                product_type_id=product_type_id,
                product_type_name="",
                product_output_per_cycle=output_qty_per_run,
                craft_cycles_summary={},
                favorite_structure_ids=frozenset(
                    UserFavoriteStructure.objects.filter(user=request.user).values_list(
                        "structure_id", flat=True
                    )
                ),
            )
        ),
    }

    if debug_enabled:
        payload["_debug"] = _to_serializable(debug_info)

    return JsonResponse(payload)


def _parse_target_system_ids(raw_values: list[str]) -> list[int]:
    target_ids: list[int] = []
    seen_ids: set[int] = set()
    for raw_value in raw_values:
        for part in re.split(r"[\s,]+", str(raw_value or "")):
            if not part:
                continue
            try:
                target_id = int(part)
            except (TypeError, ValueError):
                continue
            if target_id <= 0 or target_id in seen_ids:
                continue
            seen_ids.add(target_id)
            target_ids.append(target_id)
    return target_ids


@indy_hub_access_required
@indy_hub_permission_required("can_access_indy_hub")
@login_required
@require_http_methods(["GET"])
def craft_structure_jump_distances(request):
    solar_system_id = request.GET.get("solar_system_id")
    solar_system_name = str(request.GET.get("solar_system_name", "")).strip()

    try:
        resolved_system_id = (
            int(solar_system_id) if solar_system_id not in (None, "") else None
        )
    except (TypeError, ValueError):
        resolved_system_id = None

    origin_reference = resolve_solar_system_reference(
        solar_system_id=resolved_system_id,
        solar_system_name=solar_system_name or None,
    )
    if origin_reference is None:
        return JsonResponse({"error": "solar_system_not_found"}, status=404)

    target_system_ids = _parse_target_system_ids(
        request.GET.getlist("target_system_ids")
    )
    if not target_system_ids:
        return JsonResponse({"error": "target_system_ids_required"}, status=400)

    origin_id, origin_name, origin_security_band = origin_reference
    jump_distances = compute_solar_system_jump_distances(origin_id, target_system_ids)

    return JsonResponse(
        {
            "origin": {
                "solar_system_id": origin_id,
                "solar_system_name": origin_name,
                "security_band": origin_security_band,
            },
            "distances": [
                {
                    "solar_system_id": target_system_id,
                    "jumps": jump_distances.get(target_system_id),
                }
                for target_system_id in target_system_ids
            ],
        }
    )


@indy_hub_access_required
@indy_hub_permission_required("can_access_indy_hub")
@login_required
def fuzzwork_price(request):
    emit_view_analytics_event(view_name="api.fuzzwork_price", request=request)
    """
    Get item prices from Fuzzwork API.

    This view fetches current market prices for EVE Online items
    from the Fuzzwork Market API service.
    Supports both single type_id and comma-separated multiple type_ids.
    """
    type_id = request.GET.get("type_id")
    full = str(request.GET.get("full", "")).strip().lower() in {"1", "true", "yes"}
    price_source = str(request.GET.get("price_source", "market")).strip().lower()
    if not type_id:
        return JsonResponse({"error": "type_id parameter required"}, status=400)

    try:
        # Support multiple type IDs separated by commas
        type_ids = [t.strip() for t in type_id.split(",") if t.strip()]
        if not type_ids:
            return JsonResponse({"error": "Invalid type_id parameter"}, status=400)

        # Remove duplicates and join back
        unique_type_ids = list(set(type_ids))
        if price_source == "adjusted":
            from ..services.market_prices import fetch_adjusted_prices

            adjusted_prices = fetch_adjusted_prices(unique_type_ids, timeout=10)
            if full:
                return JsonResponse(
                    {
                        str(tid): {
                            "adjusted_price": float(
                                price_data.get("adjusted_price", 0)
                            ),
                            "average_price": float(price_data.get("average_price", 0)),
                        }
                        for tid, price_data in adjusted_prices.items()
                    }
                )

            return JsonResponse(
                {
                    str(tid): float(price_data.get("adjusted_price", 0))
                    for tid, price_data in adjusted_prices.items()
                }
            )

        # Local
        from ..services.fuzzwork import fetch_fuzzwork_aggregates

        # Fetch price data from Fuzzwork API
        data = fetch_fuzzwork_aggregates(unique_type_ids, timeout=10)

        # Optional: return the full Fuzzwork payload for each requested typeId.
        # This is used by the "Calcul" tab for deep inspection.
        if full:
            result = {}
            for tid in unique_type_ids:
                # Fuzzwork keys are strings in the aggregates response.
                result[tid] = data.get(tid, {})
            return JsonResponse(result)

        # Return simplified price data (use sell.min for material costs, sell.min for products)
        result = {}
        for tid in unique_type_ids:
            if tid in data:
                item_data = data[tid]
                # Use sell.min as the default price (what you'd pay to buy)
                sell_min = float(item_data.get("sell", {}).get("min", 0))
                result[tid] = sell_min
            else:
                result[tid] = 0

        return JsonResponse(result)

    except (ValueError, KeyError) as e:
        logger.error(f"Error parsing price data: {e}")
        return JsonResponse({"error": "Invalid data received"}, status=500)
    except Exception as e:
        if e.__class__.__name__ in {"FuzzworkError", "MarketPriceError"}:
            logger.error("Error fetching price data: %s", e)
            return JsonResponse({"error": "Unable to fetch price data"}, status=503)
        raise


@indy_hub_access_required
@indy_hub_permission_required("can_access_indy_hub")
@login_required
@require_http_methods(["POST"])
def save_production_config(request):
    emit_view_analytics_event(view_name="api.save_production_config", request=request)
    return JsonResponse(
        {
            "error": "Legacy simulation persistence has been removed. Use production project workspace saving instead.",
        },
        status=410,
    )


@indy_hub_access_required
@indy_hub_permission_required("can_access_indy_hub")
@login_required
def load_production_config(request):
    emit_view_analytics_event(view_name="api.load_production_config", request=request)
    return JsonResponse(
        {
            "error": "Legacy simulation loading has been removed. Open the migrated production project instead.",
        },
        status=410,
    )


@indy_hub_access_required
@indy_hub_permission_required("can_access_indy_hub")
@login_required
@require_http_methods(["POST"])
def toggle_favorite_structure(request):
    try:
        structure_id = int(request.POST.get("structure_id") or 0)
    except (TypeError, ValueError):
        return JsonResponse({"error": "invalid_structure_id"}, status=400)
    if structure_id <= 0:
        return JsonResponse({"error": "invalid_structure_id"}, status=400)

    structure = get_object_or_404(
        IndustryStructure.visible_to(request.user), pk=structure_id
    )
    obj, created = UserFavoriteStructure.objects.get_or_create(
        user=request.user,
        structure=structure,
    )
    if not created:
        obj.delete()
        is_favorite = False
    else:
        is_favorite = True

    return JsonResponse({"is_favorite": is_favorite, "structure_id": structure_id})
