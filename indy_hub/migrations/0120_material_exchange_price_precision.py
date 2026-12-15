# Django
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("indy_hub", "0119_staticlocationname"),
    ]

    operations = [
        migrations.AlterField(
            model_name="materialexchangebuyorderitem",
            name="total_price",
            field=models.DecimalField(decimal_places=6, max_digits=24),
        ),
        migrations.AlterField(
            model_name="materialexchangebuyorderitem",
            name="unit_price",
            field=models.DecimalField(
                decimal_places=6,
                help_text="Price per unit member pays to corp (Jita Sell + markup)",
                max_digits=24,
            ),
        ),
        migrations.AlterField(
            model_name="materialexchangesellorderitem",
            name="total_price",
            field=models.DecimalField(decimal_places=6, max_digits=24),
        ),
        migrations.AlterField(
            model_name="materialexchangesellorderitem",
            name="unit_price",
            field=models.DecimalField(
                decimal_places=6,
                help_text="Price per unit corp pays to member (Jita Buy + markup)",
                max_digits=24,
            ),
        ),
        migrations.AlterField(
            model_name="materialexchangetransaction",
            name="total_price",
            field=models.DecimalField(decimal_places=6, max_digits=26),
        ),
        migrations.AlterField(
            model_name="materialexchangetransaction",
            name="unit_price",
            field=models.DecimalField(decimal_places=6, max_digits=24),
        ),
    ]
