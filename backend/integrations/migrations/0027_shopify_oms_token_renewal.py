from django.db import migrations, models


class Migration(migrations.Migration):
    """ShopifyConnection.oms_token_renewal - see integrations.shopify_token.
    A nullable column with no default: adding it is instant, and the FynkTech
    AI connector's INSERT into this table (an explicit column list) leaves it
    NULL."""

    dependencies = [
        ("integrations", "0026_leopards"),
    ]

    operations = [
        migrations.AddField(
            model_name="shopifyconnection",
            name="oms_token_renewal",
            field=models.JSONField(blank=True, default=None, null=True),
        ),
    ]
