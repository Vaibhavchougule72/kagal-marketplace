from decimal import Decimal, ROUND_HALF_UP

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from datetime import date

from marketplace.models import Order


START_DATE = date(2026, 12, 1)
GATEWAY_RATE = Decimal("0.025")


def money(value):
    return Decimal(str(value or 0)).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP
    )


def get_store_sales(order):
    total = Decimal("0.00")

    for item in order.items.all():

        if item.store_price is not None:
            price = item.store_price

        elif item.original_price is not None:
            price = item.original_price

        else:
            price = item.price

        total += (
            Decimal(str(price or 0))
            * Decimal(str(item.quantity or 0))
        )

    return money(total)


def calculate_loka_extra(order):
    total = Decimal("0.00")

    for item in order.items.all():
        total += (
            Decimal(str(item.loka_extra or 0))
            * Decimal(str(item.quantity or 0))
        )

    return money(total)


class Command(BaseCommand):

    help = "Backfill historical LOKA order accounting fields"

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Actually save changes. Without this, runs in dry-run mode."
        )

    def handle(self, *args, **options):

        apply_changes = options["apply"]

        orders = (
            Order.objects
            .filter(created_at__date__gte=START_DATE)
            .exclude(status="CANCELLED")
            .prefetch_related("items")
            .order_by("created_at")
        )

        total_orders = orders.count()

        updated_orders = 0
        skipped_commission = []
        changes = []

        self.stdout.write(
            self.style.WARNING(
                f"Checking {total_orders} orders from {START_DATE}"
            )
        )

        for order in orders:

            update_fields = []
            order_changes = {}

            # --------------------------------
            # STORE SALES
            # --------------------------------

            store_sales = get_store_sales(order)

            # --------------------------------
            # LOKA EXTRA
            # --------------------------------

            if order.total_loka_extra is None:

                value = calculate_loka_extra(order)

                order.total_loka_extra = value
                update_fields.append("total_loka_extra")
                order_changes["loka_extra"] = value

            # --------------------------------
            # COMMISSION
            # --------------------------------

            if order.commission_amount is None:

                commission_percent = Decimal(
                    str(order.commission_percent or 0)
                )

                if commission_percent > 0:

                    commission = money(
                        store_sales
                        * commission_percent
                        / Decimal("100")
                    )

                    order.commission_amount = commission
                    update_fields.append("commission_amount")
                    order_changes["commission"] = commission

                else:
                    skipped_commission.append(order.id)

            # --------------------------------
            # PAYMENT GATEWAY FEE
            # --------------------------------

            if order.payment_gateway_fee is None:

                gateway_fee = Decimal("0.00")

                if order.payment_method == "UPI":

                    gateway_fee = money(
                        Decimal(str(order.total or 0))
                        * GATEWAY_RATE
                    )

                order.payment_gateway_fee = gateway_fee
                update_fields.append("payment_gateway_fee")
                order_changes["gateway_fee"] = gateway_fee

            # --------------------------------
            # FINAL SUBTOTAL
            # --------------------------------

            if order.final_subtotal is None:

                discount = (
                    Decimal(str(order.discount or 0))
                    + Decimal(str(order.store_offer_discount or 0))
                )

                final_subtotal = money(
                    Decimal(str(order.subtotal or 0))
                    - discount
                )

                order.final_subtotal = final_subtotal
                update_fields.append("final_subtotal")
                order_changes["final_subtotal"] = final_subtotal

            # --------------------------------
            # TOTAL BEFORE LOKA MONEY
            # --------------------------------

            if order.total_before_loka_money is None:

                final_subtotal = Decimal(
                    str(order.final_subtotal or 0)
                )

                before_loka = (
                    final_subtotal
                    + Decimal(str(order.delivery_fee or 0))
                    + Decimal(str(order.handling_fee or 0))
                ).quantize(
                    Decimal("1"),
                    rounding=ROUND_HALF_UP
                )

                order.total_before_loka_money = before_loka
                update_fields.append("total_before_loka_money")
                order_changes["before_loka_money"] = before_loka

            # --------------------------------
            # SAVE
            # --------------------------------

            if update_fields:

                updated_orders += 1

                changes.append({
                    "order_id": order.id,
                    "fields": order_changes
                })

                if apply_changes:
                    order.save(update_fields=update_fields)

        # --------------------------------
        # REPORT
        # --------------------------------

        self.stdout.write("")
        self.stdout.write(
            self.style.SUCCESS(
                f"Orders checked: {total_orders}"
            )
        )

        self.stdout.write(
            self.style.SUCCESS(
                f"Orders requiring updates: {updated_orders}"
            )
        )

        self.stdout.write(
            self.style.WARNING(
                f"Orders with zero commission percentage: "
                f"{len(skipped_commission)}"
            )
        )

        if skipped_commission:
            self.stdout.write(
                f"Commission needs verification for order IDs: "
                f"{skipped_commission}"
            )

        for entry in changes[:30]:
            self.stdout.write(str(entry))

        if len(changes) > 30:
            self.stdout.write(
                f"... and {len(changes) - 30} more orders."
            )

        if apply_changes:
            self.stdout.write(
                self.style.SUCCESS(
                    "BACKFILL COMPLETED SUCCESSFULLY."
                )
            )
        else:
            self.stdout.write(
                self.style.WARNING(
                    "DRY RUN ONLY. No database records were changed."
                )
            )
            self.stdout.write(
                "Run again with --apply to save the changes."
            )