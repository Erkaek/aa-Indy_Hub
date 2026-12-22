# Standard Library
import logging
import sys
from importlib import import_module

# Third Party
from celery.signals import beat_init

# Django
from django.apps import AppConfig, apps
from django.conf import settings
from django.db import connection
from django.db.models.signals import post_migrate

logger = logging.getLogger(__name__)


def _reconcile_periodic_tasks_at_beat_start(sender=None, **kwargs) -> None:
    """Repair Indy Hub's database schedule whenever Celery Beat starts.

    Migration hooks remain the primary installation path, but a Beat restart
    must also recover rows missed by an unusual or app-scoped deployment flow.
    The database scheduler notices the ``PeriodicTask`` change marker and
    reloads the repaired rows through its normal refresh cycle.
    """

    if not apps.is_installed("django_celery_beat"):
        return

    try:
        from .tasks import setup_periodic_tasks

        setup_periodic_tasks()
    except Exception as exc:
        logger.exception(
            "Could not reconcile Indy Hub periodic tasks at Celery Beat startup: %s",
            exc,
        )


def _bootstrap_user_analytics():
    """Prepare local reporting data after migration on opted-in installations."""
    from .app_settings import analytics_enabled

    if not analytics_enabled():
        return

    # Rebuild the scalable admin-users read model asynchronously. The
    # schema migration intentionally avoids a synchronous 10k-user
    # data migration; signals keep rows current after this bootstrap.
    try:
        # Django
        from django.contrib.auth import get_user_model

        from .models import AdminUserStatus
        from .tasks.housekeeping import rebuild_admin_user_statuses

        user_model = get_user_model()
        has_missing_statuses = user_model.objects.filter(
            indy_hub_admin_status__isnull=True
        ).exists()
        if has_missing_statuses:
            rebuild_admin_user_statuses.delay()
            logger.info("Queued bounded AdminUserStatus reconstruction after migrate.")
        elif not AdminUserStatus.objects.exists():
            logger.info("No users require AdminUserStatus reconstruction.")
    except Exception as e:
        logger.warning("Could not queue AdminUserStatus reconstruction: %s", e)

    # Consolidate retained usage JSON asynchronously. Migration 0114 is
    # schema-only, so deploys never parse historical JSON while holding
    # the migration lock.
    try:
        from .services.user_usage_rollups import stale_usage_rollup_queryset
        from .tasks.housekeeping import consolidate_indy_hub_usage_rollups

        if stale_usage_rollup_queryset().exists():
            consolidate_indy_hub_usage_rollups.delay()
            logger.info(
                "Queued bounded Indy Hub usage-rollup reconstruction after migrate."
            )
    except Exception as e:
        logger.warning("Could not queue usage-rollup reconstruction: %s", e)


class IndyHubConfig(AppConfig):
    """
    Django application configuration for IndyHub.

    Handles initialization of the application, including signal registration
    and configuration of periodic tasks for industry data updates.
    """

    name = "indy_hub"
    verbose_name = "Indy Hub"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        """
        Initializes the application when Django starts.

        This method:
        1. Loads signal handlers for event processing
        2. Sets up periodic tasks for automated industry data updates
        3. Injects beat schedule for compatibility
        """
        super().ready()

        try:
            # Alliance Auth
            from allianceauth.services.hooks import get_extension_logger

            logger = get_extension_logger(__name__)
        except Exception:
            logger = logging.getLogger(__name__)

        # Load signals
        try:
            import_module("indy_hub.signals")
            logger.info("IndyHub signals loaded.")
        except Exception as e:
            logger.exception(f"Error loading signals: {e}")

        # Material Exchange / craft project forms can submit thousands of POST
        # fields (one per EVE market group or type id). Raise Django's default
        # DATA_UPLOAD_MAX_NUMBER_FIELDS = 1000 to a sane minimum so users do
        # not hit TooManyFieldsSent. Respect any larger value the project has
        # already configured.
        try:
            from .app_settings import MAX_FORM_FIELDS

            current_limit = getattr(settings, "DATA_UPLOAD_MAX_NUMBER_FIELDS", None)
            if current_limit is not None and current_limit < MAX_FORM_FIELDS:
                settings.DATA_UPLOAD_MAX_NUMBER_FIELDS = MAX_FORM_FIELDS
                logger.info(
                    "IndyHub raised DATA_UPLOAD_MAX_NUMBER_FIELDS to %s (was %s).",
                    MAX_FORM_FIELDS,
                    current_limit,
                )
        except Exception as e:
            logger.warning("Could not adjust DATA_UPLOAD_MAX_NUMBER_FIELDS: %s", e)

        # The craft project save endpoint POSTs a full cached payload snapshot
        # whose JSON body routinely exceeds Django's default
        # DATA_UPLOAD_MAX_MEMORY_SIZE = 2_621_440 (2.5 MB) for non-trivial
        # projects, which surfaces as "Failed to save table". Raise the limit
        # so realistic workspaces round-trip cleanly.
        try:
            from .app_settings import MAX_REQUEST_BODY_BYTES

            current_body_limit = getattr(settings, "DATA_UPLOAD_MAX_MEMORY_SIZE", None)
            if (
                current_body_limit is not None
                and current_body_limit < MAX_REQUEST_BODY_BYTES
            ):
                settings.DATA_UPLOAD_MAX_MEMORY_SIZE = MAX_REQUEST_BODY_BYTES
                logger.info(
                    "IndyHub raised DATA_UPLOAD_MAX_MEMORY_SIZE to %s (was %s).",
                    MAX_REQUEST_BODY_BYTES,
                    current_body_limit,
                )
        except Exception as e:
            logger.warning("Could not adjust DATA_UPLOAD_MAX_MEMORY_SIZE: %s", e)

        # Ensure Celery task modules are registered.
        # Some modules (e.g. signals) may import a single task submodule early,
        # which can prevent Celery autodiscovery from registering all tasks.
        try:
            from .tasks import ensure_task_submodules_imported

            ensure_task_submodules_imported()
        except Exception as e:
            logger.warning(f"Could not import indy_hub task submodules: {e}")

        def _setup_periodic_tasks(sender, **kwargs):
            # Skip tasks configuration during tests
            if (
                "test" in sys.argv
                or "runtests.py" in sys.argv[0]
                or getattr(settings, "TESTING", False)
                or "pytest" in sys.modules
            ):
                logger.info("Skipping periodic tasks setup during tests.")
                return

            plan = kwargs.get("plan")
            if plan:
                indy_plan = [
                    backwards
                    for migration, backwards in plan
                    if migration.app_label == "indy_hub"
                ]
                if indy_plan and all(indy_plan):
                    try:
                        from .tasks import remove_periodic_tasks

                        remove_periodic_tasks()
                        logger.info("IndyHub periodic tasks removed during rollback.")
                    except Exception as e:
                        logger.exception(
                            "Error removing IndyHub periodic tasks during rollback: %s",
                            e,
                        )
                    return

            if not apps.is_installed("django_celery_beat"):
                logger.warning(
                    "django_celery_beat not installed; skipping periodic tasks setup."
                )
                return

            # Check that Celery Beat tables exist
            try:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT 1 FROM django_celery_beat_crontabschedule LIMIT 1"
                    )
            except Exception as e:
                logger.warning(
                    "Celery Beat tables not available, skipping periodic tasks setup: %s",
                    e,
                )
                return

            # Inject beat schedule for compatibility (optional, non-blocking)
            try:
                # AA Example App
                from indy_hub.schedules import (
                    ANALYTICS_BEAT_SCHEDULE,
                    get_beat_schedule,
                )

                schedule = get_beat_schedule()
                if hasattr(settings, "CELERYBEAT_SCHEDULE"):
                    for name in ANALYTICS_BEAT_SCHEDULE.keys() - schedule.keys():
                        settings.CELERYBEAT_SCHEDULE.pop(name, None)
                    settings.CELERYBEAT_SCHEDULE.update(schedule)
                else:
                    settings.CELERYBEAT_SCHEDULE = schedule
            except Exception as e:
                logger.warning("Could not inject indy_hub beat schedule: %s", e)

            # Configure periodic tasks
            try:
                from .tasks import setup_periodic_tasks

                setup_periodic_tasks()
            except Exception as e:
                logger.exception("Error setting up periodic tasks: %s", e)

            _bootstrap_user_analytics()

            # Bootstrap stale snapshots once after migration when local tables are empty.
            # This helps fresh/reinstalled instances populate role/skill/structure
            # snapshots without waiting for the next periodic schedule.
            try:
                # Alliance Auth
                from allianceauth.eveonline.models import EveCharacter

                from .models import (
                    CachedStructureName,
                    CharacterRoles,
                    IndustrySkillSnapshot,
                )
                from .tasks.housekeeping import refresh_stale_snapshots

                has_characters = EveCharacter.objects.exists()
                should_bootstrap = has_characters and any(
                    [
                        not CharacterRoles.objects.exists(),
                        not IndustrySkillSnapshot.objects.exists(),
                        not CachedStructureName.objects.exists(),
                    ]
                )
                if should_bootstrap:
                    refresh_stale_snapshots.delay()
                    logger.info(
                        "Queued indy_hub refresh_stale_snapshots after migrate (empty snapshot/cache table detected)."
                    )
                elif not has_characters:
                    logger.info(
                        "Skipping post-migrate refresh_stale_snapshots: eveonline_evecharacter is empty."
                    )
            except Exception as e:
                logger.warning(
                    "Could not queue refresh_stale_snapshots after migrate: %s",
                    e,
                )

        post_migrate.connect(_setup_periodic_tasks, sender=self)
        beat_init.connect(
            _reconcile_periodic_tasks_at_beat_start,
            dispatch_uid="indy_hub.reconcile_periodic_tasks_at_beat_start",
            weak=False,
        )

        # Check dependencies (optional logging)
        if not apps.is_installed("esi"):
            logger.warning("ESI not installed; some features may be disabled.")
