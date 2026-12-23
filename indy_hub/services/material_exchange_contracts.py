"""Shared checks for automatic and manual Material Exchange assignments."""

# Standard Library
from decimal import Decimal, InvalidOperation

# Django
from django.db import transaction

# Alliance Auth
from allianceauth.authentication.models import CharacterOwnership

# AA Example App
from indy_hub.models import (
    ESIContract,
    MaterialExchangeBuyOrder,
    MaterialExchangeBuyOrderItem,
    MaterialExchangeSellOrder,
    MaterialExchangeSellOrderItem,
)
from indy_hub.utils.material_exchange_contract_check import normalize_text


class ContractConflict(Exception):
    """The contract cannot safely be applied to this order."""


def owned_character_ids(user):
    """Every character currently linked to this account can trade for it."""
    return list(
        CharacterOwnership.objects.filter(user=user).values_list(
            "character__character_id", flat=True
        )
    )


def party_error(order, contract, corporation_id, character_ids):
    if isinstance(order, MaterialExchangeSellOrder):
        if contract.issuer_id not in character_ids:
            return "issuer is not linked to the seller"
        if contract.assignee_id != corporation_id:
            return "recipient is not the hub corporation"
    else:
        if contract.issuer_corporation_id != corporation_id:
            return "issuer is not the hub corporation"
        if contract.assignee_id not in character_ids:
            return "recipient is not linked to the buyer"
    return ""


def contract_price_matches(contract, order):
    """The order total is already rounded according to the exchange pricing rules."""
    try:
        contract_price = Decimal(str(contract.price))
        expected_price = Decimal(str(order.total_price))
        reward = Decimal(str(contract.reward))
    except (InvalidOperation, TypeError):
        return False, "invalid contract price"
    if reward != 0:
        return False, f"unexpected reward {reward:,.2f} ISK"
    if contract_price != expected_price:
        return (
            False,
            f"price {contract_price:,.2f} ISK vs expected {expected_price:,.2f} ISK",
        )
    return True, f"price {contract_price:,.0f} ISK OK"


def pending_statuses(order):
    statuses = [order.Status.DRAFT, order.Status.AWAITING_VALIDATION]
    if isinstance(order, MaterialExchangeSellOrder):
        statuses.extend([order.Status.ANOMALY, order.Status.ANOMALY_REJECTED])
    return statuses


class ContractCandidates:
    """Load reservations once per task. The write path rechecks under lock."""

    def __init__(self, contracts):
        self.contracts = list(contracts)
        ids = {c.contract_id for c in self.contracts}
        titles = {normalize_text(c.title).upper() for c in self.contracts if c.title}
        self.used = set()
        self.references = set()
        for model in (MaterialExchangeSellOrder, MaterialExchangeBuyOrder):
            self.used.update(
                model.objects.filter(esi_contract_id__in=ids).values_list(
                    "esi_contract_id", flat=True
                )
            )
            self.references.update(
                normalize_text(ref)
                for ref in model.objects.filter(order_reference__in=titles).values_list(
                    "order_reference", flat=True
                )
            )

    def for_order(self, order):
        ref = normalize_text(order.order_reference)
        for contract in self.contracts:
            if order.esi_contract_id:
                if order.esi_contract_id == contract.contract_id:
                    yield contract
                continue
            if contract.contract_id in self.used:
                continue
            # A typo can be tolerated. An exact match on another order wins.
            title = normalize_text(contract.title)
            if title != ref and title in self.references:
                continue
            yield contract


def lock_contract_order(
    order, contract_id, *, statuses, get_characters=owned_character_ids, live=None
):
    """Lock the shared contract first, then the order, in the caller's transaction.

    The contract primary key serializes competing workers even across buy/sell
    tables. Keep historical links intact and refuse ambiguous legacy data.
    """
    contract = (
        ESIContract.objects.select_for_update()
        .filter(pk=contract_id, contract_type="item_exchange")
        .first()
    )
    if contract is None:
        raise ContractConflict("contract unavailable in the corporation cache")
    current = (
        type(order)
        .objects.select_for_update()
        .filter(pk=order.pk, config_id=order.config_id, status__in=statuses)
        .first()
    )
    if current is None or current.esi_contract_id not in (None, contract_id):
        raise ContractConflict("order changed or already assigned")
    if contract.corporation_id != current.config.corporation_id:
        raise ContractConflict("contract belongs to another corporation")
    for model, line_model in (
        (MaterialExchangeSellOrder, MaterialExchangeSellOrderItem),
        (MaterialExchangeBuyOrder, MaterialExchangeBuyOrderItem),
    ):
        orders = model.objects.filter(esi_contract_id=contract_id)
        lines = line_model.objects.filter(esi_contract_id=contract_id)
        if isinstance(current, model):
            orders = orders.exclude(pk=current.pk)
            lines = lines.exclude(order_id=current.pk)
        if orders.exists() or lines.exists():
            raise ContractConflict("contract already assigned to another order")
    if (
        current.items.exclude(esi_contract_id=None)
        .exclude(esi_contract_id=contract_id)
        .exists()
    ):
        raise ContractConflict("order lines refer to another contract")

    user = (
        current.seller
        if isinstance(current, MaterialExchangeSellOrder)
        else current.buyer
    )
    # Fresh ESI data may arrive before the next cache rebuild. A status-only
    # response still uses the stored parties and price.
    if live:
        if live.get("type", "item_exchange") != "item_exchange":
            raise ContractConflict("unexpected contract type")
        for field in (
            "issuer_id",
            "issuer_corporation_id",
            "assignee_id",
            "price",
            "reward",
        ):
            if field in live:
                setattr(contract, field, live[field])
    issue = party_error(
        current, contract, contract.corporation_id, get_characters(user)
    )
    if issue:
        raise ContractConflict(issue)
    valid, reason = contract_price_matches(contract, current)
    if not valid:
        raise ContractConflict(reason)
    return current, contract


def lock_manual_completion(order):
    """Apply the same checks to the administrative delivery and payment paths."""
    if order.esi_contract_id:
        locked, _contract = lock_contract_order(
            order, order.esi_contract_id, statuses=[order.status]
        )
        return locked
    # Some earlier orders were handled entirely by hand.
    current = type(order).objects.select_for_update().get(pk=order.pk)
    if (
        current.esi_contract_id
        or current.status != order.status
        or current.items.filter(esi_contract_id__isnull=False).exists()
    ):
        raise ContractConflict("order or contract assignment changed")
    return current


@transaction.atomic
def assign_pending_contract(order, contract_id):
    """Reserve a checked contract without bypassing automatic item validation."""
    current, contract = lock_contract_order(
        order, contract_id, statuses=pending_statuses(order)
    )
    if contract.status not in {
        "outstanding",
        "in_progress",
        "finished",
        "finished_issuer",
        "finished_contractor",
    }:
        raise ContractConflict("contract is not active or finished")
    current.esi_contract_id = contract_id
    current.save(update_fields=["esi_contract_id", "updated_at"])
    current.items.update(
        esi_contract_id=contract_id,
        esi_contract_validated=False,
        esi_validation_checked_at=None,
    )
