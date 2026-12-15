"""Helpers for structure selection and recommendations in the craft workspace."""

from __future__ import annotations

# Standard Library
import logging
import re
from collections import deque
from decimal import Decimal
from functools import lru_cache
from math import ceil

# Django
from django.core.exceptions import ValidationError
from django.db import connection

# AA Example App
from indy_hub.models import IndustryActivityMixin, IndustryStructure
from indy_hub.services.industry_constants import (
    COPYING_JOB_COST_BASE_RATE,
    PERCENT_FACTOR,
    SCC_SURCHARGE_RATE,
)
from indy_hub.services.industry_rules import get_industry_rule
from indy_hub.services.industry_structures import (
    IndustryStructureResolvedBonus,
    _rules_validation_errors,
    _sde_lru_cache,
    get_industry_sde_qualification,
)

_SDE_ACTIVITY_ID_BY_NAME = {
    "manufacturing": IndustryActivityMixin.ACTIVITY_MANUFACTURING,
    "reaction": IndustryActivityMixin.ACTIVITY_REACTIONS,
}

logger = logging.getLogger(__name__)


def _activity_id_from_sde_value(value: object) -> int:
    if isinstance(value, int):
        if value == IndustryActivityMixin.ACTIVITY_REACTIONS_LEGACY:
            return IndustryActivityMixin.ACTIVITY_REACTIONS
        return value

    text = str(value or "").strip().casefold()
    if not text:
        return IndustryActivityMixin.ACTIVITY_MANUFACTURING
    if text.isdigit():
        numeric_value = int(text)
        if numeric_value == IndustryActivityMixin.ACTIVITY_REACTIONS_LEGACY:
            return IndustryActivityMixin.ACTIVITY_REACTIONS
        return numeric_value
    if text in {"reaction", "reactions", "reactions legacy"}:
        return IndustryActivityMixin.ACTIVITY_REACTIONS
    return _SDE_ACTIVITY_ID_BY_NAME.get(
        text, IndustryActivityMixin.ACTIVITY_MANUFACTURING
    )


SUPER_CAPITAL_GROUP_NAMES = {"Supercarrier", "Titan"}
CAPITAL_GROUP_NAMES = {
    "Capital Industrial Ship",
    "Carrier",
    "Command Carrier",
    "Dreadnought",
    "Force Auxiliary",
    "Freighter",
    "Jump Freighter",
    "Lancer Dreadnought",
}

_SUPER_CAPITAL_KEYWORDS = ("supercarrier", "titan")
_CAPITAL_KEYWORDS = (
    "capital",
    "carrier",
    "dreadnought",
    "auxiliary",
    "freighter",
    "lancer",
)


def _is_super_carrier_variant(normalized_group: str) -> bool:
    compact = normalized_group.replace(" ", "")
    if "supercarrier" in compact:
        return True
    tokens = set(normalized_group.split())
    return "super" in tokens and "carrier" in tokens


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


def _normalize_decimal(value: Decimal | int | float | str | None) -> Decimal:
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _combine_bonus_percentages(
    bonuses: list[IndustryStructureResolvedBonus],
    field_name: str,
) -> Decimal:
    multiplier = Decimal("1")
    for bonus in bonuses:
        percent = getattr(bonus, field_name, Decimal("0")) or Decimal("0")
        if percent <= 0:
            continue
        multiplier *= Decimal("1") - (percent / PERCENT_FACTOR)
    return (Decimal("1") - multiplier) * PERCENT_FACTOR


def _serialize_bonus_breakdown(
    bonuses: list[IndustryStructureResolvedBonus],
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for bonus in bonuses:
        material_bonus = _normalize_decimal(
            getattr(bonus, "material_efficiency_percent", Decimal("0")),
        )
        time_bonus = _normalize_decimal(
            getattr(bonus, "time_efficiency_percent", Decimal("0")),
        )
        job_bonus = _normalize_decimal(
            getattr(bonus, "job_cost_percent", Decimal("0")),
        )
        if material_bonus <= 0 and time_bonus <= 0 and job_bonus <= 0:
            continue
        rows.append(
            {
                "source": str(getattr(bonus, "source", "") or ""),
                "label": str(getattr(bonus, "label", "") or ""),
                "supported_types_label": str(
                    getattr(bonus, "supported_types_label", "") or ""
                ),
                "material_efficiency_percent": float(material_bonus),
                "time_efficiency_percent": float(time_bonus),
                "job_cost_percent": float(job_bonus),
            }
        )
    return rows


def _item_supported_by_bonus(
    bonus: IndustryStructureResolvedBonus,
    item_tags: set[str],
    *,
    group_id: int | None = None,
    category_id: int | None = None,
) -> bool:
    if bonus.target_filter_id is not None:
        return (group_id is not None and int(group_id) in bonus.target_group_ids) or (
            category_id is not None and int(category_id) in bonus.target_category_ids
        )
    # Compatibility for deliberately supplied legacy bonuses. Resolved CCP
    # manufacturing/reaction bonuses always carry an authoritative numeric filter.
    if not bonus.supported_type_names:
        return True
    supported_names = {
        _normalize_label(name) for name in bonus.supported_type_names if name
    }
    return bool(item_tags & supported_names)


def _normalize_label(value: str | None) -> str:
    text = str(value or "").strip().casefold()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    words = []
    for word in text.split():
        if len(word) > 3 and word.endswith("s"):
            word = word[:-1]
        words.append(word)
    return " ".join(words)


def _reaction_service_category_for_item(
    group_name: str = "", *, group_id: int | None = None
) -> str | None:
    if group_id is not None:
        missing_bindings = []
        for effect, service_category in (
            ("rigReactionHybMatBonus", "hybrid_reactions"),
            ("rigReactionBioMatBonus", "biochemical_reactions"),
            ("rigReactionCompMatBonus", "composite_reactions"),
        ):
            rule = get_industry_rule(effect)
            if rule is None:
                missing_bindings.append(effect)
                continue
            if int(group_id) in rule.group_ids:
                return service_category
        if missing_bindings:
            raise ValidationError(
                f"Missing CCP reaction family binding {', '.join(missing_bindings)}; "
                f"cannot classify reaction group {group_id} for facility services or taxes."
            )
        return None
    normalized_group = _normalize_label(group_name)
    if normalized_group in {
        "biochemical reaction",
        "biochemical material",
        "molecular forged material",
    }:
        return "biochemical_reactions"
    if normalized_group in {
        "hybrid reaction",
        "hybrid polymer",
    }:
        return "hybrid_reactions"
    if normalized_group in {
        "composite reaction",
        "composite",
        "intermediate material",
        "unrefined mineral",
    }:
        return "composite_reactions"
    return None


@_sde_lru_cache(maxsize=1)
def _get_manufacturing_ship_group_names() -> set[str]:
    """Return normalized manufacturing ship group names from live SDE data.

    Fallback to static constants if live SDE lookup is unavailable.
    """

    group_name_expr = _sde_name_expression("eve_sde_itemgroup", alias="grp")
    category_name_expr = _sde_name_expression("eve_sde_itemcategory", alias="category")

    fallback_names = set(SUPER_CAPITAL_GROUP_NAMES) | set(CAPITAL_GROUP_NAMES)
    fallback_normalized = {_normalize_label(name) for name in fallback_names if name}

    try:
        with connection.cursor() as cursor:
            cursor.execute(
                f"""
                SELECT DISTINCT {group_name_expr}
                FROM eve_sde_blueprintactivityproduct product
                JOIN eve_sde_blueprintactivity activity ON activity.id = product.blueprint_activity_id
                JOIN eve_sde_itemtype item ON item.id = product.item_type_id
                JOIN eve_sde_itemgroup grp ON grp.id = item.group_id
                JOIN eve_sde_itemcategory category ON category.id = grp.category_id
                WHERE activity.activity = 'manufacturing'
                                AND COALESCE(item.published, 0) = 1
                                AND {category_name_expr} = 'Ship'
                """
            )
            rows = cursor.fetchall()
        names = {
            _normalize_label(str(group_name or ""))
            for (group_name,) in rows
            if str(group_name or "").strip()
        }
        if names:
            # Keep static baseline names to avoid regressions when an SDE snapshot
            # is partial or uses unexpected naming variants.
            return names | fallback_normalized
    except Exception:
        logger.exception(
            "Failed to load manufacturing ship group names from SDE; "
            "falling back to static ship group mapping."
        )

    return fallback_normalized


@_sde_lru_cache(maxsize=1)
def _get_super_capital_ship_group_names() -> set[str]:
    return {
        group_name
        for group_name in _get_manufacturing_ship_group_names()
        if any(keyword in group_name for keyword in _SUPER_CAPITAL_KEYWORDS)
        or _is_super_carrier_variant(group_name)
    }


@_sde_lru_cache(maxsize=1)
def _get_capital_ship_group_names() -> set[str]:
    super_capital_names = _get_super_capital_ship_group_names()
    return {
        group_name
        for group_name in _get_manufacturing_ship_group_names()
        if group_name not in super_capital_names
        and any(keyword in group_name for keyword in _CAPITAL_KEYWORDS)
    }


@_rules_validation_errors
def _service_category_for_item(
    activity_id: int, group_name: str, *, group_id: int | None = None
) -> str | None:
    if activity_id in {
        IndustryActivityMixin.ACTIVITY_REACTIONS,
        IndustryActivityMixin.ACTIVITY_REACTIONS_LEGACY,
    }:
        return _reaction_service_category_for_item(group_name, group_id=group_id)
    if activity_id != IndustryActivityMixin.ACTIVITY_MANUFACTURING:
        return None

    if group_id is not None:
        # Service eligibility uses the numeric SDE group even in a translated
        # installation. Freighters retain their existing capital-service policy.
        if int(group_id) in {30, 659}:
            return "manufacturing_super_capitals"
        capital_filter = get_industry_rule("rigCapShipManufactureMaterialBonus")
        if capital_filter is None:
            raise ValidationError(
                "Missing CCP capital manufacturing service binding; "
                f"cannot classify product group {group_id} for facility services or taxes."
            )
        if int(group_id) in set(capital_filter.group_ids) | {513, 902}:
            return "manufacturing_capitals"
        return "manufacturing"

    normalized_group = _normalize_label(group_name)
    if _is_super_carrier_variant(normalized_group):
        return "manufacturing_super_capitals"
    if normalized_group in _get_super_capital_ship_group_names():
        return "manufacturing_super_capitals"
    if normalized_group in _get_capital_ship_group_names():
        return "manufacturing_capitals"
    return "manufacturing"


def _structure_supports_item(
    structure: IndustryStructure,
    activity_id: int,
    service_category: str | None,
) -> bool:
    if activity_id == IndustryActivityMixin.ACTIVITY_MANUFACTURING:
        if service_category == "manufacturing_super_capitals":
            return bool(structure.enable_manufacturing_super_capitals)
        if service_category == "manufacturing_capitals":
            return bool(structure.enable_manufacturing_capitals)
        return bool(structure.enable_manufacturing)

    if activity_id in {
        IndustryActivityMixin.ACTIVITY_REACTIONS,
        IndustryActivityMixin.ACTIVITY_REACTIONS_LEGACY,
    }:
        if service_category == "biochemical_reactions":
            return bool(structure.enable_biochemical_reactions)
        if service_category == "hybrid_reactions":
            return bool(structure.enable_hybrid_reactions)
        if service_category == "composite_reactions":
            return bool(structure.enable_composite_reactions)
        # A future reaction group cannot borrow another family's service/tax.
        return False

    return False


def _activity_label(activity_id: int) -> str:
    return dict(IndustryActivityMixin.INDUSTRY_ACTIVITY_CHOICES).get(
        activity_id, str(activity_id)
    )


@_sde_lru_cache(maxsize=1)
def _load_stargate_adjacency() -> dict[int, tuple[int, ...]]:
    adjacency: dict[int, set[int]] = {}
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT solar_system_id, destination_id
            FROM eve_sde_stargate
            WHERE solar_system_id IS NOT NULL
                        AND destination_id IS NOT NULL
            """
        )
        for source_system_id, destination_system_id in cursor.fetchall():
            source_id = int(source_system_id or 0)
            destination_id = int(destination_system_id or 0)
            if source_id <= 0 or destination_id <= 0:
                continue
            adjacency.setdefault(source_id, set()).add(destination_id)
            adjacency.setdefault(destination_id, set()).add(source_id)
    return {
        solar_system_id: tuple(sorted(destinations))
        for solar_system_id, destinations in adjacency.items()
    }


def compute_solar_system_jump_distances(
    origin_solar_system_id: int,
    target_solar_system_ids: list[int] | tuple[int, ...] | set[int],
) -> dict[int, int | None]:
    origin_id = int(origin_solar_system_id or 0)
    target_ids = {
        int(target_id)
        for target_id in (target_solar_system_ids or [])
        if int(target_id or 0) > 0
    }
    if origin_id <= 0 or not target_ids:
        return {}

    adjacency = _load_stargate_adjacency()
    distances: dict[int, int | None] = {target_id: None for target_id in target_ids}
    if origin_id in target_ids:
        distances[origin_id] = 0

    visited = {origin_id}
    queue: deque[tuple[int, int]] = deque([(origin_id, 0)])
    remaining_targets = {
        target_id for target_id in target_ids if target_id != origin_id
    }

    while queue and remaining_targets:
        current_system_id, current_distance = queue.popleft()
        for neighbor_system_id in adjacency.get(current_system_id, ()):
            if neighbor_system_id in visited:
                continue
            visited.add(neighbor_system_id)
            next_distance = current_distance + 1
            if neighbor_system_id in remaining_targets:
                distances[neighbor_system_id] = next_distance
                remaining_targets.remove(neighbor_system_id)
                if not remaining_targets:
                    break
            queue.append((neighbor_system_id, next_distance))

    return distances


def _structure_distance_penalty(
    anchor: dict[str, object] | None,
    candidate: dict[str, object],
) -> tuple[Decimal, str]:
    if not anchor:
        return Decimal("0"), "best"
    if int(anchor["structure_id"]) == int(candidate["structure_id"]):
        return Decimal("0"), "same_structure"
    if anchor.get("solar_system_id") and anchor.get("solar_system_id") == candidate.get(
        "solar_system_id"
    ):
        return Decimal("0.25"), "same_system"
    if anchor.get("constellation_id") and anchor.get(
        "constellation_id"
    ) == candidate.get("constellation_id"):
        return Decimal("1.10"), "same_constellation"
    if anchor.get("region_id") and anchor.get("region_id") == candidate.get(
        "region_id"
    ):
        return Decimal("2.75"), "same_region"
    return Decimal("6.00"), "remote"


def _distance_label(distance_band: str) -> str:
    return {
        "best": "Best standalone",
        "same_structure": "Same structure",
        "same_system": "Same system",
        "same_constellation": "Same constellation",
        "same_region": "Same region",
        "remote": "Remote",
    }.get(distance_band, "Remote")


def _distance_rank(distance_band: str) -> int:
    return {
        "best": 0,
        "same_structure": 0,
        "same_system": 1,
        "same_constellation": 2,
        "same_region": 3,
        "remote": 4,
    }.get(distance_band, 4)


def _structure_distance_rank_between(
    first: dict[str, object],
    second: dict[str, object],
) -> int:
    if int(first["structure_id"]) == int(second["structure_id"]):
        return 0
    if first.get("solar_system_id") and first.get("solar_system_id") == second.get(
        "solar_system_id"
    ):
        return 1
    if first.get("constellation_id") and first.get("constellation_id") == second.get(
        "constellation_id"
    ):
        return 2
    if first.get("region_id") and first.get("region_id") == second.get("region_id"):
        return 3
    return 4


def _installation_cost_percent(
    *,
    activity_id: int,
    job_cost_bonus_percent: Decimal,
    tax_percent: Decimal,
    system_cost_index_percent: Decimal,
) -> dict[str, Decimal]:
    base_multiplier = (
        COPYING_JOB_COST_BASE_RATE
        if int(activity_id or 0) == IndustryActivityMixin.ACTIVITY_COPYING
        else Decimal("1")
    )
    adjusted_job_cost_percent = (system_cost_index_percent * base_multiplier) * (
        Decimal("1") - (job_cost_bonus_percent / PERCENT_FACTOR)
    )
    facility_tax_percent = tax_percent * base_multiplier
    scc_surcharge_percent = (SCC_SURCHARGE_RATE * PERCENT_FACTOR) * base_multiplier
    total_installation_cost_percent = (
        adjusted_job_cost_percent + facility_tax_percent + scc_surcharge_percent
    )
    return {
        "adjusted_job_cost_percent": adjusted_job_cost_percent,
        "facility_tax_percent": facility_tax_percent,
        "scc_surcharge_percent": scc_surcharge_percent,
        "total_installation_cost_percent": total_installation_cost_percent,
    }


def _standalone_sort_key(option: dict[str, object]) -> tuple[object, ...]:
    return (
        -float(option["material_bonus_percent"]),
        -float(option["time_bonus_percent"]),
        float(option["total_installation_cost_percent"]),
        float(option["tax_percent"]),
        float(option["system_cost_index_percent"]),
        -float(option["job_cost_bonus_percent"]),
        option["structure_type_name"] or "",
        option["name"],
        option["system_name"],
    )


def _job_count_for_item(item: dict[str, object]) -> int:
    total_needed = int(item.get("total_needed") or 0)
    produced_per_cycle = max(1, int(item.get("produced_per_cycle") or 1))
    if total_needed <= 0:
        return 1
    return max(1, int(ceil(total_needed / produced_per_cycle)))


def _option_penalty_tuple(
    item: dict[str, object],
    option: dict[str, object],
    best_option: dict[str, object],
) -> tuple[Decimal, Decimal, Decimal]:
    weight = Decimal(str(_job_count_for_item(item)))
    material_penalty = (
        max(
            Decimal("0"),
            _normalize_decimal(best_option["material_bonus_percent"])
            - _normalize_decimal(option["material_bonus_percent"]),
        )
        * weight
    )
    installation_penalty = (
        max(
            Decimal("0"),
            _normalize_decimal(option["total_installation_cost_percent"])
            - _normalize_decimal(best_option["total_installation_cost_percent"]),
        )
        * weight
    )
    time_penalty = (
        max(
            Decimal("0"),
            _normalize_decimal(best_option["time_bonus_percent"])
            - _normalize_decimal(option["time_bonus_percent"]),
        )
        * weight
    )
    return material_penalty, installation_penalty, time_penalty


def _compute_network_dispersion(
    selected_options: list[dict[str, object]],
) -> tuple[int, int]:
    unique_options: list[dict[str, object]] = []
    seen_structure_ids: set[int] = set()
    for option in selected_options:
        structure_id = int(option["structure_id"])
        if structure_id in seen_structure_ids:
            continue
        seen_structure_ids.add(structure_id)
        unique_options.append(option)

    if len(unique_options) <= 1:
        return 0, 0

    pairwise_distances: dict[tuple[int, int], int] = {}
    max_distance_rank = 0
    for left_index, left_option in enumerate(unique_options):
        for right_index in range(left_index + 1, len(unique_options)):
            right_option = unique_options[right_index]
            distance_rank = _structure_distance_rank_between(left_option, right_option)
            pairwise_distances[(left_index, right_index)] = distance_rank
            pairwise_distances[(right_index, left_index)] = distance_rank
            if distance_rank > max_distance_rank:
                max_distance_rank = distance_rank

    visited = {0}
    mst_total_rank = 0
    while len(visited) < len(unique_options):
        best_edge = None
        best_edge_weight = None
        for source_index in visited:
            for target_index in range(len(unique_options)):
                if target_index in visited:
                    continue
                edge_weight = pairwise_distances[(source_index, target_index)]
                if best_edge_weight is None or edge_weight < best_edge_weight:
                    best_edge = target_index
                    best_edge_weight = edge_weight
        visited.add(int(best_edge))
        mst_total_rank += int(best_edge_weight or 0)

    return max_distance_rank, mst_total_rank


def _find_best_structure_assignment(
    planner_items: list[dict[str, object]],
) -> tuple[
    dict[int, dict[str, object]], tuple[Decimal, Decimal, Decimal, int, int, int] | None
]:
    searchable_items = [item for item in planner_items if item.get("options")]
    if not searchable_items:
        return {}, None

    for item in searchable_items:
        best_option = item["options"][0]
        item["_best_option"] = best_option
        item["_option_penalties"] = {
            int(option["structure_id"]): _option_penalty_tuple(
                item, option, best_option
            )
            for option in item["options"]
        }

    searchable_items.sort(
        key=lambda item: (
            not bool(item.get("is_final_product")),
            len(item.get("options") or []),
            -_job_count_for_item(item),
            item.get("type_name") or "",
        )
    )

    best_assignment: dict[int, dict[str, object]] = {}
    best_objective: tuple[Decimal, Decimal, Decimal, int, int, int] | None = None
    current_assignment: dict[int, dict[str, object]] = {}

    def should_prune(
        lower_bound: tuple[Decimal, Decimal, Decimal, int, int, int],
    ) -> bool:
        return best_objective is not None and lower_bound >= best_objective

    def search(
        item_index: int,
        chosen_structure_ids: set[int],
        material_penalty: Decimal,
        installation_penalty: Decimal,
        time_penalty: Decimal,
    ) -> None:
        nonlocal best_assignment, best_objective

        lower_bound = (
            material_penalty,
            installation_penalty,
            time_penalty,
            len(chosen_structure_ids),
            0,
            0,
        )
        if should_prune(lower_bound):
            return

        if item_index >= len(searchable_items):
            selected_options = list(current_assignment.values())
            max_distance_rank, mst_total_rank = _compute_network_dispersion(
                selected_options
            )
            objective = (
                material_penalty,
                installation_penalty,
                time_penalty,
                len(chosen_structure_ids),
                max_distance_rank,
                mst_total_rank,
            )
            if best_objective is None or objective < best_objective:
                best_objective = objective
                best_assignment = dict(current_assignment)
            return

        item = searchable_items[item_index]
        option_penalties = item["_option_penalties"]
        ordered_options = sorted(
            item["options"],
            key=lambda option: (
                0 if int(option["structure_id"]) in chosen_structure_ids else 1,
                option_penalties[int(option["structure_id"])],
                _standalone_sort_key(option),
            ),
        )

        for option in ordered_options:
            structure_id = int(option["structure_id"])
            penalties = option_penalties[structure_id]
            current_assignment[int(item["type_id"])] = option
            added_structure = structure_id not in chosen_structure_ids
            if added_structure:
                chosen_structure_ids.add(structure_id)
            search(
                item_index + 1,
                chosen_structure_ids,
                material_penalty + penalties[0],
                installation_penalty + penalties[1],
                time_penalty + penalties[2],
            )
            if added_structure:
                chosen_structure_ids.remove(structure_id)
            current_assignment.pop(int(item["type_id"]), None)

    search(0, set(), Decimal("0"), Decimal("0"), Decimal("0"))

    for item in searchable_items:
        item.pop("_best_option", None)
        item.pop("_option_penalties", None)

    return best_assignment, best_objective


def _fetch_craftable_item_rows(type_ids: list[int]) -> list[dict[str, object]]:
    if not type_ids:
        return []

    placeholders = ", ".join(["%s"] * len(type_ids))
    item_name_expr = _sde_name_expression("eve_sde_itemtype", alias="item")
    group_name_expr = _sde_name_expression("eve_sde_itemgroup", alias="grp")
    category_name_expr = _sde_name_expression(
        "eve_sde_itemcategory",
        alias="category",
    )
    rows: list[dict[str, object]] = []
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT
                product.item_type_id AS type_id,
                activity.blueprint_item_type_id AS blueprint_type_id,
                {item_name_expr} AS type_name,
                product.quantity AS produced_per_cycle,
                item.base_price AS base_price,
                activity.activity AS activity_name,
                {group_name_expr} AS group_name,
                {category_name_expr} AS category_name,
                grp.id AS group_id,
                category.id AS category_id
            FROM eve_sde_blueprintactivityproduct product
            JOIN eve_sde_blueprintactivity activity ON activity.id = product.blueprint_activity_id
            JOIN eve_sde_itemtype item ON item.id = product.item_type_id
            JOIN eve_sde_itemtype blueprint_item ON blueprint_item.id = activity.blueprint_item_type_id
            JOIN eve_sde_itemgroup grp ON grp.id = item.group_id
            JOIN eve_sde_itemcategory category ON category.id = grp.category_id
            WHERE product.item_type_id IN ({placeholders})
                        AND activity.activity IN ('manufacturing', 'reaction')
                        AND COALESCE(item.published, 0) = 1
                        AND COALESCE(blueprint_item.published, 0) = 1
            ORDER BY {item_name_expr}
            """,
            type_ids,
        )

        for (
            type_id,
            blueprint_type_id,
            type_name,
            produced_per_cycle,
            base_price,
            activity_name,
            group_name,
            category_name,
            group_id,
            category_id,
        ) in cursor.fetchall():
            activity_id = _activity_id_from_sde_value(activity_name)
            rows.append(
                {
                    "type_id": int(type_id),
                    "blueprint_type_id": int(blueprint_type_id or 0),
                    "type_name": str(type_name or type_id),
                    "produced_per_cycle": int(produced_per_cycle or 1),
                    "base_price": float(base_price or 0),
                    "activity_id": activity_id,
                    "activity_label": _activity_label(activity_id),
                    "group_name": str(group_name or ""),
                    "category_name": str(category_name or ""),
                    "group_id": int(group_id),
                    "category_id": int(category_id),
                }
            )
    return rows


def build_craft_structure_planner(
    *,
    user=None,
    product_type_id: int | None,
    product_type_name: str,
    product_output_per_cycle: int,
    craft_cycles_summary: dict[int, dict[str, object]],
    include_all_options: bool = True,
    selected_structure_assignments: dict[int, int] | None = None,
    favorite_structure_ids: frozenset[int] = frozenset(),
) -> dict[str, object]:
    selected_assignments: dict[int, int] = {}
    for type_id, structure_id in (selected_structure_assignments or {}).items():
        try:
            numeric_type_id = int(type_id or 0)
            numeric_structure_id = int(structure_id or 0)
        except (TypeError, ValueError):
            continue
        if numeric_type_id > 0 and numeric_structure_id > 0:
            selected_assignments[numeric_type_id] = numeric_structure_id
    craftable_type_ids: list[int] = []
    if product_type_id:
        craftable_type_ids.append(int(product_type_id))
    for type_id in craft_cycles_summary.keys():
        numeric_id = int(type_id)
        if numeric_id not in craftable_type_ids:
            craftable_type_ids.append(numeric_id)

    if not craftable_type_ids:
        return {"items": [], "structures": [], "summary": {"has_structures": False}}

    item_rows = _fetch_craftable_item_rows(craftable_type_ids)
    item_rows_by_type_id = {int(row["type_id"]): row for row in item_rows}
    industry_qualification = get_industry_sde_qualification()

    if product_type_id and product_type_id not in item_rows_by_type_id:
        item_rows_by_type_id[int(product_type_id)] = {
            "type_id": int(product_type_id),
            "type_name": product_type_name,
            "produced_per_cycle": int(product_output_per_cycle or 1),
            "activity_id": IndustryActivityMixin.ACTIVITY_MANUFACTURING,
            "activity_label": _activity_label(
                IndustryActivityMixin.ACTIVITY_MANUFACTURING
            ),
            "group_name": "",
            "category_name": "",
        }

    structures = list(
        IndustryStructure.visible_to(user)
        .prefetch_related("rigs")
        .order_by(
            "solar_system_name",
            "name",
            "id",
        )
    )
    if favorite_structure_ids:
        structures.sort(
            key=lambda s: (
                0 if s.id in favorite_structure_ids else 1,
                s.solar_system_name,
                s.name,
                s.id,
            )
        )

    serialized_structures = [
        {
            "structure_id": int(structure.id),
            "name": structure.display_name,
            "system_name": structure.solar_system_name,
            "constellation_name": structure.constellation_name,
            "region_name": structure.region_name,
            "solar_system_id": int(structure.solar_system_id or 0),
            "constellation_id": int(structure.constellation_id or 0),
            "region_id": int(structure.region_id or 0),
            "structure_type_name": structure.structure_type_name,
            "is_favorite": structure.id in favorite_structure_ids,
        }
        for structure in structures
    ]

    registered_structure_ids = {int(structure.id) for structure in structures}
    missing_selected_structure_ids = (
        set(selected_assignments.values()) - registered_structure_ids
    )
    invalid_structures = [
        {
            "structure_id": structure_id,
            "name": f"Structure {structure_id}",
            "error": "The selected structure is no longer registered.",
            "selected_type_ids": [
                type_id
                for type_id, selected_id in selected_assignments.items()
                if selected_id == structure_id
            ],
        }
        for structure_id in sorted(missing_selected_structure_ids)
    ]

    if not structures:
        return {
            "items": [],
            "structures": serialized_structures,
            "invalid_structures": invalid_structures,
            "invalid_items": [],
            "summary": {
                "has_structures": False,
                "invalid_structure_count": len(invalid_structures),
                "invalid_item_count": 0,
                "industry_qualification": industry_qualification,
                "message": "No registered structures available.",
            },
        }

    resolved_bonuses_by_structure = {}
    for structure in structures:
        try:
            resolved_bonuses_by_structure[int(structure.id)] = (
                IndustryStructure.get_resolved_bonuses(structure)
            )
        except ValidationError as exc:
            invalid_structures.append(
                {
                    "structure_id": int(structure.id),
                    "name": structure.display_name,
                    "error": " ".join(exc.messages),
                    "selected_type_ids": [
                        type_id
                        for type_id, structure_id in selected_assignments.items()
                        if structure_id == int(structure.id)
                    ],
                }
            )
    errors_by_id = {row["structure_id"]: row["error"] for row in invalid_structures}
    for structure in serialized_structures:
        error = errors_by_id.get(structure["structure_id"], "")
        structure["is_calculation_valid"] = not bool(error)
        structure["calculation_error"] = error
    structures_by_id = {int(structure.id): structure for structure in structures}
    invalid_selected_structure_names = {
        type_id: row["name"]
        for row in invalid_structures
        for type_id in row["selected_type_ids"]
    }
    invalid_service_selections_by_structure = {}

    planner_items: list[dict[str, object]] = []
    invalid_items: list[dict[str, object]] = []
    standalone_recommendations: dict[int, dict[str, object]] = {}

    for type_id in craftable_type_ids:
        item_row = item_rows_by_type_id.get(int(type_id))
        if item_row is None:
            continue

        group_name = str(item_row.get("group_name") or "")
        category_name = str(item_row.get("category_name") or "")
        item_tags = {
            _normalize_label(value) for value in {group_name, category_name} if value
        }
        activity_id = int(item_row["activity_id"])
        group_id = item_row.get("group_id")
        category_id = item_row.get("category_id")
        calculation_error = ""
        try:
            service_category = _service_category_for_item(
                activity_id, group_name, group_id=group_id
            )
        except ValidationError as exc:
            service_category = None
            calculation_error = " ".join(exc.messages)
        if (
            activity_id
            in {
                IndustryActivityMixin.ACTIVITY_REACTIONS,
                IndustryActivityMixin.ACTIVITY_REACTIONS_LEGACY,
            }
            and service_category is None
            and not calculation_error
        ):
            calculation_error = (
                f"Unknown reaction family for product {type_id} "
                f"(group {group_id if group_id is not None else group_name!s}); "
                "update the verified reaction family rules before choosing a facility or tax."
            )
        if calculation_error:
            invalid_items.append(
                {
                    "type_id": int(type_id),
                    "type_name": str(item_row["type_name"]),
                    "group_id": group_id,
                    "activity_id": activity_id,
                    "error": calculation_error,
                }
            )
        selected_structure_id = selected_assignments.get(int(type_id))
        if selected_structure_id in resolved_bonuses_by_structure:
            selected_structure = structures_by_id[selected_structure_id]
            if not _structure_supports_item(
                selected_structure, activity_id, service_category
            ):
                selection_error = invalid_service_selections_by_structure.get(
                    selected_structure_id
                )
                if selection_error is None:
                    selection_error = {
                        "structure_id": selected_structure_id,
                        "name": selected_structure.display_name,
                        "error": calculation_error
                        or "The selected structure does not support this product's industry activity.",
                        "selection_only": True,
                        "selected_type_ids": [],
                    }
                    invalid_service_selections_by_structure[selected_structure_id] = (
                        selection_error
                    )
                    invalid_structures.append(selection_error)
                selection_error["selected_type_ids"].append(int(type_id))
                invalid_selected_structure_names[int(type_id)] = (
                    selected_structure.display_name
                )
        total_needed = int(
            (craft_cycles_summary.get(type_id) or {}).get("total_needed")
            or (craft_cycles_summary.get(str(type_id)) or {}).get("total_needed")
            or 0
        )
        if product_type_id and int(type_id) == int(product_type_id):
            total_needed = max(total_needed, int(product_output_per_cycle or 1))

        options: list[dict[str, object]] = []
        for structure in structures:
            if calculation_error:
                continue
            if int(structure.id) not in resolved_bonuses_by_structure:
                continue
            if not _structure_supports_item(structure, activity_id, service_category):
                continue

            applicable_bonuses = [
                bonus
                for bonus in resolved_bonuses_by_structure[int(structure.id)]
                if bonus.activity_id == activity_id
                and _item_supported_by_bonus(
                    bonus, item_tags, group_id=group_id, category_id=category_id
                )
            ]
            rig_bonuses = [
                bonus
                for bonus in applicable_bonuses
                if str(getattr(bonus, "source", "")).strip().casefold() == "rig"
            ]
            structure_bonuses = [
                bonus
                for bonus in applicable_bonuses
                if str(getattr(bonus, "source", "")).strip().casefold() != "rig"
            ]
            material_bonus_percent = _combine_bonus_percentages(
                applicable_bonuses,
                "material_efficiency_percent",
            )
            job_cost_bonus_percent = _combine_bonus_percentages(
                applicable_bonuses,
                "job_cost_percent",
            )
            time_bonus_percent = _combine_bonus_percentages(
                applicable_bonuses,
                "time_efficiency_percent",
            )
            rig_material_bonus_percent = _combine_bonus_percentages(
                rig_bonuses,
                "material_efficiency_percent",
            )
            rig_time_bonus_percent = _combine_bonus_percentages(
                rig_bonuses,
                "time_efficiency_percent",
            )
            structure_material_bonus_percent = _combine_bonus_percentages(
                structure_bonuses,
                "material_efficiency_percent",
            )
            structure_time_bonus_percent = _combine_bonus_percentages(
                structure_bonuses,
                "time_efficiency_percent",
            )
            system_index = structure.get_system_cost_index(activity_id)
            if (
                system_index is None
                and activity_id == IndustryActivityMixin.ACTIVITY_REACTIONS
            ):
                system_index = structure.get_system_cost_index(
                    IndustryActivityMixin.ACTIVITY_REACTIONS_LEGACY
                )

            system_cost_index_percent = _normalize_decimal(
                getattr(system_index, "cost_index_percent", Decimal("0"))
            )
            tax_percent = _normalize_decimal(
                structure.get_activity_tax_percent(
                    activity_id, service_category=service_category
                )
            )
            installation_cost_percent = _installation_cost_percent(
                activity_id=activity_id,
                job_cost_bonus_percent=job_cost_bonus_percent,
                tax_percent=tax_percent,
                system_cost_index_percent=system_cost_index_percent,
            )
            options.append(
                {
                    "structure_id": int(structure.id),
                    "name": structure.display_name,
                    "structure_type_name": structure.structure_type_name,
                    "system_name": structure.solar_system_name,
                    "constellation_name": structure.constellation_name,
                    "region_name": structure.region_name,
                    "solar_system_id": int(structure.solar_system_id or 0),
                    "constellation_id": int(structure.constellation_id or 0),
                    "region_id": int(structure.region_id or 0),
                    "material_bonus_percent": float(material_bonus_percent),
                    "job_cost_bonus_percent": float(job_cost_bonus_percent),
                    "time_bonus_percent": float(time_bonus_percent),
                    "rig_material_bonus_percent": float(rig_material_bonus_percent),
                    "rig_time_bonus_percent": float(rig_time_bonus_percent),
                    "structure_material_bonus_percent": float(
                        structure_material_bonus_percent
                    ),
                    "structure_time_bonus_percent": float(structure_time_bonus_percent),
                    "bonus_breakdowns": _serialize_bonus_breakdown(applicable_bonuses),
                    "tax_percent": float(tax_percent),
                    "system_cost_index_percent": float(system_cost_index_percent),
                    "adjusted_job_cost_percent": float(
                        installation_cost_percent["adjusted_job_cost_percent"]
                    ),
                    "facility_tax_percent": float(
                        installation_cost_percent["facility_tax_percent"]
                    ),
                    "scc_surcharge_percent": float(
                        installation_cost_percent["scc_surcharge_percent"]
                    ),
                    "total_installation_cost_percent": float(
                        installation_cost_percent["total_installation_cost_percent"]
                    ),
                    "service_category": service_category,
                    "is_favorite": int(structure.id) in favorite_structure_ids,
                }
            )

        options.sort(key=_standalone_sort_key)
        if options:
            standalone_recommendations[int(type_id)] = options[0]

        planner_items.append(
            {
                "type_id": int(item_row["type_id"]),
                "blueprint_type_id": int(item_row.get("blueprint_type_id") or 0),
                "type_name": str(item_row["type_name"]),
                "activity_id": activity_id,
                "activity_label": str(item_row["activity_label"]),
                "group_name": group_name,
                "category_name": category_name,
                "group_id": group_id,
                "category_id": category_id,
                "service_category": service_category,
                "calculation_error": calculation_error,
                "base_price": float(item_row.get("base_price") or 0),
                "estimated_item_value": float(
                    max(0, float(item_row.get("base_price") or 0))
                    * int(item_row.get("produced_per_cycle") or 1)
                ),
                "produced_per_cycle": int(item_row.get("produced_per_cycle") or 1),
                "total_needed": int(total_needed or 0),
                "is_final_product": bool(
                    product_type_id and int(item_row["type_id"]) == int(product_type_id)
                ),
                "options": options,
            }
        )

    planner_items.sort(
        key=lambda item: (
            not bool(item["is_final_product"]),
            item["activity_id"],
            item["type_name"],
        )
    )

    assignment_by_type_id, optimization_objective = _find_best_structure_assignment(
        planner_items
    )

    anchor_option = None
    for item in planner_items:
        if item["is_final_product"] and int(item["type_id"]) in assignment_by_type_id:
            anchor_option = assignment_by_type_id[int(item["type_id"])]
            break
    if anchor_option is None:
        for item in planner_items:
            assigned_option = assignment_by_type_id.get(int(item["type_id"]))
            if assigned_option is not None:
                anchor_option = assigned_option
                break

    selected_structure_ids: set[int] = set()
    for item in planner_items:
        adjusted_options: list[dict[str, object]] = []
        selected_option = assignment_by_type_id.get(int(item["type_id"]))
        selected_structure_id = (
            int(selected_option["structure_id"])
            if selected_option is not None
            else None
        )
        user_selected_structure_id = selected_assignments.get(int(item["type_id"]))
        # Prefer the best favorite structure when the user hasn't made an explicit choice.
        if user_selected_structure_id is None and favorite_structure_ids:
            best_fav = next(
                (
                    opt
                    for opt in sorted(item["options"], key=_standalone_sort_key)
                    if int(opt["structure_id"]) in favorite_structure_ids
                ),
                None,
            )
            if best_fav is not None:
                user_selected_structure_id = int(best_fav["structure_id"])

        for option in item["options"]:
            distance_penalty, distance_band = _structure_distance_penalty(
                anchor_option, option
            )
            adjusted_option = dict(option)
            adjusted_option["distance_band"] = distance_band
            adjusted_option["distance_label"] = _distance_label(distance_band)
            adjusted_option["distance_rank"] = _distance_rank(distance_band)
            adjusted_option["adjusted_score"] = float(
                -adjusted_option["distance_rank"] - float(distance_penalty)
            )
            adjusted_options.append(adjusted_option)

        adjusted_options.sort(
            key=lambda option: (
                (
                    0
                    if selected_structure_id
                    and int(option["structure_id"]) == selected_structure_id
                    else 1
                ),
                _standalone_sort_key(option),
                int(option["distance_rank"]),
            )
        )
        if include_all_options:
            item["options"] = adjusted_options
        elif adjusted_options:
            compact_options = [
                option
                for option in adjusted_options
                if (
                    selected_structure_id
                    and int(option["structure_id"]) == selected_structure_id
                )
                or (
                    user_selected_structure_id
                    and int(option["structure_id"]) == user_selected_structure_id
                )
            ]
            item["options"] = compact_options or [adjusted_options[0]]
        else:
            item["options"] = []
        user_selected_option = next(
            (
                option
                for option in adjusted_options
                if user_selected_structure_id
                and int(option["structure_id"]) == user_selected_structure_id
            ),
            None,
        )
        if user_selected_option is not None:
            item["selected_structure_id"] = int(user_selected_option["structure_id"])
            item["selected_structure_name"] = str(user_selected_option["name"])
        elif (
            user_selected_structure_id
            and int(item["type_id"]) in invalid_selected_structure_names
        ):
            item["selected_structure_id"] = int(user_selected_structure_id)
            item["selected_structure_name"] = invalid_selected_structure_names[
                int(item["type_id"])
            ]
        else:
            item["selected_structure_id"] = None
            item["selected_structure_name"] = ""
        if selected_option is not None:
            item["recommended_structure_id"] = int(selected_option["structure_id"])
            item["recommended_structure_name"] = str(selected_option["name"])
            selected_distance_penalty, selected_distance_band = (
                _structure_distance_penalty(
                    anchor_option,
                    selected_option,
                )
            )
            item["recommended_distance_label"] = _distance_label(selected_distance_band)
            item["recommended_distance_rank"] = _distance_rank(selected_distance_band)
            item["recommended_distance_penalty"] = float(selected_distance_penalty)
            selected_structure_ids.add(int(selected_option["structure_id"]))
        else:
            item["recommended_structure_id"] = None
            item["recommended_structure_name"] = ""
            item["recommended_distance_label"] = ""
            item["recommended_distance_rank"] = None
            item["recommended_distance_penalty"] = 0.0

    return {
        "items": planner_items,
        "structures": serialized_structures,
        "invalid_structures": invalid_structures,
        "invalid_items": invalid_items,
        "summary": {
            "has_structures": bool(resolved_bonuses_by_structure),
            "invalid_structure_count": len(invalid_structures),
            "invalid_item_count": len(invalid_items),
            "industry_qualification": industry_qualification,
            "has_full_options": bool(include_all_options),
            "anchor_structure_id": (
                int(anchor_option["structure_id"]) if anchor_option else None
            ),
            "anchor_structure_name": (
                str(anchor_option["name"]) if anchor_option else ""
            ),
            "selected_structure_count": len(selected_structure_ids),
            "structure_count": len(serialized_structures),
            "item_count": len(planner_items),
            "optimization_objective": (
                [
                    float(optimization_objective[0]),
                    float(optimization_objective[1]),
                    float(optimization_objective[2]),
                    int(optimization_objective[3]),
                    int(optimization_objective[4]),
                    int(optimization_objective[5]),
                ]
                if optimization_objective is not None
                else None
            ),
        },
    }
