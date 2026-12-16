"""Helpers for multi-product production project imports and aggregation."""

from __future__ import annotations

# Standard Library
import hashlib
import json
import re
from collections import OrderedDict
from collections.abc import Iterable, Sequence
from copy import copy, deepcopy
from datetime import timedelta
from functools import lru_cache
from math import ceil
from time import perf_counter

# Django
from django.core.cache import cache
from django.db import connection

# Alliance Auth
from allianceauth.services.hooks import get_extension_logger

# Alliance Auth (External Libs)
from eve_sde.models import EveSDE

from .. import app_settings
from ..models import (
    PROJECT_REF_BASE36_ALPHABET,
    PROJECT_REF_LENGTH,
    Blueprint,
    IndustryStructure,
    IndustryStructureRig,
    IndustrySystemCostIndex,
    ProductionProject,
    ProductionProjectItem,
)
from ..utils.eve import (
    get_blueprint_product_type_id,
    get_type_name,
    is_reaction_blueprint,
)
from .corporation_blueprint_visibility import get_viewable_corporation_ids
from .craft_materials import (
    compute_job_material_quantity,
    is_base_item_material_efficiency_exempt,
)
from .craft_structures import build_craft_structure_planner
from .craft_times import build_craft_time_map
from .industry_constants import get_craft_calculation_parameters
from .industry_rules import INDUSTRY_RULES_VERSION
from .industry_skills import build_craft_character_advisor
from .industry_structures import get_industry_calculation_cache_token
from .market_fees import build_craft_market_fee_profiles
from .temporary_project_models import TemporaryItemsQuerySet as _TemporaryItemsQuerySet
from .temporary_project_models import (
    TemporaryProductionProject,
)
from .temporary_project_workspace import (
    build_temporary_project_workspace_state as _build_temporary_project_workspace_state,
)
from .temporary_project_workspace import (
    create_temporary_project_workspace as _create_temporary_project_workspace,
)
from .temporary_project_workspace import (
    delete_temporary_project_workspace as _delete_temporary_project_workspace,
)
from .temporary_project_workspace import (
    generate_temporary_project_ref as _generate_temporary_project_ref,
)
from .temporary_project_workspace import (
    get_temporary_project_workspace as _get_temporary_project_workspace,
)
from .temporary_project_workspace import (
    set_temporary_project_workspace as _set_temporary_project_workspace,
)
from .temporary_project_workspace import (
    temporary_project_cache_key as _temporary_project_cache_key,
)

# Re-export temporary workspace helpers for stable imports from this module.
build_temporary_project_workspace_state = _build_temporary_project_workspace_state
create_temporary_project_workspace = _create_temporary_project_workspace
delete_temporary_project_workspace = _delete_temporary_project_workspace
generate_temporary_project_ref = _generate_temporary_project_ref
get_temporary_project_workspace = _get_temporary_project_workspace
set_temporary_project_workspace = _set_temporary_project_workspace
temporary_project_cache_key = _temporary_project_cache_key

logger = get_extension_logger(__name__)

EFT_HEADER_RE = re.compile(r"^\[(?P<hull>[^,\]]+?)\s*,\s*(?P<fit_name>.*?)\s*\]$")
QUANTITY_SUFFIX_RE = re.compile(r"^(?P<name>.+?)\s+x(?P<quantity>\d+)$", re.IGNORECASE)
QUANTITY_PREFIX_RE = re.compile(
    r"^(?P<quantity>\d+)\s*x?\s+(?P<name>.+)$", re.IGNORECASE
)
OFFLINE_SUFFIX_RE = re.compile(r"\s*/offline\s*$", re.IGNORECASE)
EFT_EMPTY_SLOT_RE = re.compile(
    r"^\[\s*empty\s+(?:low|med|high|rig|service)\s+slot\s*\]$",
    re.IGNORECASE,
)
STRATEGIC_CRUISER_SUBSYSTEM_NAME_RE = re.compile(
    r"\b(?:legion|loki|proteus|tengu)\s+(?:defensive|offensive|core|propulsion)\b",
    re.IGNORECASE,
)
EFT_CATEGORY_SPECS: list[dict[str, object]] = [
    {"key": "low_slots", "label": "Low slots", "order": 10},
    {"key": "mid_slots", "label": "Mid slots", "order": 20},
    {"key": "high_slots", "label": "High slots", "order": 30},
    {"key": "rig_slots", "label": "Rig slots", "order": 40},
    {"key": "subsystems", "label": "Subsystems", "order": 50},
    {"key": "service_slots", "label": "Service slots", "order": 60},
    {"key": "drone_bay", "label": "Drone bay", "order": 70},
    {"key": "cargo", "label": "Cargo", "order": 80},
]

MANUAL_CATEGORY = {"key": "manual", "label": "Manual list", "order": 90}
HULL_CATEGORY = {"key": "hull", "label": "Hull", "order": 0}
EFT_CATEGORY_SPEC_BY_KEY = {
    str(category["key"]): category for category in EFT_CATEGORY_SPECS
}
DRONE_GROUP_KEYWORDS = ("drone", "fighter", "fighter bomber")
SUBSYSTEM_GROUP_KEYWORDS = ("subsystem", "strategic cruiser")
SERVICE_GROUP_KEYWORDS = ("service",)
EFT_DRONE_CATEGORY_INDEX = 6
PROJECT_WORKSPACE_PAYLOAD_CACHE_KEY = "cachedProjectPayload"
PROJECT_WORKSPACE_PAYLOAD_CACHE_VERSION = 7
PROJECT_WORKSPACE_CORP_AUTHORIZATION_FINGERPRINT_KEY = (
    "corpBlueprintAuthorizationFingerprint"
)
PROJECT_WORKSPACE_SDE_SIGNATURE_KEY = "cachedProjectSdeSignature"
PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_KEY = "cachedProjectScopedSdeSignature"
PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_VERSION = 1
PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_ID_LIMIT = 5000
PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_QUERY_CHUNK_SIZE = 500
PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_CACHE_TIMEOUT_SECONDS = 60 * 60 * 6
LEGACY_SINGLE_BLUEPRINT_PROJECT_NOTE = (
    "Migrated from legacy single-blueprint craft flow."
)

_SDE_ACTIVITY_NAME_BY_ID = {
    1: "manufacturing",
    9: "reaction",
    11: "reaction",
}
_SDE_ACTIVITY_ID_BY_NAME = {
    "manufacturing": 1,
    "reaction": 9,
}


def build_temporary_project_items(
    selected_entries: Sequence[dict[str, object]],
) -> list[ProductionProjectItem]:
    item_rows: list[ProductionProjectItem] = []
    for synthetic_id, entry in enumerate(selected_entries, start=1):
        is_craftable = bool(entry.get("is_craftable"))
        raw_inclusion_mode = str(entry.get("inclusion_mode") or "").strip().lower()
        inclusion_mode = raw_inclusion_mode or (
            ProductionProjectItem.InclusionMode.PRODUCE
            if is_craftable
            else ProductionProjectItem.InclusionMode.BUY
        )
        if (
            not is_craftable
            and inclusion_mode == ProductionProjectItem.InclusionMode.PRODUCE
        ):
            inclusion_mode = ProductionProjectItem.InclusionMode.BUY
        item_rows.append(
            ProductionProjectItem(
                id=synthetic_id,
                type_id=entry.get("type_id"),
                type_name=str(entry.get("type_name") or "").strip()[:255],
                quantity_requested=max(1, int(entry.get("quantity") or 1)),
                category_key=str(entry.get("category_key") or "")[:64],
                category_label=str(entry.get("category_label") or "")[:255],
                category_order=_coerce_category_order(entry.get("category_order")),
                source_line=str(entry.get("source_line") or "")[:65535],
                is_selected=True,
                is_craftable=is_craftable,
                inclusion_mode=inclusion_mode,
                blueprint_type_id=entry.get("blueprint_type_id"),
                metadata={
                    "group_name": entry.get("group_name") or "",
                    "categories": entry.get("categories") or [],
                    "source_lines": entry.get("source_lines") or [],
                    "not_craftable_reason": entry.get("not_craftable_reason"),
                    **(
                        entry.get("metadata")
                        if isinstance(entry.get("metadata"), dict)
                        else {}
                    ),
                },
            )
        )
    return item_rows


def build_temporary_project_payload(
    *,
    user,
    temp_project_ref: str,
    temp_state: dict[str, object],
    skill_cache_ttl=timedelta(hours=1),
    me_te_overrides: dict[int, dict[str, int]] | None = None,
    runs_override: int | None = None,
    final_output_quantity_overrides: dict[int, int] | None = None,
    include_full_structure_options: bool = True,
    favorite_structure_ids: frozenset[int] = frozenset(),
) -> dict[str, object]:
    project = TemporaryProductionProject(
        user=user,
        name=str(
            temp_state.get("name")
            or temp_state.get("source_name")
            or "Temporary craft table"
        ),
        status=ProductionProject.Status.DRAFT,
        source_kind=str(
            temp_state.get("source_kind") or ProductionProject.SourceKind.MANUAL
        ),
        source_text=str(temp_state.get("source_text") or ""),
        source_name=str(temp_state.get("source_name") or ""),
        notes=str(temp_state.get("notes") or ""),
        workspace_state=dict(temp_state.get("workspace_state") or {}),
        project_ref=str(temp_project_ref or ""),
        temp_project_ref=str(temp_project_ref or ""),
        items=_TemporaryItemsQuerySet(
            build_temporary_project_items(temp_state.get("selected_entries") or [])
        ),
    )
    payload = build_project_workspace_payload(
        project,
        skill_cache_ttl=skill_cache_ttl,
        me_te_overrides=me_te_overrides,
        runs_override=runs_override,
        final_output_quantity_overrides=final_output_quantity_overrides,
        include_full_structure_options=include_full_structure_options,
        favorite_structure_ids=favorite_structure_ids,
    )
    payload["temp_project_ref"] = temp_project_ref
    payload["is_temporary_project"] = True
    return payload


def _sde_activity_name(activity_id: int | str | None) -> str:
    return _SDE_ACTIVITY_NAME_BY_ID.get(int(activity_id or 0), "manufacturing")


def _sde_activity_id(activity_name: str | None) -> int:
    return _SDE_ACTIVITY_ID_BY_NAME.get(str(activity_name or ""), 1)


@lru_cache(maxsize=64)
def _get_table_column_names(table_name: str) -> frozenset[str]:
    try:
        with connection.cursor() as cursor:
            return frozenset(
                column.name
                for column in connection.introspection.get_table_description(
                    cursor,
                    table_name,
                )
            )
    except Exception:
        return frozenset()


@lru_cache(maxsize=128)
def _sde_name_expression(table_name: str, *, alias: str | None = None) -> str:
    columns = _get_table_column_names(table_name)
    prefix = f"{alias}." if alias else ""
    if "name_en" in columns and "name" in columns:
        return f"COALESCE({prefix}name_en, {prefix}name)"
    if "name_en" in columns:
        return f"{prefix}name_en"
    if "name" in columns:
        return f"{prefix}name"
    return f"{prefix}name"


def strip_project_workspace_cache(
    workspace_state: dict[str, object] | None,
) -> dict[str, object]:
    cleaned_state = dict(workspace_state or {})
    cleaned_state.pop(PROJECT_WORKSPACE_PAYLOAD_CACHE_KEY, None)
    cleaned_state.pop(PROJECT_WORKSPACE_SDE_SIGNATURE_KEY, None)
    cleaned_state.pop(PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_KEY, None)
    cleaned_state.pop("pendingWorkspaceRefresh", None)
    cleaned_state.pop("pendingWorkspaceSourceTab", None)
    return cleaned_state


def get_project_workspace_sde_signature() -> dict[str, object]:
    state = EveSDE.get_solo()
    if not state or not (
        state.build_number or state.release_date or state.last_check_date
    ):
        return {}

    return {
        "build_number": state.build_number,
        "release_date": (state.release_date.isoformat() if state.release_date else ""),
        "last_synced_at": "",
        "updated_at": (
            state.last_check_date.isoformat() if state.last_check_date else ""
        ),
    }


def _chunked_ids(values: Sequence[int], size: int) -> Iterable[list[int]]:
    chunk_size = max(1, int(size or 1))
    for index in range(0, len(values), chunk_size):
        yield list(values[index : index + chunk_size])


def _project_workspace_scoped_sde_signature_cache_key(
    *,
    type_ids: Sequence[int],
    blueprint_type_ids: Sequence[int],
    global_signature: dict[str, object],
) -> str:
    cache_payload = json.dumps(
        {
            "version": PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_VERSION,
            "type_ids": list(type_ids),
            "blueprint_type_ids": list(blueprint_type_ids),
            "global_signature": global_signature,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(cache_payload.encode("utf-8")).hexdigest()
    return f"indy_hub:craft-project:scoped-sde-signature:{digest}"


def _payload_uses_unpublished_blueprints(payload: dict[str, object] | None) -> bool:
    if not isinstance(payload, dict):
        return False

    blueprint_type_ids: set[int] = set()

    def collect(nodes: object) -> None:
        for node in nodes if isinstance(nodes, list) else []:
            if not isinstance(node, dict):
                continue
            blueprint_type_id = int(node.get("blueprint_type_id") or 0)
            if blueprint_type_id > 0:
                blueprint_type_ids.add(blueprint_type_id)
            collect(node.get("sub_materials"))

    collect(payload.get("materials_tree"))
    if not blueprint_type_ids:
        return False

    sorted_blueprint_type_ids = sorted(blueprint_type_ids)
    with connection.cursor() as cursor:
        for chunk in _chunked_ids(
            sorted_blueprint_type_ids,
            PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_QUERY_CHUNK_SIZE,
        ):
            placeholders = ", ".join(["%s"] * len(chunk))
            cursor.execute(
                f"""
                SELECT id
                FROM eve_sde_itemtype
                WHERE id IN ({placeholders}) AND COALESCE(published, 0) = 0
                LIMIT 1
                """,
                chunk,
            )
            if cursor.fetchone() is not None:
                return True
    return False


def _collect_payload_blueprint_type_ids(payload: dict[str, object] | None) -> set[int]:
    blueprint_type_ids: set[int] = set()
    if not isinstance(payload, dict):
        return blueprint_type_ids

    def collect(nodes: object) -> None:
        for node in nodes if isinstance(nodes, list) else []:
            if not isinstance(node, dict):
                continue
            blueprint_type_id = int(node.get("blueprint_type_id") or 0)
            if blueprint_type_id > 0:
                blueprint_type_ids.add(blueprint_type_id)
            collect(node.get("sub_materials"))

    collect(payload.get("materials_tree"))
    for key in ("bp_type_id", "type_id"):
        try:
            blueprint_type_id = int(payload.get(key) or 0)
        except (TypeError, ValueError):
            blueprint_type_id = 0
        if blueprint_type_id > 0:
            blueprint_type_ids.add(blueprint_type_id)

    page = payload.get("page")
    if isinstance(page, dict):
        blueprint_configs = page.get("blueprint_configs")
        for config in blueprint_configs if isinstance(blueprint_configs, list) else []:
            if not isinstance(config, dict):
                continue
            try:
                blueprint_type_id = int(config.get("type_id") or 0)
            except (TypeError, ValueError):
                continue
            if blueprint_type_id > 0:
                blueprint_type_ids.add(blueprint_type_id)

    final_outputs = payload.get("final_outputs")
    for output in final_outputs if isinstance(final_outputs, list) else []:
        if not isinstance(output, dict):
            continue
        try:
            blueprint_type_id = int(output.get("blueprint_type_id") or 0)
        except (TypeError, ValueError):
            continue
        if blueprint_type_id > 0:
            blueprint_type_ids.add(blueprint_type_id)
    return blueprint_type_ids


def _coerce_positive_type_id(value: object) -> int:
    try:
        type_id = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return type_id if type_id > 0 else 0


def _collect_payload_type_ids(payload: dict[str, object] | None) -> set[int]:
    type_ids: set[int] = set()
    if not isinstance(payload, dict):
        return type_ids

    def add(value: object) -> None:
        type_id = _coerce_positive_type_id(value)
        if type_id > 0:
            type_ids.add(type_id)

    def collect_nodes(nodes: object) -> None:
        for node in nodes if isinstance(nodes, list) else []:
            if not isinstance(node, dict):
                continue
            add(node.get("type_id"))
            add(node.get("blueprint_type_id"))
            collect_nodes(node.get("sub_materials"))

    for key in ("bp_type_id", "type_id", "product_type_id"):
        add(payload.get(key))
    collect_nodes(payload.get("materials_tree"))

    for list_key in ("materials", "direct_materials", "final_outputs"):
        rows = payload.get(list_key)
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            add(row.get("type_id"))
            add(row.get("blueprint_type_id"))
            add(row.get("product_type_id"))

    page = payload.get("page")
    if isinstance(page, dict):
        blueprint_configs = page.get("blueprint_configs")
        for config in blueprint_configs if isinstance(blueprint_configs, list) else []:
            if not isinstance(config, dict):
                continue
            add(config.get("type_id"))
            add(config.get("product_type_id"))

    recipe_map = payload.get("recipe_map")
    if isinstance(recipe_map, dict):
        for raw_product_type_id, recipe in recipe_map.items():
            add(raw_product_type_id)
            if not isinstance(recipe, dict):
                continue
            for input_key in ("inputs_per_cycle", "inputs_per_cycle_me0"):
                inputs = recipe.get(input_key)
                for entry in inputs if isinstance(inputs, list) else []:
                    if isinstance(entry, dict):
                        add(entry.get("type_id"))

    cycle_summary = payload.get("craft_cycles_summary")
    if isinstance(cycle_summary, dict):
        for raw_type_id, entry in cycle_summary.items():
            add(raw_type_id)
            if isinstance(entry, dict):
                add(entry.get("type_id"))

    return type_ids


def get_project_workspace_scoped_sde_signature(
    payload: dict[str, object] | None,
) -> dict[str, object]:
    blueprint_type_ids = sorted(_collect_payload_blueprint_type_ids(payload))
    type_ids = sorted(_collect_payload_type_ids(payload) | set(blueprint_type_ids))
    global_signature = get_project_workspace_sde_signature()

    if (
        len(type_ids) > PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_ID_LIMIT
        or len(blueprint_type_ids) > PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_ID_LIMIT
    ):
        return {
            "version": PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_VERSION,
            "scope": "global-fallback",
            "type_id_count": len(type_ids),
            "blueprint_type_id_count": len(blueprint_type_ids),
            "global_signature": global_signature,
        }

    cache_key = _project_workspace_scoped_sde_signature_cache_key(
        type_ids=type_ids,
        blueprint_type_ids=blueprint_type_ids,
        global_signature=global_signature,
    )
    cached_signature = cache.get(cache_key)
    if isinstance(cached_signature, dict):
        return cached_signature

    signature: dict[str, object] = {
        "version": PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_VERSION,
        "blueprint_type_ids": blueprint_type_ids,
        "type_ids": type_ids,
        "item_types": [],
        "products": [],
        "materials": [],
        "activities": [],
    }

    if type_ids:
        item_type_rows = []
        item_type_name_expr = _sde_name_expression("eve_sde_itemtype")
        with connection.cursor() as cursor:
            for chunk in _chunked_ids(
                type_ids,
                PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_QUERY_CHUNK_SIZE,
            ):
                placeholders = ", ".join(["%s"] * len(chunk))
                cursor.execute(
                    f"""
                    SELECT id, {item_type_name_expr}, COALESCE(published, 0), group_id
                    FROM eve_sde_itemtype
                    WHERE id IN ({placeholders})
                    ORDER BY id
                    """,
                    chunk,
                )
                item_type_rows.extend(cursor.fetchall())
        signature["item_types"] = [
            {
                "type_id": int(type_id),
                "name": str(type_name or ""),
                "published": bool(published),
                "group_id": int(group_id) if group_id is not None else None,
            }
            for type_id, type_name, published, group_id in sorted(
                item_type_rows,
                key=lambda row: int(row[0]),
            )
        ]

    if not blueprint_type_ids:
        cache.set(
            cache_key,
            signature,
            PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_CACHE_TIMEOUT_SECONDS,
        )
        return signature

    product_rows = []
    material_rows = []
    activity_rows = []
    product_type_name_expr = _sde_name_expression(
        "eve_sde_itemtype",
        alias="product_t",
    )
    material_type_name_expr = _sde_name_expression(
        "eve_sde_itemtype",
        alias="material_t",
    )
    with connection.cursor() as cursor:
        for chunk in _chunked_ids(
            blueprint_type_ids,
            PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_QUERY_CHUNK_SIZE,
        ):
            placeholders = ", ".join(["%s"] * len(chunk))
            cursor.execute(
                f"""
                SELECT
                    activity.blueprint_item_type_id,
                    activity.activity,
                    p.item_type_id,
                    p.quantity,
                    {product_type_name_expr},
                    COALESCE(product_t.published, 0),
                    product_t.group_id
                FROM eve_sde_blueprintactivityproduct p
                JOIN eve_sde_blueprintactivity activity ON activity.id = p.blueprint_activity_id
                JOIN eve_sde_itemtype product_t ON product_t.id = p.item_type_id
                WHERE activity.blueprint_item_type_id IN ({placeholders})
                    AND activity.activity IN ('manufacturing', 'reaction')
                ORDER BY activity.blueprint_item_type_id, activity.activity, p.item_type_id
                """,
                chunk,
            )
            product_rows.extend(cursor.fetchall())

            cursor.execute(
                f"""
                SELECT
                    activity.blueprint_item_type_id,
                    activity.activity,
                    m.item_type_id,
                    m.quantity,
                    {material_type_name_expr},
                    COALESCE(material_t.published, 0),
                    material_t.group_id
                FROM eve_sde_blueprintactivitymaterial m
                JOIN eve_sde_blueprintactivity activity ON activity.id = m.blueprint_activity_id
                JOIN eve_sde_itemtype material_t ON material_t.id = m.item_type_id
                WHERE activity.blueprint_item_type_id IN ({placeholders})
                    AND activity.activity IN ('manufacturing', 'reaction')
                ORDER BY activity.blueprint_item_type_id, activity.activity, m.item_type_id
                """,
                chunk,
            )
            material_rows.extend(cursor.fetchall())

            cursor.execute(
                f"""
                SELECT blueprint_item_type_id, activity, time
                FROM eve_sde_blueprintactivity
                WHERE blueprint_item_type_id IN ({placeholders})
                    AND activity IN ('manufacturing', 'reaction')
                ORDER BY blueprint_item_type_id, activity
                """,
                chunk,
            )
            activity_rows.extend(cursor.fetchall())

    signature["products"] = [
        {
            "blueprint_type_id": int(blueprint_type_id),
            "activity_id": _sde_activity_id(activity_id),
            "product_type_id": int(product_type_id),
            "quantity": int(quantity or 0),
            "product_name": str(product_name or ""),
            "product_published": bool(product_published),
            "product_group_id": (
                int(product_group_id) if product_group_id is not None else None
            ),
        }
        for (
            blueprint_type_id,
            activity_id,
            product_type_id,
            quantity,
            product_name,
            product_published,
            product_group_id,
        ) in sorted(
            product_rows,
            key=lambda row: (int(row[0]), str(row[1]), int(row[2])),
        )
    ]
    signature["materials"] = [
        {
            "blueprint_type_id": int(blueprint_type_id),
            "activity_id": _sde_activity_id(activity_id),
            "material_type_id": int(material_type_id),
            "quantity": int(quantity or 0),
            "material_name": str(material_name or ""),
            "material_published": bool(material_published),
            "material_group_id": (
                int(material_group_id) if material_group_id is not None else None
            ),
        }
        for (
            blueprint_type_id,
            activity_id,
            material_type_id,
            quantity,
            material_name,
            material_published,
            material_group_id,
        ) in sorted(
            material_rows,
            key=lambda row: (int(row[0]), str(row[1]), int(row[2])),
        )
    ]
    signature["activities"] = [
        {
            "blueprint_type_id": int(blueprint_type_id),
            "activity_id": _sde_activity_id(activity_id),
            "time": int(activity_time or 0),
        }
        for blueprint_type_id, activity_id, activity_time in sorted(
            activity_rows,
            key=lambda row: (int(row[0]), str(row[1])),
        )
    ]

    cache.set(
        cache_key,
        signature,
        PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_CACHE_TIMEOUT_SECONDS,
    )
    return signature


def _get_cached_project_scoped_sde_signature(
    workspace_state: dict[str, object],
) -> dict[str, object] | None:
    cached_scoped_signature = workspace_state.get(
        PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_KEY
    )
    if not isinstance(cached_scoped_signature, dict):
        return None
    if (
        cached_scoped_signature.get("version")
        != PROJECT_WORKSPACE_SCOPED_SDE_SIGNATURE_VERSION
    ):
        return None
    return cached_scoped_signature


def _cached_payload_includes_blueprint_configs(
    cached_payload: dict[str, object] | None,
    workspace_state: dict[str, object] | None,
) -> bool:
    if not isinstance(cached_payload, dict):
        return False

    used_blueprint_type_ids = _collect_payload_blueprint_type_ids(cached_payload)
    if isinstance(workspace_state, dict):
        try:
            workspace_blueprint_type_id = int(
                workspace_state.get("blueprint_type_id") or 0
            )
        except (TypeError, ValueError):
            workspace_blueprint_type_id = 0
        if workspace_blueprint_type_id > 0:
            used_blueprint_type_ids.add(workspace_blueprint_type_id)
    if not used_blueprint_type_ids:
        return True

    page = cached_payload.get("page")
    if not isinstance(page, dict):
        return True
    blueprint_configs = page.get("blueprint_configs")
    configured_blueprint_type_ids: set[int] = set()
    for config in blueprint_configs if isinstance(blueprint_configs, list) else []:
        if not isinstance(config, dict):
            continue
        try:
            blueprint_type_id = int(config.get("type_id") or 0)
        except (TypeError, ValueError):
            continue
        if blueprint_type_id > 0:
            configured_blueprint_type_ids.add(blueprint_type_id)
    return used_blueprint_type_ids.issubset(configured_blueprint_type_ids)


def get_corporation_blueprint_authorization_fingerprint(user) -> list[int]:
    """Return the current corporation blueprint visibility as a stable list."""

    return sorted({int(corp_id) for corp_id in get_viewable_corporation_ids(user)})


def cached_project_workspace_payload_matches_corp_authorization(
    cached_payload: dict[str, object] | None,
    workspace_state: dict[str, object] | None,
    *,
    user,
) -> bool:
    """Reject cached corporation data after visibility or toggle changes."""

    if not isinstance(cached_payload, dict):
        return False

    state = workspace_state if isinstance(workspace_state, dict) else {}
    effective_use_corp_blueprints = bool(
        app_settings.PERSONAL_PROJECTS_ALLOW_CORP_BP
        and state.get("use_corp_blueprints", False)
    )
    cached_workspace_state = cached_payload.get("workspace_state")
    cached_use_corp_blueprints = bool(
        isinstance(cached_workspace_state, dict)
        and cached_workspace_state.get("use_corp_blueprints", False)
    )
    if cached_use_corp_blueprints != effective_use_corp_blueprints:
        return False
    if not effective_use_corp_blueprints:
        return True

    cached_fingerprint = cached_payload.get(
        PROJECT_WORKSPACE_CORP_AUTHORIZATION_FINGERPRINT_KEY
    )
    if not isinstance(cached_fingerprint, list):
        return False
    try:
        normalized_cached_fingerprint = sorted(
            {int(corp_id) for corp_id in cached_fingerprint}
        )
    except (TypeError, ValueError):
        return False

    return normalized_cached_fingerprint == (
        get_corporation_blueprint_authorization_fingerprint(user)
    )


def cached_project_workspace_payload_matches_state(
    cached_payload: dict[str, object] | None,
    workspace_state: dict[str, object] | None,
    *,
    user,
) -> bool:
    if not isinstance(cached_payload, dict):
        return False

    # Version 6 already carries raw recipes. Rebase its derived bonuses instead
    # of replacing an intentionally saved recipe with the current SDE recipe.
    if cached_payload.get("cache_version") not in {
        6,
        PROJECT_WORKSPACE_PAYLOAD_CACHE_VERSION,
    }:
        return False

    if isinstance(workspace_state, dict) and workspace_state.get(
        "pendingWorkspaceRefresh"
    ):
        return False
    normalized_workspace_state = strip_project_workspace_cache(workspace_state)

    if not cached_project_workspace_payload_matches_corp_authorization(
        cached_payload,
        normalized_workspace_state,
        user=user,
    ):
        return False

    if not _cached_payload_includes_blueprint_configs(
        cached_payload,
        normalized_workspace_state,
    ):
        return False

    try:
        saved_runs = max(1, int(normalized_workspace_state.get("runs") or 1))
    except (TypeError, ValueError):
        saved_runs = 1

    payload_runs = cached_payload.get("num_runs")
    if payload_runs is None:
        return True

    try:
        normalized_payload_runs = max(1, int(payload_runs or 1))
    except (TypeError, ValueError):
        return False

    return normalized_payload_runs == saved_runs


def project_workspace_preserves_recipe(
    cached_payload: dict[str, object],
    previous_state: dict[str, object],
    workspace_state: dict[str, object],
) -> bool:
    """Compare recipe inputs, allowing browser normalization of saved defaults."""
    if bool(previous_state.get("use_corp_blueprints")) != bool(
        workspace_state.get("use_corp_blueprints")
    ):
        return False
    output_overrides = extract_workspace_final_output_quantity_overrides(
        workspace_state
    )
    # EFT quantity overrides index fit groups, not their raw hull/module rows.
    outputs = cached_payload.get("editable_final_outputs")
    if not isinstance(outputs, list):
        outputs = cached_payload.get("final_outputs") or []
    if output_overrides:
        if len(output_overrides) != len(outputs) and int(
            previous_state.get("runs") or 1
        ) != int(workspace_state.get("runs") or 1):
            return False
        if any(
            index >= len(outputs)
            or int(outputs[index].get("quantity") or 0) != quantity
            for index, quantity in output_overrides.items()
        ):
            return False
    elif int(previous_state.get("runs") or 1) != int(workspace_state.get("runs") or 1):
        return False

    requested = _extract_workspace_me_te_overrides(workspace_state)
    previous = _extract_workspace_me_te_overrides(previous_state)
    if set(previous) - set(requested) or any(
        set(config) - set(requested.get(blueprint_id, {}))
        for blueprint_id, config in previous.items()
    ):
        return False
    configs = (cached_payload.get("page") or {}).get("blueprint_configs") or []
    baseline = {
        int(row["type_id"]): {
            "me": _clamp_blueprint_me(row.get("material_efficiency")),
            "te": _clamp_blueprint_te(row.get("time_efficiency")),
        }
        for row in configs
        if isinstance(row, dict) and row.get("type_id")
    }
    return all(
        blueprint_id in baseline
        and all(baseline[blueprint_id][key] == value for key, value in config.items())
        for blueprint_id, config in requested.items()
    )


def get_project_structure_planner_signature(user=None) -> str:
    """Fingerprint live facility inputs, excluding the derived bonus cache.

    A saved recipe can stay frozen while rig loadouts, taxes, service flags and
    registered facilities change. Include deletes and bulk updates as well as
    ordinary saves, without relying on signals or clearing shared cache keys.
    """
    structure_fields = [
        field.attname
        for field in IndustryStructure._meta.concrete_fields
        if not field.name.startswith("resolved_bonuses_cache")
        and field.name not in {"created_at", "updated_at"}
    ]
    structures = list(
        IndustryStructure.visible_to(user).order_by("pk").values(*structure_fields)
    )
    rigs = list(
        IndustryStructureRig.objects.filter(
            structure_id__in=[row["id"] for row in structures]
        )
        .order_by("pk")
        .values_list(
            "pk",
            "structure_id",
            "slot_index",
            "rig_type_id",
            "rig_type_name",
        )
    )
    systems = {row["solar_system_id"] for row in structures if row["solar_system_id"]}
    indices = (
        list(
            IndustrySystemCostIndex.objects.filter(
                solar_system_id__in=systems,
            )
            .order_by("solar_system_id", "activity_id")
            .values_list(
                "solar_system_id",
                "activity_id",
                "cost_index_percent",
            )
        )
        if systems
        else []
    )
    # Invalidate planners built before personal facilities were scoped to their owner.
    content = json.dumps(
        ["visible-v1", getattr(user, "pk", None), structures, rigs, indices],
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def refresh_project_payload_industry_rules(
    cached_payload: dict[str, object],
    workspace_state: dict[str, object] | None,
    *,
    user=None,
    force: bool = False,
    include_full_structure_options: bool = False,
) -> dict[str, object]:
    """Refresh derived bonuses on a copy, preserving the saved recipe snapshot.

    This does not write the project or refresh its SDE recipes. Version 6 has
    the raw per-run quantities needed by the browser's demand calculation.
    The caller must check authorization before passing a saved payload here.
    """

    payload = deepcopy(cached_payload)
    # These are current calculation policy, not part of the frozen SDE recipe.
    payload["calculation_parameters"] = get_craft_calculation_parameters()
    calculation_version = get_industry_calculation_cache_token()
    registry_signature = get_project_structure_planner_signature(user)
    if (
        force
        or payload.get("cache_version") != PROJECT_WORKSPACE_PAYLOAD_CACHE_VERSION
        or payload.get("industry_rules_version") != INDUSTRY_RULES_VERSION
        or payload.get("industry_calculation_version") != calculation_version
        or payload.get("structure_planner_signature") != registry_signature
    ):
        state = strip_project_workspace_cache(workspace_state)
        payload["structure_planner"] = build_craft_structure_planner(
            user=user,
            product_type_id=None,
            product_type_name="",
            product_output_per_cycle=0,
            craft_cycles_summary=payload.get("craft_cycles_summary") or {},
            include_all_options=include_full_structure_options,
            selected_structure_assignments=_extract_workspace_structure_assignments(
                state
            ),
        )
        payload["cache_version"] = PROJECT_WORKSPACE_PAYLOAD_CACHE_VERSION
        payload["industry_rules_version"] = INDUSTRY_RULES_VERSION
        payload["industry_calculation_version"] = calculation_version
        payload["structure_planner_signature"] = registry_signature
    return payload


def get_cached_project_workspace_payload(
    project: ProductionProject,
) -> tuple[dict[str, object] | None, bool]:
    workspace_state = dict(project.workspace_state or {})
    cached_payload = workspace_state.get(PROJECT_WORKSPACE_PAYLOAD_CACHE_KEY)
    if not isinstance(cached_payload, dict):
        return None, False
    if not cached_project_workspace_payload_matches_state(
        cached_payload,
        workspace_state,
        user=project.user,
    ):
        logger.info(
            "Discarding cached craft payload for project %s because it is out of sync with the saved workspace state.",
            getattr(project, "id", None),
        )
        return None, False
    if _payload_uses_unpublished_blueprints(cached_payload):
        logger.info(
            "Discarding cached craft payload for project %s because it references unpublished blueprint types.",
            getattr(project, "id", None),
        )
        return None, False

    cached_signature = workspace_state.get(PROJECT_WORKSPACE_SDE_SIGNATURE_KEY)
    payload = refresh_project_payload_industry_rules(
        cached_payload, workspace_state, user=project.user
    )
    payload.update(
        {
            "project_id": project.id,
            "project_ref": project.project_ref,
            "name": project.name,
            "project_status": project.status,
            "source_kind": project.source_kind,
            "workspace_state": strip_project_workspace_cache(workspace_state),
        }
    )
    cached_scoped_signature = _get_cached_project_scoped_sde_signature(workspace_state)
    if cached_scoped_signature is not None:
        current_scoped_signature = get_project_workspace_scoped_sde_signature(payload)
        sde_has_changed = cached_scoped_signature != current_scoped_signature
    else:
        current_signature = get_project_workspace_sde_signature()
        sde_has_changed = bool(
            cached_signature and cached_signature != current_signature
        )
    return payload, sde_has_changed


def _resolve_preferred_blueprint_for_product(product_type_id: int) -> int | None:
    numeric_product_type_id = int(product_type_id or 0)
    if numeric_product_type_id <= 0:
        return None

    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT activity.blueprint_item_type_id
            FROM eve_sde_blueprintactivityproduct p
            JOIN eve_sde_blueprintactivity activity ON activity.id = p.blueprint_activity_id
                        JOIN eve_sde_itemtype t ON t.id = activity.blueprint_item_type_id
                        JOIN eve_sde_itemtype product_t ON product_t.id = p.item_type_id
                        WHERE p.item_type_id = %s
                            AND activity.activity IN ('manufacturing', 'reaction')
                            AND COALESCE(t.published, 0) = 1
                            AND COALESCE(product_t.published, 0) = 1
                        ORDER BY CASE activity.activity WHEN 'manufacturing' THEN 0 WHEN 'reaction' THEN 1 ELSE 99 END,
                        activity.blueprint_item_type_id ASC
            LIMIT 1
            """,
            [numeric_product_type_id],
        )
        row = cursor.fetchone()

    return int(row[0]) if row and row[0] is not None else None


def detect_project_import_kind(raw_text: str) -> str:
    """Return the most likely import kind for raw project input."""

    first_line = next(
        (line.strip() for line in raw_text.splitlines() if line.strip()), ""
    )
    if first_line and EFT_HEADER_RE.match(first_line):
        return "eft"
    return "manual"


def parse_project_import_text(
    raw_text: str,
    *,
    preferred_kind: str | None = None,
) -> dict[str, object]:
    """Parse EFT or manual input into normalized import entries."""

    normalized_text = (raw_text or "").replace("\r\n", "\n")
    kind = preferred_kind or detect_project_import_kind(normalized_text)

    if kind == "eft":
        return _parse_eft_project_import(normalized_text)
    return _parse_manual_project_import(normalized_text)


def normalize_production_project_ref(project_ref: str) -> str:
    """Validate and normalize a fixed-width base36 project token."""

    token = str(project_ref or "").strip().lower()
    if len(token) != PROJECT_REF_LENGTH:
        raise ValueError("Invalid production project token length.")
    if any(char not in PROJECT_REF_BASE36_ALPHABET for char in token):
        raise ValueError("Invalid production project token alphabet.")
    return token


def aggregate_project_import_entries(
    entries: Sequence[dict[str, object]],
) -> list[dict[str, object]]:
    """Aggregate duplicate import entries into one line with summed quantities."""

    aggregated: OrderedDict[str, dict[str, object]] = OrderedDict()
    for entry in entries:
        type_name = str(entry.get("type_name") or "").strip()
        if not type_name:
            continue

        quantity = max(1, int(entry.get("quantity") or 1))
        aggregate_key = str(entry.get("type_id") or "").strip() or type_name.casefold()
        metadata = (
            entry.get("metadata") if isinstance(entry.get("metadata"), dict) else {}
        )
        fit_group = str(metadata.get("fit_group") or "").strip()
        if fit_group:
            # Keep EFT entries isolated per fit so identical final items from
            # different fits do not get merged before project creation.
            aggregate_key = f"{aggregate_key}::fit::{fit_group}"
        category_key = str(entry.get("category_key") or "")
        category_label = str(entry.get("category_label") or "")
        category_order = _coerce_category_order(entry.get("category_order"))

        if aggregate_key not in aggregated:
            aggregated[aggregate_key] = {
                "type_id": entry.get("type_id"),
                "type_name": type_name,
                "quantity": quantity,
                "category_key": category_key,
                "category_label": category_label,
                "category_order": category_order,
                "categories": (
                    [
                        {
                            "key": category_key,
                            "label": category_label,
                            "order": category_order,
                        }
                    ]
                    if category_key or category_label
                    else []
                ),
                "metadata": (
                    dict(entry.get("metadata") or {})
                    if isinstance(entry.get("metadata"), dict)
                    else {}
                ),
                "source_lines": [str(entry.get("source_line") or type_name)],
            }
            continue

        current = aggregated[aggregate_key]
        current["quantity"] = int(current.get("quantity") or 0) + quantity
        current["source_lines"].append(str(entry.get("source_line") or type_name))

        seen_category_keys = {
            str(cat.get("key") or "") for cat in current.get("categories", [])
        }
        if category_key and category_key not in seen_category_keys:
            current.setdefault("categories", []).append(
                {
                    "key": category_key,
                    "label": category_label,
                    "order": category_order,
                }
            )

        current_order = _coerce_category_order(current.get("category_order"))
        if category_order < current_order:
            current["category_order"] = category_order
            current["category_key"] = category_key
            current["category_label"] = category_label

    return list(aggregated.values())


def resolve_project_import_entries(
    entries: Sequence[dict[str, object]],
) -> list[dict[str, object]]:
    """Resolve imported names against SDE and annotate craftability."""

    if not entries:
        return []

    names = []
    seen_names: set[str] = set()
    for entry in entries:
        normalized_name = str(entry.get("type_name") or "").strip()
        if not normalized_name:
            continue
        lowered = normalized_name.casefold()
        if lowered in seen_names:
            continue
        seen_names.add(lowered)
        names.append(normalized_name)

    resolved_type_map = _resolve_item_types_by_name(names)
    blueprint_map = _resolve_blueprints_for_products(
        [
            info["type_id"]
            for info in resolved_type_map.values()
            if info.get("type_id") is not None
        ]
    )

    resolved_entries: list[dict[str, object]] = []
    for entry in entries:
        type_name = str(entry.get("type_name") or "").strip()
        resolved_info = resolved_type_map.get(type_name.casefold())
        enriched = dict(entry)

        if not resolved_info:
            enriched.update(
                {
                    "resolved": False,
                    "type_id": None,
                    "is_craftable": False,
                    "blueprint_type_id": None,
                    "not_craftable_reason": "unknown_item",
                }
            )
            resolved_entries.append(enriched)
            continue

        type_id = int(resolved_info["type_id"])
        blueprint_type_id = blueprint_map.get(type_id)
        enriched.update(
            {
                "resolved": True,
                "type_id": type_id,
                "type_name": resolved_info.get("type_name") or type_name,
                "group_name": resolved_info.get("group_name") or "",
                "is_craftable": blueprint_type_id is not None,
                "blueprint_type_id": blueprint_type_id,
                "not_craftable_reason": None if blueprint_type_id else "no_blueprint",
            }
        )
        category_override = _normalize_resolved_eft_category(
            enriched,
            str(resolved_info.get("group_name") or ""),
        )
        if category_override:
            enriched.update(
                {
                    "category_key": str(category_override["key"]),
                    "category_label": str(category_override["label"]),
                    "category_order": int(category_override["order"]),
                    "categories": [
                        {
                            "key": str(category_override["key"]),
                            "label": str(category_override["label"]),
                            "order": int(category_override["order"]),
                        }
                    ],
                }
            )
        resolved_entries.append(enriched)

    return resolved_entries


def build_project_import_preview(
    raw_text: str,
    *,
    preferred_kind: str | None = None,
) -> dict[str, object]:
    """Parse, aggregate and resolve import text for project preview."""

    parsed = parse_project_import_text(raw_text, preferred_kind=preferred_kind)
    aggregated = aggregate_project_import_entries(parsed["entries"])
    resolved_entries = resolve_project_import_entries(aggregated)
    grouped_entries = _group_project_entries(resolved_entries)

    fits: list[dict[str, object]] = []
    if parsed["source_kind"] == "eft":
        fits_by_group: OrderedDict[str, dict[str, object]] = OrderedDict()
        for index, entry in enumerate(resolved_entries):
            metadata = (
                entry.get("metadata") if isinstance(entry.get("metadata"), dict) else {}
            )
            fit_group = str(metadata.get("fit_group") or "")
            if not fit_group:
                continue
            fit_entry = fits_by_group.setdefault(
                fit_group,
                {
                    "fit_group": fit_group,
                    "fit_index": int(metadata.get("fit_index") or len(fits_by_group)),
                    "label": str(
                        metadata.get("fit_display_name")
                        or metadata.get("fit_hull_name")
                        or entry.get("type_name")
                        or "Fit"
                    ),
                    "hull_name": str(metadata.get("fit_hull_name") or ""),
                    "fit_name": str(metadata.get("fit_name") or ""),
                    "default_quantity": 1,
                    "entry_count": 0,
                    "hull_entry_index": None,
                },
            )
            fit_entry["entry_count"] = int(fit_entry.get("entry_count") or 0) + 1
            if metadata.get("is_fit_hull") and fit_entry["hull_entry_index"] is None:
                fit_entry["hull_entry_index"] = index

        fits = sorted(
            fits_by_group.values(),
            key=lambda entry: int(entry.get("fit_index") or 0),
        )

    return {
        "source_kind": parsed["source_kind"],
        "source_name": parsed.get("source_name") or "",
        "entries": resolved_entries,
        "groups": grouped_entries,
        "fits": fits,
        "summary": {
            "total_lines": len(parsed["entries"]),
            "total_unique_items": len(resolved_entries),
            "total_quantity": sum(
                int(entry.get("quantity") or 0) for entry in resolved_entries
            ),
            "fit_count": len(fits),
            "craftable_items": sum(
                1 for entry in resolved_entries if entry.get("is_craftable")
            ),
            "non_craftable_items": sum(
                1 for entry in resolved_entries if not entry.get("is_craftable")
            ),
            "unresolved_items": sum(
                1 for entry in resolved_entries if not entry.get("resolved")
            ),
        },
    }


def parse_project_me_te_overrides(query_params) -> dict[int, dict[str, int]]:
    """Parse per-blueprint ME/TE overrides from request query params."""

    overrides: dict[int, dict[str, int]] = {}
    for key, value in query_params.items():
        if not value:
            continue
        try:
            numeric_value = int(value)
        except (TypeError, ValueError):
            continue

        if key.startswith("me_"):
            try:
                blueprint_type_id = int(key.replace("me_", "", 1))
            except (TypeError, ValueError):
                continue
            overrides.setdefault(blueprint_type_id, {})["me"] = max(
                0, min(numeric_value, 10)
            )
        elif key.startswith("te_"):
            try:
                blueprint_type_id = int(key.replace("te_", "", 1))
            except (TypeError, ValueError):
                continue
            overrides.setdefault(blueprint_type_id, {})["te"] = max(
                0, min(numeric_value, 20)
            )
    return overrides


def parse_project_final_output_quantity_overrides(query_params) -> dict[int, int]:
    """Parse per-final-output quantity overrides from request query params."""

    overrides: dict[int, int] = {}
    for key, value in query_params.items():
        if not key.startswith("final_qty_") or value in (None, ""):
            continue
        try:
            output_index = int(key.replace("final_qty_", "", 1))
            quantity = max(1, int(value))
        except (TypeError, ValueError):
            continue
        if output_index >= 0:
            overrides[output_index] = quantity
    return overrides


def _clamp_blueprint_me(value) -> int:
    try:
        return max(0, min(int(value or 0), 10))
    except (TypeError, ValueError):
        return 0


def _clamp_blueprint_te(value) -> int:
    try:
        return max(0, min(int(value or 0), 20))
    except (TypeError, ValueError):
        return 0


def _select_best_owned_blueprint_entry(
    user_entry: dict[str, object],
) -> tuple[dict[str, object] | None, bool]:
    candidates: list[tuple[dict[str, object], bool]] = []
    original = user_entry.get("original")
    if isinstance(original, dict) and original:
        candidates.append((original, False))
    best_copy = user_entry.get("best_copy")
    if isinstance(best_copy, dict) and best_copy:
        candidates.append((best_copy, True))
    if not candidates:
        return None, False

    return max(
        candidates,
        key=lambda candidate: (
            _clamp_blueprint_me(candidate[0].get("me")),
            _clamp_blueprint_te(candidate[0].get("te")),
            0 if candidate[1] else 1,
        ),
    )


def _extract_workspace_me_te_overrides(
    workspace_state: dict[str, object] | None,
) -> dict[int, dict[str, int]]:
    """Extract saved per-blueprint ME/TE choices from project workspace state."""

    state = workspace_state if isinstance(workspace_state, dict) else {}
    overrides: dict[int, dict[str, int]] = {}
    me_te_config = state.get("meTeConfig")
    if isinstance(me_te_config, dict):
        blueprint_configs = me_te_config.get("blueprintConfigs")
        if isinstance(blueprint_configs, dict):
            for raw_type_id, raw_config in blueprint_configs.items():
                try:
                    blueprint_type_id = int(raw_type_id)
                except (TypeError, ValueError):
                    continue
                if blueprint_type_id <= 0 or not isinstance(raw_config, dict):
                    continue
                entry: dict[str, int] = {}
                if "me" in raw_config:
                    entry["me"] = _clamp_blueprint_me(raw_config.get("me"))
                if "te" in raw_config:
                    entry["te"] = _clamp_blueprint_te(raw_config.get("te"))
                if entry:
                    overrides[blueprint_type_id] = entry
        return overrides

    for raw_config in state.get("blueprint_efficiencies") or []:
        if not isinstance(raw_config, dict):
            continue
        try:
            blueprint_type_id = int(raw_config.get("blueprint_type_id") or 0)
        except (TypeError, ValueError):
            continue
        if blueprint_type_id <= 0:
            continue
        me = _clamp_blueprint_me(raw_config.get("material_efficiency"))
        te = _clamp_blueprint_te(raw_config.get("time_efficiency"))
        if me or te:
            overrides[blueprint_type_id] = {"me": me, "te": te}
    return overrides


def _extract_workspace_structure_assignments(
    workspace_state: dict[str, object] | None,
) -> dict[int, int]:
    """Extract saved per-item structure choices from project workspace state."""

    state = workspace_state if isinstance(workspace_state, dict) else {}
    structure_state = state.get("structure")
    if not isinstance(structure_state, dict):
        return {}

    assignments: dict[int, int] = {}
    for raw_assignment in structure_state.get("assignments") or []:
        if not isinstance(raw_assignment, dict):
            continue
        try:
            type_id = int(
                raw_assignment.get("typeId") or raw_assignment.get("type_id") or 0
            )
            structure_id = int(
                raw_assignment.get("structureId")
                or raw_assignment.get("structure_id")
                or 0
            )
        except (TypeError, ValueError):
            continue
        if type_id > 0 and structure_id > 0:
            assignments[type_id] = structure_id
    return assignments


def extract_workspace_final_output_quantity_overrides(
    workspace_state: dict[str, object] | None,
) -> dict[int, int]:
    state = workspace_state if isinstance(workspace_state, dict) else {}
    raw_entries = state.get("finalOutputQuantities") or state.get(
        "final_output_quantities"
    )

    overrides: dict[int, int] = {}
    if isinstance(raw_entries, dict):
        for raw_index, raw_quantity in raw_entries.items():
            try:
                output_index = int(raw_index)
                quantity = max(1, int(raw_quantity))
            except (TypeError, ValueError):
                continue
            if output_index >= 0:
                overrides[output_index] = quantity
        return overrides

    for raw_entry in raw_entries if isinstance(raw_entries, list) else []:
        if not isinstance(raw_entry, dict):
            continue
        try:
            output_index = int(raw_entry.get("index") or 0)
            quantity = max(1, int(raw_entry.get("quantity") or 0))
        except (TypeError, ValueError):
            continue
        if output_index >= 0 and quantity > 0:
            overrides[output_index] = quantity
    return overrides


def _merge_final_output_quantity_overrides(
    *sources: dict[int, int] | None,
) -> dict[int, int]:
    merged: dict[int, int] = {}
    for source in sources:
        for raw_index, raw_quantity in (source or {}).items():
            try:
                output_index = int(raw_index)
                quantity = max(1, int(raw_quantity))
            except (TypeError, ValueError):
                continue
            if output_index >= 0:
                merged[output_index] = quantity
    return merged


def _merge_me_te_overrides(
    *sources: dict[int, dict[str, int]] | None,
) -> dict[int, dict[str, int]]:
    merged: dict[int, dict[str, int]] = {}
    for source in sources:
        for raw_type_id, raw_config in (source or {}).items():
            try:
                blueprint_type_id = int(raw_type_id)
            except (TypeError, ValueError):
                continue
            if blueprint_type_id <= 0 or not isinstance(raw_config, dict):
                continue
            entry = merged.setdefault(blueprint_type_id, {})
            if "me" in raw_config:
                entry["me"] = _clamp_blueprint_me(raw_config.get("me"))
            if "te" in raw_config:
                entry["te"] = _clamp_blueprint_te(raw_config.get("te"))
    return merged


def _remember_project_blueprint_for_product(
    product_blueprint_cache: dict[int, int | None],
    product_type_id: int | None,
    blueprint_type_id: int | None,
) -> None:
    numeric_product_type_id = int(product_type_id or 0)
    numeric_blueprint_type_id = int(blueprint_type_id or 0)
    if numeric_product_type_id > 0 and numeric_blueprint_type_id > 0:
        product_blueprint_cache[numeric_product_type_id] = numeric_blueprint_type_id


def create_project_from_entries(
    *,
    user,
    name: str,
    status: str,
    source_kind: str,
    source_text: str,
    source_name: str,
    selected_entries: Sequence[dict[str, object]],
    notes: str = "",
) -> ProductionProject:
    """Persist a production project with its selected aggregated entries."""

    project = ProductionProject.objects.create(
        user=user,
        name=(name or source_name or "New production project").strip()[:255],
        status=status,
        source_kind=source_kind,
        source_text=source_text,
        source_name=(source_name or "").strip()[:255],
        notes=notes,
        summary={
            "selected_items": len(selected_entries),
            "selected_quantity": sum(
                max(0, int(entry.get("quantity") or 0)) for entry in selected_entries
            ),
            "craftable_items": sum(
                1 for entry in selected_entries if entry.get("is_craftable")
            ),
            "buy_items": sum(
                1 for entry in selected_entries if entry.get("inclusion_mode") == "buy"
            ),
        },
    )

    item_rows: list[ProductionProjectItem] = []
    for entry in selected_entries:
        is_craftable = bool(entry.get("is_craftable"))
        raw_inclusion_mode = str(entry.get("inclusion_mode") or "").strip().lower()
        inclusion_mode = raw_inclusion_mode or (
            ProductionProjectItem.InclusionMode.PRODUCE
            if is_craftable
            else ProductionProjectItem.InclusionMode.BUY
        )
        if (
            not is_craftable
            and inclusion_mode == ProductionProjectItem.InclusionMode.PRODUCE
        ):
            inclusion_mode = ProductionProjectItem.InclusionMode.BUY
        item_rows.append(
            ProductionProjectItem(
                project=project,
                type_id=entry.get("type_id"),
                type_name=str(entry.get("type_name") or "").strip()[:255],
                quantity_requested=max(1, int(entry.get("quantity") or 1)),
                category_key=str(entry.get("category_key") or "")[:64],
                category_label=str(entry.get("category_label") or "")[:255],
                category_order=_coerce_category_order(entry.get("category_order")),
                source_line=str(entry.get("source_line") or "")[:65535],
                is_selected=True,
                is_craftable=is_craftable,
                inclusion_mode=inclusion_mode,
                blueprint_type_id=entry.get("blueprint_type_id"),
                metadata={
                    "group_name": entry.get("group_name") or "",
                    "categories": entry.get("categories") or [],
                    "source_lines": entry.get("source_lines") or [],
                    "not_craftable_reason": entry.get("not_craftable_reason"),
                    **(
                        entry.get("metadata")
                        if isinstance(entry.get("metadata"), dict)
                        else {}
                    ),
                },
            )
        )
    if item_rows:
        ProductionProjectItem.objects.bulk_create(item_rows)
    return project


def _get_blueprint_output_quantity(blueprint_type_id: int) -> int:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT p.quantity
            FROM eve_sde_blueprintactivityproduct p
            JOIN eve_sde_blueprintactivity activity ON activity.id = p.blueprint_activity_id
            JOIN eve_sde_itemtype blueprint_t ON blueprint_t.id = activity.blueprint_item_type_id
            JOIN eve_sde_itemtype product_t ON product_t.id = p.item_type_id
            WHERE activity.blueprint_item_type_id = %s
                        AND activity.activity IN ('manufacturing', 'reaction')
                        AND COALESCE(blueprint_t.published, 0) = 1
                        AND COALESCE(product_t.published, 0) = 1
            ORDER BY CASE activity.activity WHEN 'manufacturing' THEN 0 WHEN 'reaction' THEN 1 ELSE 99 END
            LIMIT 1
            """,
            [int(blueprint_type_id)],
        )
        row = cursor.fetchone()
    return max(1, int((row[0] if row else 1) or 1))


def _get_project_item_base_quantity_for_runs(
    *,
    project: ProductionProject,
    item: ProductionProjectItem,
    saved_runs: int,
    is_single_item_project: bool,
) -> int:
    raw_quantity = max(1, int(item.quantity_requested or 1))
    normalized_saved_runs = max(1, int(saved_runs or 1))
    if (
        is_single_item_project
        and normalized_saved_runs > 1
        and str(project.notes or "").strip() == LEGACY_SINGLE_BLUEPRINT_PROJECT_NOTE
    ):
        blueprint_type_id = int(item.blueprint_type_id or 0)
        if blueprint_type_id > 0:
            output_quantity = _get_blueprint_output_quantity(blueprint_type_id)
            if raw_quantity == output_quantity * normalized_saved_runs:
                return output_quantity
    return raw_quantity


def _scale_project_selected_items_for_runs(
    *,
    project: ProductionProject,
    selected_items: Sequence[ProductionProjectItem],
    saved_runs: int,
    target_runs: int,
) -> list[ProductionProjectItem]:
    normalized_saved_runs = max(1, int(saved_runs or 1))
    normalized_target_runs = max(1, int(target_runs or 1))
    is_single_item_project = len(selected_items) == 1

    scaled_items: list[ProductionProjectItem] = []
    for item in selected_items:
        scaled_item = copy(item)
        base_quantity = _get_project_item_base_quantity_for_runs(
            project=project,
            item=item,
            saved_runs=normalized_saved_runs,
            is_single_item_project=is_single_item_project,
        )
        scaled_item.quantity_requested = max(1, base_quantity * normalized_target_runs)
        scaled_items.append(scaled_item)

    return scaled_items


def _scale_project_selected_items_for_fit_group_multipliers(
    selected_items: Sequence[ProductionProjectItem],
    fit_group_multipliers: dict[str, int],
) -> list[ProductionProjectItem]:
    scaled_items: list[ProductionProjectItem] = []
    for item in selected_items:
        metadata = item.metadata if isinstance(item.metadata, dict) else {}
        fit_group = str(metadata.get("fit_group") or "")
        normalized_multiplier = max(
            1,
            int(fit_group_multipliers.get(fit_group) or 1),
        )
        scaled_item = copy(item)
        scaled_item.quantity_requested = max(
            1,
            int(item.quantity_requested or 1) * normalized_multiplier,
        )
        scaled_items.append(scaled_item)
    return scaled_items


def apply_project_output_quantities(
    project: ProductionProject,
    selected_items: Sequence[ProductionProjectItem],
    *,
    saved_runs: int,
    target_runs: int,
    final_quantity_overrides: dict[int, int],
) -> tuple[list[ProductionProjectItem], dict[str, int]]:
    """Apply the workspace's indexed outputs to copies in category/id order."""
    selected_items = _scale_project_selected_items_for_runs(
        project=project,
        selected_items=selected_items,
        saved_runs=saved_runs,
        target_runs=target_runs,
    )
    if project.source_kind == ProductionProject.SourceKind.EFT:
        fit_group_keys: list[str] = []
        for item in selected_items:
            metadata = item.metadata if isinstance(item.metadata, dict) else {}
            fit_group = str(metadata.get("fit_group") or "")
            if fit_group and fit_group not in fit_group_keys:
                fit_group_keys.append(fit_group)

        fit_group_multipliers = {
            fit_group: max(1, int(final_quantity_overrides.get(index) or 1))
            for index, fit_group in enumerate(fit_group_keys)
        }
        selected_items = _scale_project_selected_items_for_fit_group_multipliers(
            selected_items,
            fit_group_multipliers,
        )
    elif final_quantity_overrides:
        fit_group_multipliers = {}
        for output_index, quantity in final_quantity_overrides.items():
            if 0 <= output_index < len(selected_items):
                selected_items[output_index].quantity_requested = max(1, int(quantity))
    else:
        fit_group_multipliers = {}
    return selected_items, fit_group_multipliers


def create_project_from_single_blueprint(
    *,
    user,
    blueprint_type_id: int,
    blueprint_name: str,
    runs: int = 1,
    name: str = "",
    status: str = ProductionProject.Status.DRAFT,
    me: int = 0,
    te: int = 0,
    active_tab: str = "materials",
    workspace_state: dict[str, object] | None = None,
) -> ProductionProject:
    numeric_blueprint_type_id = int(blueprint_type_id)
    resolved_blueprint_type_id = numeric_blueprint_type_id
    product_type_id = get_blueprint_product_type_id(resolved_blueprint_type_id)
    if not product_type_id:
        resolved_blueprint_type_id = (
            _resolve_blueprints_for_products([numeric_blueprint_type_id]).get(
                numeric_blueprint_type_id
            )
            or numeric_blueprint_type_id
        )
        product_type_id = get_blueprint_product_type_id(resolved_blueprint_type_id)

    safe_runs = max(1, int(runs or 1))
    product_type_name = get_type_name(product_type_id) if product_type_id else ""
    resolved_blueprint_name = (
        get_type_name(resolved_blueprint_type_id)
        or blueprint_name
        or product_type_name
        or str(resolved_blueprint_type_id)
    )
    output_quantity = _get_blueprint_output_quantity(resolved_blueprint_type_id)
    final_quantity = max(1, output_quantity * safe_runs)

    project = create_project_from_entries(
        user=user,
        name=(
            name
            or product_type_name
            or resolved_blueprint_name
            or "New production project"
        ),
        status=(
            status
            if status in ProductionProject.Status.values
            else ProductionProject.Status.DRAFT
        ),
        source_kind=ProductionProject.SourceKind.MANUAL,
        source_text=str(resolved_blueprint_name or "").strip(),
        source_name=str(resolved_blueprint_name or "").strip(),
        selected_entries=[
            {
                "type_id": product_type_id,
                "type_name": product_type_name
                or resolved_blueprint_name
                or str(resolved_blueprint_type_id),
                "quantity": final_quantity,
                "category_key": "manual",
                "category_label": "Manual list",
                "category_order": 90,
                "source_line": product_type_name
                or resolved_blueprint_name
                or str(resolved_blueprint_type_id),
                "is_craftable": True,
                "blueprint_type_id": resolved_blueprint_type_id,
                "inclusion_mode": ProductionProjectItem.InclusionMode.PRODUCE,
            }
        ],
        notes=LEGACY_SINGLE_BLUEPRINT_PROJECT_NOTE,
    )

    persisted_workspace_state = dict(workspace_state or {})
    if not persisted_workspace_state:
        persisted_workspace_state = {
            "blueprint_type_id": resolved_blueprint_type_id,
            "blueprint_name": resolved_blueprint_name,
            "runs": safe_runs,
            "active_tab": active_tab or "materials",
            "items": [],
            "blueprint_efficiencies": [
                {
                    "blueprint_type_id": resolved_blueprint_type_id,
                    "material_efficiency": max(0, min(int(me or 0), 10)),
                    "time_efficiency": max(0, min(int(te or 0), 20)),
                }
            ],
            "custom_prices": [],
        }

    project.workspace_state = persisted_workspace_state
    project.save(update_fields=["workspace_state", "updated_at"])
    return project


def build_project_workspace_payload(
    project: ProductionProject,
    *,
    skill_cache_ttl=timedelta(hours=1),
    me_te_overrides: dict[int, dict[str, int]] | None = None,
    runs_override: int | None = None,
    final_output_quantity_overrides: dict[int, int] | None = None,
    include_full_structure_options: bool = True,
    favorite_structure_ids: frozenset[int] = frozenset(),
) -> dict[str, object]:
    """Build a craft workspace payload for a multi-product project."""

    profile_started_at = perf_counter()
    workspace_timing_steps: list[dict[str, object]] = []

    def record_timing_step(step_id: str, label: str, started_at: float) -> None:
        workspace_timing_steps.append(
            {
                "id": step_id,
                "label": label,
                "duration_ms": round((perf_counter() - started_at) * 1000, 1),
            }
        )

    def build_workspace_timing() -> dict[str, object]:
        return {
            "total_ms": round((perf_counter() - profile_started_at) * 1000, 1),
            "steps": workspace_timing_steps,
        }

    selected_items_started_at = perf_counter()
    selected_items = list(
        project.items.filter(is_selected=True)
        .exclude(inclusion_mode=ProductionProjectItem.InclusionMode.SKIP)
        .order_by("category_order", "id")
    )
    record_timing_step(
        "selected-items", "Project items query", selected_items_started_at
    )

    workspace_state = strip_project_workspace_cache(project.workspace_state)
    overrides = _merge_me_te_overrides(
        _extract_workspace_me_te_overrides(workspace_state),
        me_te_overrides,
    )
    final_quantity_overrides = _merge_final_output_quantity_overrides(
        extract_workspace_final_output_quantity_overrides(workspace_state),
        final_output_quantity_overrides,
    )
    use_corp_blueprints = bool(
        app_settings.PERSONAL_PROJECTS_ALLOW_CORP_BP
        and workspace_state.get("use_corp_blueprints", False)
    )
    workspace_state["use_corp_blueprints"] = use_corp_blueprints
    viewable_corporation_ids = (
        set(get_corporation_blueprint_authorization_fingerprint(project.user))
        if use_corp_blueprints
        else set()
    )
    is_eft_project = project.source_kind == ProductionProject.SourceKind.EFT
    owned_blueprint_inventory_map: dict[int, dict[str, object]] = {}
    owned_blueprint_efficiency_cache: dict[int, dict[str, int]] = {}

    def get_owned_blueprint_efficiency(blueprint_type_id: int) -> dict[str, int]:
        numeric_blueprint_type_id = int(blueprint_type_id or 0)
        if numeric_blueprint_type_id <= 0:
            return {}
        if numeric_blueprint_type_id in owned_blueprint_efficiency_cache:
            return owned_blueprint_efficiency_cache[numeric_blueprint_type_id]

        user_entry = owned_blueprint_inventory_map.get(numeric_blueprint_type_id, {})
        owned_entry, _is_copy = _select_best_owned_blueprint_entry(user_entry)
        owned_blueprint_efficiency_cache[numeric_blueprint_type_id] = (
            {
                "me": _clamp_blueprint_me(owned_entry.get("me")),
                "te": _clamp_blueprint_te(owned_entry.get("te")),
            }
            if owned_entry
            else {}
        )
        return owned_blueprint_efficiency_cache[numeric_blueprint_type_id]

    def get_effective_blueprint_efficiency(blueprint_type_id: int) -> dict[str, int]:
        numeric_blueprint_type_id = int(blueprint_type_id or 0)
        if numeric_blueprint_type_id <= 0:
            return {"me": 0, "te": 0}
        override = overrides.get(numeric_blueprint_type_id) or {}
        owned_efficiency = get_owned_blueprint_efficiency(numeric_blueprint_type_id)
        return {
            "me": (
                _clamp_blueprint_me(override.get("me"))
                if "me" in override
                else _clamp_blueprint_me(owned_efficiency.get("me"))
            ),
            "te": (
                _clamp_blueprint_te(override.get("te"))
                if "te" in override
                else _clamp_blueprint_te(owned_efficiency.get("te"))
            ),
        }

    saved_runs = max(1, int(workspace_state.get("runs") or 1))
    if runs_override is not None:
        try:
            target_runs = max(1, int(runs_override))
        except (TypeError, ValueError):
            target_runs = 1
    else:
        target_runs = saved_runs
    workspace_state["runs"] = target_runs

    if not selected_items:
        return {
            "type_id": 0,
            "bp_type_id": 0,
            "project_id": project.id,
            "project_ref": project.project_ref,
            "name": project.name,
            "project_status": project.status,
            "source_kind": project.source_kind,
            "workspace_state": workspace_state,
            "cache_version": PROJECT_WORKSPACE_PAYLOAD_CACHE_VERSION,
            "calculation_parameters": get_craft_calculation_parameters(),
            "industry_rules_version": INDUSTRY_RULES_VERSION,
            "industry_calculation_version": get_industry_calculation_cache_token(),
            "structure_planner_signature": get_project_structure_planner_signature(
                project.user
            ),
            PROJECT_WORKSPACE_CORP_AUTHORIZATION_FINGERPRINT_KEY: sorted(
                viewable_corporation_ids
            ),
            "product_type_id": None,
            "final_product_qty": 0,
            "materials_tree": [],
            "materials": [],
            "direct_materials": [],
            "materials_by_group": {},
            "market_group_map": {},
            "recipe_map": {},
            "craft_cycles_summary": {},
            "blueprint_configs_grouped": [],
            "production_time_map": {},
            "craft_character_advisor": {"characters": [], "items": {}, "summary": {}},
            "structure_planner": {
                "items": [],
                "structures": [],
                "summary": {"has_structures": False},
            },
            "final_outputs": [],
            "page": {
                "blueprint_configs": [],
                "craft_cycles_summary_static": {},
                "main_bp_info": {},
                "workspace_timing": build_workspace_timing(),
            },
        }

    selected_items, fit_group_multipliers = apply_project_output_quantities(
        project,
        selected_items,
        saved_runs=saved_runs,
        target_runs=target_runs,
        final_quantity_overrides=final_quantity_overrides,
    )
    if is_eft_project or final_quantity_overrides:
        workspace_state["runs"] = 1
        target_runs = 1

    blueprint_product_cache: dict[int, dict[str, object] | None] = {}
    blueprint_recipe_cache: dict[tuple[int, int], dict[str, object]] = {}
    blueprint_material_rows_cache: dict[int, list[tuple[int, str, int]]] = {}
    product_blueprint_cache: dict[int, int | None] = {}
    type_meta_cache: dict[int, tuple[int | None, int | None]] = {}
    type_name_cache_started_at = perf_counter()
    type_name_cache = _resolve_type_names(
        [
            value
            for item in selected_items
            for value in (item.type_id, item.blueprint_type_id)
            if value
        ]
    )
    record_timing_step("type-names", "Resolve type names", type_name_cache_started_at)
    market_group_cache: dict[int, dict[str, object]] = {}
    recipe_map: dict[int, dict[str, object]] = {}

    def get_type_meta(type_id: int) -> tuple[int | None, int | None]:
        numeric_type_id = int(type_id or 0)
        if numeric_type_id <= 0:
            return (None, None)
        if numeric_type_id in type_meta_cache:
            return type_meta_cache[numeric_type_id]

        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT t.meta_group_id_raw, g.category_id
                FROM eve_sde_itemtype t
                LEFT JOIN eve_sde_itemgroup g ON t.group_id = g.id
                WHERE t.id = %s AND COALESCE(t.published, 0) = 1
                LIMIT 1
                """,
                [numeric_type_id],
            )
            row = cursor.fetchone()

        type_meta_cache[numeric_type_id] = (
            int(row[0]) if row and row[0] is not None else None,
            int(row[1]) if row and row[1] is not None else None,
        )
        return type_meta_cache[numeric_type_id]

    def get_market_group_info(type_id: int) -> dict[str, object]:
        numeric_type_id = int(type_id or 0)
        if numeric_type_id <= 0:
            return {"group_name": "", "group_id": None}
        if numeric_type_id in market_group_cache:
            return market_group_cache[numeric_type_id]

        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT COALESCE(g.name, ''), g.id
                FROM eve_sde_itemtype t
                LEFT JOIN eve_sde_itemgroup g ON t.group_id = g.id
                WHERE t.id = %s AND COALESCE(t.published, 0) = 1
                LIMIT 1
                """,
                [numeric_type_id],
            )
            row = cursor.fetchone()

        market_group_cache[numeric_type_id] = {
            "group_name": str(row[0] or "") if row else "",
            "group_id": int(row[1]) if row and row[1] is not None else None,
        }
        return market_group_cache[numeric_type_id]

    def get_blueprint_product_row(blueprint_type_id: int) -> dict[str, object] | None:
        numeric_blueprint_type_id = int(blueprint_type_id or 0)
        if numeric_blueprint_type_id <= 0:
            return None
        if numeric_blueprint_type_id in blueprint_product_cache:
            return blueprint_product_cache[numeric_blueprint_type_id]

        item_type_name_expr = _sde_name_expression("eve_sde_itemtype", alias="t")
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT
                    p.item_type_id,
                    {item_type_name_expr},
                    p.quantity,
                    activity.activity,
                    COALESCE(g.name, ''),
                    g.id
                FROM eve_sde_blueprintactivityproduct p
                JOIN eve_sde_blueprintactivity activity ON activity.id = p.blueprint_activity_id
                                JOIN eve_sde_itemtype t ON t.id = p.item_type_id
                                JOIN eve_sde_itemtype blueprint_t ON blueprint_t.id = activity.blueprint_item_type_id
                LEFT JOIN eve_sde_itemgroup g ON t.group_id = g.id
                                WHERE activity.blueprint_item_type_id = %s
                                    AND activity.activity IN ('manufacturing', 'reaction')
                                    AND COALESCE(t.published, 0) = 1
                                    AND COALESCE(blueprint_t.published, 0) = 1
                ORDER BY CASE activity.activity WHEN 'manufacturing' THEN 0 WHEN 'reaction' THEN 1 ELSE 99 END
                LIMIT 1
                """,
                [numeric_blueprint_type_id],
            )
            row = cursor.fetchone()

        blueprint_product_cache[numeric_blueprint_type_id] = (
            {
                "product_type_id": int(row[0]),
                "product_type_name": str(row[1] or ""),
                "produced_per_cycle": int(row[2] or 1),
                "activity_id": _sde_activity_id(row[3]),
                "group_name": str(row[4] or ""),
                "group_id": int(row[5]) if row[5] is not None else None,
            }
            if row
            else None
        )
        return blueprint_product_cache[numeric_blueprint_type_id]

    def get_blueprint_for_product(product_type_id: int) -> int | None:
        numeric_product_type_id = int(product_type_id or 0)
        if numeric_product_type_id <= 0:
            return None
        if numeric_product_type_id in product_blueprint_cache:
            return product_blueprint_cache[numeric_product_type_id]

        product_blueprint_cache[numeric_product_type_id] = (
            _resolve_preferred_blueprint_for_product(numeric_product_type_id)
        )
        return product_blueprint_cache[numeric_product_type_id]

    def material_efficiency_applies(
        blueprint_type_id: int,
        material_type_id: int,
    ) -> bool:
        blueprint_product = get_blueprint_product_row(blueprint_type_id)
        if not blueprint_product:
            return True

        parent_meta_group_id, parent_category_id = get_type_meta(
            int(blueprint_product["product_type_id"])
        )
        material_meta_group_id, material_category_id = get_type_meta(material_type_id)
        return not is_base_item_material_efficiency_exempt(
            parent_meta_group_id,
            parent_category_id,
            material_meta_group_id,
            material_category_id,
        )

    def build_recipe_entry(
        blueprint_type_id: int,
        blueprint_me: int = 0,
    ) -> dict[str, object]:
        cache_key = (int(blueprint_type_id), int(blueprint_me or 0))
        if cache_key in blueprint_recipe_cache:
            return blueprint_recipe_cache[cache_key]

        product_row = get_blueprint_product_row(blueprint_type_id) or {}
        produced_per_cycle = int(product_row.get("produced_per_cycle") or 1)
        adjusted_inputs = []
        me0_inputs = []

        # Use pre-cached material rows instead of making individual queries
        for (
            material_type_id,
            _material_name,
            base_quantity,
        ) in get_blueprint_material_rows(blueprint_type_id):
            raw_qty = int(base_quantity or 0)
            if raw_qty <= 0:
                continue
            adjusted_qty = ceil(raw_qty * (100 - int(blueprint_me or 0)) / 100)
            if adjusted_qty > 0:
                adjusted_inputs.append(
                    {
                        "type_id": int(material_type_id),
                        "quantity": int(adjusted_qty),
                    }
                )
            me0_inputs.append(
                {"type_id": int(material_type_id), "quantity": int(raw_qty)}
            )

        blueprint_recipe_cache[cache_key] = {
            "produced_per_cycle": produced_per_cycle,
            "inputs_per_cycle": adjusted_inputs,
            "inputs_per_cycle_me0": me0_inputs,
        }
        return blueprint_recipe_cache[cache_key]

    def get_blueprint_material_rows(
        blueprint_type_id: int,
    ) -> list[tuple[int, str, int]]:
        numeric_blueprint_type_id = int(blueprint_type_id or 0)
        if numeric_blueprint_type_id <= 0:
            return []
        if numeric_blueprint_type_id in blueprint_material_rows_cache:
            return blueprint_material_rows_cache[numeric_blueprint_type_id]

        item_type_name_expr = _sde_name_expression("eve_sde_itemtype", alias="t")
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT m.item_type_id, {item_type_name_expr}, m.quantity
                FROM eve_sde_blueprintactivitymaterial m
                JOIN eve_sde_blueprintactivity activity ON activity.id = m.blueprint_activity_id
                JOIN eve_sde_itemtype t ON t.id = m.item_type_id
                                WHERE activity.blueprint_item_type_id = %s
                                    AND activity.activity IN ('manufacturing', 'reaction')
                                    AND COALESCE(t.published, 0) = 1
                """,
                [numeric_blueprint_type_id],
            )
            rows = [
                (
                    int(material_type_id),
                    str(material_name or ""),
                    int(base_quantity or 0),
                )
                for material_type_id, material_name, base_quantity in cursor.fetchall()
            ]

        blueprint_material_rows_cache[numeric_blueprint_type_id] = rows
        return rows

    def prefill_blueprint_product_cache(blueprint_type_ids: set[int]) -> None:
        """Batch-fetch all blueprint products to avoid N+1 queries."""
        if not blueprint_type_ids:
            return
        blueprint_ids_list = list(blueprint_type_ids)
        item_type_name_expr = _sde_name_expression("eve_sde_itemtype", alias="t")
        placeholders = ", ".join(["%s"] * len(blueprint_ids_list))
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT
                    activity.blueprint_item_type_id,
                    p.item_type_id,
                    {item_type_name_expr},
                    p.quantity,
                    activity.activity,
                    COALESCE(g.name, ''),
                    g.id
                FROM eve_sde_blueprintactivityproduct p
                JOIN eve_sde_blueprintactivity activity ON activity.id = p.blueprint_activity_id
                JOIN eve_sde_itemtype t ON t.id = p.item_type_id
                JOIN eve_sde_itemtype blueprint_t ON blueprint_t.id = activity.blueprint_item_type_id
                LEFT JOIN eve_sde_itemgroup g ON t.group_id = g.id
                WHERE activity.blueprint_item_type_id IN ({placeholders})
                    AND activity.activity IN ('manufacturing', 'reaction')
                    AND COALESCE(t.published, 0) = 1
                    AND COALESCE(blueprint_t.published, 0) = 1
                ORDER BY activity.blueprint_item_type_id,
                    CASE activity.activity WHEN 'manufacturing' THEN 0 WHEN 'reaction' THEN 1 ELSE 99 END
                """,
                blueprint_ids_list,
            )
            for row in cursor.fetchall():
                blueprint_type_id = int(row[0])
                if blueprint_type_id not in blueprint_product_cache:
                    blueprint_product_cache[blueprint_type_id] = {
                        "product_type_id": int(row[1]),
                        "product_type_name": str(row[2] or ""),
                        "produced_per_cycle": int(row[3] or 1),
                        "activity_id": _sde_activity_id(row[4]),
                        "group_name": str(row[5] or ""),
                        "group_id": int(row[6]) if row[6] is not None else None,
                    }

    def prefill_blueprint_material_cache(blueprint_type_ids: set[int]) -> None:
        """Batch-fetch all blueprint materials to avoid N+1 queries."""
        if not blueprint_type_ids:
            return
        blueprint_ids_list = list(blueprint_type_ids)
        item_type_name_expr = _sde_name_expression("eve_sde_itemtype", alias="t")
        placeholders = ", ".join(["%s"] * len(blueprint_ids_list))
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT
                    activity.blueprint_item_type_id,
                    m.item_type_id,
                    {item_type_name_expr},
                    m.quantity
                FROM eve_sde_blueprintactivitymaterial m
                JOIN eve_sde_blueprintactivity activity ON activity.id = m.blueprint_activity_id
                JOIN eve_sde_itemtype t ON t.id = m.item_type_id
                WHERE activity.blueprint_item_type_id IN ({placeholders})
                    AND activity.activity IN ('manufacturing', 'reaction')
                    AND COALESCE(t.published, 0) = 1
                """,
                blueprint_ids_list,
            )
            material_rows_by_bp: dict[int, list[tuple[int, str, int]]] = {}
            for (
                blueprint_type_id,
                material_type_id,
                material_name,
                base_quantity,
            ) in cursor.fetchall():
                bp_id = int(blueprint_type_id)
                if bp_id not in material_rows_by_bp:
                    material_rows_by_bp[bp_id] = []
                material_rows_by_bp[bp_id].append(
                    (
                        int(material_type_id),
                        str(material_name or ""),
                        int(base_quantity or 0),
                    )
                )
            for bp_id, rows in material_rows_by_bp.items():
                blueprint_material_rows_cache[bp_id] = rows

    def prefill_market_group_cache(type_ids: set[int]) -> None:
        """Batch-fetch all market group info to avoid N+1 queries."""
        if not type_ids:
            return
        type_ids_list = list(type_ids)
        placeholders = ", ".join(["%s"] * len(type_ids_list))
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT
                    t.id,
                    COALESCE(g.name, ''),
                    g.id
                FROM eve_sde_itemtype t
                LEFT JOIN eve_sde_itemgroup g ON t.group_id = g.id
                WHERE t.id IN ({placeholders})
                """,
                type_ids_list,
            )
            for type_id, group_name, group_id in cursor.fetchall():
                type_id_int = int(type_id)
                if type_id_int not in market_group_cache:
                    market_group_cache[type_id_int] = {
                        "group_name": str(group_name or ""),
                        "group_id": int(group_id) if group_id is not None else None,
                    }

    def prefill_type_meta_cache(type_ids: set[int]) -> None:
        """Batch-fetch all type metadata to avoid N+1 queries."""
        if not type_ids:
            return
        type_ids_list = list(type_ids)
        placeholders = ", ".join(["%s"] * len(type_ids_list))
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT
                    t.id,
                    t.meta_group_id_raw,
                    g.category_id
                FROM eve_sde_itemtype t
                LEFT JOIN eve_sde_itemgroup g ON t.group_id = g.id
                WHERE t.id IN ({placeholders}) AND COALESCE(t.published, 0) = 1
                """,
                type_ids_list,
            )
            for type_id, meta_group_id, category_id in cursor.fetchall():
                type_id_int = int(type_id)
                if type_id_int not in type_meta_cache:
                    type_meta_cache[type_id_int] = (
                        int(meta_group_id) if meta_group_id is not None else None,
                        int(category_id) if category_id is not None else None,
                    )

    def collect_project_blueprint_type_ids() -> set[int]:
        """
        Collect blueprint type IDs in phases to minimize N+1 queries:
        1. Fast recursive pass collecting all IDs (using get_blueprint_material_rows which triggers individual queries)
        2. Pre-fill ALL caches at once
        3. Continue using cached data
        """
        blueprint_type_ids: set[int] = set()

        def collect_output_blueprints(
            *,
            type_id: int | None,
            blueprint_type_id: int | None,
            seen: set[int] | None = None,
        ) -> None:
            numeric_type_id = int(type_id or 0) if type_id else None
            numeric_blueprint_type_id = (
                int(blueprint_type_id or 0) if blueprint_type_id else 0
            )
            if numeric_blueprint_type_id > 0 and not get_blueprint_product_row(
                numeric_blueprint_type_id
            ):
                normalized_blueprint_type_id = get_blueprint_for_product(
                    numeric_type_id or numeric_blueprint_type_id
                )
                if normalized_blueprint_type_id:
                    numeric_blueprint_type_id = int(normalized_blueprint_type_id)
            if numeric_blueprint_type_id <= 0:
                return

            current_seen = set(seen or set())
            if numeric_blueprint_type_id in current_seen:
                return
            current_seen.add(numeric_blueprint_type_id)
            blueprint_type_ids.add(numeric_blueprint_type_id)

            product_row = get_blueprint_product_row(numeric_blueprint_type_id) or {}
            resolved_product_type_id = int(
                numeric_type_id or product_row.get("product_type_id") or 0
            )
            _remember_project_blueprint_for_product(
                product_blueprint_cache,
                resolved_product_type_id,
                numeric_blueprint_type_id,
            )

            for (
                material_type_id,
                _material_name,
                _base_quantity,
            ) in get_blueprint_material_rows(numeric_blueprint_type_id):
                child_blueprint_type_id = get_blueprint_for_product(material_type_id)
                collect_output_blueprints(
                    type_id=material_type_id,
                    blueprint_type_id=child_blueprint_type_id,
                    seen=current_seen,
                )

        for item in selected_items:
            collect_output_blueprints(
                type_id=item.type_id,
                blueprint_type_id=item.blueprint_type_id,
            )

        # Now that we've collected all blueprint IDs, pre-fill caches for all of them
        # This ensures all subsequent get_blueprint_product_row() calls use cached data
        if blueprint_type_ids:
            prefill_blueprint_product_cache(blueprint_type_ids)
            prefill_blueprint_material_cache(blueprint_type_ids)

        return blueprint_type_ids

    blueprint_inventory_started_at = perf_counter()
    all_blueprint_type_ids = collect_project_blueprint_type_ids()

    # Prefill market group cache for all types in the project to avoid N+1 queries
    all_type_ids_for_cache: set[int] = set()
    for item in selected_items:
        if item.type_id:
            all_type_ids_for_cache.add(int(item.type_id))
    # Also add product types from all blueprints
    for bp_type_id in all_blueprint_type_ids:
        product_row = get_blueprint_product_row(bp_type_id) or {}
        if product_row.get("product_type_id"):
            all_type_ids_for_cache.add(int(product_row["product_type_id"]))
    # Also add all material types from all blueprints
    for material_rows in blueprint_material_rows_cache.values():
        for material_type_id, _name, _qty in material_rows:
            all_type_ids_for_cache.add(int(material_type_id))

    # Prefill market group and type meta caches
    if all_type_ids_for_cache:
        prefill_market_group_cache(all_type_ids_for_cache)
        prefill_type_meta_cache(all_type_ids_for_cache)

    owned_blueprint_inventory_map = _resolve_user_blueprint_inventory(
        user=project.user,
        blueprint_type_ids=all_blueprint_type_ids,
        include_corp=use_corp_blueprints,
        viewable_corporation_ids=viewable_corporation_ids,
    )
    record_timing_step(
        "blueprint-inventory",
        "Resolve owned blueprint inventory",
        blueprint_inventory_started_at,
    )

    def build_project_output_node(
        *,
        type_id: int | None,
        type_name: str,
        quantity_needed: int,
        blueprint_type_id: int | None,
        source_item: ProductionProjectItem,
        seen: set[int] | None = None,
    ) -> dict[str, object]:
        numeric_quantity = max(1, int(quantity_needed or 1))
        numeric_type_id = int(type_id or 0) if type_id else None
        numeric_blueprint_type_id = (
            int(blueprint_type_id or 0) if blueprint_type_id else 0
        )
        sde_type_name = str(type_name_cache.get(numeric_type_id or 0) or "").strip()
        display_type_name = sde_type_name or str(type_name or "").strip()
        if numeric_blueprint_type_id > 0 and not get_blueprint_product_row(
            numeric_blueprint_type_id
        ):
            normalized_blueprint_type_id = get_blueprint_for_product(
                numeric_type_id or numeric_blueprint_type_id
            )
            if normalized_blueprint_type_id:
                numeric_blueprint_type_id = int(normalized_blueprint_type_id)
        market_group = get_market_group_info(numeric_type_id or 0)

        if not numeric_blueprint_type_id:
            return {
                "type_id": numeric_type_id,
                "type_name": display_type_name,
                "quantity": numeric_quantity,
                "cycles": None,
                "produced_per_cycle": None,
                "total_produced": None,
                "surplus": None,
                "market_group": market_group["group_name"],
                "market_group_id": market_group["group_id"],
                "project_inclusion_mode": source_item.inclusion_mode,
                "sub_materials": [],
            }
        current_seen = set(seen or set())
        if numeric_blueprint_type_id in current_seen:
            logger.warning(
                "Stopping recursive craft project expansion for blueprint %s to avoid cycle.",
                numeric_blueprint_type_id,
            )
            return {
                "type_id": numeric_type_id,
                "type_name": display_type_name,
                "quantity": numeric_quantity,
                "cycles": 0,
                "produced_per_cycle": 0,
                "total_produced": 0,
                "surplus": 0,
                "market_group": market_group["group_name"],
                "market_group_id": market_group["group_id"],
                "project_inclusion_mode": source_item.inclusion_mode,
                "sub_materials": [],
            }

        current_seen.add(numeric_blueprint_type_id)
        product_row = get_blueprint_product_row(numeric_blueprint_type_id) or {}
        product_type_id_from_row = int(product_row.get("product_type_id") or 0)
        # Legacy and manual-list projects can store the *blueprint* type_id as
        # the project item's type_id (e.g. when only the BPO matched the
        # manual name). When the caller passes a type_id that is actually the
        # blueprint itself, fall back to the product row's product_type_id so
        # downstream pricing, recipe and market-group lookups target the
        # manufactured item instead of the BPO (which has no market data).
        if (
            product_type_id_from_row
            and numeric_type_id
            and numeric_type_id == numeric_blueprint_type_id
        ):
            numeric_type_id = product_type_id_from_row
            market_group = get_market_group_info(numeric_type_id)
            sde_type_name = str(type_name_cache.get(numeric_type_id or 0) or "").strip()
            display_type_name = sde_type_name or str(type_name or "").strip()
        resolved_product_type_id = int(numeric_type_id or product_type_id_from_row or 0)
        resolved_product_type_name = str(
            product_row.get("product_type_name")
            or type_name_cache.get(resolved_product_type_id)
            or display_type_name
            or ""
        )
        _remember_project_blueprint_for_product(
            product_blueprint_cache,
            resolved_product_type_id,
            numeric_blueprint_type_id,
        )
        produced_per_cycle = max(1, int(product_row.get("produced_per_cycle") or 1))
        cycles = max(1, ceil(numeric_quantity / produced_per_cycle))
        total_produced = cycles * produced_per_cycle
        surplus = max(0, total_produced - numeric_quantity)
        blueprint_efficiency = get_effective_blueprint_efficiency(
            numeric_blueprint_type_id
        )
        blueprint_me = int(blueprint_efficiency.get("me") or 0)

        recipe_map.setdefault(
            int(numeric_type_id or product_row.get("product_type_id") or 0),
            build_recipe_entry(numeric_blueprint_type_id, blueprint_me),
        )

        children: list[dict[str, object]] = []
        material_rows = get_blueprint_material_rows(numeric_blueprint_type_id)
        for material_type_id, material_name, base_quantity in material_rows:
            material_type_id = int(material_type_id)
            apply_material_efficiency = material_efficiency_applies(
                numeric_blueprint_type_id,
                material_type_id,
            )
            child_quantity = compute_job_material_quantity(
                base_quantity,
                cycles,
                blueprint_me,
                apply_material_efficiency=apply_material_efficiency,
            )
            child_blueprint_type_id = get_blueprint_for_product(material_type_id)
            child_item = copy(source_item)
            child_item.inclusion_mode = (
                source_item.inclusion_mode
                if child_blueprint_type_id
                else ProductionProjectItem.InclusionMode.BUY
            )
            child_node = build_project_output_node(
                type_id=material_type_id,
                type_name=str(
                    material_name
                    or type_name_cache.get(material_type_id)
                    or material_type_id
                ),
                quantity_needed=child_quantity,
                blueprint_type_id=child_blueprint_type_id,
                source_item=child_item,
                seen=current_seen,
            )
            child_node["material_bonus_applicable"] = apply_material_efficiency
            child_node["base_quantity_per_run"] = int(base_quantity or 0)
            child_node["job_runs"] = cycles
            child_node["blueprint_material_efficiency"] = blueprint_me
            children.append(child_node)

        return {
            "type_id": resolved_product_type_id,
            "type_name": resolved_product_type_name,
            "quantity": numeric_quantity,
            "cycles": cycles,
            "produced_per_cycle": produced_per_cycle,
            "total_produced": total_produced,
            "surplus": surplus,
            "blueprint_type_id": numeric_blueprint_type_id,
            "market_group": market_group["group_name"]
            or str(product_row.get("group_name") or ""),
            "market_group_id": (
                market_group["group_id"]
                if market_group["group_id"] is not None
                else product_row.get("group_id")
            ),
            "project_inclusion_mode": source_item.inclusion_mode,
            "sub_materials": children,
        }

    root_nodes_started_at = perf_counter()
    root_nodes = [
        build_project_output_node(
            type_id=item.type_id,
            type_name=item.type_name,
            quantity_needed=item.quantity_requested,
            blueprint_type_id=item.blueprint_type_id,
            source_item=item,
        )
        for item in selected_items
    ]
    selected_item_root_pairs = list(zip(selected_items, root_nodes))

    eft_editable_final_outputs: list[dict[str, object]] | None = None
    if is_eft_project and selected_item_root_pairs:
        grouped_pairs: dict[
            str, list[tuple[ProductionProjectItem, dict[str, object]]]
        ] = {}
        for pair_index, (item, root_node) in enumerate(selected_item_root_pairs):
            metadata = item.metadata if isinstance(item.metadata, dict) else {}
            fit_group = str(metadata.get("fit_group") or f"eft_fit_{pair_index}")
            grouped_pairs.setdefault(fit_group, []).append((item, root_node))

        grouped_root_nodes: list[dict[str, object]] = []
        eft_editable_final_outputs = []
        for _group_index, (fit_group, pairs) in enumerate(grouped_pairs.items()):
            group_multiplier = max(
                1,
                int(fit_group_multipliers.get(fit_group) or 1),
            )
            hull_pair = next(
                (
                    pair
                    for pair in pairs
                    if isinstance(pair[0].metadata, dict)
                    and pair[0].metadata.get("is_fit_hull")
                ),
                None,
            )
            fit_metadata = (
                hull_pair[0].metadata
                if hull_pair is not None and isinstance(hull_pair[0].metadata, dict)
                else (
                    pairs[0][0].metadata
                    if isinstance(pairs[0][0].metadata, dict)
                    else {}
                )
            )
            fit_label = str(
                fit_metadata.get("fit_display_name")
                or fit_metadata.get("fit_hull_name")
                or "Project quantity"
            )
            grouped_root_nodes.append(
                {
                    "type_id": (
                        int(hull_pair[0].type_id or 0)
                        if hull_pair is not None
                        else None
                    ),
                    "type_name": fit_label,
                    "quantity": group_multiplier,
                    "cycles": group_multiplier,
                    "produced_per_cycle": 1,
                    "total_produced": group_multiplier,
                    "surplus": 0,
                    "blueprint_type_id": None,
                    "market_group": "",
                    "market_group_id": None,
                    "project_inclusion_mode": ProductionProjectItem.InclusionMode.PRODUCE,
                    "sub_materials": [node for _item, node in pairs],
                    "is_synthetic_final_output": True,
                }
            )
            eft_editable_final_outputs.append(
                {
                    "type_id": (
                        int(hull_pair[0].type_id or 0)
                        if hull_pair is not None
                        else None
                    ),
                    "type_name": fit_label,
                    "quantity": group_multiplier,
                    "is_craftable": True,
                    "blueprint_type_id": None,
                    "inclusion_mode": ProductionProjectItem.InclusionMode.PRODUCE,
                    "category_key": "project_quantity",
                    "category_label": fit_label,
                    "is_synthetic": True,
                }
            )

        root_nodes = grouped_root_nodes
    record_timing_step("materials-tree", "Build materials tree", root_nodes_started_at)

    cycle_summary: dict[int, dict[str, object]] = {}
    all_type_ids: set[int] = set()

    def register_node(node: dict[str, object]) -> None:
        type_id = int(node.get("type_id") or 0) if node.get("type_id") else 0
        if type_id > 0:
            all_type_ids.add(type_id)
        blueprint_type_id = int(node.get("blueprint_type_id") or 0)
        if blueprint_type_id > 0:
            type_name = str(node.get("type_name") or type_name_cache.get(type_id) or "")
            group_name = str(node.get("market_group") or "")
            entry = cycle_summary.setdefault(
                type_id,
                {
                    "type_id": type_id,
                    "type_name": type_name,
                    "market_group": group_name,
                    "total_needed": 0,
                    "produced_per_cycle": max(
                        1, int(node.get("produced_per_cycle") or 1)
                    ),
                },
            )
            entry["total_needed"] = int(entry.get("total_needed") or 0) + int(
                node.get("quantity") or 0
            )
        for child in node.get("sub_materials", []):
            register_node(child)

    cycle_summary_started_at = perf_counter()
    for node in root_nodes:
        register_node(node)

    for type_id, entry in cycle_summary.items():
        produced_per_cycle = max(1, int(entry.get("produced_per_cycle") or 1))
        total_needed = max(0, int(entry.get("total_needed") or 0))
        cycles = ceil(total_needed / produced_per_cycle) if total_needed > 0 else 0
        total_produced = produced_per_cycle * cycles
        entry["cycles"] = cycles
        entry["total_produced"] = total_produced
        entry["surplus"] = max(0, total_produced - total_needed)
    record_timing_step(
        "cycle-summary", "Aggregate production cycles", cycle_summary_started_at
    )

    market_groups_started_at = perf_counter()
    market_group_map = _resolve_market_groups(all_type_ids)
    for type_id, entry in cycle_summary.items():
        if not entry.get("market_group"):
            info = (
                market_group_map.get(type_id)
                or market_group_map.get(str(type_id))
                or {}
            )
            entry["market_group"] = info.get("group_name") or ""
    record_timing_step(
        "market-groups", "Resolve market groups", market_groups_started_at
    )

    missing_blueprint_name_ids = sorted(
        {
            int(blueprint_type_id)
            for blueprint_type_id in product_blueprint_cache.values()
            if int(blueprint_type_id or 0) > 0
            and int(blueprint_type_id) not in type_name_cache
        }
    )
    if missing_blueprint_name_ids:
        missing_blueprint_names_started_at = perf_counter()
        type_name_cache.update(_resolve_type_names(missing_blueprint_name_ids))
        record_timing_step(
            "blueprint-names",
            "Resolve missing blueprint names",
            missing_blueprint_names_started_at,
        )

    production_time_started_at = perf_counter()
    production_time_map = build_craft_time_map(
        recipe_map=recipe_map,
        product_type_id=None,
        product_type_name="",
        product_output_per_cycle=0,
        root_blueprint_type_id=None,
    )
    record_timing_step(
        "production-times", "Build production time map", production_time_started_at
    )

    character_advisor_started_at = perf_counter()
    craft_character_advisor = build_craft_character_advisor(
        user=project.user,
        production_time_map=production_time_map,
        skill_cache_ttl=skill_cache_ttl,
    )
    record_timing_step(
        "character-advisor", "Build character advisor", character_advisor_started_at
    )

    market_fee_profiles_started_at = perf_counter()
    market_fee_profiles = build_craft_market_fee_profiles(project.user)
    record_timing_step(
        "market-fee-profiles",
        "Build market fee profiles",
        market_fee_profiles_started_at,
    )

    structure_planner_started_at = perf_counter()
    registry_signature = get_project_structure_planner_signature(project.user)
    structure_planner = build_craft_structure_planner(
        user=project.user,
        product_type_id=None,
        product_type_name="",
        product_output_per_cycle=0,
        craft_cycles_summary=cycle_summary,
        include_all_options=include_full_structure_options,
        selected_structure_assignments=_extract_workspace_structure_assignments(
            workspace_state
        ),
        favorite_structure_ids=favorite_structure_ids,
    )
    record_timing_step(
        "structure-planner", "Build structure planner", structure_planner_started_at
    )

    blueprint_configs_started_at = perf_counter()
    blueprint_configs, blueprint_configs_grouped = (
        _build_project_blueprint_configs_grouped(
            user=project.user,
            cycle_summary=cycle_summary,
            product_blueprint_cache=product_blueprint_cache,
            overrides=overrides,
            type_name_cache=type_name_cache,
            market_group_map=market_group_map,
            user_bp_map=owned_blueprint_inventory_map,
        )
    )
    record_timing_step(
        "blueprint-configs", "Build blueprint configs", blueprint_configs_started_at
    )

    final_outputs = []
    for item, root_node in selected_item_root_pairs:
        resolved_type_id = int(root_node.get("type_id") or item.type_id or 0) or None
        resolved_type_name = str(root_node.get("type_name") or item.type_name or "")
        final_outputs.append(
            {
                "type_id": resolved_type_id,
                "type_name": resolved_type_name,
                "quantity": item.quantity_requested,
                "is_craftable": item.is_craftable,
                "blueprint_type_id": item.blueprint_type_id,
                "inclusion_mode": item.inclusion_mode,
                "category_key": item.category_key,
                "category_label": item.category_label,
            }
        )

    editable_final_outputs = list(final_outputs)
    if is_eft_project and eft_editable_final_outputs is not None:
        editable_final_outputs = eft_editable_final_outputs

    main_blueprint_info = {}
    root_blueprint_type_id = 0
    root_product_type_id = 0
    root_product_output_per_cycle = 0
    root_final_product_qty = 0
    num_runs = max(1, int(workspace_state.get("runs") or target_runs or 1))
    main_me = 0
    main_te = 0
    direct_materials = []
    materials_by_group = {}

    if len(selected_items) == 1 and root_nodes:
        root_item = selected_items[0]
        root_node = root_nodes[0]
        root_blueprint_type_id = int(
            root_node.get("blueprint_type_id")
            or root_item.blueprint_type_id
            or workspace_state.get("blueprint_type_id")
            or 0
        )
        root_product_type_id = int(root_node.get("type_id") or root_item.type_id or 0)
        root_product_output_per_cycle = max(
            0,
            int(
                root_node.get("produced_per_cycle")
                or _get_blueprint_output_quantity(root_blueprint_type_id)
                or 0
            ),
        )
        root_final_product_qty = max(
            0,
            int(root_item.quantity_requested or root_node.get("quantity") or 0),
        )
        # Set main_me/te from root blueprint for all project types
        root_efficiency = get_effective_blueprint_efficiency(root_blueprint_type_id)
        main_me = int(root_efficiency.get("me") or 0)
        main_te = int(root_efficiency.get("te") or 0)

    if is_eft_project:
        root_final_product_qty = sum(
            max(1, int(output.get("quantity") or 0))
            for output in editable_final_outputs
        )

        # For EFT projects, recalculate main_me/te from root efficiency if needed
        # (overrides any manual project values)
        root_efficiency = get_effective_blueprint_efficiency(root_blueprint_type_id)
        main_me = int(root_efficiency.get("me") or 0)
        main_te = int(root_efficiency.get("te") or 0)

        root_children = (
            root_node.get("sub_materials")
            if isinstance(root_node.get("sub_materials"), list)
            else []
        )
        direct_materials = [
            {
                "type_id": int(child.get("type_id") or 0),
                "type_name": str(child.get("type_name") or ""),
                "quantity": max(0, int(child.get("quantity") or 0)),
            }
            for child in root_children
            if int(child.get("type_id") or 0) > 0
        ]
        for material in direct_materials:
            material_type_id = int(material["type_id"])
            group_info = (
                market_group_map.get(material_type_id)
                or market_group_map.get(str(material_type_id))
                or {}
            )
            group_id = group_info.get("group_id")
            group_name = str(group_info.get("group_name") or "Other materials")
            group_key = str(group_id if group_id is not None else group_name)
            group_entry = materials_by_group.setdefault(
                group_key,
                {
                    "group_id": group_id,
                    "group_name": group_name,
                    "items": [],
                },
            )
            group_entry["items"].append(material)

        matching_blueprint_config = next(
            (
                blueprint
                for blueprint in blueprint_configs
                if int(blueprint.get("type_id") or 0) == root_blueprint_type_id
            ),
            None,
        )
        if matching_blueprint_config:
            main_blueprint_info = {
                "type_id": root_blueprint_type_id,
                "product_type_id": int(
                    matching_blueprint_config.get("product_type_id")
                    or root_product_type_id
                    or 0
                ),
                "material_efficiency": int(
                    matching_blueprint_config.get("material_efficiency") or main_me or 0
                ),
                "time_efficiency": int(
                    matching_blueprint_config.get("time_efficiency") or main_te or 0
                ),
                "user_material_efficiency": matching_blueprint_config.get(
                    "user_material_efficiency"
                ),
                "user_time_efficiency": matching_blueprint_config.get(
                    "user_time_efficiency"
                ),
                "is_owned": bool(matching_blueprint_config.get("user_owns", False)),
                "user_owns": bool(matching_blueprint_config.get("user_owns", False)),
                "is_copy": bool(matching_blueprint_config.get("is_copy", False)),
                "runs_available": matching_blueprint_config.get("runs_available"),
            }

    return {
        "type_id": root_blueprint_type_id,
        "bp_type_id": root_blueprint_type_id,
        "project_id": project.id,
        "project_ref": project.project_ref,
        "name": project.name,
        "project_status": project.status,
        "source_kind": project.source_kind,
        "workspace_state": workspace_state,
        "cache_version": PROJECT_WORKSPACE_PAYLOAD_CACHE_VERSION,
        "calculation_parameters": get_craft_calculation_parameters(),
        "industry_rules_version": INDUSTRY_RULES_VERSION,
        "industry_calculation_version": get_industry_calculation_cache_token(),
        "structure_planner_signature": registry_signature,
        PROJECT_WORKSPACE_CORP_AUTHORIZATION_FINGERPRINT_KEY: sorted(
            viewable_corporation_ids
        ),
        "product_type_id": root_product_type_id or None,
        "output_qty_per_run": root_product_output_per_cycle,
        "product_output_per_cycle": root_product_output_per_cycle,
        "final_product_qty": root_final_product_qty,
        "num_runs": num_runs,
        "me": main_me,
        "te": main_te,
        "materials_tree": root_nodes,
        "materials": direct_materials,
        "direct_materials": direct_materials,
        "materials_by_group": materials_by_group,
        "market_group_map": market_group_map,
        "recipe_map": recipe_map,
        "craft_cycles_summary": cycle_summary,
        "blueprint_configs_grouped": blueprint_configs_grouped,
        "production_time_map": production_time_map,
        "craft_character_advisor": craft_character_advisor,
        "market_fee_profiles": market_fee_profiles,
        "structure_planner": structure_planner,
        "final_outputs": final_outputs,
        "editable_final_outputs": editable_final_outputs,
        "page": {
            "blueprint_configs": [
                {
                    "type_id": blueprint.get("type_id"),
                    "product_type_id": blueprint.get("product_type_id"),
                    "material_efficiency": blueprint.get("material_efficiency", 0),
                    "time_efficiency": blueprint.get("time_efficiency", 0),
                    "user_material_efficiency": blueprint.get(
                        "user_material_efficiency"
                    ),
                    "user_time_efficiency": blueprint.get("user_time_efficiency"),
                    "is_owned": blueprint.get("user_owns", False),
                    "user_owns": blueprint.get("user_owns", False),
                    "is_copy": blueprint.get("is_copy", False),
                    "runs_available": blueprint.get("runs_available"),
                    "shared_copies_available": bool(
                        blueprint.get("shared_copies_available", [])
                    ),
                }
                for blueprint in blueprint_configs
            ],
            "craft_cycles_summary_static": {
                str(type_id): {
                    "type_id": entry.get("type_id"),
                    "type_name": entry.get("type_name"),
                    "cycles": entry.get("cycles", 0),
                    "total_needed": entry.get("total_needed", 0),
                    "produced_per_cycle": entry.get("produced_per_cycle", 0),
                    "total_produced": entry.get("total_produced", 0),
                    "surplus": entry.get("surplus", 0),
                }
                for type_id, entry in cycle_summary.items()
            },
            "main_bp_info": main_blueprint_info,
            "workspace_timing": build_workspace_timing(),
        },
    }


def _parse_eft_project_import(raw_text: str) -> dict[str, object]:
    lines = [line.rstrip() for line in raw_text.split("\n")]
    header_indices = [
        index
        for index, line in enumerate(lines)
        if line.strip() and EFT_HEADER_RE.match(line.strip())
    ]
    if not header_indices:
        first_non_empty_index = next(
            (index for index, line in enumerate(lines) if line.strip()), None
        )
        if first_non_empty_index is None:
            return {"source_kind": "eft", "source_name": "", "entries": []}
        return _parse_manual_project_import(raw_text)

    entries: list[dict[str, object]] = []
    fit_source_names: list[str] = []

    for fit_index, header_index in enumerate(header_indices):
        header_line = lines[header_index].strip()
        header_match = EFT_HEADER_RE.match(header_line)
        if not header_match:
            continue

        hull_name = header_match.group("hull").strip()
        fit_name = header_match.group("fit_name").strip()
        fit_group = f"eft_fit_{fit_index}"
        fit_display_name = (
            f"{hull_name}, {fit_name}"
            if hull_name and fit_name
            else fit_name or hull_name
        )
        fit_metadata = {
            "fit_group": fit_group,
            "fit_index": fit_index,
            "fit_hull_name": hull_name,
            "fit_name": fit_name,
            "fit_display_name": fit_display_name,
        }

        entries.append(
            _build_entry(
                type_name=hull_name,
                quantity=1,
                category=HULL_CATEGORY,
                source_line=header_line,
                metadata={**fit_metadata, "is_fit_hull": True},
            )
        )

        next_header_index = (
            header_indices[fit_index + 1]
            if fit_index + 1 < len(header_indices)
            else len(lines)
        )
        grouped_lines = _split_non_empty_groups(
            lines[header_index + 1 : next_header_index]
        )
        section_index = 0
        for separator_size, group_lines in grouped_lines:
            # Two or more empty lines indicate bay sections in EFT exports.
            # When optional sections are missing, jump directly to drone bay.
            if separator_size >= 2 and section_index < EFT_DRONE_CATEGORY_INDEX:
                section_index = EFT_DRONE_CATEGORY_INDEX
            category = _get_eft_category(section_index)
            section_index += 1
            for raw_line in group_lines:
                parsed_line = _parse_line_item(raw_line)
                if not parsed_line:
                    continue
                entries.append(
                    _build_entry(
                        type_name=parsed_line["type_name"],
                        quantity=parsed_line["quantity"],
                        category=category,
                        source_line=raw_line,
                        metadata=fit_metadata,
                    )
                )

        if hull_name and fit_name:
            fit_source_names.append(f"{hull_name} // {fit_name}")
        else:
            fit_source_names.append(fit_name or hull_name)

    if not entries:
        return {"source_kind": "eft", "source_name": "", "entries": []}

    if len(fit_source_names) == 1:
        source_name = fit_source_names[0]
    elif fit_source_names:
        source_name = f"{fit_source_names[0]} + {len(fit_source_names) - 1} more fits"
    else:
        source_name = ""

    return {
        "source_kind": "eft",
        "source_name": source_name,
        "entries": entries,
    }


def _parse_manual_project_import(raw_text: str) -> dict[str, object]:
    entries: list[dict[str, object]] = []
    for raw_line in raw_text.splitlines():
        parsed_line = _parse_line_item(raw_line)
        if not parsed_line:
            continue
        entries.append(
            _build_entry(
                type_name=parsed_line["type_name"],
                quantity=parsed_line["quantity"],
                category=MANUAL_CATEGORY,
                source_line=raw_line,
            )
        )

    return {
        "source_kind": "manual",
        "source_name": "",
        "entries": entries,
    }


def _group_project_entries(
    entries: Sequence[dict[str, object]],
) -> list[dict[str, object]]:
    grouped: OrderedDict[str, dict[str, object]] = OrderedDict()
    for entry in sorted(
        entries,
        key=lambda row: (
            _coerce_category_order(row.get("category_order")),
            str(row.get("category_label") or ""),
            str(row.get("type_name") or ""),
        ),
    ):
        category_key = str(entry.get("category_key") or "other")
        category_label = str(entry.get("category_label") or "Other")
        if category_key not in grouped:
            grouped[category_key] = {
                "key": category_key,
                "label": category_label,
                "order": _coerce_category_order(entry.get("category_order")),
                "items": [],
            }
        grouped[category_key]["items"].append(entry)
    return list(grouped.values())


def _resolve_item_types_by_name(names: Sequence[str]) -> dict[str, dict[str, object]]:
    if not names:
        return {}

    placeholders = ", ".join(["%s"] * len(names))
    lower_names = [name.casefold() for name in names]
    query = f"""
                SELECT t.id, t.name, COALESCE(g.name, '')
        FROM eve_sde_itemtype t
        LEFT JOIN eve_sde_itemgroup g ON t.group_id = g.id
                WHERE LOWER(t.name) IN ({placeholders})
                    AND COALESCE(t.published, 0) = 1
    """

    resolved: dict[str, dict[str, object]] = {}
    with connection.cursor() as cursor:
        cursor.execute(query, lower_names)
        for type_id, type_name, group_name in cursor.fetchall():
            resolved[str(type_name).casefold()] = {
                "type_id": int(type_id),
                "type_name": str(type_name),
                "group_name": str(group_name or ""),
            }
    return resolved


def _resolve_blueprints_for_products(type_ids: Iterable[int]) -> dict[int, int]:
    type_id_list = [int(type_id) for type_id in type_ids if int(type_id or 0) > 0]
    if not type_id_list:
        return {}

    placeholders = ", ".join(["%s"] * len(type_id_list))
    query = f"""
        SELECT p.item_type_id, activity.blueprint_item_type_id, activity.activity
        FROM eve_sde_blueprintactivityproduct p
        JOIN eve_sde_blueprintactivity activity ON activity.id = p.blueprint_activity_id
        JOIN eve_sde_itemtype blueprint_t ON blueprint_t.id = activity.blueprint_item_type_id
        JOIN eve_sde_itemtype product_t ON product_t.id = p.item_type_id
        WHERE activity.activity IN ('manufacturing', 'reaction')
                AND p.item_type_id IN ({placeholders})
                AND COALESCE(blueprint_t.published, 0) = 1
                AND COALESCE(product_t.published, 0) = 1
        ORDER BY
            p.item_type_id,
            CASE activity.activity WHEN 'manufacturing' THEN 0 WHEN 'reaction' THEN 1 ELSE 99 END,
            activity.blueprint_item_type_id
    """

    blueprint_map: dict[int, int] = {}
    with connection.cursor() as cursor:
        cursor.execute(query, type_id_list)
        for product_type_id, blueprint_type_id, _activity_name in cursor.fetchall():
            if product_type_id is None or blueprint_type_id is None:
                continue
            numeric_product_type_id = int(product_type_id)
            if numeric_product_type_id in blueprint_map:
                continue
            blueprint_map[numeric_product_type_id] = int(blueprint_type_id)
    return blueprint_map


def _split_non_empty_groups(lines: Sequence[str]) -> list[tuple[int, list[str]]]:
    groups: list[tuple[int, list[str]]] = []
    current_group: list[str] = []
    blank_run = 0
    separator_size = 0
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            blank_run += 1
            if current_group:
                groups.append((separator_size, current_group))
                current_group = []
                separator_size = 0
            continue
        if not current_group:
            separator_size = blank_run
        blank_run = 0
        current_group.append(line)
    if current_group:
        groups.append((separator_size, current_group))
    return groups


def _parse_line_item(raw_line: str) -> dict[str, object] | None:
    line = str(raw_line or "").strip()
    if not line:
        return None

    line = OFFLINE_SUFFIX_RE.sub("", line).strip()
    if not line or EFT_EMPTY_SLOT_RE.match(line):
        return None

    suffix_match = QUANTITY_SUFFIX_RE.match(line)
    if suffix_match:
        return {
            "type_name": suffix_match.group("name").strip(),
            "quantity": max(1, int(suffix_match.group("quantity"))),
        }

    prefix_match = QUANTITY_PREFIX_RE.match(line)
    if prefix_match:
        return {
            "type_name": prefix_match.group("name").strip(),
            "quantity": max(1, int(prefix_match.group("quantity"))),
        }

    return {"type_name": line, "quantity": 1}


def _build_entry(
    *,
    type_name: str,
    quantity: int,
    category: dict[str, object],
    source_line: str,
    metadata: dict[str, object] | None = None,
) -> dict[str, object]:
    entry = {
        "type_name": str(type_name).strip(),
        "quantity": max(1, int(quantity or 1)),
        "category_key": str(category["key"]),
        "category_label": str(category["label"]),
        "category_order": int(category["order"]),
        "source_line": str(source_line).strip(),
    }
    if isinstance(metadata, dict) and metadata:
        entry["metadata"] = dict(metadata)
    return entry


def _get_eft_category(group_index: int) -> dict[str, object]:
    if group_index < len(EFT_CATEGORY_SPECS):
        return EFT_CATEGORY_SPECS[group_index]
    return {
        "key": f"eft_group_{group_index}",
        "label": f"Group {group_index + 1}",
        "order": 100 + group_index,
    }


def _normalize_resolved_eft_category(
    entry: dict[str, object],
    group_name: str,
) -> dict[str, object] | None:
    category_key = str(entry.get("category_key") or "")
    if category_key not in {"subsystems", "service_slots", "drone_bay"}:
        return None

    normalized_group_name = str(group_name or "").casefold()
    type_name = str(entry.get("type_name") or "")
    source_line = str(entry.get("source_line") or "")
    is_drone_group = any(
        keyword in normalized_group_name for keyword in DRONE_GROUP_KEYWORDS
    )
    is_subsystem_group = any(
        keyword in normalized_group_name for keyword in SUBSYSTEM_GROUP_KEYWORDS
    )
    is_service_group = any(
        keyword in normalized_group_name for keyword in SERVICE_GROUP_KEYWORDS
    )
    if not is_subsystem_group and _looks_like_strategic_cruiser_subsystem(
        type_name=type_name,
        source_line=source_line,
    ):
        is_subsystem_group = True

    if is_subsystem_group:
        return EFT_CATEGORY_SPEC_BY_KEY["subsystems"]
    if is_service_group:
        return EFT_CATEGORY_SPEC_BY_KEY["service_slots"]
    if is_drone_group:
        return EFT_CATEGORY_SPEC_BY_KEY["drone_bay"]
    if not is_drone_group:
        return EFT_CATEGORY_SPEC_BY_KEY["cargo"]
    return None


def _looks_like_strategic_cruiser_subsystem(
    *, type_name: str, source_line: str
) -> bool:
    candidate_texts = [str(type_name or ""), str(source_line or "")]
    return any(
        STRATEGIC_CRUISER_SUBSYSTEM_NAME_RE.search(text)
        for text in candidate_texts
        if text
    )


def _resolve_type_names(type_ids: Iterable[int | None]) -> dict[int, str]:
    numeric_ids = sorted(
        {int(type_id) for type_id in type_ids if int(type_id or 0) > 0}
    )
    if not numeric_ids:
        return {}

    placeholders = ", ".join(["%s"] * len(numeric_ids))
    item_type_name_expr = _sde_name_expression("eve_sde_itemtype")
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT id, {item_type_name_expr}
            FROM eve_sde_itemtype
                        WHERE id IN ({placeholders})
                            AND COALESCE(published, 0) = 1
            """,
            numeric_ids,
        )
        return {
            int(type_id): str(type_name or "")
            for type_id, type_name in cursor.fetchall()
        }


def _resolve_market_groups(type_ids: Iterable[int]) -> dict[int, dict[str, object]]:
    numeric_ids = sorted(
        {int(type_id) for type_id in type_ids if int(type_id or 0) > 0}
    )
    if not numeric_ids:
        return {}

    placeholders = ", ".join(["%s"] * len(numeric_ids))
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT t.id, COALESCE(g.name, ''), g.id
            FROM eve_sde_itemtype t
            LEFT JOIN eve_sde_itemgroup g ON t.group_id = g.id
                        WHERE t.id IN ({placeholders})
                            AND COALESCE(t.published, 0) = 1
            """,
            numeric_ids,
        )
        return {
            int(type_id): {
                "group_name": str(group_name or ""),
                "group_id": int(group_id) if group_id is not None else None,
            }
            for type_id, group_name, group_id in cursor.fetchall()
        }


def _resolve_user_blueprint_inventory(
    *,
    user,
    blueprint_type_ids: Iterable[int | None],
    include_corp: bool = True,
    viewable_corporation_ids: Iterable[int] | None = None,
) -> dict[int, dict[str, object]]:
    numeric_ids = sorted(
        {int(type_id) for type_id in blueprint_type_ids if int(type_id or 0) > 0}
    )
    if not numeric_ids:
        return {}

    user_blueprints = (
        Blueprint.objects.filter(
            owner_user=user,
            owner_kind=Blueprint.OwnerKind.CHARACTER,
            type_id__in=numeric_ids,
        )
        .values_list(
            "type_id",
            "material_efficiency",
            "time_efficiency",
            "bp_type",
            "runs",
        )
        .order_by("type_id", "-material_efficiency", "-time_efficiency")
    )

    # Corp blueprints are only queried when the caller explicitly requests them
    if include_corp:
        viewable_corp_ids = (
            {int(corp_id) for corp_id in viewable_corporation_ids}
            if viewable_corporation_ids is not None
            else get_viewable_corporation_ids(user)
        )
        corp_blueprints = (
            Blueprint.objects.filter(
                owner_kind=Blueprint.OwnerKind.CORPORATION,
                corporation_id__in=viewable_corp_ids,
                type_id__in=numeric_ids,
            )
            .values_list(
                "type_id",
                "material_efficiency",
                "time_efficiency",
                "bp_type",
                "runs",
            )
            .order_by("type_id", "-material_efficiency", "-time_efficiency")
            if viewable_corp_ids
            else Blueprint.objects.none().values_list(
                "type_id", "material_efficiency", "time_efficiency", "bp_type", "runs"
            )
        )
    else:
        corp_blueprints = Blueprint.objects.none().values_list(
            "type_id", "material_efficiency", "time_efficiency", "bp_type", "runs"
        )

    def _accumulate(entry, bp_me, bp_te, bp_type, runs, *, prefix=""):
        """Merge one BP row into the entry dict under the given prefix."""
        orig_key = f"{prefix}original" if prefix else "original"
        copy_key = f"{prefix}best_copy" if prefix else "best_copy"
        runs_key = f"{prefix}copy_runs_total" if prefix else "copy_runs_total"
        if bp_type == Blueprint.BPType.ORIGINAL:
            existing = entry.get(orig_key)
            if not existing:
                entry[orig_key] = {"me": int(bp_me or 0), "te": int(bp_te or 0)}
            elif bp_me > existing["me"] or (
                bp_me == existing["me"] and bp_te > existing["te"]
            ):
                entry[orig_key] = {"me": int(bp_me or 0), "te": int(bp_te or 0)}
        else:
            entry[runs_key] = int(entry.get(runs_key) or 0) + int(runs or 0)
            existing = entry.get(copy_key)
            if not existing:
                entry[copy_key] = {"me": int(bp_me or 0), "te": int(bp_te or 0)}
            elif bp_me > existing["me"] or (
                bp_me == existing["me"] and bp_te > existing["te"]
            ):
                entry[copy_key] = {"me": int(bp_me or 0), "te": int(bp_te or 0)}

    user_bp_map: dict[int, dict[str, object]] = {}
    personal_type_ids: set[int] = set()
    for bp_type_id, bp_me, bp_te, bp_type, runs in user_blueprints:
        entry = user_bp_map.setdefault(
            int(bp_type_id),
            {
                "original": None,
                "best_copy": None,
                "copy_runs_total": 0,
                # Corp-specific fields (populated below if include_corp)
                "corp_original": None,
                "corp_best_copy": None,
                "corp_copy_runs_total": 0,
                "corp_source": False,
            },
        )
        _accumulate(entry, bp_me, bp_te, bp_type, runs)
        personal_type_ids.add(int(bp_type_id))

    if include_corp:
        for bp_type_id, bp_me, bp_te, bp_type, runs in corp_blueprints:
            tid = int(bp_type_id)
            entry = user_bp_map.setdefault(
                tid,
                {
                    "original": None,
                    "best_copy": None,
                    "copy_runs_total": 0,
                    "corp_original": None,
                    "corp_best_copy": None,
                    "corp_copy_runs_total": 0,
                    "corp_source": tid not in personal_type_ids,
                },
            )
            _accumulate(entry, bp_me, bp_te, bp_type, runs, prefix="corp_")
            if tid not in personal_type_ids:
                # Personal blueprints always take precedence. Corporation
                # blueprints are an explicit fallback when no personal source
                # exists for this type.
                _accumulate(entry, bp_me, bp_te, bp_type, runs)

    return user_bp_map


def _build_project_blueprint_configs_grouped(
    *,
    user,
    cycle_summary: dict[int, dict[str, object]],
    product_blueprint_cache: dict[int, int | None],
    overrides: dict[int, dict[str, int]],
    type_name_cache: dict[int, str],
    market_group_map: dict[int, dict[str, object]] | None = None,
    user_bp_map: dict[int, dict[str, object]] | None = None,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    market_group_map = market_group_map or {}
    if user_bp_map is None:
        user_bp_map = _resolve_user_blueprint_inventory(
            user=user,
            blueprint_type_ids=product_blueprint_cache.values(),
        )
    blueprints = []
    for type_id, entry in sorted(
        cycle_summary.items(),
        key=lambda item: str(item[1].get("type_name") or ""),
    ):
        blueprint_type_id = product_blueprint_cache.get(int(type_id))
        if not blueprint_type_id:
            continue
        is_reaction = bool(is_reaction_blueprint(int(blueprint_type_id)))
        override = overrides.get(int(blueprint_type_id), {})
        user_entry = user_bp_map.get(int(blueprint_type_id), {})
        selected_owned_entry, selected_is_copy = _select_best_owned_blueprint_entry(
            user_entry
        )
        user_owns = bool(selected_owned_entry)
        is_copy = bool(selected_is_copy)
        runs_available = (
            int(user_entry.get("copy_runs_total") or 0) if is_copy else None
        )
        user_material_efficiency = (
            int(selected_owned_entry.get("me") or 0) if selected_owned_entry else None
        )
        user_time_efficiency = (
            int(selected_owned_entry.get("te") or 0) if selected_owned_entry else None
        )
        # Reaction "blueprints" (Reaction Formulas) cannot have non-zero ME/TE
        # and cannot be copied: force ME/TE to 0 (template hides the inputs)
        # and clear runs/shared copies so the card never enters the orange
        # "shared copies available" branch. They still belong in the tab so
        # players can see which formulas the project consumes (issue #69).
        if is_reaction:
            default_me = 0
            default_te = 0
            shared_copies: list[dict[str, object]] = []
            runs_available = None
            # Reactions cannot be copied in EVE: any owned reaction formula is
            # by definition an original, so never flag the card as "copy
            # owned" (the template would otherwise display a misleading
            # "COPY OWNED" badge).
            is_copy = False
        else:
            default_me = (
                user_material_efficiency if user_material_efficiency is not None else 0
            )
            default_te = user_time_efficiency if user_time_efficiency is not None else 0
            shared_copies = []
        market_group_info = market_group_map.get(int(type_id)) or {}
        category_name = str(market_group_info.get("group_name") or "").strip()
        blueprints.append(
            {
                "type_id": int(blueprint_type_id),
                "type_name": type_name_cache.get(int(blueprint_type_id))
                or f"Blueprint {blueprint_type_id}",
                "material_efficiency": (
                    int(override["me"])
                    if "me" in override and not is_reaction
                    else default_me
                ),
                "time_efficiency": (
                    int(override["te"])
                    if "te" in override and not is_reaction
                    else default_te
                ),
                "user_material_efficiency": user_material_efficiency,
                "user_time_efficiency": user_time_efficiency,
                "user_owns": user_owns,
                "is_copy": is_copy,
                "is_reaction": is_reaction,
                "runs_available": runs_available,
                "shared_copies_available": shared_copies,
                "product_type_id": int(type_id),
                "product_type_name": str(entry.get("type_name") or ""),
                "total_needed": int(entry.get("total_needed") or 0),
                "category_name": category_name,
                # Corp-source fields for client-side toggle
                "corp_source": bool(user_entry.get("corp_source")),
                "corp_me": int(
                    (
                        user_entry.get("corp_original")
                        or user_entry.get("corp_best_copy")
                        or {}
                    ).get("me")
                    or 0
                ),
                "corp_te": int(
                    (
                        user_entry.get("corp_original")
                        or user_entry.get("corp_best_copy")
                        or {}
                    ).get("te")
                    or 0
                ),
                "corp_runs": int(user_entry.get("corp_copy_runs_total") or 0),
            }
        )

    if not blueprints:
        return ([], [])

    # Group cards by product category (eve_sde item group) so the Blueprints
    # tab is easier to scan when a project mixes ships, modules, ammo, …
    # Reactions are always rendered last in their own dedicated section since
    # their cards are simpler (no ME/TE / copy controls).
    fallback_group = "Other"
    reactions_group = "Reactions"
    grouped_by_category: dict[str, list[dict[str, object]]] = {}
    for bp in blueprints:
        if bp.get("is_reaction"):
            key = reactions_group
        else:
            key = bp.get("category_name") or fallback_group
        grouped_by_category.setdefault(key, []).append(bp)

    def _group_sort_key(item: tuple[str, list[dict[str, object]]]) -> tuple:
        name, _cards = item
        # Reactions last, then "Other" before reactions, then alphabetical.
        return (
            name == reactions_group,
            name == fallback_group,
            name.casefold(),
        )

    grouped = [
        {
            "group_name": group_name,
            "levels": [{"level": 0, "blueprints": cards}],
        }
        for group_name, cards in sorted(
            grouped_by_category.items(), key=_group_sort_key
        )
    ]

    return (blueprints, grouped)


def _coerce_category_order(value: object) -> int:
    try:
        if value is None:
            return 999
        return int(value)
    except (TypeError, ValueError):
        return 999
