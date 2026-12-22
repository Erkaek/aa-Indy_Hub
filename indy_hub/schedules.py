"""
Celery periodic task configuration for indy_hub module
"""

# Third Party
# Celery
from celery.schedules import crontab

from .app_settings import analytics_enabled

# Periodic task configuration for indy_hub
INDY_HUB_BEAT_SCHEDULE = {
    "indy-hub-check-industry-rules": {
        "task": "indy_hub.tasks.industry_rules.check_industry_rules",
        "schedule": crontab(minute="*/10"),
        "options": {"priority": 7},
    },
    "indy-hub-update-all-blueprints": {
        "task": "indy_hub.tasks.industry.update_all_blueprints",
        "schedule": crontab(hour=3, minute=30),  # Daily at 03:30
        "options": {"priority": 7},  # Low priority for background updates
        "apply_offset": True,
    },
    "indy-hub-update-all-industry-jobs": {
        "task": "indy_hub.tasks.industry.update_all_industry_jobs",
        "schedule": crontab(minute=0, hour="*/2"),  # Every 2 hours
        "options": {"priority": 7},  # Slightly higher priority for jobs
        "apply_offset": True,
    },
    "indy-hub-dispatch-pending-industry-bulk-updates": {
        "task": "indy_hub.tasks.industry.dispatch_pending_industry_bulk_updates",
        "schedule": crontab(minute="*"),
        "options": {"priority": 7},
    },
    "indy-hub-update-system-cost-indices": {
        "task": "indy_hub.tasks.system_cost_indices.sync_industry_system_cost_indices",
        "schedule": crontab(minute=15, hour="*/2"),  # Every 2 hours
        "options": {"priority": 7},
        "apply_offset": True,
    },
    "indy-hub-sync-persisted-structures": {
        "task": "indy_hub.tasks.industry_structure_sync.sync_persisted_industry_structure_registry",
        "schedule": crontab(minute=35, hour=6),  # Daily at 06:35
        "options": {"priority": 7},
        "apply_offset": True,
    },
    "indy-hub-dispatch-job-digests": {
        "task": "indy_hub.tasks.notifications.dispatch_job_notification_digests",
        "schedule": crontab(minute=5, hour="*"),  # Every hour at HH:05
        "options": {"priority": 6},
    },
    "indy-hub-notify-recently-completed-jobs": {
        "task": "indy_hub.tasks.notifications.notify_recently_completed_jobs",
        "schedule": crontab(minute="*/5"),  # Every 5 minutes
        "options": {"priority": 5},
    },
    "indy-hub-cleanup-old-jobs": {
        "task": "indy_hub.tasks.industry.cleanup_old_jobs",
        "schedule": crontab(
            hour=2, minute=0, day_of_month="*/3"
        ),  # Every 3 days at 02:00
        "options": {"priority": 8},  # Low priority for cleanup
    },
    "indy-hub-update-type-names": {
        "task": "indy_hub.tasks.industry.update_type_names",
        "schedule": crontab(
            hour=3, minute=0, day_of_month="*/3"
        ),  # Every 3 days at 03:00
        "options": {"priority": 8},  # Low priority for caching
        "apply_offset": True,
    },
    "indy-hub-refresh-stale-snapshots": {
        "task": "indy_hub.tasks.housekeeping.refresh_stale_snapshots",
        "schedule": crontab(minute=0, hour="*/3"),  # Every 3 hours
        "options": {"priority": 7},
        "apply_offset": True,
    },
    # Material Exchange combined cycle: sync -> validate -> check completed
    "indy-hub-material-exchange-cycle": {
        "task": "indy_hub.tasks.material_exchange_contracts.run_material_exchange_cycle",
        "schedule": crontab(minute="*/5"),  # Every 5 minutes
        "options": {"priority": 4},
        "apply_offset": True,
    },
    # Removed: legacy `indy-hub-refresh-production-items` task (no longer needed with base eve_sde flow)
}

ANALYTICS_BEAT_SCHEDULE = {
    "indy-hub-rebuild-admin-user-statuses": {
        "task": "indy_hub.tasks.housekeeping.rebuild_admin_user_statuses",
        "schedule": crontab(hour=4, minute=15),
        "options": {"priority": 8},
        "apply_offset": True,
    },
    "indy-hub-consolidate-usage-rollups": {
        "task": "indy_hub.tasks.housekeeping.consolidate_indy_hub_usage_rollups",
        "schedule": crontab(hour=4, minute=45),
        "options": {"priority": 8},
        "apply_offset": True,
    },
}


def get_beat_schedule():
    """Return only the schedules enabled for this installation."""
    if analytics_enabled():
        return INDY_HUB_BEAT_SCHEDULE | ANALYTICS_BEAT_SCHEDULE
    return INDY_HUB_BEAT_SCHEDULE.copy()
