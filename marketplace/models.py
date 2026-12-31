from django.db import models
from django.utils import timezone
from datetime import date, timedelta
from django.contrib.auth.models import User
from cloudinary.models import CloudinaryField
from decimal import Decimal
from .firebase import send_push_notification
from firebase_admin import messaging
import uuid
from django.core.validators import MinValueValidator, MaxValueValidator
from django.core.exceptions import ValidationError
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP

class Category(models.Model):
    name = models.CharField(max_length=200)
    image = CloudinaryField('image', blank=True, null=True)

    def __str__(self):
        return self.name

class SubCategory(models.Model):
    category = models.ForeignKey(
        Category,
        on_delete=models.CASCADE,
        related_name="subcategories"
    )

    name = models.CharField(max_length=100)

    priority = models.PositiveIntegerField(
        default=0,
        help_text="Controls the display order of subcategories"
    )

    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Product Subcategory"
        verbose_name_plural = "Product Subcategories"
        ordering = ["priority", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["category", "name"],
                name="unique_subcategory_per_category"
            )
        ]

    def __str__(self):
        return f"{self.category.name} - {self.name}"

    
class Store(models.Model):
    name = models.CharField(max_length=200)
    category = models.ForeignKey("Category", on_delete=models.CASCADE)
    # NEW: Multiple categories
    categories = models.ManyToManyField(
        "Category",
        related_name="stores",
        blank=True
    )
    subcategories = models.ManyToManyField(
        "SubCategory",
        related_name="stores",
        blank=True,
        help_text="Select the subcategories this store offers."
    )
    image = CloudinaryField('image', blank=True, null=True)
    description = models.TextField(blank=True)

    latitude = models.DecimalField(
        max_digits=10,
        decimal_places=7,
        null=True,
        blank=True,
        validators=[
            MinValueValidator(-90),
            MaxValueValidator(90)
        ],
        help_text="Store location latitude"
    )

    longitude = models.DecimalField(
        max_digits=10,
        decimal_places=7,
        null=True,
        blank=True,
        validators=[
            MinValueValidator(-180),
            MaxValueValidator(180)
        ],
        help_text="Store location longitude"
    )

    partner_closed = models.BooleanField(
        default=False,
        help_text="Temporarily closed by store partner"
    )

    admin_closed = models.BooleanField(
        default=False,
        help_text="Temporarily closed by LOKA administration"
    )

    commission_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=10,
        help_text="Platform commission percentage"
    )

    average_rating = models.FloatField(
        default=0
    )

    total_ratings = models.IntegerField(
        default=0
    )

    is_featured = models.BooleanField(
        default=False,
        verbose_name="Featured Store"
    )

    featured_priority = models.IntegerField(default=0)

    category_priority = models.PositiveIntegerField(
        default=100,
        db_index=True,
        help_text="Controls store ranking on the category stores page. Lower number appears first."
    )

    is_visible = models.BooleanField(
        default=True,
        verbose_name="Show Store",
        help_text="If disabled, the store will be hidden from customers."
    )

    def is_open(self):
        # Store is closed if either admin or partner has closed it
        if self.admin_closed or self.partner_closed:
            return False
        
        now = timezone.localtime()
        today = now.date()
        current_time = now.time()
        weekday = now.weekday()
        

        # 🔴 Holiday check
        if self.storeholiday_set.filter(date=today).exists():
            return False

        # 🟢 Get all timings for today
        timings = self.timings.filter(day=weekday, is_closed=False)

        for timing in timings:

            # ✅ Normal case
            if timing.open_time < timing.close_time:
                if timing.open_time <= current_time <= timing.close_time:
                    return True

            # ✅ Midnight crossing case
            else:
                if current_time >= timing.open_time or current_time <= timing.close_time:
                    return True

        return False

    def get_next_open_time(self):
        now = timezone.localtime()
        weekday = now.weekday()
        current_time = now.time()

        for i in range(7):
            day = (weekday + i) % 7

            timings = self.timings.filter(day=day, is_closed=False).order_by("open_time")

            for timing in timings:
                # ✅ Same day → check future time only
                if i == 0:
                    if current_time < timing.open_time:
                        return timing.open_time.strftime("%I:%M %p")
                else:
                    return timing.open_time.strftime("%I:%M %p")

        return "Closed"

    @property
    def next_open_time(self):
        return self.get_next_open_time()
    def __str__(self):
        return self.name

class Product(models.Model):
    name = models.CharField(max_length=200)
    store = models.ForeignKey("Store", on_delete=models.CASCADE)
    category = models.ForeignKey("Category", on_delete=models.CASCADE)

    price = models.DecimalField(max_digits=10, decimal_places=2)
    
    subcategory = models.ForeignKey(
        SubCategory,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="products"
    )

    FOOD_TYPE_CHOICES = [
        ("VEG", "Veg"),
        ("NON_VEG", "Non-Veg"),
    ]

    food_type = models.CharField(
        max_length=10,
        choices=FOOD_TYPE_CHOICES,
        blank=True,
        default="",
        db_index=True,
        help_text="Select whether this product is Veg or Non-Veg."
    )
     # ✅ HERO SETTINGS
    is_hero = models.BooleanField(default=False)
    offer_text = models.CharField(max_length=100, blank=True, null=True)

    discount_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        blank=True,
        null=True
    )

    @property
    def effective_store_price(self):
        """
        Actual selling price of the store item before LOKA Extra.
        Uses discount_price when available.
        """
        return self.discount_price or self.price

 
    @property
    def loka_extra(self):
        """
        LOKA Extra based on fixed price slabs.
        """

        original_price = Decimal(str(self.price))

        if original_price <= Decimal("50"):
            return Decimal("0.00")

        elif original_price < Decimal("100"):
            return Decimal("5.00")

        elif original_price < Decimal("200"):
            return Decimal("10.00")

        elif original_price < Decimal("300"):
            return Decimal("20.00")

        elif original_price < Decimal("400"):
            return Decimal("30.00")

        else:
            return Decimal("40.00")


    @property
    def loka_price(self):
        """Price after adding LOKA Extra, before discount."""
        return Decimal(str(self.price)) + self.loka_extra


    @property
    def customer_price(self):
        """
        Apply the store discount percentage to LOKA price.
        Round the final price to the nearest whole rupee.
        """
        original_price = Decimal(str(self.price))
        loka_price = self.loka_price

        if self.discount_price is not None and original_price > 0:
            discount_ratio = (
                Decimal(str(self.discount_price)) / original_price
            )

            discounted_price = loka_price * discount_ratio

        else:
            discounted_price = loka_price

        return discounted_price.quantize(
            Decimal("1"),
            rounding=ROUND_HALF_UP
        )
    
    hero_priority = models.IntegerField(default=0)

    image = CloudinaryField('image', blank=True, null=True)
    description = models.TextField(blank=True)

    is_featured = models.BooleanField(default=False)

    is_active = models.BooleanField(default=True)
    
    partner_unavailable = models.BooleanField(
        default=False,
        help_text="Temporarily unavailable by store partner"
    )

    upi_only = models.BooleanField(
        default=False,
        help_text="If enabled, this product allows only UPI payment"
    )

    unavailable_10_12 = models.BooleanField(
        default=False,
        help_text="Hide product from 10 AM - 12 PM"
    )

    unavailable_12_3 = models.BooleanField(
        default=False,
        help_text="Hide product from 12 PM - 3 PM"
    )

    unavailable_3_630 = models.BooleanField(
        default=False,
        help_text="Hide product from 3 PM - 6:30 PM"
    )

    unavailable_630_9 = models.BooleanField(
        default=False,
        help_text="Hide product from 6:30 PM - 9 PM"
    )

    from django.utils import timezone

    from django.utils import timezone

    def is_available_now(self):

        if self.partner_unavailable:
            return False
        
        now = timezone.localtime()
        current_minutes = now.hour * 60 + now.minute

        # 10:00 AM - 12:00 PM
        if 10 * 60 <= current_minutes < 12 * 60:
            return not self.unavailable_10_12

        # 12:00 PM - 3:00 PM
        if 12 * 60 <= current_minutes < 15 * 60:
            return not self.unavailable_12_3

        # 3:00 PM - 6:30 PM
        if 15 * 60 <= current_minutes < 18 * 60 + 30:
            return not self.unavailable_3_630

        # 6:30 PM - 9:00 PM
        if 18 * 60 + 30 <= current_minutes < 21 * 60:
            return not self.unavailable_630_9

        # Outside product availability schedule
        return True

    def clean(self):
        super().clean()

        if (
            self.subcategory_id
            and self.category_id
            and self.subcategory.category_id != self.category_id
        ):
            raise ValidationError({
                "subcategory": (
                    "The selected subcategory must belong "
                    "to the selected product category."
                )
            })

    def __str__(self):
        return self.name

class StoreOffer(models.Model):

    title = models.CharField(max_length=150)

    store = models.ForeignKey(
        Store,
        on_delete=models.CASCADE,
        related_name="offers"
    )

    discount_percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        validators=[
            MinValueValidator(0.01),
            MaxValueValidator(100)
        ]
    )

    min_cart_value = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(0)]
    )

    max_discount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
        help_text="Optional maximum discount amount."
    )

    start_at = models.DateTimeField()
    end_at = models.DateTimeField()

    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def clean(self):
        super().clean()

        if self.start_at and self.end_at:
            if self.end_at <= self.start_at:
                raise ValidationError({
                    "end_at": "End time must be after start time."
                })

    def is_valid_now(self):
        now = timezone.now()

        return (
            self.is_active
            and self.start_at <= now <= self.end_at
        )

    def __str__(self):
        return f"{self.title} - {self.store.name}"

class Order(models.Model):

    STATUS_CHOICES = [
        ('REQUEST_SUBMITTED', 'Request Submitted'),
        ('ACCEPTED', 'Accepted'),
        ('PICKED_UP', 'Picked Up'),
        ('OUT_FOR_DELIVERY', 'Out For Delivery'),
        ('DELIVERED', 'Delivered'),
        ('FAILED', 'Failed'),
        ('CANCELLED', 'Cancelled'),
    ]

    PAYMENT_CHOICES = [
        ('COD', 'Cash on Delivery'),
        ('UPI', 'UPI'),
    ]

    store = models.ForeignKey(Store, on_delete=models.CASCADE)

    commission_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0,
        help_text="Commission percentage applicable when this order was placed"
    )

    customer_name = models.CharField(max_length=200)
    phone = models.CharField(max_length=10, db_index=True)
    address = models.TextField()

    customer_note = models.TextField(
        blank=True,
        null=True,
        max_length=500
    )

    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)

    subtotal = models.DecimalField(max_digits=10, decimal_places=2)
    delivery_fee = models.DecimalField(max_digits=10, decimal_places=2)
    handling_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    discount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    
    store_offer_discount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0
    )
    
    loka_money_used = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0
    )

    coupon_code = models.CharField(max_length=20, null=True, blank=True)
    total = models.DecimalField(max_digits=10, decimal_places=2)

    # Final subtotal after all discounts
    final_subtotal = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True
    )

    # Total before deducting LOKA Money
    total_before_loka_money = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True
    )

    # Total LOKA Extra earned across all products
    total_loka_extra = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True
    )

    # LOKA commission earned on this order
    commission_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True
    )

    # Estimated payment gateway fee (2.5%)
    payment_gateway_fee = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True
    )
    payment_method = models.CharField(max_length=10, choices=PAYMENT_CHOICES)

    payment_id = models.CharField(max_length=200, null=True, blank=True)
    refund_id = models.CharField(max_length=200, null=True, blank=True)
    refund_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    is_refunded = models.BooleanField(default=False)

    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='REQUEST_SUBMITTED', db_index=True)

    created_at = models.DateTimeField(auto_now_add=True,db_index=True)

    assigned_delivery = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='delivery_orders'
    )

    accepted_at = models.DateTimeField(null=True, blank=True)
    picked_at = models.DateTimeField(null=True, blank=True)
    out_for_delivery_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    delivery_otp = models.CharField(max_length=6, blank=True, null=True)
    delivery_otp_sent_at = models.DateTimeField(blank=True, null=True)

    delivery_partner_phone = models.CharField(max_length=10, blank=True, null=True, db_index=True)

    delivery_distance = models.FloatField(null=True, blank=True)
    delivery_time_minutes = models.IntegerField(null=True, blank=True)
    delivery_payout = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    rider_latitude = models.FloatField(null=True, blank=True)
    rider_longitude = models.FloatField(null=True, blank=True)

    def __str__(self):
        return f"Order #{self.id} - {self.customer_name}"
        
    from django.utils import timezone

    def save(self, *args, **kwargs):

        old_status = None

        if self.pk:

            try:

                old_status = Order.objects.get(pk=self.pk).status

            except Order.DoesNotExist:

                pass

        from .views import calculate_distance  # import here to avoid circular import
        import math

        # -------------------------
        # STATUS TIMESTAMPS
        # -------------------------
        if self.status == "ACCEPTED" and not self.accepted_at:
            self.accepted_at = timezone.now()

        if self.status == "PICKED_UP" and not self.picked_at:
            self.picked_at = timezone.now()

        if self.status == "OUT_FOR_DELIVERY" and not self.out_for_delivery_at:
            self.out_for_delivery_at = timezone.now()

        if self.status == "DELIVERED" and not self.delivered_at:
            self.delivered_at = timezone.now()

        # ==================================================
        # 🔥 DELIVERY METRICS CALCULATION (MAIN LOGIC)
        # ==================================================
        if self.status == "DELIVERED":

            try:
                # 📍 Store location (YOU MUST ADD THESE FIELDS IF NOT EXISTS)
                store_lat = 16.579644   # fallback (bus stand)
                store_lon = 74.312721

                # If you later add store lat/lon → replace above

                # 📏 distance
                raw_distance = calculate_distance(
                    store_lat,
                    store_lon,
                    self.latitude,
                    self.longitude
                )
                if raw_distance <= 1:
                    distance = raw_distance
                else:
                    distance = raw_distance * 1.55

                # ⏱ time
                time_minutes = int(distance * 5)

                # 💰 payout formula
                # 💰 NEW RIDER PAYOUT LOGIC
                payout = 12 + (distance * 3.5)

                # round to nearest rupee
                payout = round(payout)

                # minimum guarantee
                payout = max(payout, 15)

                # SAVE
                self.delivery_distance = round(distance, 2)
                self.delivery_time_minutes = time_minutes
                self.delivery_payout = round(payout, 2)

            except Exception as e:
                print("DELIVERY CALCULATION ERROR:", e)

        super().save(*args, **kwargs)
        # ==================================================
        # PUSH NOTIFICATIONS
        # ==================================================

        if old_status != self.status:

            title = ""
            body = ""

            # -----------------------------------
            # ORDER ACCEPTED
            # -----------------------------------
            if self.status == "ACCEPTED":

                title = "Order Accepted ✅"

                body = (
                    f"Your order has been accepted by restaurant."
                )

            # -----------------------------------
            # PICKED UP
            # -----------------------------------
            elif self.status == "PICKED_UP":

                title = "Order In Progress 🛵"

                body = (
                    f"Your order is being prepared."
                )

            # -----------------------------------
            # OUT FOR DELIVERY
            # -----------------------------------
            elif self.status == "OUT_FOR_DELIVERY":

                title = "Out for Delivery 🚚"

                body = (
                    f"Rider is on the way with your order."
                )

            # -----------------------------------
            # DELIVERED
            # -----------------------------------
            elif self.status == "DELIVERED":

                title = "Order Delivered 🎉"

                body = (
                    f"Your order was delivered successfully."
                )

            # -----------------------------------
            # SEND PUSH
            # -----------------------------------
            if title:

                devices = DeviceToken.objects.filter(
                    phone=self.phone
                )

                for device in devices:

                    try:

                        send_push_notification(
                            device.token,
                            title,
                            body
                        )

                    except messaging.UnregisteredError:

                        print(
                            "🗑 Removing invalid FCM token:",
                            device.id
                        )

                        device.delete()

                    except Exception as e:

                        print(
                            "❌ Push Notification Error:",
                            str(e)
                        )

from django.contrib.auth.models import User

class DeliveryPartnerProfile(models.Model):

    user = models.OneToOneField(User, on_delete=models.CASCADE)

    phone = models.CharField(max_length=10, db_index=True)
    is_available = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)

    joined_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.user.username

class RiderDeviceToken(models.Model):
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="rider_device_tokens"
    )
    token = models.TextField(unique=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"Rider device - {self.user.username}"

class RiderOrderOffer(models.Model):

    STATUS_CHOICES = [
        ("PENDING", "Pending"),
        ("ACCEPTED", "Accepted"),
        ("DECLINED", "Declined"),
        ("EXPIRED", "Expired"),
        ("ESCALATED", "Escalated"),
        ("CANCELLED", "Cancelled"),
    ]

    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="rider_offers"
    )

    rider = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="rider_order_offers"
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="PENDING",
        db_index=True
    )

    notification_count = models.PositiveSmallIntegerField(default=0)

    first_notified_at = models.DateTimeField(null=True, blank=True)
    last_notified_at = models.DateTimeField(null=True, blank=True)
    next_notification_at = models.DateTimeField(null=True, blank=True)

    accepted_at = models.DateTimeField(null=True, blank=True)
    declined_at = models.DateTimeField(null=True, blank=True)
    escalated_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

        constraints = [
            models.UniqueConstraint(
                fields=["order", "rider"],
                name="unique_rider_offer_per_order"
            )
        ]

        indexes = [
            models.Index(fields=["status", "next_notification_at"]),
            models.Index(fields=["order", "status"]),
        ]

    def __str__(self):
        return f"Order #{self.order_id} offered to {self.rider.username}"

class RiderAssignmentState(models.Model):

    last_assigned_rider = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="last_rider_assignment_states"
    )

    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        rider_name = (
            self.last_assigned_rider.username
            if self.last_assigned_rider
            else "Not set"
        )
        return f"Rider assignment cursor: {rider_name}"

    
class StorePartnerProfile(models.Model):
    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="store_partner_profile"
    )

    store = models.ForeignKey(
        Store,
        on_delete=models.CASCADE,
        related_name="partners"
    )

    phone = models.CharField(
        max_length=10,
        blank=True
    )

    is_active = models.BooleanField(
        default=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    def __str__(self):
        return f"{self.user.username} - {self.store.name}"


class PartnerDeviceToken(models.Model):
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="partner_device_tokens"
    )

    store = models.ForeignKey(
        Store,
        on_delete=models.CASCADE,
        related_name="partner_device_tokens"
    )

    token = models.TextField(
        unique=True
    )

    is_active = models.BooleanField(
        default=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    def __str__(self):
        return f"{self.store.name} - {self.user.username}"

class OrderItem(models.Model):

    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name='items'
    )

    product = models.ForeignKey(
        Product,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    # ✅ ADD THIS
    bundle = models.ForeignKey(
        "Bundle",
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    bundle_name = models.CharField(
        max_length=200,
        null=True,
        blank=True
    )

    quantity = models.IntegerField()

    # customer paid price
    price = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    @property
    def item_total(self):
        return self.price * self.quantity

    # actual store selling price before LOKA Extra
    store_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True
    )

    # LOKA Extra per unit
    loka_extra = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0
    )

    # actual store price
    original_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True
    )

    # platform discount
    discount_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0
    )

    def __str__(self):

        if self.product:
            return self.product.name

        if self.bundle:
            return self.bundle.name

        return self.bundle_name or "Bundle Item"
    
    @property
    def display_name(self):

        if self.product:
            return self.product.name

        if self.bundle:
            return self.bundle.name

        return self.bundle_name or "Unknown Item"
    def __str__(self):

        return self.display_name
    def save(self, *args, **kwargs):

        if self.bundle and not self.bundle_name:
            self.bundle_name = self.bundle.name

        super().save(*args, **kwargs)

import uuid
class PendingOrder(models.Model):

    store_id = models.IntegerField()

    commission_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0,
        help_text="Commission percentage applicable when this pending order was created"
    )

    customer_name = models.CharField(max_length=100)
    phone = models.CharField(max_length=10, db_index=True)
    address = models.TextField()

    customer_note = models.TextField(
        blank=True,
        null=True,
        max_length=500
    )

    customer = models.ForeignKey(
        "Customer",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="pending_orders"
    )

    latitude = models.FloatField()
    longitude = models.FloatField()

    subtotal = models.DecimalField(max_digits=10, decimal_places=2)
    delivery_fee = models.DecimalField(max_digits=10, decimal_places=2)
    handling_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    discount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    store_offer_discount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0
    )
    loka_money_used = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0
    )

    # Final subtotal after all discounts
    final_subtotal = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True
    )

    # Total before deducting LOKA Money
    total_before_loka_money = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True
    )

    # Total LOKA Extra earned across all products
    total_loka_extra = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True
    )

    coupon_code = models.CharField(max_length=20, null=True, blank=True)
    total = models.DecimalField(max_digits=10, decimal_places=2)

    payment_method = models.CharField(max_length=10)

    items_snapshot = models.JSONField(default=dict)

    otp = models.CharField(max_length=128)
    otp_expiry = models.DateTimeField()
    otp_attempts = models.IntegerField(default=0)

    resend_count = models.IntegerField(default=0)

    is_payment_processing = models.BooleanField(default=False)

    is_payment_processed = models.BooleanField(default=False)
    created_order = models.ForeignKey(
        "Order",
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    payment_id = models.CharField(
        max_length=200,
        null=True,
        blank=True
    )

    razorpay_order_id = models.CharField(
        max_length=200,
        blank=True,
        null=True
    )

    cart_data = models.JSONField(
        default=dict
    )

    is_completed = models.BooleanField(
        default=False
    )

    created_at = models.DateTimeField(auto_now_add=True,db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    payment_token = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        null=True,
        blank=True
    )

    payment_token_expires_at = models.DateTimeField(
        null=True,
        blank=True
    )
    


    from django.utils import timezone

    def is_expired(self):
        if not self.otp_expiry:
            return True
        return timezone.now() > self.otp_expiry
    
    def can_resend(self):
        return timezone.now() > self.created_at + timedelta(seconds=30)

    def __str__(self):
        return f"PendingOrder #{self.id}"
    
class Bundle(models.Model):
    name = models.CharField(max_length=200)
    store = models.ForeignKey("Store", on_delete=models.CASCADE)

    description = models.TextField(blank=True)
    price = models.DecimalField(max_digits=8, decimal_places=2)

    image = CloudinaryField('image', blank=True, null=True)

    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True,db_index=True)
    
    def savings(self):
        return int(self.original_price() - self.price)

    def __str__(self):
        return self.name


class BundleItem(models.Model):

    bundle = models.ForeignKey(Bundle, on_delete=models.CASCADE, related_name="items")

    product = models.ForeignKey(Product, on_delete=models.CASCADE)

    quantity = models.IntegerField(default=1)

    def __str__(self):
        return f"{self.bundle.name} - {self.product.name}"
    

class CustomerRisk(models.Model):

    phone = models.CharField(max_length=10, unique=True)

    successful_orders = models.IntegerField(default=0)
    cancelled_orders = models.IntegerField(default=0)
    refused_orders = models.IntegerField(default=0)

    cod_blocked = models.BooleanField(default=False)

    updated_at = models.DateTimeField(auto_now=True)

    def total_bad_orders(self):
        return self.cancelled_orders + self.refused_orders

    def __str__(self):
        return self.phone
    
class Coupon(models.Model):

    customer = models.ForeignKey(
        "Customer",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="coupons"
    )

    code = models.CharField(
        max_length=20,
        unique=True
    )

    description = models.CharField(
        max_length=200,
        blank=True
    )

    discount_type = models.CharField(
        max_length=10,
        choices=[
            ("PERCENT", "Percent"),
            ("FLAT", "Flat")
        ]
    )

    discount_value = models.DecimalField(
        max_digits=6,
        decimal_places=2
    )

    min_order_value = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0
    )

    max_discount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True
    )

    usage_limit = models.IntegerField(
        default=1
    )

    used_count = models.IntegerField(
        default=0
    )

    valid_from = models.DateTimeField()

    valid_to = models.DateTimeField()

    is_active = models.BooleanField(
        default=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True
    )

    def __str__(self):
        return self.code
    
class CouponUsage(models.Model):

    coupon = models.ForeignKey(Coupon, on_delete=models.CASCADE)

    phone = models.CharField(max_length=10, db_index=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("coupon", "phone")

    def __str__(self):
        return f"{self.phone} - {self.coupon.code}"
    

class StoreTiming(models.Model):

    DAYS = [
        (0, "Monday"),
        (1, "Tuesday"),
        (2, "Wednesday"),
        (3, "Thursday"),
        (4, "Friday"),
        (5, "Saturday"),
        (6, "Sunday"),
    ]

    store = models.ForeignKey("Store", on_delete=models.CASCADE, related_name="timings")

    day = models.IntegerField(choices=DAYS)

    open_time = models.TimeField()
    close_time = models.TimeField()

    is_closed = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.store.name} - {self.get_day_display()}"
    
class StoreHoliday(models.Model):

    store = models.ForeignKey("Store", on_delete=models.CASCADE)

    date = models.DateField()

    reason = models.CharField(max_length=200, blank=True)

    def __str__(self):
        return f"{self.store.name} - {self.date}"
    
class Banner(models.Model):
    title = models.CharField(max_length=100)
    subtitle = models.CharField(max_length=200, blank=True, null=True)

    image = CloudinaryField(
        'image',
        blank=True,
        null=True
    )
    product = models.ForeignKey(Product, null=True, blank=True, on_delete=models.SET_NULL)
    bundle = models.ForeignKey(
        Bundle,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )
    button_text = models.CharField(max_length=50, default="Order Now")
    button_link = models.CharField(max_length=200, blank=True, null=True)

    is_active = models.BooleanField(default=True)
    is_popup = models.BooleanField(default=False)

    priority = models.IntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.title
    def clean(self):

        from django.core.exceptions import ValidationError

        if self.product and self.bundle:
            raise ValidationError(
                "Select either product OR bundle."
            )

        if not self.product and not self.bundle:
            raise ValidationError(
                "Select at least one product or bundle."
            )
        
class StoreRating(models.Model):

    order = models.OneToOneField(
        Order,
        on_delete=models.CASCADE
    )

    store = models.ForeignKey(
        Store,
        on_delete=models.CASCADE,
        related_name="ratings"
    )

    customer_phone = models.CharField(
        max_length=10
    )

    rating = models.IntegerField()

    comment = models.TextField(
        blank=True,
        null=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    def __str__(self):
        return f"{self.store.name} - {self.rating}"
    
from django.db import models
from django.contrib.auth.models import User

class DeviceToken(models.Model):

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        null=True,
        blank=True
    )

    # ✅ CUSTOMER PHONE
    phone = models.CharField(
        max_length=10,
        null=True,
        blank=True,
        db_index=True
    )

    token = models.TextField(
        unique=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    def __str__(self):

        return f"{self.phone} - {self.token[:20]}"
    

class CheckoutLead(models.Model):

    name = models.CharField(
        max_length=200,
        blank=True,
        null=True
    )

    phone = models.CharField(
        max_length=10,
        db_index=True
    )

    address = models.TextField(
        blank=True,
        null=True
    )

    last_cart_value = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0
    )

    last_payment_method = models.CharField(
        max_length=20,
        blank=True,
        null=True
    )

    last_store = models.ForeignKey(
        Store,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    checkout_attempts = models.IntegerField(
        default=1
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    def __str__(self):
        return f"{self.phone} - {self.name}"
    

class Expense(models.Model):

    reason = models.CharField(
        max_length=255
    )

    amount = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    payment_method = models.CharField(
        max_length=100,
        blank=True,
        null=True
    )

    notes = models.TextField(
        blank=True,
        null=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    def __str__(self):
        return f"{self.reason} - ₹{self.amount}"
    

class OfferSlider(models.Model):

    title = models.CharField(
        max_length=200,
        blank=True,
        null=True
    )

    image = CloudinaryField(
        'image'
    )

    link = models.CharField(
        max_length=500,
        blank=True,
        null=True,
        help_text="Example: /store/1/ OR /category/2/"
    )

    is_active = models.BooleanField(
        default=True
    )

    priority = models.IntegerField(
        default=0
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:
        ordering = ["priority"]

    def __str__(self):
        return self.title or f"Offer {self.id}"



from django.contrib.auth.models import User


class NotificationCampaign(models.Model):

    AUDIENCE_CHOICES = [
        ("all", "All Customers"),
        ("new", "New Customers"),
        ("repeat", "Repeat Customers"),
        ("inactive", "Inactive Customers"),
        ("phone", "Specific Customer"),
    ]

    STATUS_CHOICES = [
        ("sending", "Sending"),
        ("completed", "Completed"),
        ("failed", "Failed"),
    ]

    title = models.CharField(
        max_length=100
    )

    message = models.TextField()

    audience = models.CharField(
        max_length=20,
        choices=AUDIENCE_CHOICES
    )

    phone = models.CharField(
        max_length=10,
        blank=True,
        null=True
    )

    high_priority = models.BooleanField(
        default=False
    )

    save_history = models.BooleanField(
        default=True
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="completed"
    )

    total_recipients = models.PositiveIntegerField(
        default=0
    )

    successful = models.PositiveIntegerField(
        default=0
    )

    failed = models.PositiveIntegerField(
        default=0
    )

    created_by = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.title} ({self.created_at:%d %b %Y})"


class Complaint(models.Model):

    SEVERITY_CHOICES = [
        ("LOW", "Low"),
        ("MEDIUM", "Medium"),
        ("HIGH", "High"),
        ("CRITICAL", "Critical"),
    ]

    CATEGORY_CHOICES = [
        ("PORTAL", "Portal / App"),
        ("FOOD_QUALITY", "Food Quality"),
        ("DELIVERED_FOOD", "Delivered Food Condition"),
        ("DELIVERY_SERVICE", "Delivery Service"),
    ]

    STATUS_CHOICES = [
        ("NEW", "New"),
        ("UNDER_REVIEW", "Under Review"),
        ("WAITING_RESTAURANT", "Waiting for Restaurant"),
        ("WAITING_DELIVERY", "Waiting for Delivery Partner"),
        ("RESOLVED", "Resolved"),
        ("CLOSED", "Closed"),
        ("REJECTED", "Rejected"),
    ]

    order = models.OneToOneField(
        Order,
        on_delete=models.CASCADE,
        related_name="complaint"
    )

    store = models.ForeignKey(
        Store,
        on_delete=models.CASCADE,
        related_name="complaints"
    )

    customer_name = models.CharField(max_length=200)

    phone = models.CharField(
        max_length=10,
        db_index=True
    )

    delivery_partner = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="delivery_complaints"
    )

    severity = models.CharField(
        max_length=20,
        choices=SEVERITY_CHOICES
    )

    category = models.CharField(
        max_length=30,
        choices=CATEGORY_CHOICES
    )

    subcategory = models.CharField(max_length=100)

    description = models.TextField()

    status = models.CharField(
        max_length=30,
        choices=STATUS_CHOICES,
        default="NEW",
        db_index=True
    )

    resolution_note = models.TextField(blank=True)

    internal_note = models.TextField(blank=True)

    refund_amount = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=0
    )

    coupon_code = models.CharField(
        max_length=30,
        blank=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    resolved_at = models.DateTimeField(
        null=True,
        blank=True
    )

    @property
    
    def complaint_number(self):
        if self.created_at:
            return f"CMP-{self.created_at:%Y%m%d}-{self.id:05d}"
        return f"CMP-{self.id:05d}"

    def __str__(self):
        return self.complaint_number

class ComplaintPhoto(models.Model):

    complaint = models.ForeignKey(
        Complaint,
        related_name="photos",
        on_delete=models.CASCADE
    )

    image = CloudinaryField("image")

    uploaded_at = models.DateTimeField(
        auto_now_add=True
    )

    def __str__(self):
        return f"{self.complaint.complaint_number}"

from django.db import models
from django.utils import timezone

class Customer(models.Model):

    GENDER_CHOICES = [
        ("MALE", "Male"),
        ("FEMALE", "Female"),
        ("OTHER", "Other"),
        ("PREFER_NOT_TO_SAY", "Prefer not to say"),
    ]

    phone = models.CharField(
        max_length=10,
        unique=True,
        db_index=True
    )

    name = models.CharField(
        max_length=150,
        blank=True,
        default=""
    )

    email = models.EmailField(
        blank=True,
        default=""
    )
    
    referral_code = models.CharField(
        max_length=20,
        unique=True,
        null=True,
        blank=True
    )

    gender = models.CharField(
        max_length=20,
        choices=GENDER_CHOICES,
        blank=True,
        null=True
    )

    date_of_birth = models.DateField(
        blank=True,
        null=True
    )

    is_active = models.BooleanField(
        default=True
    )

    is_verified = models.BooleanField(
        default=False
    )

    last_login_at = models.DateTimeField(
        null=True,
        blank=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    def __str__(self):
        return f"{self.name or 'Customer'} - {self.phone}"

class CustomerAddress(models.Model):
    ADDRESS_TYPES = [
        ("HOME", "Home"),
        ("WORK", "Work"),
        ("OTHER", "Other"),
    ]

    customer = models.ForeignKey(
        Customer,
        on_delete=models.CASCADE,
        related_name="addresses"
    )
    label = models.CharField(
        max_length=10,
        choices=ADDRESS_TYPES,
        default="HOME"
    )
    full_name = models.CharField(max_length=150)
    phone = models.CharField(max_length=10)
    address = models.TextField()
    latitude = models.DecimalField(max_digits=10, decimal_places=7)
    longitude = models.DecimalField(max_digits=10, decimal_places=7)
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_default", "-created_at"]

    def __str__(self):
        return f"{self.customer.name} - {self.label}"

class LokaMoneyAccount(models.Model):
    customer = models.OneToOneField(
        Customer,
        on_delete=models.CASCADE,
        related_name="loka_money_account"
    )

    balance = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00")
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.customer.name} - ₹{self.balance}"

class LokaMoneyTransaction(models.Model):

    CREDIT = "CREDIT"
    DEBIT = "DEBIT"
    REFUND = "REFUND"

    TRANSACTION_TYPES = [
        (CREDIT, "Credit"),
        (DEBIT, "Debit"),
        (REFUND, "Refund"),
    ]

    account = models.ForeignKey(
        LokaMoneyAccount,
        on_delete=models.CASCADE,
        related_name="transactions"
    )

    order = models.ForeignKey(
        "Order",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="loka_money_transactions"
    )

    transaction_type = models.CharField(
        max_length=10,
        choices=TRANSACTION_TYPES
    )

    amount = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    balance_after = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    description = models.CharField(
        max_length=255
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return (
            f"{self.account.customer.name} - "
            f"{self.transaction_type} ₹{self.amount}"
        )

class CustomerReferral(models.Model):
    referrer = models.ForeignKey(
        Customer,
        on_delete=models.CASCADE,
        related_name="referrals_made"
    )

    referred_customer = models.OneToOneField(
        Customer,
        on_delete=models.CASCADE,
        related_name="referred_by_record"
    )

    referral_code = models.CharField(
        max_length=20,
        unique=True
    )

    reward_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("20.00")
    )

    is_rewarded = models.BooleanField(
        default=False
    )

    rewarded_at = models.DateTimeField(
        null=True,
        blank=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    def __str__(self):
        return (
            f"{self.referrer.phone} → "
            f"{self.referred_customer.phone}"
        )

class CustomerJourneyReward(models.Model):

    LOKA_MONEY = "LOKA_MONEY"
    COUPON = "COUPON"
    FREE_DELIVERY = "FREE_DELIVERY"

    REWARD_TYPES = [
        (LOKA_MONEY, "LOKA Money"),
        (COUPON, "Coupon"),
        (FREE_DELIVERY, "Free Delivery"),
    ]

    ISSUED = "ISSUED"
    USED = "USED"
    EXPIRED = "EXPIRED"

    REWARD_STATUSES = [
        (ISSUED, "Issued"),
        (USED, "Used"),
        (EXPIRED, "Expired"),
    ]

    customer = models.ForeignKey(
        "Customer",
        on_delete=models.CASCADE,
        related_name="journey_rewards"
    )

    milestone_number = models.PositiveSmallIntegerField()

    journey_start_date = models.DateField(
        default=date(2026, 11, 5),
        db_index=True,
        help_text="Identifies the My Journey cycle this reward belongs to."
    )
        
    reward_type = models.CharField(
        max_length=20,
        choices=REWARD_TYPES
    )

    reward_amount = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal("0.00")
    )

    source_order = models.ForeignKey(
        "Order",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="journey_rewards"
    )

    coupon = models.ForeignKey(
        "Coupon",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="journey_rewards"
    )

    status = models.CharField(
        max_length=10,
        choices=REWARD_STATUSES,
        default=ISSUED
    )

    issued_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        ordering = ["milestone_number"]
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "customer",
                    "milestone_number",
                    "journey_start_date"
                ],
                name="unique_customer_journey_cycle_milestone"
            )
        ]

    def __str__(self):
        return (
            f"{self.customer.phone} - "
            f"Order milestone {self.milestone_number} - "
            f"{self.get_reward_type_display()}"
        )



class CustomerOTP(models.Model):
    phone = models.CharField(
        max_length=10,
        db_index=True
    )

    otp = models.CharField(
        max_length=128
    )

    purpose = models.CharField(
        max_length=30,
        choices=[
            ("LOGIN", "Login"),
            ("REGISTER", "Register"),
            ("RESET", "Reset"),
            ("DELETE", "Delete Account"),
        ],
        default="LOGIN"
    )

    attempts = models.PositiveIntegerField(
        default=0
    )

    resend_count = models.PositiveIntegerField(
        default=0
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    expires_at = models.DateTimeField()

    verified_at = models.DateTimeField(
        null=True,
        blank=True
    )

    is_used = models.BooleanField(
        default=False
    )

    def is_expired(self):
        return timezone.now() >= self.expires_at

    def __str__(self):
        return f"{self.phone} - {self.purpose}"


class FavoriteOrder(models.Model):
    customer = models.ForeignKey(
        "Customer",
        on_delete=models.CASCADE,
        related_name="favorite_orders"
    )

    order = models.OneToOneField(
        "Order",
        on_delete=models.CASCADE,
        related_name="favorite_record"
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Favorite Order #{self.order.id} - {self.customer.phone}"


class NotificationJob(models.Model):

    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("processing", "Processing"),
        ("completed", "Completed"),
        ("failed", "Failed"),
    ]

    campaign = models.OneToOneField(
        NotificationCampaign,
        on_delete=models.CASCADE,
        related_name="job",
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="pending",
        db_index=True,
    )

    attempts = models.PositiveIntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)

    started_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    completed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    error_message = models.TextField(blank=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"Notification Job #{self.pk} - {self.status}"


class CustomerVisit(models.Model):

    PLATFORM_CHOICES = [
        ("WEBSITE", "Website"),
        ("ANDROID_APP", "Android App"),
    ]

    customer = models.ForeignKey(
        Customer,
        on_delete=models.CASCADE,
        related_name="visits"
    )

    session_token = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False,
        db_index=True
    )

    platform = models.CharField(
        max_length=20,
        choices=PLATFORM_CHOICES,
        default="WEBSITE"
    )

    started_at = models.DateTimeField(
        default=timezone.now,
        db_index=True
    )

    last_seen_at = models.DateTimeField(
        default=timezone.now,
        db_index=True
    )

    class Meta:
        ordering = ["-last_seen_at"]
        indexes = [
            models.Index(
                fields=["customer", "started_at"]
            ),
            models.Index(
                fields=["platform", "started_at"]
            ),
        ]

    def __str__(self):
        return (
            f"{self.customer.name or self.customer.phone} - "
            f"{self.platform} - {self.started_at}"
        )


# =====================================================
# LOKA APP UPDATE SETTINGS
# Centrally manage Android app versions and updates
# =====================================================

class AppUpdateSettings(models.Model):

    # Latest version available on Play Store
    latest_version_code = models.PositiveIntegerField(
        default=7,
        help_text="Latest Android app version code available on Play Store."
    )

    latest_version_name = models.CharField(
        max_length=20,
        default="1.13",
        help_text="Latest Android app version name."
    )

    # Minimum version allowed to use the app
    minimum_supported_version = models.PositiveIntegerField(
        default=7,
        help_text="App versions below this number must update."
    )

    # Enable / disable update checking
    is_enabled = models.BooleanField(
        default=True,
        help_text="Enable or disable app version checking."
    )

    # Android website download popup
    show_download_popup = models.BooleanField(
        default=True,
        help_text="Show app download popup to Android website visitors."
    )

    download_popup_interval_days = models.PositiveIntegerField(
        default=7,
        help_text="Number of days before showing the download popup again."
    )

    # Update popup content
    update_title = models.CharField(
        max_length=150,
        default="A New LOKA Update Is Here!"
    )

    update_message = models.TextField(
        default="Update LOKA to enjoy the latest features and a smoother ordering experience."
    )

    # Download popup content
    download_title = models.CharField(
        max_length=150,
        default="Get the LOKA App!"
    )

    download_message = models.TextField(
        default="Enjoy faster access, smoother ordering and a better experience with the LOKA App."
    )

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "LOKA App Update Settings"
        verbose_name_plural = "LOKA App Update Settings"

    def clean(self):
        super().clean()

        from django.core.exceptions import ValidationError

        if self.minimum_supported_version > self.latest_version_code:
            raise ValidationError({
                "minimum_supported_version": (
                    "Minimum supported version cannot exceed "
                    "the latest available version."
                )
            })

    def save(self, *args, **kwargs):

        self.pk = 1

        self.full_clean()

        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError(
            "App update settings cannot be deleted."
        )

    def __str__(self):
        return "LOKA App Update Settings"

# =====================================================
# CUSTOMER FUNNEL ANALYTICS
# =====================================================

class CustomerSession(models.Model):

    session_key = models.CharField(
        max_length=40,
        unique=True,
        db_index=True
    )

    visitor_key = models.CharField(
        max_length=40,
        db_index=True,
        blank=True,
        default=""
    )

    customer = models.ForeignKey(
        "Customer",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="analytics_sessions"
    )

    phone = models.CharField(
        max_length=10,
        blank=True,
        null=True,
        db_index=True
    )

    started_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True
    )

    last_activity_at = models.DateTimeField(
        auto_now=True
    )

    last_ping_at = models.DateTimeField(
        null=True,
        blank=True
    )

    active_seconds = models.PositiveIntegerField(
        default=0
    )

    device_type = models.CharField(
        max_length=30,
        blank=True
    )

    browser = models.CharField(
        max_length=100,
        blank=True
    )

    user_agent = models.TextField(
        blank=True
    )

    last_path = models.CharField(
        max_length=500,
        blank=True
    )

    class Meta:
        ordering = ["-started_at"]
        indexes = [
            models.Index(
                fields=["started_at", "phone"]
            ),
            models.Index(
                fields=["customer", "started_at"]
            ),
        ]

    def __str__(self):
        return f"Session {self.session_key}"


class CustomerActivity(models.Model):

    EVENT_CHOICES = [

        ("VISIT", "Visited LOKA"),

        ("EXPLORE", "Explored Store"),

        ("PRODUCT_VIEW", "Viewed Product"),

        ("ADD_TO_CART", "Added to Cart"),

        ("CHECKOUT", "Opened Checkout"),

        ("ORDER_PLACED", "Order Placed"),

    ]

    session = models.ForeignKey(
        CustomerSession,
        on_delete=models.CASCADE,
        related_name="activities"
    )

    event_type = models.CharField(
        max_length=30,
        choices=EVENT_CHOICES,
        db_index=True
    )

    store = models.ForeignKey(
        "Store",
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    product = models.ForeignKey(
        "Product",
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    path = models.CharField(
        max_length=500,
        blank=True
    )

    metadata = models.JSONField(
        default=dict,
        blank=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True
    )

    class Meta:
        ordering = ["-created_at"]

        indexes = [
            models.Index(
                fields=["event_type", "created_at"]
            ),
            models.Index(
                fields=["session", "event_type"]
            ),
        ]

    def __str__(self):
        return f"{self.event_type} - Session {self.session_id}"
    


# =====================================================
# BEHAVIOURAL PUSH NOTIFICATIONS
# =====================================================

class BehaviouralNotification(models.Model):

    TRIGGER_CHOICES = [
        ("VISIT", "Visited LOKA"),
        ("EXPLORE", "Explored Store"),
        ("PRODUCT_VIEW", "Viewed Product"),
        ("ADD_TO_CART", "Added to Cart"),
        ("CHECKOUT", "Opened Checkout"),
    ]

    STATUS_CHOICES = [
        ("PENDING", "Pending"),
        ("PROCESSING", "Processing"),
        ("SENT", "Sent"),
        ("DRY_RUN", "Dry Run - Not Sent"),
        ("CANCELLED", "Cancelled"),
        ("FAILED", "Failed"),
    ]

    # Customer receiving the notification
    customer = models.ForeignKey(
        "Customer",
        on_delete=models.CASCADE,
        related_name="behavioural_notifications"
    )

    # Session in which the activity occurred
    session = models.ForeignKey(
        "CustomerSession",
        on_delete=models.CASCADE,
        related_name="behavioural_notifications"
    )

    # Original activity that triggered this notification
    activity = models.OneToOneField(
        "CustomerActivity",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="behavioural_notification"
    )

    trigger_type = models.CharField(
        max_length=30,
        choices=TRIGGER_CHOICES,
        db_index=True
    )

    title = models.CharField(
        max_length=150
    )

    message = models.TextField()

    # Higher number = higher priority
    priority = models.PositiveSmallIntegerField(
        default=1
    )

    scheduled_at = models.DateTimeField(
        db_index=True
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="PENDING",
        db_index=True
    )

    attempts = models.PositiveSmallIntegerField(
        default=0
    )

    max_attempts = models.PositiveSmallIntegerField(
        default=3
    )

    sent_at = models.DateTimeField(
        null=True,
        blank=True
    )

    cancelled_at = models.DateTimeField(
        null=True,
        blank=True
    )

    locked_at = models.DateTimeField(
        null=True,
        blank=True
    )

    error_message = models.TextField(
        blank=True,
        default=""
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        ordering = ["-created_at"]

        indexes = [
            models.Index(
                fields=["status", "scheduled_at"],
                name="behav_status_sched_idx"
            ),
            models.Index(
                fields=["customer", "created_at"],
                name="behav_customer_date_idx"
            ),
            models.Index(
                fields=["session", "status"],
                name="behav_session_status_idx"
            ),
        ]

        verbose_name = "Behavioural Notification"
        verbose_name_plural = "Behavioural Notifications"

    def __str__(self):
        return (
            f"{self.customer} | "
            f"{self.trigger_type} | "
            f"{self.status}"
        )
    

class BehaviouralActivityProcessing(models.Model):

    STATUS_CHOICES = [
        ("PROCESSING", "Processing"),
        ("PROCESSED", "Processed"),
        ("IGNORED", "Ignored"),
        ("FAILED", "Failed"),
    ]

    activity = models.OneToOneField(
        "CustomerActivity",
        on_delete=models.CASCADE,
        related_name="processing_record"
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="PROCESSING",
        db_index=True
    )

    attempts = models.PositiveSmallIntegerField(default=0)

    error_message = models.TextField(blank=True, default="")

    processed_at = models.DateTimeField(
        null=True,
        blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Activity #{self.activity_id} - {self.status}"


class FreeDeliveryCampaign(models.Model):

    is_active = models.BooleanField(default=False)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Free Delivery Campaign"
        verbose_name_plural = "Free Delivery Campaign"

    def __str__(self):
        return (
            "Free Delivery Active"
            if self.is_active
            else "Free Delivery Inactive"
        )