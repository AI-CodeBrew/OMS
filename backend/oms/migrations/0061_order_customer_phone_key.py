# Customer profiling (user, 2026-12-04): Order.customer_phone_key - the
# customer's phone cleaned into one key across every store, filled by
# Postgres itself from customer_phone.
#
# Adding a stored generated column rewrites oms.orders once (a short lock -
# a few seconds at ~17k rows): apply it on live outside working hours,
# before the backend deploy.

from django.db import migrations, models
import django.db.models.expressions

# Same rules as oms.approval_checks.normalize_phone ("+92 305-4094932",
# "0092 305...", "923054094932", "3054094932" -> "03054094932"), but NULL
# when the number can't be read as 11 digits starting with 0 - no customer
# key. oms.customers.phone_key is its Python twin (kept equal by a test).
# IMMUTABLE: a generated column may only use immutable functions. If these
# rules ever change, the column has to be rebuilt (drop + re-add it).
PHONE_KEY_SQL = r"""
create or replace function oms.phone_key(raw text) returns text
language plpgsql immutable parallel safe as $$
declare
  d text := regexp_replace(coalesce(raw, ''), '[^0-9]', '', 'g');
  l text;
begin
  -- Already local (0 + 10 digits) - kept as is, so an area code like
  -- Peshawar's 091 is never mistaken for a country code.
  if length(d) = 11 and left(d, 1) = '0' and left(d, 2) <> '00' then
    return d;
  end if;
  l := ltrim(d, '0');
  -- Pakistan's code, or India's (a checkout's country picker often fills it).
  if left(l, 2) in ('92', '91') and length(l) > 10 then
    l := substr(l, 3);
  end if;
  l := ltrim(l, '0');
  if length(l) = 10 then
    return '0' || l;
  end if;
  return null;
end
$$;
"""
DROP_PHONE_KEY_SQL = "drop function if exists oms.phone_key(text);"


class Migration(migrations.Migration):

    dependencies = [
        ("oms", "0060_auto_advice_log"),
    ]

    operations = [
        migrations.RunSQL(sql=PHONE_KEY_SQL, reverse_sql=DROP_PHONE_KEY_SQL),
        migrations.AddField(
            model_name="order",
            name="customer_phone_key",
            field=models.GeneratedField(
                db_persist=True,
                expression=django.db.models.expressions.Func(
                    django.db.models.expressions.F("customer_phone"),
                    function="oms.phone_key",
                    output_field=models.CharField(max_length=11),
                ),
                output_field=models.CharField(max_length=11),
            ),
        ),
        migrations.AddIndex(
            model_name="order",
            index=models.Index(
                condition=models.Q(("customer_phone_key__isnull", False)),
                fields=["customer_phone_key"],
                name="oms_order_phone_key_idx",
            ),
        ),
    ]
