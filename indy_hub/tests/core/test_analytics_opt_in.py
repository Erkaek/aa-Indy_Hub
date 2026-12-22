"""Local analytics and superuser console require explicit opt-in (issue #203)."""

# Standard Library
from unittest.mock import patch

# Third Party
from django_celery_beat.models import PeriodicTask

# Django
from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse

# AA Example App
from indy_hub.app_settings import analytics_enabled
from indy_hub.apps import _bootstrap_user_analytics
from indy_hub.middleware import IndyHubUsageTrackingMiddleware
from indy_hub.models import AdminUserStatus, IndyHubUsageDailyRollup, IndyHubUserUsage
from indy_hub.schedules import ANALYTICS_BEAT_SCHEDULE
from indy_hub.services.admin_user_status import rebuild_admin_user_statuses
from indy_hub.services.user_usage import (
    track_indy_hub_usage_for_user,
    track_indy_hub_usage_once_per_request,
)
from indy_hub.services.user_usage_rollups import rebuild_indy_hub_usage_rollup
from indy_hub.tasks import housekeeping, industry, setup_periodic_tasks
from indy_hub.tests.test_smoke import assign_main_character


@override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
)
class AnalyticsOptInTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            "analytics-admin", is_staff=True, is_superuser=True
        )
        assign_main_character(self.admin, character_id=1999988123)
        self.client.force_login(self.admin)
        self.settings_url = reverse("indy_hub:settings_hub")
        self.console_url = reverse("indy_hub:settings_admin_users")

    def test_absent_setting_hides_console_and_all_endpoints_even_for_superuser(self):
        self.assertFalse(hasattr(settings, "INDY_HUB_ANALYTICS"))
        self.assertFalse(analytics_enabled())
        with (
            patch("allianceauth.analytics.tasks.analytics_event") as event,
            CaptureQueriesContext(connection) as queries,
        ):
            self.assertNotContains(self.client.get(self.settings_url), self.console_url)
            industry.update_type_names.run()
            for path in (
                "",
                "?fragment=1",
                "summary/",
                f"detail/{self.admin.pk}/",
                "actions/status/",
                "export/",
                "global-usage-fragment/",
                f"usage-detail-fragment/{self.admin.pk}/",
            ):
                with self.subTest(path=path):
                    response = self.client.get(self.console_url + path)
                    self.assertEqual(response.status_code, 404)
            response = self.client.post(
                self.console_url + "actions/",
                {"action": "rebuild_status", "user_ids": [self.admin.pk]},
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 404)
        event.assert_not_called()
        for model in (AdminUserStatus, IndyHubUserUsage, IndyHubUsageDailyRollup):
            self.assertFalse(model.objects.exists())
            self.assertFalse(any(model._meta.db_table in q["sql"] for q in queries))

    @override_settings(INDY_HUB_USAGE_MIDDLEWARE_ENABLED=True)
    def test_false_or_non_boolean_cannot_enable_middleware_or_direct_tracking(self):
        middleware = IndyHubUsageTrackingMiddleware(lambda request: None)
        for value in (False, "False", "True", 1, None):
            with self.subTest(value=value), self.settings(INDY_HUB_ANALYTICS=value):
                request = RequestFactory().get(self.settings_url)
                request.user = self.admin
                request.resolver_match = resolve(request.path)
                self.assertFalse(analytics_enabled())
                with (
                    self.assertNumQueries(0),
                    patch("indy_hub.services.user_usage.cache") as cache,
                ):
                    middleware.process_view(request, None, (), {})
                    track_indy_hub_usage_once_per_request(request)
                    track_indy_hub_usage_for_user(self.admin)
                self.assertFalse(cache.mock_calls)
                self.assertFalse(hasattr(request, "_indy_hub_usage_tracked"))
                self.assertEqual(self.client.get(self.console_url).status_code, 404)

    @override_settings(INDY_HUB_ANALYTICS=True)
    def test_opt_in_records_locally_without_aa_events_and_opt_out_keeps_history(self):
        with patch("allianceauth.analytics.tasks.analytics_event") as event:
            self.assertContains(self.client.get(self.settings_url), self.console_url)
            self.assertContains(self.client.get(self.console_url), "adminUsersPage")
            response = self.client.get(self.console_url + "global-usage-fragment/")
            self.assertIn("Visits / 30d", response.json()["html"])
            industry.update_type_names.run()
            response = self.client.post(reverse("indy_hub:save_production_config"))
            self.assertEqual(response.status_code, 410)
        event.assert_not_called()
        usage = IndyHubUserUsage.objects.get(user=self.admin)
        self.assertEqual(usage.total_usage_count, 2)
        self.assertTrue(IndyHubUsageDailyRollup.objects.filter(usage=usage).exists())
        self.assertTrue(AdminUserStatus.objects.filter(user=self.admin).exists())

        def snapshot():
            return [
                list(model.objects.order_by("pk").values())
                for model in (
                    IndyHubUserUsage,
                    IndyHubUsageDailyRollup,
                    AdminUserStatus,
                )
            ]

        before = snapshot()
        with self.settings(INDY_HUB_ANALYTICS=False):
            self.assertNotContains(self.client.get(self.settings_url), self.console_url)
            self.admin.profile.refresh_from_db()
            self.admin.profile.save()
            with self.assertNumQueries(0):
                track_indy_hub_usage_for_user(self.admin)
                self.assertIsNone(rebuild_indy_hub_usage_rollup(usage.pk))
                self.assertEqual(rebuild_admin_user_statuses([self.admin.pk]), 0)
            self.assertEqual(snapshot(), before)
        self.assertEqual(self.client.get(self.console_url).status_code, 200)

    @override_settings(INDY_HUB_ANALYTICS=False)
    def test_disabled_bootstrap_queued_jobs_and_commands_do_no_work(self):
        with (
            self.assertNumQueries(0),
            patch.object(
                housekeeping.rebuild_admin_user_statuses, "apply_async"
            ) as statuses,
            patch.object(
                housekeeping.consolidate_indy_hub_usage_rollups, "apply_async"
            ) as rollups,
        ):
            _bootstrap_user_analytics()
            self.assertFalse(housekeeping.rebuild_admin_user_statuses.run()["has_more"])
            self.assertFalse(
                housekeeping.consolidate_indy_hub_usage_rollups.run()["has_more"]
            )
            self.assertEqual(
                housekeeping.rebuild_selected_admin_user_statuses.run(
                    self.admin.pk, [self.admin.pk]
                )["error"],
                "disabled",
            )
            for command in (
                "rebuild_admin_user_statuses",
                "rebuild_indy_hub_usage_rollups",
            ):
                with self.assertRaisesMessage(CommandError, "INDY_HUB_ANALYTICS"):
                    call_command(command)
        statuses.assert_not_called()
        rollups.assert_not_called()

    @override_settings(INDY_HUB_ANALYTICS=True)
    def test_bootstrap_schedules_only_missing_or_stale_reports(self):
        with (
            patch.object(housekeeping.rebuild_admin_user_statuses, "delay") as statuses,
            patch.object(
                housekeeping.consolidate_indy_hub_usage_rollups, "delay"
            ) as rollups,
        ):
            _bootstrap_user_analytics()
            statuses.assert_called_once_with()
            rollups.assert_not_called()
            statuses.reset_mock()
            usage = IndyHubUserUsage.objects.create(user=self.admin)
            _bootstrap_user_analytics()
            statuses.assert_not_called()
            rollups.assert_called_once_with()
            rollups.reset_mock()
            rebuild_indy_hub_usage_rollup(usage.pk)
            _bootstrap_user_analytics()
            statuses.assert_not_called()
            rollups.assert_not_called()

    def test_beat_reconciles_on_enable_disable_and_reenable(self):
        for enabled in (True, False, True):
            with (
                self.subTest(enabled=enabled),
                self.settings(INDY_HUB_ANALYTICS=enabled),
            ):
                setup_periodic_tasks()
                scheduled = PeriodicTask.objects.filter(
                    name__in=ANALYTICS_BEAT_SCHEDULE
                )
                self.assertEqual(scheduled.count(), 2 if enabled else 0)
                self.assertTrue(
                    PeriodicTask.objects.filter(
                        name="indy-hub-refresh-stale-snapshots", enabled=True
                    ).exists()
                )
