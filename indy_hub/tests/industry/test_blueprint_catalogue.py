"""Blueprint pagination must retain the user's current selection."""

# Django
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

# Alliance Auth (External Libs)
from eve_sde import models as sde

# AA Example App
from indy_hub.tests.test_smoke import (
    assign_main_character,
    ensure_base_eve_sde_loaded,
    grant_indy_permissions,
)


class BlueprintCatalogueTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        ensure_base_eve_sde_loaded()
        cls.user = User.objects.create_user("catalogue-member")
        assign_main_character(cls.user, character_id=919010)
        grant_indy_permissions(cls.user)
        group = sde.ItemGroup.objects.create(
            id=919010, name="Test group", published=True
        )
        for i in range(26):
            item = sde.ItemType.objects.create(
                id=919010 + i, name=f"A&B + Test {i:02}", published=True, group=group
            )
            sde.BlueprintActivity.objects.create(
                id=f"{item.pk}:manufacturing",
                blueprint_item_type_id=item.pk,
                activity="manufacturing",
                time=1,
            )

    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse("indy_hub:all_bp_list")

    def test_selector_reflects_default_and_selected_page_size(self):
        for value, expected in (("", 25), ("invalid", 25), ("50", 50)):
            with self.subTest(value=value):
                response = self.client.get(self.url, {"per_page": value})
                self.assertEqual(len(response.context["blueprints"]), min(26, expected))
                self.assertContains(
                    response, f'<option value="{expected}" selected>{expected}</option>'
                )
                self.assertContains(response, f'name="per_page" value="{expected}"')

    def test_page_size_change_preserves_filters_and_escapes_pagination_query(self):
        response = self.client.get(
            self.url,
            {
                "search": "A&B +",
                "activity_id": "1",
                "market_group_id": "919010",
                "per_page": "10",
            },
        )
        self.assertContains(response, 'type="text" name="search" value="A&amp;B +"')
        self.assertContains(
            response, '<option value="1" selected>Manufacturing</option>', html=True
        )
        self.assertContains(
            response, '<option value="919010" selected>Test group</option>', html=True
        )
        self.assertContains(response, "search=A%26B%20%2B")

    def test_out_of_range_request_fetches_rows_from_last_page(self):
        response = self.client.get(
            self.url, {"page": 999, "per_page": 25, "search": "A&B +"}
        )
        page = response.context["blueprints"]
        self.assertEqual(page.number, 2)
        self.assertEqual([row["type_name"] for row in page], ["A&B + Test 25"])
