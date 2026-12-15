# Standard Library
import random
import secrets
from datetime import date, datetime, timedelta
from datetime import timezone as datetime_timezone
from decimal import ROUND_CEILING, Decimal

# Django
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

from .utils.eve import is_reaction_blueprint


def generate_order_reference():
    """Generate a random order reference like INDY-1234567890"""
    return f"INDY-{random.randint(1000000000, 9999999999)}"


PROJECT_REF_BASE36_ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyz"
PROJECT_REF_LENGTH = 10


def generate_production_project_ref() -> str:
    """Generate a random fixed-width base36 code for production projects."""

    return "".join(
        secrets.choice(PROJECT_REF_BASE36_ALPHABET) for _ in range(PROJECT_REF_LENGTH)
    )


class BlueprintManager(models.Manager):
    """Manager for Blueprint operations (local only)"""

    pass


class IndustryJobManager(models.Manager):
    """Manager for Industry Job operations (local only)"""

    pass


class Blueprint(models.Model):
    class OwnerKind(models.TextChoices):
        CHARACTER = "character", _("Character-owned")
        CORPORATION = "corporation", _("Corporation-owned")

    class BPType(models.TextChoices):
        REACTION = "REACTION", "Reaction"
        ORIGINAL = "ORIGINAL", "Original"
        COPY = "COPY", "Copy"

    owner_user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="blueprints"
    )
    character_id = models.BigIntegerField(blank=True, null=True)
    corporation_id = models.BigIntegerField(blank=True, null=True)
    corporation_name = models.CharField(max_length=255, blank=True)
    item_id = models.BigIntegerField(unique=True)
    blueprint_id = models.BigIntegerField(blank=True, null=True)
    type_id = models.IntegerField()
    location_id = models.BigIntegerField()
    location_name = models.CharField(max_length=255, blank=True)
    location_flag = models.CharField(max_length=50)
    quantity = models.IntegerField()
    owner_kind = models.CharField(
        max_length=16,
        choices=OwnerKind.choices,
        default=OwnerKind.CHARACTER,
    )
    bp_type = models.CharField(
        max_length=16,
        choices=BPType.choices,
        default=BPType.ORIGINAL,
    )
    time_efficiency = models.IntegerField(default=0)
    material_efficiency = models.IntegerField(default=0)
    runs = models.IntegerField(default=0)
    character_name = models.CharField(max_length=255, blank=True)
    type_name = models.CharField(max_length=255, blank=True)
    last_updated = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)
    objects = BlueprintManager()

    class Meta:
        verbose_name = "Blueprint"
        verbose_name_plural = "Blueprints"
        db_table = "indy_hub_indyblueprint"
        indexes = [
            models.Index(
                fields=["character_id", "type_id"],
                name="indy_hub_bl_charact_bfe16f_idx",
            ),
            models.Index(
                fields=["owner_user", "last_updated"],
                name="indy_hub_bl_owner_u_47cf92_idx",
            ),
            models.Index(
                fields=["owner_kind", "corporation_id", "type_id"],
                name="indy_hub_bl_corp_scope_idx",
            ),
        ]
        permissions = [
            ("can_access_indy_hub", "can access Indy_Hub"),
            (
                "can_manage_corp_bp_requests",
                "can admin Corp",
            ),
            (
                "can_manage_material_hub",
                "can admin MatExchange",
            ),
        ]
        default_permissions = ()  # Disable Django's add/change/delete/view permissions

    def __str__(self):
        if self.is_corporate:
            anchor = self.corporation_name or self.corporation_id or "corp"
        else:
            anchor = self.character_name or self.character_id or "character"
        return f"{self.type_name or self.type_id} @ {anchor}"

    @property
    def is_original(self):
        return self.bp_type == self.BPType.ORIGINAL

    @property
    def is_copy(self):
        return self.bp_type in {self.BPType.COPY, "STACK"}

    @property
    def is_reaction(self):
        return self.bp_type == self.BPType.REACTION

    @property
    def is_corporate(self) -> bool:
        return self.owner_kind == self.OwnerKind.CORPORATION

    @property
    def quantity_display(self):
        """Human-readable quantity display"""
        if self.is_reaction:
            return "Reaction"
        if self.is_original:
            return "Original"
        if self.is_copy:
            runs = self.runs or 0
            return f"Copy ({runs} runs)" if runs else "Copy"
        return "Unknown"

    @property
    def product_type_id(self):
        """
        Attempts to determine the product type ID from blueprint type ID.
        For most blueprints in EVE: product_id = blueprint_id - 1
        Returns the type_id to use for icon display.
        """
        try:
            # Most blueprints follow the pattern: blueprint_type_id = product_type_id + 1
            potential_product_id = self.type_id - 1

            # Basic validation - product IDs should be positive
            if potential_product_id > 0:
                return potential_product_id
            else:
                # If calculation gives invalid result, return blueprint type_id
                return self.type_id
        except (TypeError, ValueError):
            # Fallback to blueprint type_id if calculation fails
            return self.type_id

    @property
    def icon_type_id(self):
        """
        Returns the type ID to use for displaying the blueprint icon.
        Uses product type ID when possible, falls back to blueprint type ID.
        """
        return self.product_type_id

    @property
    def me_progress_percentage(self):
        """Returns ME progress as percentage (0-100) for progress bar"""
        return int(min(100, (self.material_efficiency / 10.0) * 100))

    @property
    def te_progress_percentage(self):
        """Returns TE progress as percentage (0-100) for progress bar"""
        return int(min(100, (self.time_efficiency / 20.0) * 100))

    @classmethod
    def classify_bp_type(
        cls,
        *,
        quantity: int | None,
        type_name: str | None,
        type_id: int | None,
        runs: int | None = None,
    ) -> str:
        if type_id and is_reaction_blueprint(type_id):
            return cls.BPType.REACTION

        name = (type_name or "").lower()
        if "formula" in name or "reaction" in name:
            return cls.BPType.REACTION

        if quantity == -1 or runs == -1:
            return cls.BPType.ORIGINAL
        if quantity == -2:
            return cls.BPType.COPY
        if quantity and quantity > 0:
            return cls.BPType.COPY

        return cls.BPType.ORIGINAL

    def save(self, *args, **kwargs):
        self.bp_type = self.classify_bp_type(
            quantity=self.quantity,
            type_name=self.type_name,
            type_id=self.type_id,
            runs=self.runs,
        )
        if self.bp_type == "STACK":
            self.bp_type = self.BPType.COPY

        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            kwargs["update_fields"] = set(update_fields) | {"bp_type"}

        super().save(*args, **kwargs)


class IndustryJob(models.Model):
    owner_user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="industry_jobs"
    )
    character_id = models.BigIntegerField(blank=True, null=True)
    corporation_id = models.BigIntegerField(blank=True, null=True)
    corporation_name = models.CharField(max_length=255, blank=True)
    owner_kind = models.CharField(
        max_length=16,
        choices=Blueprint.OwnerKind.choices,
        default=Blueprint.OwnerKind.CHARACTER,
    )
    job_id = models.IntegerField(unique=True)
    installer_id = models.IntegerField()
    station_id = models.BigIntegerField(blank=True, null=True)
    location_name = models.CharField(max_length=255, blank=True)
    activity_id = models.IntegerField()
    blueprint_id = models.BigIntegerField()
    blueprint_type_id = models.IntegerField()
    runs = models.IntegerField()
    cost = models.DecimalField(max_digits=20, decimal_places=2, blank=True, null=True)
    licensed_runs = models.IntegerField(blank=True, null=True)
    probability = models.FloatField(blank=True, null=True)
    product_type_id = models.IntegerField(blank=True, null=True)
    status = models.CharField(max_length=20)
    duration = models.IntegerField()
    start_date = models.DateTimeField()
    end_date = models.DateTimeField()
    pause_date = models.DateTimeField(blank=True, null=True)
    completed_date = models.DateTimeField(blank=True, null=True)
    completed_character_id = models.IntegerField(blank=True, null=True)
    successful_runs = models.IntegerField(blank=True, null=True)
    job_completed_notified = models.BooleanField(default=False)
    # Cached names for admin display
    activity_name = models.CharField(max_length=100, blank=True)
    blueprint_type_name = models.CharField(max_length=255, blank=True)
    product_type_name = models.CharField(max_length=255, blank=True)
    character_name = models.CharField(max_length=255, blank=True)
    last_updated = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)
    objects = IndustryJobManager()

    class Meta:
        verbose_name = "Industry Job"
        verbose_name_plural = "Industry Jobs"
        indexes = [
            models.Index(
                fields=["character_id", "status"], name="indy_hub_in_charact_9ec4da_idx"
            ),
            models.Index(
                fields=["owner_user", "start_date"],
                name="indy_hub_in_owner_u_b59db7_idx",
            ),
            models.Index(
                fields=["activity_id", "status"], name="indy_hub_in_activit_8408d4_idx"
            ),
            models.Index(
                fields=["owner_kind", "corporation_id", "status"],
                name="indy_hub_in_corp_scope_idx",
            ),
        ]
        default_permissions = ()

    def __str__(self):
        if self.owner_kind == Blueprint.OwnerKind.CORPORATION:
            anchor = self.corporation_name or self.corporation_id or "corp"
        else:
            anchor = self.character_name or self.character_id or "character"
        return f"Job {self.job_id} ({self.status}) for {anchor}"

    @property
    def is_active(self):
        # Active only if status is active and end_date is in the future
        return (
            self.status == "active" and self.end_date and self.end_date > timezone.now()
        )

    @property
    def is_completed(self):
        # Completed when status flags delivered/ready or if end_date has passed
        if self.status in ["delivered", "ready"]:
            return True
        # treat overdue active jobs as completed
        return self.end_date and self.end_date <= timezone.now()

    @property
    def display_end_date(self):
        date_value = self.completed_date or self.end_date
        if date_value:
            return timezone.localtime(date_value).strftime("%Y-%m-%d %H:%M")
        return "Completed" if self.is_completed else ""

    @property
    def progress_percent(self):
        """Compute job progress percentage based on start and end dates."""
        if self.is_completed:
            return 100
        if self.start_date and self.end_date:
            total = (self.end_date - self.start_date).total_seconds()
            if total <= 0:
                return 100
            elapsed = (timezone.now() - self.start_date).total_seconds()
            percent = (elapsed / total) * 100
            return int(max(0, min(100, percent)))
        return 0

    @property
    def display_eta(self):
        """Return formatted remaining time or Completed for jobs."""
        if self.is_completed:
            return _("Completed")
        if not self.end_date:
            return ""

        now = timezone.now()
        if self.end_date > now:
            remaining = self.end_date - now
            total_seconds = int(remaining.total_seconds())

            weeks, remainder = divmod(total_seconds, 7 * 24 * 3600)
            days, remainder = divmod(remainder, 24 * 3600)
            hours, remainder = divmod(remainder, 3600)
            minutes, seconds = divmod(remainder, 60)

            parts: list[str] = []
            if weeks:
                parts.append(
                    ngettext("%(count)d week", "%(count)d weeks", weeks)
                    % {"count": weeks}
                )
            if days:
                parts.append(
                    ngettext("%(count)d day", "%(count)d days", days) % {"count": days}
                )
            if hours:
                parts.append(
                    ngettext("%(count)d hour", "%(count)d hours", hours)
                    % {"count": hours}
                )
            if minutes:
                parts.append(
                    ngettext(
                        "%(count)d minute",
                        "%(count)d minutes",
                        minutes,
                    )
                    % {"count": minutes}
                )
            if seconds and not (weeks or days or hours):
                parts.append(
                    ngettext(
                        "%(count)d second",
                        "%(count)d seconds",
                        seconds,
                    )
                    % {"count": seconds}
                )

            if not parts:
                parts.append(
                    ngettext(
                        "%(count)d second",
                        "%(count)d seconds",
                        seconds,
                    )
                    % {"count": seconds}
                )

            return ", ".join(parts)

        return _("Completed")

    @property
    def icon_url(self):
        """
        Returns the appropriate icon URL based on the job activity.
        """
        size = 32  # Default icon size for jobs

        # Copying jobs always show the resulting blueprint copy image when possible
        if self.activity_id == 5:
            copy_type_id = self.product_type_id or self.blueprint_type_id
            return f"https://images.evetech.net/types/{copy_type_id}/bpc?size={size}"

        # When blueprint and product IDs match, prefer the blueprint original artwork
        if self.product_type_id and self.blueprint_type_id == self.product_type_id:
            return (
                "https://images.evetech.net/types/"
                f"{self.product_type_id}/bp?size={size}"
            )

        # Otherwise favour the product icon if available
        if self.product_type_id:
            return (
                "https://images.evetech.net/types/"
                f"{self.product_type_id}/icon?size={size}"
            )

        # Fallback for missing product IDs – display the blueprint artwork
        return (
            "https://images.evetech.net/types/"
            f"{self.blueprint_type_id}/bp?size={size}"
        )


class IndustrySkillSnapshot(models.Model):
    owner_user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="industry_skill_snapshots"
    )
    character_id = models.BigIntegerField(unique=True)
    skill_levels = models.JSONField(default=dict, blank=True)
    mass_production_level = models.PositiveSmallIntegerField(default=0)
    advanced_mass_production_level = models.PositiveSmallIntegerField(default=0)
    laboratory_operation_level = models.PositiveSmallIntegerField(default=0)
    advanced_laboratory_operation_level = models.PositiveSmallIntegerField(default=0)
    mass_reactions_level = models.PositiveSmallIntegerField(default=0)
    advanced_mass_reactions_level = models.PositiveSmallIntegerField(default=0)
    trained_mass_production_level = models.PositiveSmallIntegerField(default=0)
    trained_advanced_mass_production_level = models.PositiveSmallIntegerField(default=0)
    trained_laboratory_operation_level = models.PositiveSmallIntegerField(default=0)
    trained_advanced_laboratory_operation_level = models.PositiveSmallIntegerField(
        default=0
    )
    trained_mass_reactions_level = models.PositiveSmallIntegerField(default=0)
    trained_advanced_mass_reactions_level = models.PositiveSmallIntegerField(default=0)
    last_updated = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Industry Skill Snapshot"
        verbose_name_plural = "Industry Skill Snapshots"
        indexes = [
            models.Index(
                fields=["owner_user", "character_id"],
                name="indy_hub_skill_user_char_idx",
            ),
        ]
        default_permissions = ()

    def __str__(self) -> str:
        return f"Skills for {self.character_id}"

    @property
    def is_alpha_clone(self) -> bool:
        # Alpha clone detection: when an account is downgraded from omega to
        # alpha, EVE keeps the trained skill level intact but caps the active
        # level (often at 5 for non-alpha-eligible skills). Therefore any
        # `trained > active` mismatch is a reliable signal that the character
        # is currently an alpha clone. Omega characters always have
        # `trained == active` for every skill.
        levels = self.skill_levels or {}
        if not isinstance(levels, dict):
            return False
        for entry in levels.values():
            if not isinstance(entry, dict):
                continue
            try:
                active = int(entry.get("active") or 0)
                trained = int(entry.get("trained") or 0)
            except (TypeError, ValueError):
                continue
            if trained > active:
                return True
        return False

    def get_skill_level(self, skill_id: int, *, trained: bool = False) -> int:
        from .services.industry_skills import get_snapshot_skill_level

        return get_snapshot_skill_level(self, skill_id, trained=trained)

    @property
    def manufacturing_slots(self) -> int:
        return 1 + self.mass_production_level + self.advanced_mass_production_level

    @property
    def research_slots(self) -> int:
        return (
            1
            + self.laboratory_operation_level
            + self.advanced_laboratory_operation_level
        )

    @property
    def reaction_slots(self) -> int:
        return 1 + self.mass_reactions_level + self.advanced_mass_reactions_level

    @property
    def progress_percent(self):
        """Compute job progress percentage based on start and end dates"""
        if self.start_date and self.end_date:
            total = (self.end_date - self.start_date).total_seconds()
            if total <= 0:
                return 100
            elapsed = (timezone.now() - self.start_date).total_seconds()
            percent = (elapsed / total) * 100
            return int(max(0, min(100, percent)))
        return 0

    @property
    def display_eta(self):
        """Return formatted remaining time or Completed for jobs"""
        if not self.end_date:
            return ""

        now = timezone.now()
        if self.end_date > now:
            remaining = self.end_date - now
            total_seconds = int(remaining.total_seconds())

            weeks, remainder = divmod(total_seconds, 7 * 24 * 3600)
            days, remainder = divmod(remainder, 24 * 3600)
            hours, remainder = divmod(remainder, 3600)
            minutes, seconds = divmod(remainder, 60)

            parts: list[str] = []
            if weeks:
                parts.append(
                    ngettext("%(count)d week", "%(count)d weeks", weeks)
                    % {"count": weeks}
                )
            if days:
                parts.append(
                    ngettext("%(count)d day", "%(count)d days", days) % {"count": days}
                )
            if hours:
                parts.append(
                    ngettext("%(count)d hour", "%(count)d hours", hours)
                    % {"count": hours}
                )
            if minutes:
                parts.append(
                    ngettext(
                        "%(count)d minute",
                        "%(count)d minutes",
                        minutes,
                    )
                    % {"count": minutes}
                )
            if seconds and not (weeks or days or hours):
                parts.append(
                    ngettext(
                        "%(count)d second",
                        "%(count)d seconds",
                        seconds,
                    )
                    % {"count": seconds}
                )

            if not parts:
                parts.append(
                    ngettext(
                        "%(count)d second",
                        "%(count)d seconds",
                        seconds,
                    )
                    % {"count": seconds}
                )

            return ", ".join(parts)

        return _("Completed")


class CharacterRoles(models.Model):
    owner_user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="character_roles"
    )
    character_id = models.BigIntegerField(unique=True)
    corporation_id = models.BigIntegerField(blank=True, null=True)
    roles = models.JSONField(default=list, blank=True)
    roles_at_hq = models.JSONField(default=list, blank=True)
    roles_at_base = models.JSONField(default=list, blank=True)
    roles_at_other = models.JSONField(default=list, blank=True)
    last_updated = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Character Roles"
        verbose_name_plural = "Character Roles"
        indexes = [
            models.Index(
                fields=["owner_user", "character_id"],
                name="indy_hub_roles_user_char_idx",
            ),
            models.Index(
                fields=["corporation_id"],
                name="indy_hub_roles_corp_idx",
            ),
            models.Index(
                fields=["last_updated"],
                name="indy_hub_roles_updated_idx",
            ),
        ]
        default_permissions = ()

    def __str__(self) -> str:
        return f"Roles for {self.character_id}"


class BlueprintCopyRequest(models.Model):
    # Blueprint identity (anonymized, deduped by type_id, ME, TE)
    type_id = models.IntegerField()
    material_efficiency = models.IntegerField()
    time_efficiency = models.IntegerField()
    requested_by = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="bp_copy_requests"
    )
    runs_requested = models.IntegerField(default=1)
    copies_requested = models.IntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    fulfilled = models.BooleanField(default=False)
    fulfilled_at = models.DateTimeField(null=True, blank=True)
    fulfilled_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="bp_copy_requests_fulfilled",
    )
    delivered = models.BooleanField(default=False)
    delivered_at = models.DateTimeField(null=True, blank=True)
    # No direct link to owner(s) to preserve anonymity

    class Meta:
        default_permissions = ()
        indexes = [
            models.Index(
                fields=(
                    "type_id",
                    "material_efficiency",
                    "time_efficiency",
                    "fulfilled",
                ),
                name="indy_copy_req_lookup",
            ),
            models.Index(
                fields=("requested_by", "fulfilled"),
                name="indy_copy_req_user_state",
            ),
            models.Index(
                fields=("requested_by", "fulfilled", "delivered"),
                name="indy_copy_req_user_deliv",
            ),
            models.Index(
                fields=(
                    "type_id",
                    "material_efficiency",
                    "time_efficiency",
                    "fulfilled",
                    "delivered",
                ),
                name="indy_copy_req_key_state",
            ),
        ]

    def __str__(self):
        return f"Copy request: {self.type_id} ME{self.material_efficiency} TE{self.time_efficiency} by {self.requested_by.username}"


class BlueprintCopyOffer(models.Model):
    class ProposalRole(models.TextChoices):
        BUYER = "buyer", "Buyer"
        SELLER = "seller", "Builder"

    request = models.ForeignKey(
        "BlueprintCopyRequest", on_delete=models.CASCADE, related_name="offers"
    )
    owner = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="bp_copy_offers"
    )
    status = models.CharField(
        max_length=16,
        choices=[
            ("accepted", "Accepted"),
            ("conditional", "Conditional"),
            ("rejected", "Rejected"),
        ],
    )
    message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    accepted_by_buyer = models.BooleanField(default=False)
    accepted_at = models.DateTimeField(null=True, blank=True)
    accepted_by_seller = models.BooleanField(default=False)
    source_scope = models.CharField(
        max_length=16,
        choices=[
            ("personal", "Personal"),
            ("corporation", "Corporation"),
        ],
        blank=True,
        null=True,
    )
    proposed_amount = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        blank=True,
        null=True,
    )
    proposed_by_role = models.CharField(
        max_length=16,
        choices=ProposalRole.choices,
        blank=True,
    )
    proposed_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        unique_together = ("request", "owner")
        default_permissions = ()

    def ensure_chat(self):
        """Return (and create if needed) the chat associated with this offer."""
        chat, created = BlueprintCopyChat.objects.get_or_create(
            offer=self,
            defaults={
                "request": self.request,
                "buyer": self.request.requested_by,
                "seller": self.owner,
            },
        )
        if not created and not chat.is_open:
            chat.reopen()
        return chat


class BlueprintCopyChat(models.Model):
    class CloseReason(models.TextChoices):
        REQUEST_WITHDRAWN = "request_closed", "Request closed"
        OFFER_ACCEPTED = "offer_accepted", "Offer accepted"
        OFFER_REJECTED = "offer_rejected", "Offer rejected"
        EXPIRED = "expired", "Expired"
        MANUAL = "manual", "Closed"
        REOPENED = "reopened", "Reopened"

    request = models.ForeignKey(
        BlueprintCopyRequest,
        on_delete=models.CASCADE,
        related_name="chats",
    )
    offer = models.OneToOneField(
        BlueprintCopyOffer,
        on_delete=models.CASCADE,
        related_name="chat",
    )
    buyer = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="bp_copy_chats_as_buyer",
    )
    seller = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="bp_copy_chats_as_seller",
    )
    is_open = models.BooleanField(default=True)
    closed_reason = models.CharField(max_length=32, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_message_at = models.DateTimeField(null=True, blank=True)
    last_message_role = models.CharField(max_length=16, blank=True, null=True)
    buyer_last_seen_at = models.DateTimeField(null=True, blank=True)
    seller_last_seen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        default_permissions = ()
        indexes = [
            models.Index(fields=["request_id", "is_open"], name="bp_copy_chat_state"),
            models.Index(fields=["buyer_id"], name="bp_copy_chat_buyer"),
            models.Index(fields=["seller_id"], name="bp_copy_chat_seller"),
        ]

    def __str__(self):
        return f"Chat for request {self.request_id} / offer {self.offer_id}"

    def role_for(self, user: User) -> str | None:
        if user.id == self.buyer_id:
            return "buyer"
        if user.id == self.seller_id:
            return "seller"
        return None

    def close(self, *, reason: str) -> None:
        if not self.is_open:
            if reason and reason != self.closed_reason:
                self.closed_reason = reason
                self.save(update_fields=["closed_reason", "updated_at"])
            return
        self.is_open = False
        self.closed_reason = reason
        self.closed_at = timezone.now()
        self.save(update_fields=["is_open", "closed_reason", "closed_at", "updated_at"])

    def reopen(self, *, reason: str | None = "") -> None:
        updates = {}
        if not self.is_open:
            self.is_open = True
            updates["is_open"] = True
        if reason is not None:
            self.closed_reason = reason
            updates["closed_reason"] = reason
        self.closed_at = None
        updates["closed_at"] = None
        if updates:
            update_fields = list(updates.keys())
            update_fields.append("updated_at")
            self.save(update_fields=update_fields)

    def register_message(self, *, sender_role: str | None = None) -> None:
        now = timezone.now()
        updates = {"last_message_at": now, "updated_at": now}
        self.last_message_at = now
        self.updated_at = now

        if sender_role:
            updates["last_message_role"] = sender_role
            self.last_message_role = sender_role
            if sender_role == BlueprintCopyMessage.SenderRole.BUYER:
                updates["buyer_last_seen_at"] = now
                self.buyer_last_seen_at = now
            elif sender_role == BlueprintCopyMessage.SenderRole.SELLER:
                updates["seller_last_seen_at"] = now
                self.seller_last_seen_at = now

        self.save(update_fields=list(updates.keys()))

    def mark_seen(self, role: str, *, force: bool = False) -> None:
        if role not in {"buyer", "seller"}:
            return

        field = "buyer_last_seen_at" if role == "buyer" else "seller_last_seen_at"
        last_seen = getattr(self, field)
        target_timestamp = self.last_message_at

        if force:
            now = timezone.now()
            setattr(self, field, now)
            self.save(update_fields=[field, "updated_at"])
            return

        if not target_timestamp:
            if not last_seen:
                now = timezone.now()
                setattr(self, field, now)
                self.save(update_fields=[field, "updated_at"])
            return

        if self.last_message_role in {
            None,
            "",
            role,
            BlueprintCopyMessage.SenderRole.SYSTEM,
        }:
            if not last_seen:
                now = timezone.now()
                setattr(self, field, now)
                self.save(update_fields=[field, "updated_at"])
            return

        if last_seen and last_seen >= target_timestamp:
            return

        now = timezone.now()
        setattr(self, field, now)
        self.save(update_fields=[field, "updated_at"])

    def has_unread_for(self, role: str) -> bool:
        if role not in {"buyer", "seller"}:
            return False

        if not self.last_message_at:
            return False

        if self.last_message_role in {
            None,
            "",
            role,
            BlueprintCopyMessage.SenderRole.SYSTEM,
        }:
            return False

        last_seen = (
            self.buyer_last_seen_at if role == "buyer" else self.seller_last_seen_at
        )
        if not last_seen:
            return True
        return last_seen < self.last_message_at


class BlueprintCopyMessage(models.Model):
    class SenderRole(models.TextChoices):
        BUYER = "buyer", "Buyer"
        SELLER = "seller", "Builder"
        SYSTEM = "system", "System"

    chat = models.ForeignKey(
        BlueprintCopyChat,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    sender = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="bp_copy_messages",
        null=True,
        blank=True,
    )
    sender_role = models.CharField(
        max_length=16,
        choices=SenderRole.choices,
    )
    content = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["chat_id", "created_at"], name="bp_copy_msg_chat"),
        ]

    def __str__(self):
        return f"ChatMessage {self.id} in chat {self.chat_id}"

    def clean(self):
        super().clean()
        content = (self.content or "").strip()
        if not content:
            raise ValidationError("Message content cannot be empty.")
        if len(content) > 2000:
            raise ValidationError("Message content cannot exceed 2000 characters.")
        self.content = content


class UserOnboardingProgress(models.Model):
    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="indy_onboarding",
    )
    dismissed = models.BooleanField(default=False)
    manual_steps = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()
        verbose_name = _("Onboarding progress")
        verbose_name_plural = _("Onboarding progress")

    def __str__(self):
        return f"Onboarding for {self.user.username}"

    def mark_step(self, key: str, completed: bool) -> None:
        manual = self.manual_steps.copy()
        if completed:
            manual[key] = True
        else:
            manual.pop(key, None)
        self.manual_steps = manual


class IndyHubUserUsage(models.Model):
    PAGE_USAGE_RETENTION_DAYS = 90
    PAGE_USAGE_MAX_KEYS = 64

    """Simple usage history and rolling activity counters per user."""

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="indy_hub_usage",
    )
    first_used_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    total_usage_count = models.PositiveIntegerField(default=0)
    activity_7d_count = models.PositiveIntegerField(default=0)
    activity_30d_count = models.PositiveIntegerField(default=0)
    daily_usage = models.JSONField(default=dict, blank=True)
    page_usage = models.JSONField(default=dict, blank=True)
    rollup_synced_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()
        verbose_name = _("Indy Hub usage")
        verbose_name_plural = _("Indy Hub usage")
        indexes = [
            models.Index(fields=["last_used_at"], name="indy_usage_last_used_idx"),
            models.Index(fields=["activity_30d_count"], name="indy_usage_30d_idx"),
        ]

    def __str__(self) -> str:
        return f"Indy usage for {self.user.username}"

    def register_usage(
        self,
        at=None,
        *,
        page_path: str | None = None,
        page_label: str | None = None,
    ) -> None:
        """Record a usage hit and refresh rolling activity windows."""
        moment = at or timezone.now()
        today = moment.date()
        start_7d = today - timedelta(days=6)
        start_30d = today - timedelta(days=29)

        def _normalize_daily_counts(raw_counts) -> dict[str, int]:
            normalized_counts: dict[str, int] = {}
            if not isinstance(raw_counts, dict):
                return normalized_counts
            for day_key, count in (raw_counts or {}).items():
                try:
                    day = date.fromisoformat(str(day_key))
                    normalized_count = int(count)
                except (TypeError, ValueError):
                    continue
                if normalized_count <= 0 or day < start_30d:
                    continue
                normalized_counts[day.isoformat()] = normalized_count
            return normalized_counts

        normalized_daily = _normalize_daily_counts(self.daily_usage)

        today_key = today.isoformat()
        normalized_daily[today_key] = normalized_daily.get(today_key, 0) + 1

        activity_7d = 0
        activity_30d = 0
        for day_key, count in normalized_daily.items():
            day = date.fromisoformat(day_key)
            if day >= start_30d:
                activity_30d += count
            if day >= start_7d:
                activity_7d += count

        if not self.first_used_at or moment < self.first_used_at:
            self.first_used_at = moment
        if not self.last_used_at or moment > self.last_used_at:
            self.last_used_at = moment
        self.total_usage_count = int(self.total_usage_count or 0) + 1
        self.activity_7d_count = activity_7d
        self.activity_30d_count = activity_30d
        self.daily_usage = normalized_daily

        if page_path:
            page_key = str(page_path).strip() or "unknown"
            normalized_page_usage = dict(self.page_usage or {})
            page_entry = normalized_page_usage.get(page_key) or {}
            page_daily_usage = _normalize_daily_counts(page_entry.get("daily_usage"))
            page_daily_usage[today_key] = page_daily_usage.get(today_key, 0) + 1
            normalized_page_usage[page_key] = {
                "label": (
                    str(page_label).strip()
                    if page_label
                    else str(page_entry.get("label") or page_key).strip()
                )
                or page_key,
                "path": page_key,
                "total_usage_count": int(page_entry.get("total_usage_count") or 0) + 1,
                "first_used_at": page_entry.get("first_used_at") or moment.isoformat(),
                "last_used_at": moment.isoformat(),
                "daily_usage": page_daily_usage,
            }

            retention_cutoff = moment - timedelta(days=self.PAGE_USAGE_RETENTION_DAYS)

            def _parse_entry_last_used(raw_value):
                if not raw_value:
                    return None
                if hasattr(raw_value, "tzinfo"):
                    return raw_value
                try:
                    return datetime.fromisoformat(str(raw_value))
                except (TypeError, ValueError):
                    return None

            def _normalize_entry_last_used(raw_value):
                parsed = _parse_entry_last_used(raw_value)
                if not parsed:
                    return None
                if parsed.tzinfo is None:
                    return parsed.replace(tzinfo=datetime_timezone.utc)
                return parsed

            retained_page_usage: dict[str, dict[str, object]] = {}
            for key, entry in normalized_page_usage.items():
                if not isinstance(entry, dict):
                    continue
                last_used_at = _normalize_entry_last_used(entry.get("last_used_at"))
                if last_used_at and last_used_at < retention_cutoff:
                    continue
                retained_page_usage[str(key)] = entry

            if len(retained_page_usage) > self.PAGE_USAGE_MAX_KEYS:

                def _entry_last_used_sort_value(entry) -> float:
                    parsed = _normalize_entry_last_used(entry.get("last_used_at"))
                    if not parsed:
                        return float("-inf")
                    return parsed.timestamp()

                sorted_entries = sorted(
                    retained_page_usage.items(),
                    key=lambda item: (
                        _entry_last_used_sort_value(item[1]),
                        int(item[1].get("total_usage_count") or 0),
                    ),
                    reverse=True,
                )
                retained_page_usage = dict(sorted_entries[: self.PAGE_USAGE_MAX_KEYS])

            self.page_usage = retained_page_usage


class IndyHubUsageDailyRollup(models.Model):
    """Prepared daily usage counters used by global administration analytics."""

    OVERALL_PAGE_KEY = ""

    usage = models.ForeignKey(
        IndyHubUserUsage,
        on_delete=models.CASCADE,
        related_name="daily_rollups",
    )
    usage_day = models.DateField()
    page_key = models.CharField(max_length=255, blank=True, default="")
    page_label = models.CharField(max_length=255, blank=True, default="")
    usage_count = models.PositiveBigIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()
        verbose_name = _("Indy Hub daily usage rollup")
        verbose_name_plural = _("Indy Hub daily usage rollups")
        constraints = [
            models.UniqueConstraint(
                fields=["usage", "usage_day", "page_key"],
                name="indy_usage_rollup_unique",
            ),
        ]
        indexes = [
            models.Index(
                fields=["usage_day", "page_key"],
                name="indy_rollup_day_page_idx",
            ),
            models.Index(
                fields=["usage", "usage_day"],
                name="indy_rollup_usage_day_idx",
            ),
        ]

    def __str__(self) -> str:
        scope = self.page_key or "all pages"
        return f"{self.usage_id} · {scope} · {self.usage_day}"


class AdminUserStatus(models.Model):
    """Local read model used by the scalable user-administration listing."""

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="indy_hub_admin_status",
    )
    main_character_id = models.BigIntegerField(null=True, blank=True)
    main_character_name = models.CharField(max_length=255, blank=True)
    corporation_id = models.BigIntegerField(null=True, blank=True)
    corporation_name = models.CharField(max_length=255, blank=True)

    scope_blueprints = models.BooleanField(default=False)
    scope_jobs = models.BooleanField(default=False)
    scope_assets = models.BooleanField(default=False)
    scope_skills = models.BooleanField(default=False)
    scope_online = models.BooleanField(default=False)
    scope_complete = models.BooleanField(default=False)
    scope_score = models.PositiveSmallIntegerField(default=0)

    settings_score = models.PositiveSmallIntegerField(default=0)
    notifications_enabled = models.BooleanField(default=False)

    last_used_at = models.DateTimeField(null=True, blank=True)
    activity_30d_count = models.PositiveIntegerField(default=0)
    total_usage_count = models.PositiveBigIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()
        verbose_name = _("Admin user status")
        verbose_name_plural = _("Admin user statuses")
        indexes = [
            models.Index(
                fields=["main_character_name"], name="indy_admin_char_name_idx"
            ),
            models.Index(fields=["corporation_id"], name="indy_admin_corp_id_idx"),
            models.Index(fields=["corporation_name"], name="indy_admin_corp_name_idx"),
            models.Index(fields=["scope_complete"], name="indy_admin_scope_ok_idx"),
            models.Index(fields=["last_used_at"], name="indy_admin_last_used_idx"),
            models.Index(fields=["activity_30d_count"], name="indy_admin_activity_idx"),
            models.Index(fields=["total_usage_count"], name="indy_admin_usage_idx"),
        ]

    def __str__(self) -> str:
        return f"Admin status for {self.user_id}"


class UserFavoriteStructure(models.Model):
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="favorite_structures",
    )
    structure = models.ForeignKey(
        "IndustryStructure",
        on_delete=models.CASCADE,
        related_name="favorited_by",
    )

    class Meta:
        unique_together = [("user", "structure")]
        default_permissions = ()
        verbose_name = _("Favorite structure")
        verbose_name_plural = _("Favorite structures")

    def __str__(self):
        return f"{self.user.username} → {self.structure_id}"


class CharacterSettings(models.Model):
    """
    Collect per-character user preferences.
    """

    SCOPE_NONE = "none"
    SCOPE_CORPORATION = "corporation"
    SCOPE_ALLIANCE = "alliance"
    SCOPE_EVERYONE = "everyone"
    COPY_SHARING_SCOPE_CHOICES = [
        (SCOPE_NONE, "None"),
        (SCOPE_CORPORATION, "Corporation"),
        (SCOPE_ALLIANCE, "Alliance"),
        (SCOPE_EVERYONE, "Everyone"),
    ]

    NOTIFY_DISABLED = "disabled"
    NOTIFY_IMMEDIATE = "immediate"
    NOTIFY_DAILY = "daily"
    NOTIFY_WEEKLY = "weekly"
    NOTIFY_MONTHLY = "monthly"
    NOTIFY_CUSTOM = "custom"
    NOTIFY_CUSTOM_HOURS = "custom_hours"

    JOB_NOTIFICATION_FREQUENCY_CHOICES = [
        (NOTIFY_DISABLED, "Disabled"),
        (NOTIFY_IMMEDIATE, "Immediate"),
        (NOTIFY_DAILY, "Daily digest"),
        (NOTIFY_WEEKLY, "Weekly digest"),
        (NOTIFY_MONTHLY, "Monthly digest"),
        (NOTIFY_CUSTOM, "Custom cadence"),
        (NOTIFY_CUSTOM_HOURS, "Hourly digest"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE)
    character_id = models.BigIntegerField()
    jobs_notify_completed = models.BooleanField(default=False)
    jobs_notify_frequency = models.CharField(
        max_length=20,
        choices=JOB_NOTIFICATION_FREQUENCY_CHOICES,
        default=NOTIFY_DISABLED,
    )
    jobs_notify_custom_days = models.PositiveSmallIntegerField(default=3)
    jobs_notify_custom_hours = models.PositiveSmallIntegerField(default=6)
    jobs_next_digest_at = models.DateTimeField(null=True, blank=True)
    jobs_last_digest_at = models.DateTimeField(null=True, blank=True)

    corp_jobs_notify_frequency = models.CharField(
        max_length=20,
        choices=JOB_NOTIFICATION_FREQUENCY_CHOICES,
        default=NOTIFY_DISABLED,
    )
    corp_jobs_notify_custom_days = models.PositiveSmallIntegerField(default=3)
    corp_jobs_notify_custom_hours = models.PositiveSmallIntegerField(default=6)
    corp_jobs_next_digest_at = models.DateTimeField(null=True, blank=True)
    corp_jobs_last_digest_at = models.DateTimeField(null=True, blank=True)
    allow_copy_requests = models.BooleanField(default=False)
    copy_sharing_scope = models.CharField(
        max_length=20,
        choices=COPY_SHARING_SCOPE_CHOICES,
        default=SCOPE_NONE,
    )
    market_broker_fee_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        help_text=_("Last broker fee percentage entered in the Craft workspace."),
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Character setting")
        verbose_name_plural = _("Character settings")
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["user", "character_id"],
                name="charsettings_user_char_uq",
            )
        ]
        indexes = [
            models.Index(
                fields=["user", "character_id"],
                name="charsettings_user_char_idx",
            )
        ]

    def __str__(self):
        return f"Settings for {self.user.username}#{self.character_id}"

    def set_copy_sharing_scope(self, scope):
        if scope not in dict(self.COPY_SHARING_SCOPE_CHOICES):
            raise ValueError(f"Invalid copy sharing scope: {scope}")
        self.copy_sharing_scope = scope
        self.allow_copy_requests = scope != self.SCOPE_NONE

    def set_job_notification_frequency(
        self,
        frequency: str,
        *,
        custom_days: int | None = None,
        custom_hours: int | None = None,
    ) -> None:
        valid = dict(self.JOB_NOTIFICATION_FREQUENCY_CHOICES)
        if frequency not in valid:
            raise ValueError(f"Invalid job notification frequency: {frequency}")
        self.jobs_notify_frequency = frequency
        if frequency == self.NOTIFY_DISABLED:
            self.jobs_notify_completed = False
            self.jobs_next_digest_at = None
        else:
            self.jobs_notify_completed = True

        if frequency == self.NOTIFY_CUSTOM:
            days_value = (
                custom_days if custom_days is not None else self.jobs_notify_custom_days
            )
            try:
                days_value = int(days_value)
            except (TypeError, ValueError):
                days_value = self.jobs_notify_custom_days or 1
            self.jobs_notify_custom_days = max(1, days_value)

        if frequency == self.NOTIFY_CUSTOM_HOURS:
            hours_value = (
                custom_hours
                if custom_hours is not None
                else self.jobs_notify_custom_hours
            )
            try:
                hours_value = int(hours_value)
            except (TypeError, ValueError):
                hours_value = self.jobs_notify_custom_hours or 1
            self.jobs_notify_custom_hours = max(1, hours_value)

    def set_corp_job_notification_frequency(
        self,
        frequency: str,
        *,
        custom_days: int | None = None,
        custom_hours: int | None = None,
    ) -> None:
        valid = dict(self.JOB_NOTIFICATION_FREQUENCY_CHOICES)
        if frequency not in valid:
            raise ValueError(f"Invalid corp job notification frequency: {frequency}")

        self.corp_jobs_notify_frequency = frequency

        if frequency == self.NOTIFY_CUSTOM:
            days_value = (
                custom_days
                if custom_days is not None
                else self.corp_jobs_notify_custom_days
            )
            try:
                days_value = int(days_value)
            except (TypeError, ValueError):
                days_value = self.corp_jobs_notify_custom_days or 1
            self.corp_jobs_notify_custom_days = max(1, days_value)

        if frequency == self.NOTIFY_CUSTOM_HOURS:
            hours_value = (
                custom_hours
                if custom_hours is not None
                else self.corp_jobs_notify_custom_hours
            )
            try:
                hours_value = int(hours_value)
            except (TypeError, ValueError):
                hours_value = self.corp_jobs_notify_custom_hours or 1
            self.corp_jobs_notify_custom_hours = max(1, hours_value)

        if frequency in {
            self.NOTIFY_DAILY,
            self.NOTIFY_WEEKLY,
            self.NOTIFY_MONTHLY,
            self.NOTIFY_CUSTOM,
            self.NOTIFY_CUSTOM_HOURS,
        }:
            if not self.corp_jobs_next_digest_at or frequency in {
                self.NOTIFY_CUSTOM,
                self.NOTIFY_CUSTOM_HOURS,
            }:
                self.schedule_next_corp_digest(reference=timezone.now())
        else:
            self.corp_jobs_next_digest_at = None

    def compute_next_digest_for(
        self,
        *,
        frequency: str,
        custom_days: int | None = None,
        custom_hours: int | None = None,
        reference=None,
    ):
        if reference is None:
            reference = timezone.now()

        freq = frequency
        if freq in {self.NOTIFY_DISABLED, self.NOTIFY_IMMEDIATE}:
            return None

        if freq == self.NOTIFY_DAILY:
            delta = timedelta(days=1)
        elif freq == self.NOTIFY_WEEKLY:
            delta = timedelta(days=7)
        elif freq == self.NOTIFY_MONTHLY:
            delta = timedelta(days=30)
        elif freq == self.NOTIFY_CUSTOM_HOURS:
            hours_source = custom_hours if custom_hours is not None else 1
            try:
                hours_source = int(hours_source)
            except (TypeError, ValueError):
                hours_source = 1
            delta = timedelta(hours=max(1, hours_source))
        else:
            days_source = custom_days if custom_days is not None else 1
            try:
                days_source = int(days_source)
            except (TypeError, ValueError):
                days_source = 1
            delta = timedelta(days=max(1, days_source))

        return reference + delta

    def compute_next_digest(self, *, reference=None):
        return self.compute_next_digest_for(
            frequency=self.jobs_notify_frequency,
            custom_days=self.jobs_notify_custom_days,
            custom_hours=self.jobs_notify_custom_hours,
            reference=reference,
        )

    def compute_next_corp_digest(self, *, reference=None):
        return self.compute_next_digest_for(
            frequency=self.corp_jobs_notify_frequency,
            custom_days=self.corp_jobs_notify_custom_days,
            custom_hours=self.corp_jobs_notify_custom_hours,
            reference=reference,
        )

    def schedule_next_digest(self, *, reference=None) -> None:
        next_at = self.compute_next_digest(reference=reference)
        self.jobs_next_digest_at = next_at

    def schedule_next_corp_digest(self, *, reference=None) -> None:
        next_at = self.compute_next_corp_digest(reference=reference)
        self.corp_jobs_next_digest_at = next_at

    def save(self, *args, **kwargs):
        if (
            self.jobs_notify_completed
            and self.jobs_notify_frequency == self.NOTIFY_DISABLED
        ):
            self.jobs_notify_frequency = self.NOTIFY_IMMEDIATE

        if self.jobs_notify_frequency == self.NOTIFY_DISABLED:
            self.jobs_notify_completed = False
            self.jobs_next_digest_at = None
        elif self.jobs_notify_frequency:
            self.jobs_notify_completed = True
            if (
                self.jobs_notify_frequency != self.NOTIFY_IMMEDIATE
                and not self.jobs_next_digest_at
            ):
                self.schedule_next_digest()
        super().save(*args, **kwargs)


class JobNotificationDigestEntry(models.Model):
    """Queued job notifications awaiting digest dispatch."""

    SCOPE_PERSONAL = "personal"
    SCOPE_CORPORATION = "corporation"
    SCOPE_CHOICES = [
        (SCOPE_PERSONAL, "Personal"),
        (SCOPE_CORPORATION, "Corporation"),
    ]

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="indy_job_notification_entries",
    )
    scope = models.CharField(
        max_length=16,
        choices=SCOPE_CHOICES,
        default=SCOPE_PERSONAL,
    )
    # For scope == SCOPE_CORPORATION, this identifies which corporation the
    # digest entry belongs to. For personal entries it is 0.
    # NOTE: kept non-null because MySQL allows multiple NULLs in UNIQUE indexes.
    corporation_id = models.BigIntegerField(default=0, db_index=True)
    job_id = models.BigIntegerField()
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["user", "job_id", "scope", "corporation_id"],
                name="job_digest_user_job_scope_corp_uq",
            )
        ]
        indexes = [
            models.Index(
                fields=["user", "sent_at"],
                name="job_digest_user_sent_idx",
            ),
        ]

    def __str__(self):
        status = "sent" if self.sent_at else "pending"
        return f"Job digest entry {self.job_id} for {self.user.username} ({status})"

    @property
    def is_sent(self) -> bool:
        return self.sent_at is not None

    def mark_sent(self) -> None:
        self.sent_at = timezone.now()


class CorporationSharingSetting(models.Model):
    """Stores per-corporation blueprint sharing preferences for a user."""

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="indy_corporation_sharing",
    )
    corporation_id = models.BigIntegerField()
    corporation_name = models.CharField(max_length=255, blank=True)
    share_scope = models.CharField(
        max_length=20,
        choices=CharacterSettings.COPY_SHARING_SCOPE_CHOICES,
        default=CharacterSettings.SCOPE_NONE,
    )
    blueprint_catalog_scope = models.CharField(
        max_length=20,
        choices=CharacterSettings.COPY_SHARING_SCOPE_CHOICES,
        default=CharacterSettings.SCOPE_NONE,
    )
    job_catalog_scope = models.CharField(
        max_length=20,
        choices=CharacterSettings.COPY_SHARING_SCOPE_CHOICES,
        default=CharacterSettings.SCOPE_NONE,
    )

    # Corporation job alerts preferences (per user, per corporation)
    corp_jobs_notify_frequency = models.CharField(
        max_length=20,
        choices=CharacterSettings.JOB_NOTIFICATION_FREQUENCY_CHOICES,
        default=CharacterSettings.NOTIFY_DISABLED,
    )
    corp_jobs_notify_custom_days = models.PositiveSmallIntegerField(default=3)
    corp_jobs_notify_custom_hours = models.PositiveSmallIntegerField(default=6)
    corp_jobs_next_digest_at = models.DateTimeField(null=True, blank=True)
    corp_jobs_last_digest_at = models.DateTimeField(null=True, blank=True)

    allow_copy_requests = models.BooleanField(default=False)
    authorized_characters = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["user", "corporation_id"],
                name="corp_sharing_user_corp_uq",
            )
        ]
        indexes = [
            models.Index(
                fields=["user", "corporation_id"],
                name="corp_sharing_user_corp_idx",
            ),
            models.Index(
                fields=["user", "share_scope"],
                name="corp_sharing_user_scope_idx",
            ),
        ]

    def __str__(self):
        corp_display = self.corporation_name or str(self.corporation_id)
        scope_labels = dict(CharacterSettings.COPY_SHARING_SCOPE_CHOICES)
        scope_display = scope_labels.get(self.share_scope, self.share_scope)
        return f"{self.user.username} -> {corp_display} [{scope_display}]"

    def set_share_scope(self, scope: str) -> None:
        if scope not in dict(CharacterSettings.COPY_SHARING_SCOPE_CHOICES):
            raise ValueError(f"Invalid copy sharing scope: {scope}")
        self.share_scope = scope
        self.allow_copy_requests = scope != CharacterSettings.SCOPE_NONE

    def set_blueprint_catalog_scope(self, scope: str) -> None:
        if scope not in dict(CharacterSettings.COPY_SHARING_SCOPE_CHOICES):
            raise ValueError(f"Invalid blueprint catalog scope: {scope}")
        self.blueprint_catalog_scope = scope

    def set_job_catalog_scope(self, scope: str) -> None:
        if scope not in dict(CharacterSettings.COPY_SHARING_SCOPE_CHOICES):
            raise ValueError(f"Invalid job catalog scope: {scope}")
        self.job_catalog_scope = scope

    def set_authorized_characters(self, character_ids) -> None:
        """Replace the manual authorization list with the provided character IDs."""

        normalized: list[int] = []
        for value in character_ids or []:
            try:
                normalized.append(int(value))
            except (TypeError, ValueError):
                continue
        unique_sorted = sorted(set(normalized))
        self.authorized_characters = unique_sorted

    def _normalized_authorized_characters(self) -> list[int]:
        normalized: list[int] = []
        for value in self.authorized_characters or []:
            try:
                normalized.append(int(value))
            except (TypeError, ValueError):
                continue
        return sorted(set(normalized))

    @property
    def authorized_character_ids(self) -> list[int]:
        return self._normalized_authorized_characters()

    @property
    def restricts_characters(self) -> bool:
        return bool(self._normalized_authorized_characters())

    def is_character_authorized(self, character_id: int | None) -> bool:
        allowed = self._normalized_authorized_characters()
        if not allowed:
            return True
        try:
            normalized = int(character_id)
        except (TypeError, ValueError):
            return False
        return normalized in allowed


class NotificationWebhook(models.Model):
    """Webhook configuration for Indy Hub notifications."""

    TYPE_MATERIAL_EXCHANGE = "material_exchange"
    TYPE_BLUEPRINT_SHARING = "blueprint_sharing"

    TYPE_CHOICES = [
        (TYPE_MATERIAL_EXCHANGE, "Material Exchange"),
        (TYPE_BLUEPRINT_SHARING, "Blueprint sharing"),
    ]

    name = models.CharField(max_length=120, blank=True)
    webhook_type = models.CharField(max_length=32, choices=TYPE_CHOICES)
    corporation_ids = models.JSONField(default=list, blank=True)
    corporation_names = models.JSONField(default=list, blank=True)
    webhook_url = models.URLField(max_length=500)
    ping_here = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Notification Webhook"
        verbose_name_plural = "Notification Webhooks"
        default_permissions = ()
        indexes = [
            models.Index(fields=["webhook_type"], name="indy_hub_webhook_type_idx"),
            models.Index(fields=["is_active"], name="indy_hub_webhook_active_idx"),
        ]

    def __str__(self):
        label = self.name or "Webhook"
        if self.webhook_type == self.TYPE_BLUEPRINT_SHARING:
            corp_label = ", ".join(self.corporation_names or []) or "(no corp)"
            return f"{label} - Blueprint sharing ({corp_label})"
        return f"{label} - Material Exchange"

    def clean(self):
        # Django
        from django.core.exceptions import NON_FIELD_ERRORS, ValidationError

        if self.webhook_type == self.TYPE_MATERIAL_EXCHANGE:
            if self.corporation_ids:
                raise ValidationError(
                    {
                        NON_FIELD_ERRORS: [
                            "Corporations must be empty for Material Exchange webhooks."
                        ]
                    }
                )
        elif self.webhook_type == self.TYPE_BLUEPRINT_SHARING:
            if not self.corporation_ids:
                raise ValidationError(
                    {
                        NON_FIELD_ERRORS: [
                            "At least one corporation is required for blueprint sharing webhooks."
                        ]
                    }
                )

    @classmethod
    def get_material_exchange_url(cls) -> str | None:
        return (
            cls.objects.filter(
                webhook_type=cls.TYPE_MATERIAL_EXCHANGE,
                is_active=True,
            )
            .values_list("webhook_url", flat=True)
            .first()
        )

    @classmethod
    def get_material_exchange_webhook(cls) -> "NotificationWebhook | None":
        return (
            cls.objects.filter(
                webhook_type=cls.TYPE_MATERIAL_EXCHANGE,
                is_active=True,
            )
            .only("webhook_url", "ping_here")
            .first()
        )

    @classmethod
    def get_blueprint_sharing_url(cls, corporation_id: int | None) -> str | None:
        if not corporation_id:
            return None
        return (
            cls.objects.filter(
                webhook_type=cls.TYPE_BLUEPRINT_SHARING,
                corporation_ids__contains=[corporation_id],
                is_active=True,
            )
            .values_list("webhook_url", flat=True)
            .first()
        )

    @classmethod
    def get_blueprint_sharing_urls(cls, corporation_id: int | None) -> list[str]:
        if not corporation_id:
            return []
        # Django
        from django.db import NotSupportedError

        try:
            return list(
                cls.objects.filter(
                    webhook_type=cls.TYPE_BLUEPRINT_SHARING,
                    corporation_ids__contains=[corporation_id],
                    is_active=True,
                ).values_list("webhook_url", flat=True)
            )
        except NotSupportedError:
            # Fallback for backends without JSON contains support (e.g. SQLite)
            urls: list[str] = []
            for webhook in cls.objects.filter(
                webhook_type=cls.TYPE_BLUEPRINT_SHARING,
                is_active=True,
            ):
                corp_ids = list(getattr(webhook, "corporation_ids", []) or [])
                if corporation_id in corp_ids:
                    if webhook.webhook_url:
                        urls.append(webhook.webhook_url)
            return urls

    @classmethod
    def get_blueprint_sharing_webhooks(
        cls, corporation_id: int | None
    ) -> list["NotificationWebhook"]:
        if not corporation_id:
            return []
        # Django
        from django.db import NotSupportedError

        try:
            return list(
                cls.objects.filter(
                    webhook_type=cls.TYPE_BLUEPRINT_SHARING,
                    corporation_ids__contains=[corporation_id],
                    is_active=True,
                ).only("webhook_url", "ping_here")
            )
        except NotSupportedError:
            webhooks: list[NotificationWebhook] = []
            for webhook in cls.objects.filter(
                webhook_type=cls.TYPE_BLUEPRINT_SHARING,
                is_active=True,
            ).only("webhook_url", "ping_here", "corporation_ids"):
                corp_ids = list(getattr(webhook, "corporation_ids", []) or [])
                if corporation_id in corp_ids:
                    if webhook.webhook_url:
                        webhooks.append(webhook)
            return webhooks


class NotificationWebhookMessage(models.Model):
    """Track Discord webhook message IDs for cleanup."""

    webhook_type = models.CharField(
        max_length=32,
        choices=NotificationWebhook.TYPE_CHOICES,
    )
    webhook_url = models.URLField(max_length=500)
    message_id = models.CharField(max_length=32)
    buy_order = models.ForeignKey(
        "MaterialExchangeBuyOrder",
        on_delete=models.CASCADE,
        related_name="webhook_messages",
        null=True,
        blank=True,
    )
    copy_request = models.ForeignKey(
        "BlueprintCopyRequest",
        on_delete=models.CASCADE,
        related_name="webhook_messages",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        indexes = [
            models.Index(fields=["webhook_type"], name="indy_webhook_msg_type"),
            models.Index(fields=["message_id"], name="indy_webhook_msg_id"),
            models.Index(fields=["buy_order"], name="indy_webhook_msg_buy"),
            models.Index(fields=["copy_request"], name="indy_webhook_msg_copy"),
        ]

    def __str__(self):
        return f"Webhook message {self.message_id}"


class ProductionProject(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", _("In progress")
        SAVED = "saved", _("Saved")
        ARCHIVED = "archived", _("Archived")

    class SourceKind(models.TextChoices):
        EFT = "eft", _("EFT fitting")
        MANUAL = "manual", _("Manual list")
        MIXED = "mixed", _("Mixed")

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="production_projects"
    )
    project_ref = models.CharField(
        max_length=PROJECT_REF_LENGTH,
        unique=True,
        blank=True,
        editable=False,
    )
    name = models.CharField(max_length=255)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    source_kind = models.CharField(
        max_length=16,
        choices=SourceKind.choices,
        default=SourceKind.MANUAL,
    )
    source_text = models.TextField(blank=True)
    source_name = models.CharField(max_length=255, blank=True)
    notes = models.TextField(blank=True)
    summary = models.JSONField(default=dict, blank=True)
    workspace_state = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()
        ordering = ["-updated_at"]
        indexes = [
            models.Index(
                fields=["user", "status", "-updated_at"],
                name="ind_prj_user_state_upd_idx",
            ),
            models.Index(
                fields=["user", "source_kind", "-updated_at"],
                name="ind_prj_user_source_upd_idx",
            ),
        ]

    def __str__(self):
        return f"{self.user.username} - {self.name}"

    def save(self, *args, **kwargs):
        if not self.project_ref:
            for attempt_index in range(8):
                candidate = generate_production_project_ref()
                if not self.__class__.objects.filter(project_ref=candidate).exists():
                    self.project_ref = candidate
                    break
            else:
                raise ValidationError(
                    "Unable to allocate a unique production project reference."
                )

            update_fields = kwargs.get("update_fields")
            if update_fields is not None:
                kwargs["update_fields"] = set(update_fields) | {"project_ref"}

        super().save(*args, **kwargs)

    @property
    def selected_items(self):
        return self.items.filter(is_selected=True).order_by("category_order", "id")

    @property
    def total_requested_quantity(self) -> int:
        return int(
            self.items.filter(is_selected=True).aggregate(
                total=models.Sum("quantity_requested")
            )["total"]
            or 0
        )


class ProductionProjectItem(models.Model):
    class InclusionMode(models.TextChoices):
        PRODUCE = "produce", _("Produce")
        BUY = "buy", _("Buy")
        SKIP = "skip", _("Skip")

    project = models.ForeignKey(
        ProductionProject,
        on_delete=models.CASCADE,
        related_name="items",
    )
    type_id = models.BigIntegerField(blank=True, null=True)
    type_name = models.CharField(max_length=255)
    quantity_requested = models.BigIntegerField(default=1)
    category_key = models.CharField(max_length=64, blank=True)
    category_label = models.CharField(max_length=255, blank=True)
    category_order = models.IntegerField(default=0)
    source_line = models.TextField(blank=True)
    is_selected = models.BooleanField(default=True)
    is_craftable = models.BooleanField(default=False)
    inclusion_mode = models.CharField(
        max_length=16,
        choices=InclusionMode.choices,
        default=InclusionMode.PRODUCE,
    )
    blueprint_type_id = models.BigIntegerField(blank=True, null=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()
        ordering = ["category_order", "type_name", "id"]
        indexes = [
            models.Index(
                fields=["project", "is_selected"],
                name="ind_prj_item_proj_sel_idx",
            ),
            models.Index(
                fields=["project", "inclusion_mode"],
                name="ind_prj_item_proj_mode_idx",
            ),
            models.Index(
                fields=["project", "type_id"],
                name="ind_prj_item_proj_type_idx",
            ),
        ]

    def __str__(self):
        return f"{self.project_id} - {self.type_name} x{self.quantity_requested}"


# ============================================================================
# Material Exchange (Corp Supply Hub) Models
# ============================================================================


class MaterialExchangeSettings(models.Model):
    """Global settings for Material Exchange enable/disable state."""

    is_enabled = models.BooleanField(
        default=True,
        help_text=_("Enable/disable the Material Exchange module"),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Material Exchange Settings")
        verbose_name_plural = _("Material Exchange Settings")
        default_permissions = ()

    def __str__(self):
        return f"Material Exchange Settings (enabled={self.is_enabled})"

    @classmethod
    def get_solo(cls) -> "MaterialExchangeSettings":
        settings_obj = cls.objects.first()
        if settings_obj:
            return settings_obj
        return cls.objects.create()


class MaterialExchangeConfig(models.Model):
    """
    Global configuration for the Material Exchange hub.
    Stores structure location, hangar division, and pricing rules.
    """

    # ESI targeting
    corporation_id = models.BigIntegerField(
        help_text=_("Corporation ID owning the hub hangar")
    )
    structure_id = models.BigIntegerField(
        help_text=_("Structure or station ID where the hub is located")
    )
    structure_name = models.CharField(max_length=255, blank=True)
    hangar_division = models.IntegerField(
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(7)],
        help_text=_("Corp hangar division (1-7)"),
    )

    # Pricing rules
    PRICE_BASE_CHOICES = [
        ("buy", _("Jita Buy Price")),
        ("sell", _("Jita Sell Price")),
    ]

    sell_markup_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0,
        help_text=_("Markup % applied when members sell to hub"),
    )
    sell_markup_base = models.CharField(
        max_length=10,
        choices=PRICE_BASE_CHOICES,
        default="buy",
        help_text=_("Base price to apply sell markup on (Jita Buy or Jita Sell)"),
    )

    buy_markup_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=5,
        help_text=_("Markup % applied when members buy from hub"),
    )
    buy_markup_base = models.CharField(
        max_length=10,
        choices=PRICE_BASE_CHOICES,
        default="buy",
        help_text=_("Base price to apply buy markup on (Jita Buy or Jita Sell)"),
    )

    enforce_jita_price_bounds = models.BooleanField(
        default=False,
        help_text=_(
            "Optional safety clamp: Jita Sell + negative % will not go below Jita Buy, "
            "and Jita Buy + positive % will not go above Jita Sell."
        ),
    )

    sell_price_overrides = models.JSONField(
        blank=True,
        default=dict,
        help_text=_(
            "Fixed per-unit prices used when members sell configured item types to the hub."
        ),
    )

    notify_admins_on_sell_anomaly = models.BooleanField(
        default=True,
        help_text=_(
            "When enabled, Material Hub admins are notified when a sell contract anomaly is detected."
        ),
    )

    # Market group filters
    allowed_market_groups_buy = models.JSONField(
        blank=True,
        default=list,
        help_text=_(
            "List of market group IDs allowed for buying. Empty = all industry market groups allowed."
        ),
    )
    allowed_market_groups_sell = models.JSONField(
        blank=True,
        default=list,
        help_text=_(
            "List of market group IDs allowed for selling. Empty = all industry market groups allowed."
        ),
    )
    allowed_type_ids_buy = models.JSONField(
        blank=True,
        default=list,
        help_text=_(
            "List of specific type IDs explicitly allowed for buying. Combined with market groups."
        ),
    )
    allowed_type_ids_sell = models.JSONField(
        blank=True,
        default=list,
        help_text=_(
            "List of specific type IDs explicitly allowed for selling. Combined with market groups."
        ),
    )

    # Stock sync
    last_stock_sync = models.DateTimeField(blank=True, null=True)
    last_price_sync = models.DateTimeField(blank=True, null=True)

    # Status
    is_active = models.BooleanField(
        default=True, help_text=_("Enable/disable the Material Exchange")
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Material Exchange Configuration")
        verbose_name_plural = _("Material Exchange Configurations")
        default_permissions = ()

    def __str__(self):
        return f"Material Exchange Config (Corp {self.corporation_id})"


class MaterialExchangeAcceptedLocation(models.Model):
    """Accepted delivery and storage locations for a Material Exchange config."""

    config = models.ForeignKey(
        MaterialExchangeConfig,
        on_delete=models.CASCADE,
        related_name="accepted_locations",
    )
    structure_id = models.BigIntegerField(
        help_text=_("Accepted structure or station ID for the hub")
    )
    structure_name = models.CharField(max_length=255, blank=True)
    hangar_division = models.IntegerField(
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(7)],
        help_text=_("Corp hangar division (1-7) for this accepted location"),
    )
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Material Exchange Accepted Location")
        verbose_name_plural = _("Material Exchange Accepted Locations")
        default_permissions = ()
        ordering = ["sort_order", "id"]
        unique_together = (("config", "structure_id", "hangar_division"),)

    def __str__(self):
        label = (self.structure_name or "").strip() or f"Structure {self.structure_id}"
        return f"{label} / Hangar {self.hangar_division}"


class CachedCorporationAsset(models.Model):
    """Cached corporation assets fetched from ESI for reuse across views/tasks."""

    corporation_id = models.BigIntegerField(db_index=True)
    item_id = models.BigIntegerField(blank=True, null=True, db_index=True)
    location_id = models.BigIntegerField(db_index=True)
    location_flag = models.CharField(max_length=50, blank=True, db_index=True)
    type_id = models.BigIntegerField(db_index=True)
    quantity = models.BigIntegerField(default=0)
    is_singleton = models.BooleanField(default=False)
    is_blueprint = models.BooleanField(default=False)
    synced_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        verbose_name = "Cached Corporation Asset"
        verbose_name_plural = "Cached Corporation Assets"
        default_permissions = ()
        db_table = "indy_hub_corp_assets"
        indexes = [
            models.Index(
                fields=["corporation_id", "location_id"], name="cca_corp_loc_idx"
            ),
            models.Index(
                fields=["corporation_id", "type_id"], name="cca_corp_type_idx"
            ),
            models.Index(
                fields=["corporation_id", "location_flag"], name="cca_corp_flag_idx"
            ),
        ]

    def __str__(self):
        return f"Corp {self.corporation_id} asset {self.type_id} @ {self.location_id} ({self.location_flag})"


class CachedCorporationDivision(models.Model):
    """Cached corporation hangar division names from ESI."""

    corporation_id = models.BigIntegerField(db_index=True)
    division = models.IntegerField()
    name = models.CharField(max_length=255)
    synced_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        unique_together = ("corporation_id", "division")
        default_permissions = ()
        indexes = [
            models.Index(
                fields=["corporation_id", "division"], name="ccd_corp_div_idx"
            ),
        ]

    def __str__(self):
        return f"Corp {self.corporation_id} division {self.division}: {self.name}"


class CachedCharacterAsset(models.Model):
    """Cached character assets fetched from ESI for reuse across views/tasks."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, db_index=True)
    character_id = models.BigIntegerField(db_index=True)
    # ESI asset item_id (needed to follow container parent chains).
    item_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    # Raw ESI location_id (may point to a container item_id).
    raw_location_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    location_id = models.BigIntegerField(db_index=True)
    location_flag = models.CharField(max_length=50, blank=True, db_index=True)
    type_id = models.BigIntegerField(db_index=True)
    quantity = models.BigIntegerField(default=0)
    is_singleton = models.BooleanField(default=False)
    is_blueprint = models.BooleanField(default=False)
    synced_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        verbose_name = "Cached Character Asset"
        verbose_name_plural = "Cached Character Assets"
        default_permissions = ()
        db_table = "indy_hub_char_assets"
        indexes = [
            models.Index(fields=["user", "character_id"], name="cca_user_char_idx"),
            models.Index(fields=["user", "location_id"], name="cca_user_loc_idx"),
            models.Index(fields=["user", "type_id"], name="cca_user_type_idx"),
            models.Index(fields=["user", "item_id"], name="cca_user_item_idx"),
        ]

    def __str__(self):
        return (
            f"User {self.user_id} char {self.character_id} asset {self.type_id} "
            f"@ {self.location_id} ({self.location_flag})"
        )


class CachedStructureName(models.Model):
    """Cached structure names to avoid repeated ESI lookups."""

    structure_id = models.BigIntegerField(primary_key=True)
    name = models.CharField(max_length=255)
    last_resolved = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "Cached Structure Name"
        verbose_name_plural = "Cached Structure Names"
        default_permissions = ()

    def __str__(self):
        return f"{self.structure_id}: {self.name}"


class MaterialExchangeStock(models.Model):
    """
    Cached stock levels from corporation assets (ESI).
    Refreshed on-demand via Celery task.
    Single source of truth for Material Exchange inventory.
    """

    config = models.ForeignKey(
        MaterialExchangeConfig, on_delete=models.CASCADE, related_name="stock_items"
    )
    type_id = models.IntegerField(help_text=_("EVE item type ID"))
    type_name = models.CharField(max_length=255, blank=True, db_index=True)
    quantity = models.BigIntegerField(default=0)

    # Pricing cache (from Jita via Fuzzwork)
    jita_buy_price = models.DecimalField(
        max_digits=20, decimal_places=2, default=0, blank=True
    )
    jita_sell_price = models.DecimalField(
        max_digits=20, decimal_places=2, default=0, blank=True
    )
    last_price_update = models.DateTimeField(blank=True, null=True)

    # Audit trail
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)
    last_stock_sync = models.DateTimeField(
        blank=True, null=True, help_text=_("When this item's quantity was last synced")
    )

    class Meta:
        verbose_name = _("Material Exchange Stock")
        verbose_name_plural = _("Material Exchange Stock")
        default_permissions = ()
        unique_together = ("config", "type_id")
        indexes = [
            models.Index(fields=["type_id"], name="mes_type_idx"),
            models.Index(fields=["config", "type_id"], name="mes_cfg_type_idx"),
            models.Index(fields=["config", "quantity"], name="mes_config_qty_idx"),
            models.Index(fields=["config", "updated_at"], name="mes_config_upd_idx"),
            models.Index(fields=["type_name"], name="mes_typename_idx"),
        ]

    def __str__(self):
        return f"{self.type_name or self.type_id} x{self.quantity}"

    @property
    def sell_price_to_member(self):
        """Price when member buys FROM hub (base price + buy_markup)."""
        if not self.config:
            return 0
        from .utils.material_exchange_pricing import compute_sell_price_to_member

        return compute_sell_price_to_member(
            config=self.config,
            jita_buy=self.jita_buy_price or 0,
            jita_sell=self.jita_sell_price or 0,
        )

    @property
    def buy_price_from_member(self):
        """Price when member sells TO hub (base price + sell_markup)."""
        if not self.config:
            return 0
        from .utils.material_exchange_pricing import compute_buy_price_from_member

        return compute_buy_price_from_member(
            config=self.config,
            type_id=self.type_id,
            jita_buy=self.jita_buy_price or 0,
            jita_sell=self.jita_sell_price or 0,
        )


class MaterialExchangeSellOrder(models.Model):
    """
    A member wants to sell materials TO the corp hub.
    One order can contain multiple items (materials).

    Workflow:
    1. User creates sell order in Auth
    2. User creates contract in-game
    3. Auth validates contract against sell order
    4. Corporation accepts contract
    """

    class Status(models.TextChoices):
        DRAFT = "draft", _("Order Created - Awaiting Contract")
        AWAITING_VALIDATION = "awaiting_validation", _("Awaiting Auth Validation")
        ANOMALY = "anomaly", _("Anomaly - Waiting User/Admin Action")
        ANOMALY_REJECTED = "anomaly_rejected", _(
            "Anomaly - Contract Refused In-Game (Redo Required)"
        )
        VALIDATED = "validated", _("Validated - Awaiting Contract Accept")
        COMPLETED = "completed", _("Completed")
        REJECTED = "rejected", _("Rejected")
        CANCELLED = "cancelled", _("Cancelled")

    config = models.ForeignKey(
        MaterialExchangeConfig,
        on_delete=models.CASCADE,
        related_name="sell_orders",
    )
    seller = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="material_sell_orders"
    )
    character_id = models.BigIntegerField(
        null=True,
        blank=True,
        db_index=True,
        help_text=_("EVE character ID used to create this sell order"),
    )

    status = models.CharField(
        max_length=30, choices=Status.choices, default=Status.DRAFT
    )

    # ESI Contract tracking
    esi_contract_id = models.BigIntegerField(
        null=True,
        blank=True,
        db_index=True,
        help_text=_("ESI contract ID for this sell order"),
    )
    contract_validated_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("When the contract was validated against this order"),
    )

    # Approval/processing
    approved_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_sell_orders",
    )
    approved_at = models.DateTimeField(null=True, blank=True)

    payment_verified_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="verified_sell_payments",
    )
    payment_verified_at = models.DateTimeField(null=True, blank=True)
    payment_journal_ref = models.CharField(
        max_length=255,
        blank=True,
        help_text=_("ESI wallet journal ref ID if verified"),
    )

    order_reference = models.CharField(
        max_length=50,
        unique=True,
        blank=True,
        db_index=True,
        help_text=_("Unique order reference (INDY-{id}) for contract matching"),
    )

    rounded_total_price = models.DecimalField(
        max_digits=20,
        decimal_places=0,
        null=True,
        blank=True,
        help_text=_("Rounded total price for contract (ceil to whole ISK)"),
    )

    notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Material Exchange Sell Order")
        verbose_name_plural = _("Material Exchange Sell Orders")
        default_permissions = ()
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["status", "-created_at"],
                name="mes_sell_state_created_idx",
            ),
            models.Index(
                fields=["seller", "-created_at"],
                name="mes_sell_seller_created_idx",
            ),
            models.Index(fields=["esi_contract_id"], name="mes_sell_contract_idx"),
            models.Index(
                fields=["seller", "status", "-created_at"],
                name="indy_me_sell_user_state_idx",
            ),
            models.Index(
                fields=["config", "status", "-created_at"],
                name="indy_me_sell_cfg_state_idx",
            ),
        ]

    def __str__(self):
        return f"Sell #{self.id}: {self.seller.username} ({self.items.count()} items)"

    def save(self, *args, **kwargs):
        """Auto-generate unique order reference if not set."""
        if not self.order_reference:
            # Generate a unique reference
            max_attempts = 100
            for attempt in range(max_attempts):
                reference = generate_order_reference()
                if not MaterialExchangeSellOrder.objects.filter(
                    order_reference=reference
                ).exists():
                    self.order_reference = reference
                    break
            else:
                # Fallback: use ID if we can't generate unique after max_attempts
                super().save(*args, **kwargs)
                self.order_reference = f"INDY-{self.id:010d}"
                super().save(update_fields=["order_reference"])
                return

        super().save(*args, **kwargs)

    @property
    def total_price(self):
        """Rounded total price (ceil to whole ISK) for contract matching."""
        if self.rounded_total_price is not None:
            return self.rounded_total_price
        total = sum(
            (item.total_price for item in self.items.all()),
            Decimal("0"),
        )
        return total.quantize(Decimal("1"), rounding=ROUND_CEILING)

    @property
    def raw_total_price(self):
        """Unrounded total price based on items."""
        return sum(
            (item.total_price for item in self.items.all()),
            Decimal("0"),
        )

    def update_rounded_total_price(self, save: bool = True) -> Decimal:
        """Recalculate and optionally persist the rounded total price."""
        rounded = self.raw_total_price.quantize(Decimal("1"), rounding=ROUND_CEILING)
        self.rounded_total_price = rounded
        if save:
            self.save(update_fields=["rounded_total_price", "updated_at"])
        return rounded

    @property
    def total_quantity(self):
        """Total quantity across all items"""
        return sum(item.quantity for item in self.items.all())

    @property
    def esi_contract_validated(self):
        """All items in order are validated"""
        items = self.items.all()
        if not items.exists():
            return False
        return all(item.esi_contract_validated for item in items)

    @property
    def esi_validation_checked_at(self):
        """Most recent validation check time"""
        latest = self.items.all().order_by("-esi_validation_checked_at").first()
        return latest.esi_validation_checked_at if latest else None


class MaterialExchangeSellOrderItem(models.Model):
    """
    Individual item in a sell order.
    """

    order = models.ForeignKey(
        MaterialExchangeSellOrder,
        on_delete=models.CASCADE,
        related_name="items",
    )
    type_id = models.IntegerField(help_text=_("Material type ID"))
    type_name = models.CharField(max_length=255, blank=True)
    quantity = models.BigIntegerField(validators=[MinValueValidator(1)])

    # Pricing snapshot at order creation
    unit_price = models.DecimalField(
        max_digits=24,
        decimal_places=6,
        help_text=_("Price per unit corp pays to member (Jita Buy + markup)"),
    )
    total_price = models.DecimalField(max_digits=24, decimal_places=6)

    # ESI contract validation
    esi_contract_id = models.BigIntegerField(
        null=True,
        blank=True,
        help_text=_("ESI contract ID for this item"),
    )
    esi_contract_validated = models.BooleanField(
        default=False,
        help_text=_("Whether ESI validation confirmed this item in contract"),
    )
    esi_validation_checked_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("Last time ESI contract was validated for this item"),
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Material Exchange Sell Order Item")
        verbose_name_plural = _("Material Exchange Sell Order Items")
        default_permissions = ()
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["type_id"], name="mes_sell_item_type_idx"),
            models.Index(fields=["order"], name="mes_sell_item_order_idx"),
        ]

    def __str__(self):
        return f"SellItem #{self.id}: {self.type_name} x{self.quantity}"


class MaterialExchangeBuyOrder(models.Model):
    """
    A member wants to buy materials FROM the corp hub.
    One order can contain multiple items (materials).

    Workflow:
    1. User creates buy order in Auth
    2. Corporation creates contract in-game to user
    3. Auth validates contract against buy order
    4. User accepts contract
    """

    class Status(models.TextChoices):
        DRAFT = "draft", _("Order Created - Awaiting Contract")
        AWAITING_VALIDATION = "awaiting_validation", _("Awaiting Auth Validation")
        VALIDATED = "validated", _("Validated - Awaiting User Accept")
        COMPLETED = "completed", _("Completed")
        REJECTED = "rejected", _("Rejected")
        CANCELLED = "cancelled", _("Cancelled")

    config = models.ForeignKey(
        MaterialExchangeConfig,
        on_delete=models.CASCADE,
        related_name="buy_orders",
    )
    buyer = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="material_buy_orders"
    )

    status = models.CharField(
        max_length=30, choices=Status.choices, default=Status.DRAFT
    )

    # ESI Contract tracking
    esi_contract_id = models.BigIntegerField(
        null=True,
        blank=True,
        db_index=True,
        help_text=_("ESI contract ID for this buy order"),
    )
    contract_validated_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("When the contract was validated against this order"),
    )

    # Approval/processing
    approved_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_buy_orders",
    )
    approved_at = models.DateTimeField(null=True, blank=True)

    delivered_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="delivered_buy_orders",
    )
    delivered_at = models.DateTimeField(null=True, blank=True)
    delivery_method = models.CharField(
        max_length=50,
        blank=True,
        choices=[
            ("contract", _("Contract")),
            ("trade", _("Direct Trade")),
            ("hangar", _("Corp Hangar Access")),
        ],
    )

    order_reference = models.CharField(
        max_length=50,
        unique=True,
        blank=True,
        db_index=True,
        help_text=_("Unique order reference (INDY-{id}) for contract matching"),
    )

    rounded_total_price = models.DecimalField(
        max_digits=20,
        decimal_places=0,
        null=True,
        blank=True,
        help_text=_("Rounded total price for contract (ceil to whole ISK)"),
    )

    notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Material Exchange Buy Order")
        verbose_name_plural = _("Material Exchange Buy Orders")
        default_permissions = ()
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["status", "-created_at"],
                name="mes_buy_state_created_idx",
            ),
            models.Index(
                fields=["buyer", "-created_at"],
                name="mes_buy_buyer_created_idx",
            ),
            models.Index(fields=["esi_contract_id"], name="mes_buy_contract_idx"),
            models.Index(
                fields=["buyer", "status", "-created_at"],
                name="indy_me_buy_user_state_idx",
            ),
            models.Index(
                fields=["config", "status", "-created_at"],
                name="indy_me_buy_cfg_state_idx",
            ),
        ]

    def __str__(self):
        return f"Buy #{self.id}: {self.buyer.username} ({self.items.count()} items)"

    def save(self, *args, **kwargs):
        """Auto-generate unique order reference if not set."""
        if not self.order_reference:
            # Generate a unique reference
            max_attempts = 100
            for attempt in range(max_attempts):
                reference = generate_order_reference()
                if not MaterialExchangeBuyOrder.objects.filter(
                    order_reference=reference
                ).exists():
                    self.order_reference = reference
                    break
            else:
                # Fallback: use ID if we can't generate unique after max_attempts
                super().save(*args, **kwargs)
                self.order_reference = f"INDY-{self.id:010d}"
                super().save(update_fields=["order_reference"])
                return

        super().save(*args, **kwargs)

    @property
    def total_price(self):
        """Rounded total price (ceil to whole ISK) for contract matching."""
        if self.rounded_total_price is not None:
            return self.rounded_total_price
        total = sum(
            (item.total_price for item in self.items.all()),
            Decimal("0"),
        )
        return total.quantize(Decimal("1"), rounding=ROUND_CEILING)

    @property
    def raw_total_price(self):
        """Unrounded total price based on items."""
        return sum(
            (item.total_price for item in self.items.all()),
            Decimal("0"),
        )

    def update_rounded_total_price(self, save: bool = True) -> Decimal:
        """Recalculate and optionally persist the rounded total price."""
        rounded = self.raw_total_price.quantize(Decimal("1"), rounding=ROUND_CEILING)
        self.rounded_total_price = rounded
        if save:
            self.save(update_fields=["rounded_total_price", "updated_at"])
        return rounded

    @property
    def total_quantity(self):
        """Total quantity across all items"""
        return sum(item.quantity for item in self.items.all())

    @property
    def esi_contract_validated(self):
        """All items in order are validated"""
        items = self.items.all()
        if not items.exists():
            return False
        return all(item.esi_contract_validated for item in items)

    @property
    def esi_validation_checked_at(self):
        """Most recent validation check time"""
        latest = self.items.all().order_by("-esi_validation_checked_at").first()
        return latest.esi_validation_checked_at if latest else None


class MaterialExchangeBuyOrderItem(models.Model):
    """
    Individual item in a buy order.
    """

    order = models.ForeignKey(
        MaterialExchangeBuyOrder,
        on_delete=models.CASCADE,
        related_name="items",
    )
    type_id = models.IntegerField(help_text=_("Material type ID"))
    type_name = models.CharField(max_length=255, blank=True)
    quantity = models.BigIntegerField(validators=[MinValueValidator(1)])

    # Pricing snapshot at order creation
    unit_price = models.DecimalField(
        max_digits=24,
        decimal_places=6,
        help_text=_("Price per unit member pays to corp (Jita Sell + markup)"),
    )
    total_price = models.DecimalField(max_digits=24, decimal_places=6)

    # Stock check at creation
    stock_available_at_creation = models.BigIntegerField(default=0)

    # ESI contract validation
    esi_contract_id = models.BigIntegerField(
        null=True,
        blank=True,
        help_text=_("ESI contract ID for this item"),
    )
    esi_contract_validated = models.BooleanField(
        default=False,
        help_text=_("Whether ESI validation confirmed this item in contract"),
    )
    esi_validation_checked_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("Last time ESI contract was validated for this item"),
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Material Exchange Buy Order Item")
        verbose_name_plural = _("Material Exchange Buy Order Items")
        default_permissions = ()
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["type_id"], name="mes_buy_item_type_idx"),
            models.Index(fields=["order"], name="mes_buy_item_order_idx"),
        ]

    def __str__(self):
        return f"BuyItem #{self.id}: {self.type_name} x{self.quantity}"


class MaterialExchangeTransaction(models.Model):
    """
    Complete transaction log for finance reporting.
    Created when sell or buy order is completed.
    """

    class TransactionType(models.TextChoices):
        SELL = "sell", _("Member Sold to Hub")
        BUY = "buy", _("Member Bought from Hub")

    config = models.ForeignKey(
        MaterialExchangeConfig,
        on_delete=models.CASCADE,
        related_name="transactions",
    )
    transaction_type = models.CharField(max_length=10, choices=TransactionType.choices)

    # Link to original order
    sell_order = models.OneToOneField(
        MaterialExchangeSellOrder,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="transaction",
    )
    buy_order = models.OneToOneField(
        MaterialExchangeBuyOrder,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="transaction",
    )

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="material_transactions"
    )
    type_id = models.IntegerField()
    type_name = models.CharField(max_length=255)
    quantity = models.BigIntegerField()
    unit_price = models.DecimalField(max_digits=24, decimal_places=6)
    total_price = models.DecimalField(max_digits=26, decimal_places=6)

    completed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Material Exchange Transaction")
        verbose_name_plural = _("Material Exchange Transactions")
        default_permissions = ()
        ordering = ["-completed_at"]
        indexes = [
            models.Index(
                fields=["transaction_type", "-completed_at"],
                name="mes_tx_type_completed_idx",
            ),
            models.Index(
                fields=["user", "-completed_at"],
                name="mes_tx_user_completed_idx",
            ),
            models.Index(
                fields=["type_id", "-completed_at"],
                name="mes_tx_item_completed_idx",
            ),
        ]

    def __str__(self):
        return f"{self.get_transaction_type_display()} #{self.id}: {self.user.username} - {self.type_name} x{self.quantity}"


class ESIContract(models.Model):
    """
    Cached ESI corporation contracts for Material Exchange validation.
    Synced periodically to avoid excessive ESI calls.
    """

    # ESI contract data
    contract_id = models.BigIntegerField(unique=True, primary_key=True)
    issuer_id = models.BigIntegerField(db_index=True)
    issuer_corporation_id = models.BigIntegerField()
    assignee_id = models.BigIntegerField(db_index=True)
    acceptor_id = models.BigIntegerField(default=0)

    # Contract details
    contract_type = models.CharField(max_length=50, db_index=True)
    status = models.CharField(max_length=50, db_index=True)
    title = models.TextField(blank=True)

    # Locations
    start_location_id = models.BigIntegerField(blank=True, null=True)
    end_location_id = models.BigIntegerField(blank=True, null=True)

    # Pricing
    price = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    reward = models.DecimalField(max_digits=20, decimal_places=2, default=0)
    collateral = models.DecimalField(max_digits=20, decimal_places=2, default=0)

    # Timestamps from ESI
    date_issued = models.DateTimeField()
    date_expired = models.DateTimeField()
    date_accepted = models.DateTimeField(blank=True, null=True)
    date_completed = models.DateTimeField(blank=True, null=True)

    # Tracking
    corporation_id = models.BigIntegerField(
        db_index=True, help_text="Corporation this contract belongs to"
    )
    last_synced = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("ESI Contract")
        verbose_name_plural = _("ESI Contracts")
        default_permissions = ()
        ordering = ["-date_issued"]
        indexes = [
            models.Index(
                fields=["corporation_id", "status", "contract_type"],
                name="esi_ct_corp_state_type_idx",
            ),
            models.Index(
                fields=["issuer_id", "status"],
                name="esi_ct_issuer_state_idx",
            ),
            models.Index(
                fields=["acceptor_id", "contract_type"],
                name="esi_ct_acceptor_type_idx",
            ),
            models.Index(fields=["-date_issued"], name="esi_ct_issued_desc_idx"),
        ]

    def __str__(self):
        return f"Contract {self.contract_id}: {self.contract_type} ({self.status})"


class ESIContractItem(models.Model):
    """
    Items within an ESI contract.
    Linked to ESIContract for validation purposes.
    """

    contract = models.ForeignKey(
        ESIContract,
        on_delete=models.CASCADE,
        related_name="items",
    )
    record_id = models.BigIntegerField(help_text="ESI record_id for this item")
    type_id = models.IntegerField(db_index=True)
    quantity = models.BigIntegerField()
    is_included = models.BooleanField(
        default=False, help_text="Item is given by issuer"
    )
    is_singleton = models.BooleanField(default=False)

    last_synced = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("ESI Contract Item")
        verbose_name_plural = _("ESI Contract Items")
        default_permissions = ()
        unique_together = [["contract", "record_id"]]
        indexes = [
            models.Index(
                fields=["contract", "type_id"],
                name="esi_ct_item_contract_type_idx",
            ),
            models.Index(
                fields=["type_id", "is_included"],
                name="esi_ct_item_type_included_idx",
            ),
        ]

    def __str__(self):
        return f"Contract {self.contract_id} - Item {self.type_id} x{self.quantity}"


class IndustryActivityMixin:
    ACTIVITY_MANUFACTURING = 1
    ACTIVITY_TE_RESEARCH = 3
    ACTIVITY_ME_RESEARCH = 4
    ACTIVITY_COPYING = 5
    ACTIVITY_INVENTION = 8
    ACTIVITY_REACTIONS = 9
    ACTIVITY_REACTIONS_LEGACY = 11

    INDUSTRY_ACTIVITY_CHOICES = [
        (ACTIVITY_MANUFACTURING, "Manufacturing"),
        (ACTIVITY_TE_RESEARCH, "TE Research"),
        (ACTIVITY_ME_RESEARCH, "ME Research"),
        (ACTIVITY_COPYING, "Copying"),
        (ACTIVITY_INVENTION, "Invention"),
        (ACTIVITY_REACTIONS, "Reactions"),
        (ACTIVITY_REACTIONS_LEGACY, "Reactions (Legacy)"),
    ]


class IndustrySystemCostIndex(models.Model, IndustryActivityMixin):
    solar_system_id = models.BigIntegerField()
    solar_system_name = models.CharField(max_length=255)
    activity_id = models.PositiveSmallIntegerField(
        choices=IndustryActivityMixin.INDUSTRY_ACTIVITY_CHOICES
    )
    cost_index_percent = models.DecimalField(
        max_digits=8,
        decimal_places=5,
        validators=[
            MinValueValidator(Decimal("0")),
            MaxValueValidator(Decimal("100")),
        ],
    )
    source_updated_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Industry System Cost Index"
        verbose_name_plural = "Industry System Cost Indices"
        default_permissions = ()
        db_table = "indy_hub_industrysystemcostindex"
        unique_together = (("solar_system_id", "activity_id"),)
        indexes = [
            models.Index(
                fields=["solar_system_id", "activity_id"],
                name="ind_sci_system_activity_idx",
            ),
            models.Index(
                fields=["solar_system_name", "activity_id"],
                name="ind_sci_name_activity_idx",
            ),
        ]

    def __str__(self) -> str:
        return (
            f"{self.solar_system_name} ({self.solar_system_id}) - "
            f"{self.get_activity_id_display()}: {self.cost_index_percent}%"
        )

    @property
    def cost_index_ratio(self) -> Decimal:
        return (self.cost_index_percent or Decimal("0")) / Decimal("100")


class IndustryStructure(models.Model):
    # Bump whenever `resolve_structure_bonuses`/rig type-family mappings change so
    # previously cached `resolved_bonuses_cache` rows are invalidated automatically
    # instead of silently serving stale supported-type lists (e.g. the
    # numeric CCP target filters or source-specific Dogma bindings).
    RESOLVED_BONUSES_CACHE_VERSION = 3

    class SecurityBand(models.TextChoices):
        HIGHSEC = "highsec", _("Highsec")
        LOWSEC = "lowsec", _("Lowsec")
        NULLSEC = "nullsec", _("Nullsec / Wormhole")

    class VisibilityScope(models.TextChoices):
        PUBLIC = "public", _("Shared")
        PERSONAL = "personal", _("Personal Copy")

    class SyncSource(models.TextChoices):
        MANUAL = "manual", _("Manual")
        ESI_CORPORATION = "esi_corporation", _("Corporation ESI")

    ACTIVITY_FIELD_LABELS = (
        ("enable_manufacturing", "Manufacturing"),
        ("enable_manufacturing_capitals", "Manufacturing (Capitals)"),
        ("enable_manufacturing_super_capitals", "Manufacturing (Super-Capitals)"),
        ("enable_research", "Research"),
        ("enable_invention", "Invention"),
        ("enable_biochemical_reactions", "Biochemical Reactions"),
        ("enable_hybrid_reactions", "Hybrid Reactions"),
        ("enable_composite_reactions", "Composite Reactions"),
    )

    TAX_FIELD_LABELS = (
        ("manufacturing_tax_percent", "Manufacturing"),
        ("manufacturing_capitals_tax_percent", "Manufacturing (Capitals)"),
        ("manufacturing_super_capitals_tax_percent", "Manufacturing (Super-Capitals)"),
        ("research_tax_percent", "Research"),
        ("invention_tax_percent", "Invention"),
        ("biochemical_reactions_tax_percent", "Biochemical Reactions"),
        ("hybrid_reactions_tax_percent", "Hybrid Reactions"),
        ("composite_reactions_tax_percent", "Composite Reactions"),
    )

    MANUFACTURING_ACTIVITY_FIELDS = (
        "enable_manufacturing",
        "enable_manufacturing_capitals",
        "enable_manufacturing_super_capitals",
    )

    REACTION_ACTIVITY_FIELDS = (
        "enable_biochemical_reactions",
        "enable_hybrid_reactions",
        "enable_composite_reactions",
    )

    MANUFACTURING_TAX_FIELDS = (
        "manufacturing_tax_percent",
        "manufacturing_capitals_tax_percent",
        "manufacturing_super_capitals_tax_percent",
    )

    REACTION_TAX_FIELDS = (
        "biochemical_reactions_tax_percent",
        "hybrid_reactions_tax_percent",
        "composite_reactions_tax_percent",
    )

    @staticmethod
    def normalize_registry_name(value: str | None) -> str:
        return "".join(str(value or "").split()).casefold()

    name = models.CharField(max_length=255)
    personal_tag = models.CharField(max_length=80, blank=True)
    structure_type_id = models.BigIntegerField(blank=True, null=True)
    structure_type_name = models.CharField(max_length=255, blank=True)
    solar_system_id = models.BigIntegerField(blank=True, null=True)
    solar_system_name = models.CharField(max_length=255, blank=True)
    constellation_id = models.BigIntegerField(blank=True, null=True)
    constellation_name = models.CharField(max_length=255, blank=True)
    region_id = models.BigIntegerField(blank=True, null=True)
    region_name = models.CharField(max_length=255, blank=True)
    system_security_band = models.CharField(
        max_length=16,
        choices=SecurityBand.choices,
        default=SecurityBand.HIGHSEC,
    )
    external_structure_id = models.BigIntegerField(blank=True, null=True)
    owner_corporation_id = models.BigIntegerField(blank=True, null=True)
    owner_corporation_name = models.CharField(max_length=255, blank=True)
    sync_source = models.CharField(
        max_length=32,
        choices=SyncSource.choices,
        default=SyncSource.MANUAL,
    )
    visibility_scope = models.CharField(
        max_length=16,
        choices=VisibilityScope.choices,
        default=VisibilityScope.PUBLIC,
    )
    owner_user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="personal_industry_structures",
        blank=True,
        null=True,
    )
    source_structure = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        related_name="personal_copies",
        blank=True,
        null=True,
    )
    enable_manufacturing = models.BooleanField(default=True)
    enable_manufacturing_capitals = models.BooleanField(default=False)
    enable_manufacturing_super_capitals = models.BooleanField(default=False)
    enable_research = models.BooleanField(default=True)
    enable_invention = models.BooleanField(default=True)
    enable_biochemical_reactions = models.BooleanField(default=False)
    enable_hybrid_reactions = models.BooleanField(default=False)
    enable_composite_reactions = models.BooleanField(default=False)
    manufacturing_tax_percent = models.DecimalField(
        max_digits=6,
        decimal_places=3,
        default=Decimal("0"),
        validators=[
            MinValueValidator(Decimal("0")),
            MaxValueValidator(Decimal("100")),
        ],
    )
    manufacturing_capitals_tax_percent = models.DecimalField(
        max_digits=6,
        decimal_places=3,
        default=Decimal("0"),
        validators=[
            MinValueValidator(Decimal("0")),
            MaxValueValidator(Decimal("100")),
        ],
    )
    manufacturing_super_capitals_tax_percent = models.DecimalField(
        max_digits=6,
        decimal_places=3,
        default=Decimal("0"),
        validators=[
            MinValueValidator(Decimal("0")),
            MaxValueValidator(Decimal("100")),
        ],
    )
    research_tax_percent = models.DecimalField(
        max_digits=6,
        decimal_places=3,
        default=Decimal("0"),
        validators=[
            MinValueValidator(Decimal("0")),
            MaxValueValidator(Decimal("100")),
        ],
    )
    invention_tax_percent = models.DecimalField(
        max_digits=6,
        decimal_places=3,
        default=Decimal("0"),
        validators=[
            MinValueValidator(Decimal("0")),
            MaxValueValidator(Decimal("100")),
        ],
    )
    biochemical_reactions_tax_percent = models.DecimalField(
        max_digits=6,
        decimal_places=3,
        default=Decimal("0"),
        validators=[
            MinValueValidator(Decimal("0")),
            MaxValueValidator(Decimal("100")),
        ],
    )
    hybrid_reactions_tax_percent = models.DecimalField(
        max_digits=6,
        decimal_places=3,
        default=Decimal("0"),
        validators=[
            MinValueValidator(Decimal("0")),
            MaxValueValidator(Decimal("100")),
        ],
    )
    composite_reactions_tax_percent = models.DecimalField(
        max_digits=6,
        decimal_places=3,
        default=Decimal("0"),
        validators=[
            MinValueValidator(Decimal("0")),
            MaxValueValidator(Decimal("100")),
        ],
    )
    resolved_bonuses_cache = models.JSONField(default=list, blank=True)
    resolved_bonuses_cache_signature = models.CharField(max_length=255, blank=True)
    resolved_bonuses_cache_updated_at = models.DateTimeField(blank=True, null=True)
    last_synced_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Industry Structure"
        verbose_name_plural = "Industry Structures"
        default_permissions = ()
        db_table = "indy_hub_industrystructure"
        indexes = [
            models.Index(
                fields=["structure_type_id"], name="indy_hub_in_struct_type_idx"
            ),
            models.Index(
                fields=["owner_corporation_id", "sync_source"],
                name="indy_hub_in_owner_sync_idx",
            ),
            models.Index(
                fields=["external_structure_id"], name="indy_hub_in_external_idx"
            ),
            models.Index(fields=["constellation_name"], name="indy_hub_in_constel_idx"),
            models.Index(fields=["region_name"], name="indy_hub_in_region_idx"),
            models.Index(
                fields=["visibility_scope", "owner_user"],
                name="indy_hub_in_vis_owner_idx",
            ),
            models.Index(fields=["source_structure"], name="indy_hub_in_source_idx"),
        ]

    def __str__(self) -> str:
        if self.solar_system_name:
            return f"{self.display_name} [{self.solar_system_name}]"
        return self.display_name

    @property
    def display_name(self) -> str:
        if self.personal_tag:
            return f"{self.name} [{self.personal_tag}]"
        return self.name

    def __init__(self, *args, **kwargs):
        structure_type_id = kwargs.get("structure_type_id")
        if structure_type_id not in {None, ""}:
            try:
                # AA Example App
                from indy_hub.services.industry_structures import (
                    get_default_enabled_structure_activities,
                )

                default_activity_flags = get_default_enabled_structure_activities(
                    int(structure_type_id)
                )
            except Exception:
                default_activity_flags = {}
            else:
                for field_name, field_value in default_activity_flags.items():
                    kwargs.setdefault(field_name, field_value)

        legacy_research_enabled = any(
            bool(kwargs.pop(field_name, False))
            for field_name in (
                "enable_te_research",
                "enable_me_research",
                "enable_copying",
            )
        )
        legacy_reactions_enabled = kwargs.pop("enable_reactions", None)
        legacy_research_taxes = [
            kwargs.pop(field_name, None)
            for field_name in (
                "te_research_tax_percent",
                "me_research_tax_percent",
                "copying_tax_percent",
            )
        ]
        legacy_reactions_tax = kwargs.pop("reactions_tax_percent", None)

        if "enable_research" not in kwargs and legacy_research_enabled:
            kwargs["enable_research"] = True

        if legacy_reactions_enabled is not None and not any(
            field_name in kwargs for field_name in self.REACTION_ACTIVITY_FIELDS
        ):
            for field_name in self.REACTION_ACTIVITY_FIELDS:
                kwargs[field_name] = bool(legacy_reactions_enabled)

        if "research_tax_percent" not in kwargs:
            normalized_research_taxes = [
                tax for tax in legacy_research_taxes if tax is not None
            ]
            if normalized_research_taxes:
                kwargs["research_tax_percent"] = max(normalized_research_taxes)

        if legacy_reactions_tax is not None and not any(
            field_name in kwargs for field_name in self.REACTION_TAX_FIELDS
        ):
            for field_name in self.REACTION_TAX_FIELDS:
                kwargs[field_name] = legacy_reactions_tax

        super().__init__(*args, **kwargs)

    @property
    def enable_te_research(self) -> bool:
        return self.enable_research

    @enable_te_research.setter
    def enable_te_research(self, value: bool) -> None:
        self.enable_research = bool(value)

    @property
    def enable_me_research(self) -> bool:
        return self.enable_research

    @enable_me_research.setter
    def enable_me_research(self, value: bool) -> None:
        self.enable_research = bool(value)

    @property
    def enable_copying(self) -> bool:
        return self.enable_research

    @enable_copying.setter
    def enable_copying(self, value: bool) -> None:
        self.enable_research = bool(value)

    @property
    def enable_reactions(self) -> bool:
        return any(
            getattr(self, field_name) for field_name in self.REACTION_ACTIVITY_FIELDS
        )

    @enable_reactions.setter
    def enable_reactions(self, value: bool) -> None:
        for field_name in self.REACTION_ACTIVITY_FIELDS:
            setattr(self, field_name, bool(value))

    @property
    def te_research_tax_percent(self) -> Decimal:
        return self.research_tax_percent

    @te_research_tax_percent.setter
    def te_research_tax_percent(self, value: Decimal) -> None:
        self.research_tax_percent = value

    @property
    def me_research_tax_percent(self) -> Decimal:
        return self.research_tax_percent

    @me_research_tax_percent.setter
    def me_research_tax_percent(self, value: Decimal) -> None:
        self.research_tax_percent = value

    @property
    def copying_tax_percent(self) -> Decimal:
        return self.research_tax_percent

    @copying_tax_percent.setter
    def copying_tax_percent(self, value: Decimal) -> None:
        self.research_tax_percent = value

    @property
    def reactions_tax_percent(self) -> Decimal:
        return max(
            [
                getattr(self, field_name) or Decimal("0")
                for field_name in self.REACTION_TAX_FIELDS
            ],
            default=Decimal("0"),
        )

    @reactions_tax_percent.setter
    def reactions_tax_percent(self, value: Decimal) -> None:
        for field_name in self.REACTION_TAX_FIELDS:
            setattr(self, field_name, value)

    def get_system_cost_index(self, activity_id: int) -> IndustrySystemCostIndex | None:
        if not self.solar_system_id:
            return None
        cache_key = int(activity_id)
        cache_attr = "_system_cost_index_cache"
        cache_map = getattr(self, cache_attr, None)
        if cache_map is None:
            cache_map = {}
            setattr(self, cache_attr, cache_map)

        if cache_key in cache_map:
            return cache_map[cache_key]

        resolved = IndustrySystemCostIndex.objects.filter(
            solar_system_id=self.solar_system_id,
            activity_id=cache_key,
        ).first()
        cache_map[cache_key] = resolved
        return resolved

    def get_resolved_bonuses(self):
        # AA Example App
        from indy_hub.services.industry_rules import (
            IndustryRulesError,
            get_industry_source_metadata,
        )
        from indy_hub.services.industry_structures import (
            IndustryStructureResolvedBonus,
            get_industry_calculation_cache_token,
            resolve_structure_bonuses,
        )

        # A malformed bundle may retain its old declared token. Validate before
        # accepting persistent rows, while unrelated project functions can keep
        # using the non-raising availability token.
        try:
            get_industry_source_metadata(int(self.structure_type_id or 0))
        except IndustryRulesError as exc:
            raise ValidationError(
                f"CCP industry rules unavailable: {exc}", code=exc.code
            ) from exc

        def _serialize_bonus_rows(
            rows: list[IndustryStructureResolvedBonus],
        ) -> list[dict[str, object]]:
            payload: list[dict[str, object]] = []
            for row in rows:
                payload.append(
                    {
                        "source": row.source,
                        "label": row.label,
                        "activity_id": int(row.activity_id),
                        "supported_types_label": row.supported_types_label,
                        "supported_type_names": list(row.supported_type_names or ()),
                        "target_filter_id": row.target_filter_id,
                        "target_group_ids": list(row.target_group_ids),
                        "target_category_ids": list(row.target_category_ids),
                        "dogma_effect_name": row.dogma_effect_name,
                        "modifying_attribute_id": row.modifying_attribute_id,
                        "material_efficiency_percent": str(
                            row.material_efficiency_percent or Decimal("0")
                        ),
                        "time_efficiency_percent": str(
                            row.time_efficiency_percent or Decimal("0")
                        ),
                        "job_cost_percent": str(row.job_cost_percent or Decimal("0")),
                    }
                )
            return payload

        def _deserialize_bonus_rows(
            payload: object,
        ) -> list[IndustryStructureResolvedBonus] | None:
            if not isinstance(payload, list):
                return None
            rows: list[IndustryStructureResolvedBonus] = []
            try:
                for item in payload:
                    if not isinstance(item, dict):
                        return None
                    rows.append(
                        IndustryStructureResolvedBonus(
                            source=str(item.get("source") or ""),
                            label=str(item.get("label") or ""),
                            activity_id=int(item.get("activity_id") or 0),
                            supported_types_label=str(
                                item.get("supported_types_label") or ""
                            ),
                            supported_type_names=tuple(
                                str(name)
                                for name in (item.get("supported_type_names") or [])
                                if name
                            ),
                            target_filter_id=(
                                int(item["target_filter_id"])
                                if item.get("target_filter_id") is not None
                                else None
                            ),
                            target_group_ids=tuple(
                                int(group_id)
                                for group_id in item.get("target_group_ids", ())
                            ),
                            target_category_ids=tuple(
                                int(category_id)
                                for category_id in item.get("target_category_ids", ())
                            ),
                            dogma_effect_name=str(item.get("dogma_effect_name") or ""),
                            modifying_attribute_id=(
                                int(item["modifying_attribute_id"])
                                if item.get("modifying_attribute_id") is not None
                                else None
                            ),
                            material_efficiency_percent=Decimal(
                                str(item.get("material_efficiency_percent") or "0")
                            ),
                            time_efficiency_percent=Decimal(
                                str(item.get("time_efficiency_percent") or "0")
                            ),
                            job_cost_percent=Decimal(
                                str(item.get("job_cost_percent") or "0")
                            ),
                        )
                    )
            except Exception:
                return None
            return rows

        rig_rows = list(self.rigs.all())
        rig_rows.sort(
            key=lambda rig: (
                int(getattr(rig, "slot_index", 0) or 0),
                int(getattr(rig, "rig_type_id", 0) or 0),
            )
        )
        signature = "|".join(
            [
                f"v{self.RESOLVED_BONUSES_CACHE_VERSION}",
                get_industry_calculation_cache_token(),
                str(int(self.structure_type_id or 0)),
                str(self.system_security_band or ""),
                ",".join(
                    f"{int(getattr(rig, 'slot_index', 0) or 0)}:{int(getattr(rig, 'rig_type_id', 0) or 0)}"
                    for rig in rig_rows
                ),
            ]
        )

        cached_rows = _deserialize_bonus_rows(self.resolved_bonuses_cache)
        if (
            signature
            and self.resolved_bonuses_cache_signature == signature
            and cached_rows is not None
        ):
            return cached_rows

        resolved_rows = resolve_structure_bonuses(self)
        serialized_rows = _serialize_bonus_rows(resolved_rows)
        cache_updated_at = timezone.now()
        self.resolved_bonuses_cache = serialized_rows
        self.resolved_bonuses_cache_signature = signature
        self.resolved_bonuses_cache_updated_at = cache_updated_at
        if self.pk:
            IndustryStructure.objects.filter(pk=self.pk).update(
                resolved_bonuses_cache=serialized_rows,
                resolved_bonuses_cache_signature=signature,
                resolved_bonuses_cache_updated_at=cache_updated_at,
            )
        return resolved_rows

    def get_bonus_multiplier(self, activity_id: int, bonus_field: str) -> Decimal:
        multiplier = Decimal("1")
        bonuses = [
            bonus
            for bonus in self.get_resolved_bonuses()
            if bonus.activity_id == activity_id
        ]
        for bonus in bonuses:
            percent = getattr(bonus, bonus_field, Decimal("0")) or Decimal("0")
            reduction_ratio = percent / Decimal("100")
            multiplier *= Decimal("1") - reduction_ratio
        return max(multiplier, Decimal("0"))

    def get_total_bonus_percent(self, activity_id: int, bonus_field: str) -> Decimal:
        return (
            Decimal("1") - self.get_bonus_multiplier(activity_id, bonus_field)
        ) * Decimal("100")

    def get_enabled_activity_ids(self) -> list[int]:
        activity_ids = []
        if any(
            getattr(self, field_name)
            for field_name in self.MANUFACTURING_ACTIVITY_FIELDS
        ):
            activity_ids.append(IndustryActivityMixin.ACTIVITY_MANUFACTURING)
        if self.enable_research:
            activity_ids.append(IndustryActivityMixin.ACTIVITY_TE_RESEARCH)
            activity_ids.append(IndustryActivityMixin.ACTIVITY_ME_RESEARCH)
            activity_ids.append(IndustryActivityMixin.ACTIVITY_COPYING)
        if self.enable_invention:
            activity_ids.append(IndustryActivityMixin.ACTIVITY_INVENTION)
        if any(
            getattr(self, field_name) for field_name in self.REACTION_ACTIVITY_FIELDS
        ):
            activity_ids.extend(
                [
                    IndustryActivityMixin.ACTIVITY_REACTIONS,
                    IndustryActivityMixin.ACTIVITY_REACTIONS_LEGACY,
                ]
            )
        return activity_ids

    def get_enabled_activity_rows(self) -> list[tuple[str, bool]]:
        return [
            (label, bool(getattr(self, field_name)))
            for field_name, label in self.ACTIVITY_FIELD_LABELS
        ]

    def _get_max_tax_percent_for_fields(self, field_names: tuple[str, ...]) -> Decimal:
        enabled_tax_values = [
            getattr(self, field_name) or Decimal("0") for field_name in field_names
        ]
        if not enabled_tax_values:
            return Decimal("0")
        return max(enabled_tax_values)

    def _get_tax_percent_for_service_category(self, service_category: str) -> Decimal:
        field_name = {
            "manufacturing": "manufacturing_tax_percent",
            "manufacturing_capitals": "manufacturing_capitals_tax_percent",
            "manufacturing_super_capitals": "manufacturing_super_capitals_tax_percent",
            "research": "research_tax_percent",
            "invention": "invention_tax_percent",
            "biochemical_reactions": "biochemical_reactions_tax_percent",
            "hybrid_reactions": "hybrid_reactions_tax_percent",
            "composite_reactions": "composite_reactions_tax_percent",
        }.get(service_category)
        if not field_name:
            raise ValidationError(
                f"Unknown industry service category {service_category!r}; "
                "no facility tax can be selected for this product."
            )
        return getattr(self, field_name) or Decimal("0")

    def get_activity_tax_percent(
        self,
        activity_id: int,
        *,
        service_category: str | None = None,
    ) -> Decimal:
        if service_category:
            return self._get_tax_percent_for_service_category(service_category)

        if activity_id == IndustryActivityMixin.ACTIVITY_MANUFACTURING:
            return self._get_max_tax_percent_for_fields(self.MANUFACTURING_TAX_FIELDS)
        if activity_id in {
            IndustryActivityMixin.ACTIVITY_TE_RESEARCH,
            IndustryActivityMixin.ACTIVITY_ME_RESEARCH,
            IndustryActivityMixin.ACTIVITY_COPYING,
        }:
            return self.research_tax_percent or Decimal("0")
        if activity_id == IndustryActivityMixin.ACTIVITY_INVENTION:
            return self.invention_tax_percent or Decimal("0")
        if activity_id in {
            IndustryActivityMixin.ACTIVITY_REACTIONS,
            IndustryActivityMixin.ACTIVITY_REACTIONS_LEGACY,
        }:
            return self._get_max_tax_percent_for_fields(self.REACTION_TAX_FIELDS)
        return Decimal("0")

    def get_activity_tax_rows(self) -> list[tuple[str, Decimal]]:
        rows = [
            (
                "Manufacturing",
                self.enable_manufacturing,
                self.manufacturing_tax_percent,
            ),
            (
                "Manufacturing (Capitals)",
                self.enable_manufacturing_capitals,
                self.manufacturing_capitals_tax_percent,
            ),
            (
                "Manufacturing (Super-Capitals)",
                self.enable_manufacturing_super_capitals,
                self.manufacturing_super_capitals_tax_percent,
            ),
            ("Research", self.enable_research, self.research_tax_percent),
            ("Invention", self.enable_invention, self.invention_tax_percent),
            (
                "Biochemical Reactions",
                self.enable_biochemical_reactions,
                self.biochemical_reactions_tax_percent,
            ),
            (
                "Hybrid Reactions",
                self.enable_hybrid_reactions,
                self.hybrid_reactions_tax_percent,
            ),
            (
                "Composite Reactions",
                self.enable_composite_reactions,
                self.composite_reactions_tax_percent,
            ),
        ]
        return [
            (label, tax_percent)
            for label, is_enabled, tax_percent in rows
            if is_enabled
        ]

    def is_synced_structure(self) -> bool:
        return bool(
            self.sync_source == self.SyncSource.ESI_CORPORATION
            and self.external_structure_id
        )

    def is_personal_copy(self) -> bool:
        return bool(
            self.visibility_scope == self.VisibilityScope.PERSONAL
            and self.owner_user_id
        )

    @classmethod
    def visible_to(cls, user: User | None):
        visible = models.Q(visibility_scope=cls.VisibilityScope.PUBLIC)
        if getattr(user, "is_authenticated", False) and user.pk:
            visible |= models.Q(
                visibility_scope=cls.VisibilityScope.PERSONAL, owner_user_id=user.pk
            )
        return cls.objects.filter(visible)

    def is_visible_to(self, user: User | None) -> bool:
        if self.visibility_scope == self.VisibilityScope.PUBLIC:
            return True
        if not user or not getattr(user, "is_authenticated", False):
            return False
        return self.owner_user_id == user.id

    def get_missing_profile_sections(self) -> list[str]:
        missing_sections: list[str] = []

        if not self.structure_type_id or not self.solar_system_id:
            missing_sections.append("Identity")

        if not any(
            is_enabled for _label, is_enabled in self.get_enabled_activity_rows()
        ):
            missing_sections.append("Activities")

        # Local import to avoid a circular dependency with services -> models.
        # AA Example App
        from indy_hub.services.industry_structures import structure_type_supports_rigs

        if (
            self.structure_type_id
            and structure_type_supports_rigs(self.structure_type_id)
            and not self.rigs.exists()
        ):
            missing_sections.append("Rigs")

        has_non_zero_tax = any(
            (tax_percent or Decimal("0")) > 0
            for _label, tax_percent in self.get_activity_tax_rows()
        )
        if not has_non_zero_tax:
            missing_sections.append("Taxes")

        return missing_sections

    def is_profile_incomplete(self) -> bool:
        return bool(self.get_missing_profile_sections())

    def clean(self) -> None:
        super().clean()

        validation_errors: dict[str, ValidationError] = {}

        if self.visibility_scope == self.VisibilityScope.PUBLIC:
            normalized_name = self.normalize_registry_name(self.name)
            public_name_conflict = IndustryStructure.objects.filter(
                visibility_scope=self.VisibilityScope.PUBLIC,
            )
            if self.pk:
                public_name_conflict = public_name_conflict.exclude(pk=self.pk)
            if any(
                self.normalize_registry_name(existing_name) == normalized_name
                for existing_name in public_name_conflict.values_list("name", flat=True)
            ):
                validation_errors["name"] = ValidationError(
                    "A shared structure with this registry name already exists, even when whitespace is ignored."
                )

        if (
            self.visibility_scope == self.VisibilityScope.PERSONAL
            and self.owner_user_id
            and str(self.personal_tag or "").strip()
        ):
            personal_conflict = IndustryStructure.objects.filter(
                visibility_scope=self.VisibilityScope.PERSONAL,
                owner_user_id=self.owner_user_id,
                name=self.name,
                personal_tag__iexact=str(self.personal_tag).strip(),
            )
            if self.pk:
                personal_conflict = personal_conflict.exclude(pk=self.pk)
            if personal_conflict.exists():
                validation_errors["personal_tag"] = ValidationError(
                    "You already have a personal copy with this tag for this structure."
                )

        if validation_errors:
            raise ValidationError(validation_errors)

    def save(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        invalidate_bonus_cache = not bool(self.pk)
        if self.pk:
            watched_fields = {"structure_type_id", "system_security_band"}
            if update_fields is None or watched_fields.intersection(set(update_fields)):
                previous = (
                    IndustryStructure.objects.filter(pk=self.pk)
                    .values("structure_type_id", "system_security_band")
                    .first()
                )
                if previous is not None and (
                    previous.get("structure_type_id") != self.structure_type_id
                    or previous.get("system_security_band") != self.system_security_band
                ):
                    invalidate_bonus_cache = True

        if invalidate_bonus_cache:
            self.resolved_bonuses_cache = []
            self.resolved_bonuses_cache_signature = ""
            self.resolved_bonuses_cache_updated_at = None
            if update_fields is not None:
                kwargs["update_fields"] = set(update_fields) | {
                    "resolved_bonuses_cache",
                    "resolved_bonuses_cache_signature",
                    "resolved_bonuses_cache_updated_at",
                }

        if not kwargs.get("raw", False):
            self.full_clean()
        super().save(*args, **kwargs)


class IndustryStructureRig(models.Model):
    structure = models.ForeignKey(
        IndustryStructure,
        on_delete=models.CASCADE,
        related_name="rigs",
    )
    slot_index = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(3)]
    )
    rig_type_id = models.BigIntegerField()
    rig_type_name = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Industry Structure Rig"
        verbose_name_plural = "Industry Structure Rigs"
        default_permissions = ()
        db_table = "indy_hub_industrystructurerig"
        unique_together = (("structure", "slot_index"),)
        indexes = [
            models.Index(
                fields=["structure", "slot_index"],
                name="ind_struct_rig_slot_idx",
            ),
            models.Index(fields=["rig_type_id"], name="ind_struct_rig_type_idx"),
        ]

    def __str__(self) -> str:
        label = self.rig_type_name or self.rig_type_id
        return f"{self.structure.name} - Slot {self.slot_index}: {label}"

    def _invalidate_structure_bonus_cache(self) -> None:
        if not self.structure_id:
            return
        IndustryStructure.objects.filter(pk=self.structure_id).update(
            resolved_bonuses_cache=[],
            resolved_bonuses_cache_signature="",
            resolved_bonuses_cache_updated_at=None,
        )

    def save(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        invalidate_bonus_cache = not bool(self.pk)
        previous_structure_id = None

        if self.pk:
            watched_fields = {"structure_id", "slot_index", "rig_type_id"}
            if update_fields is None or watched_fields.intersection(set(update_fields)):
                previous = (
                    IndustryStructureRig.objects.filter(pk=self.pk)
                    .values("structure_id", "slot_index", "rig_type_id")
                    .first()
                )
                if previous is not None:
                    previous_structure_id = previous.get("structure_id")
                    if (
                        previous.get("structure_id") != self.structure_id
                        or previous.get("slot_index") != self.slot_index
                        or previous.get("rig_type_id") != self.rig_type_id
                    ):
                        invalidate_bonus_cache = True

        super().save(*args, **kwargs)
        if not invalidate_bonus_cache:
            return

        if previous_structure_id and previous_structure_id != self.structure_id:
            IndustryStructure.objects.filter(pk=previous_structure_id).update(
                resolved_bonuses_cache=[],
                resolved_bonuses_cache_signature="",
                resolved_bonuses_cache_updated_at=None,
            )

        self._invalidate_structure_bonus_cache()

    def delete(self, *args, **kwargs):
        structure_id = self.structure_id
        super().delete(*args, **kwargs)
        if structure_id:
            IndustryStructure.objects.filter(pk=structure_id).update(
                resolved_bonuses_cache=[],
                resolved_bonuses_cache_signature="",
                resolved_bonuses_cache_updated_at=None,
            )


class IndustryDataQualification(models.Model):
    """Durable, global evidence for one installed SDE generation and rule bundle."""

    qualification_key = models.CharField(max_length=64, unique=True)
    build_number = models.PositiveBigIntegerField()
    rules_version = models.CharField(max_length=128)
    sde_signature = models.CharField(max_length=64)
    status = models.CharField(max_length=32, default="checking")
    evidence = models.JSONField(default=dict)
    evidence_hash = models.CharField(max_length=64, blank=True)
    archive_sha256 = models.CharField(max_length=64, blank=True)
    entry_sha256 = models.JSONField(default=dict)
    reason = models.TextField(blank=True)
    checked_at = models.DateTimeField(null=True, blank=True)
    next_check_at = models.DateTimeField(null=True, blank=True)
    lease_token = models.CharField(max_length=64, blank=True)

    class Meta:
        default_permissions = ()


class StaticLocationName(models.Model):
    """Names derived from one installed CCP SDE release; no ESI lookup on reads."""

    location_id = models.PositiveBigIntegerField(primary_key=True)
    name = models.CharField(max_length=250)
    release = models.CharField(max_length=32)

    class Meta:
        default_permissions = ()
