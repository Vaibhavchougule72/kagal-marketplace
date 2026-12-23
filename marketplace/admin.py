from django.contrib import admin
from .models import Category, SubCategory, Store, Product, Order, OrderItem
from django.urls import path
from django.utils.html import format_html
from .views import generate_delivery_pdf, generate_store_pdf
from django.urls import reverse
from .models import StoreTiming, StoreHoliday
from .models import Banner
from .models import StoreRating
admin.site.register(StoreRating)
from .models import CheckoutLead
admin.site.register(CheckoutLead)
from .models import OfferSlider
from django.db.models import Q
from .models import CustomerAddress
import csv
from django.core.paginator import Paginator
from .models import Customer
from django.http import HttpResponse
from .models import Order
from .models import Complaint, ComplaintPhoto
from django.forms.models import BaseInlineFormSet
from django.contrib.auth.models import User
from .models import Coupon, Customer
from django import forms
from datetime import timedelta
from django.utils import timezone
from django.db.models import Count, Min, Max
from .models import (
    CustomerSession,
    CustomerActivity,
    BehaviouralNotification,
    BehaviouralActivityProcessing,
)
from .models import StoreOffer
from .models import CustomerReferral, CustomerVisit, AppUpdateSettings
from django.core.exceptions import ValidationError

def download_customer_csv(modeladmin, request, queryset):

    response = HttpResponse(
        content_type='text/csv; charset=utf-8'
    )

    response.write('\ufeff')

    response[
        'Content-Disposition'
    ] = 'attachment; filename="customers.csv"'

    writer = csv.writer(response)

    writer.writerow([
        'Customer Name',
        'Phone Number'
    ])

    customers = (
        Order.objects
        .exclude(customer_name="")
        .exclude(phone="")
        .values(
            "customer_name",
            "phone"
        )
        .distinct()
    )
    
    for customer in customers:
        writer.writerow([
            customer["customer_name"],
            customer["phone"]
        ])

    return response


download_customer_csv.short_description = (
    "Download Customer CSV"
)



@admin.register(OfferSlider)
class OfferSliderAdmin(admin.ModelAdmin):

    list_display = (
        "title",
        "priority",
        "is_active",
    )

    list_filter = (
        "is_active",
    )

    search_fields = (
        "title",
    )

@admin.register(Banner)
class BannerAdmin(admin.ModelAdmin):

    list_display = (
        'title',
        'is_active',
        'is_popup',
        'priority'
    )

    list_filter = (
        'is_active',
        'is_popup'
    )

    search_fields = (
        'title',
    )

    autocomplete_fields = (
        "product",
        "bundle",
    )


@admin.action(description="Create predefined LOKA subcategories")
def create_loka_subcategories(modeladmin, request, queryset):
    from django.contrib import messages
    from django.core.exceptions import PermissionDenied
    from django.db import transaction

    if not request.user.is_superuser:
        raise PermissionDenied

    subcategory_map = {
        "Breakfast & Chinese": [
            "Rice",
            "Noodle",
            "Starters",
            "Chinese",
            "Breakfast",
            "Roti",
            "Main Course",
            "Thali",
            "Dal",
        ],
        "Icecream & Shakes": [
            "Ice-creams",
            "Shakes",
            "Soda",
            "Lassi and Rabdi",
            "Mocktails",
        ],
        "Cafe Snacks": [
            "Pizza",
            "Fries",
            "Momos",
            "Maggie",
            "Nuggets",
            "Rolls",
            "Pasta",
            "Sandwiches",
            "Beverages",
            "Burgers",
        ],
        "Meals": [
            "Main-course",
            "Starters",
            "Roti",
            "Rice",
        ],
        "Chat & Bhel": [
            "Maggie",
            "Bhel",
            "Chat",
        ],
    }

    missing_categories = [
        name
        for name in subcategory_map
        if not Category.objects.filter(name=name).exists()
    ]

    if missing_categories:
        modeladmin.message_user(
            request,
            "No changes made. Missing categories: "
            + ", ".join(missing_categories),
            level=messages.ERROR,
        )
        return

    created_count = 0
    existing_count = 0

    try:
        with transaction.atomic():
            for category_name, names in subcategory_map.items():
                category = Category.objects.get(name=category_name)

                for priority, name in enumerate(names, start=1):
                    _, created = SubCategory.objects.get_or_create(
                        category=category,
                        name=name,
                        defaults={
                            "priority": priority,
                            "is_active": True,
                        },
                    )

                    if created:
                        created_count += 1
                    else:
                        existing_count += 1

    except Exception:
        import logging

        logging.getLogger(__name__).exception(
            "Failed to create LOKA subcategories"
        )

        modeladmin.message_user(
            request,
            "Subcategory creation failed. No partial changes were committed. "
            "Check the application logs for details.",
            level=messages.ERROR,
        )
        return

    modeladmin.message_user(
        request,
        f"Completed successfully. Created: {created_count}; "
        f"already existed: {existing_count}.",
        level=messages.SUCCESS,
    )

class SubCategoryInlineFormSet(BaseInlineFormSet):

    def clean(self):
        super().clean()

        for form in self.forms:
            if not hasattr(form, "cleaned_data"):
                continue

            if form.cleaned_data.get("DELETE") and form.instance.pk:
                if form.instance.products.exists():
                    raise ValidationError(
                        f'Cannot delete subcategory '
                        f'"{form.instance.name}" because it is '
                        f'assigned to existing products. '
                        f'Deactivate it instead.'
                    )

class SubCategoryInline(admin.TabularInline):
    model = SubCategory
    formset = SubCategoryInlineFormSet
    extra = 1
    fields = ("name", "priority", "is_active")
    ordering = ("priority", "name")
    show_change_link = True

    def has_delete_permission(self, request, obj=None):
        return True

    


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "subcategory_count", "subcategory_names")
    search_fields = ("name",)
    inlines = [SubCategoryInline]
    actions = [create_loka_subcategories]

    @admin.display(description="Subcategories")
    def subcategory_count(self, obj):
        return obj.subcategories.count()

    @admin.display(description="Subcategory names")
    def subcategory_names(self, obj):
        names = obj.subcategories.order_by("priority", "name").values_list(
            "name", flat=True
        )
        names = list(names)

        if not names:
            return "No subcategories"

        preview = ", ".join(names[:5])

        if len(names) > 5:
            preview += f", +{len(names) - 5} more"

        return preview


@admin.register(SubCategory)
class SubCategoryAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "category",
        "priority",
        "is_active",
    )

    list_filter = (
        "category",
        "is_active",
    )

    search_fields = (
        "name",
        "category__name",
    )

    list_editable = (
        "priority",
        "is_active",
    )

class StoreTimingInline(admin.TabularInline):
    model = StoreTiming
    extra = 1
    def has_delete_permission(self, request, obj=None):
        return True

class StoreHolidayInline(admin.TabularInline):
    model = StoreHoliday
    extra = 1
    
from django.contrib import admin, messages
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseRedirect
from django.shortcuts import redirect
from django.urls import path, reverse
from django.views.decorators.http import require_POST

from .models import Store

class StoreAdminForm(forms.ModelForm):

    class Meta:
        model = Store
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        category_field = self.add_prefix("categories")

        if self.is_bound:
            selected_categories = self.data.getlist(category_field)
        elif self.instance and self.instance.pk:
            selected_categories = list(
                self.instance.categories.values_list("pk", flat=True)
            )
        else:
            selected_categories = []

        self.fields["subcategories"].queryset = (
            SubCategory.objects.filter(
                is_active=True
            )
            .select_related("category")
            .order_by("category__name", "priority", "name")
        )

    def clean(self):
        cleaned_data = super().clean()

        categories = cleaned_data.get("categories")
        subcategories = cleaned_data.get("subcategories")

        if categories is not None and subcategories is not None:

            selected_category_ids = set(
                categories.values_list("pk", flat=True)
            )

            invalid = [
                sub.name
                for sub in subcategories
                if sub.category_id not in selected_category_ids
            ]

            if invalid:
                self.add_error(
                    "subcategories",
                    "These subcategories do not belong to the "
                    "selected categories: " + ", ".join(invalid)
                )

        return cleaned_data
    
@admin.register(Store)
class StoreAdmin(admin.ModelAdmin):

    form = StoreAdminForm

    change_list_template = "admin/store_change_list.html"

    list_display = (
        "name",
        "category",
        "assigned_categories",
        "assigned_subcategories",
        "category_priority",
        "commission_percent",
        "is_visible",
        "admin_closed",
        "partner_closed",
        "latitude",
        "longitude",
    )

    list_editable = (
        "category_priority",
        "is_visible",
    )

    

    # Allows admins to select multiple customer-facing categories.
    filter_horizontal = ("categories", "subcategories")

    list_filter = (
        "category",
        "categories",
        "subcategories",
        "is_visible",
        "admin_closed",
        "partner_closed",
    )

    search_fields = (
        "name",
        "categories__name",
        "subcategories__name",
    )

    ordering = (
        "category",
        "category_priority",
        "name",
    )

    inlines = [
        StoreTimingInline,
        StoreHolidayInline,
    ]

    def get_queryset(self, request):
        queryset = super().get_queryset(request)

        return queryset.select_related(
            "category"
        ).prefetch_related(
            "categories",
            "subcategories",
        ).distinct()

    @admin.display(description="Offered subcategories")
    def assigned_subcategories(self, obj):
        names = [
            subcategory.name
            for subcategory in obj.subcategories.all()
        ]

        return ", ".join(names) if names else "—"
    
    @admin.display(description="Customer-facing categories")
    def assigned_categories(self, obj):
        names = [category.name for category in obj.categories.all()]
        return ", ".join(names) if names else "—"

    # ==========================================
    # CUSTOM ADMIN URLS
    # ==========================================

    def get_urls(self):

        urls = super().get_urls()

        custom_urls = [
            path(
                "close-all/",
                self.admin_site.admin_view(
                    require_POST(self.close_all_stores)
                ),
                name="loka_close_all_stores",
            ),

            path(
                "open-all/",
                self.admin_site.admin_view(
                    require_POST(self.open_all_stores)
                ),
                name="loka_open_all_stores",
            ),
        ]

        return custom_urls + urls

    # ==========================================
    # CLEAR STORE CACHE
    # ==========================================

    def clear_store_cache(self):

        store_ids = Store.objects.values_list(
            "id",
            flat=True
        )

        cache_keys = [
            f"store_open_{store_id}"
            for store_id in store_ids
        ]

        cache_keys.extend([
            "home_combos",
            "home_featured_ids",
        ])

        cache.delete_many(cache_keys)

    # ==========================================
    # CLOSE ALL STORES
    # ==========================================

    def close_all_stores(self, request):

        if not request.user.is_superuser:
            raise PermissionDenied

        with transaction.atomic():

            updated = Store.objects.filter(
                admin_closed=False
            ).update(
                admin_closed=True
            )

        self.clear_store_cache()

        self.message_user(
            request,
            f"🔴 Successfully closed {updated} stores by LOKA Admin.",
            level=messages.SUCCESS,
        )

        return redirect("admin:marketplace_store_changelist")

    # ==========================================
    # OPEN ALL STORES
    # ==========================================

    def open_all_stores(self, request):

        if not request.user.is_superuser:
            raise PermissionDenied

        with transaction.atomic():

            updated = Store.objects.filter(
                admin_closed=True
            ).update(
                admin_closed=False
            )

        self.clear_store_cache()

        self.message_user(
            request,
            f"🟢 Successfully removed admin closure from {updated} stores.",
            level=messages.SUCCESS,
        )

        return redirect("admin:marketplace_store_changelist")

    # ==========================================
    # ADMIN PAGE CONTEXT
    # ==========================================

    def changelist_view(self, request, extra_context=None):

        extra_context = extra_context or {}

        extra_context["total_stores"] = Store.objects.count()

        # Closed by either LOKA Admin or Store Partner
        extra_context["closed_stores"] = Store.objects.filter(
            Q(admin_closed=True) | Q(partner_closed=True)
        ).count()

        # Open only when both closure flags are False
        extra_context["open_stores"] = Store.objects.filter(
            admin_closed=False,
            partner_closed=False
        ).count()

        return super().changelist_view(
            request,
            extra_context=extra_context,
        )

    
from django.contrib import admin
from django.urls import path, reverse
from django.utils.html import format_html
from django.http import HttpResponse
from django.shortcuts import render, redirect
from django.contrib import messages

import pandas as pd
import traceback
import logging

from .views import generate_delivery_pdf, generate_store_pdf
from .forms import ProductUploadForm

from .models import (
    Category,
    SubCategory,
    Store,
    Product,
    Order,
    OrderItem,
    StoreTiming,
    StoreHoliday,
    Bundle,
    BundleItem,
    Coupon,
    DeliveryPartnerProfile
)

logger = logging.getLogger(__name__)

from django.core.files import File
import os

def get_optional_cell(row, column):
    value = row.get(column, "")

    if pd.isna(value):
        return ""

    return str(value).strip()

class ProductAdminForm(forms.ModelForm):
    class Meta:
        model = Product
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["subcategory"].queryset = SubCategory.objects.none()

        category_id = None

        # When the form is submitted, use the selected category.
        if self.data.get(self.add_prefix("category")):
            category_id = self.data.get(self.add_prefix("category"))

        # When editing an existing product, use its saved category.
        elif self.instance and self.instance.pk and self.instance.category_id:
            category_id = self.instance.category_id

        if category_id:
            self.fields["subcategory"].queryset = (
                SubCategory.objects.filter(
                    category_id=category_id,
                    is_active=True,
                ).order_by("priority", "name")
            )

    def clean(self):
        cleaned_data = super().clean()

        category = cleaned_data.get("category")
        subcategory = cleaned_data.get("subcategory")

        if (
            subcategory
            and category
            and subcategory.category_id != category.id
        ):
            self.add_error(
                "subcategory",
                "Select a subcategory belonging to the chosen category.",
            )

        return cleaned_data


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    form = ProductAdminForm

    def get_changelist_form(self, request, **kwargs):
        kwargs.setdefault("form", ProductAdminForm)
        return super().get_changelist_form(request, **kwargs)

    list_display = (
        'name',
        'store',
        'category',
        'subcategory',
        'food_type',
        'price',
        'is_hero',
        'discount_price',
        'is_active',
        'upi_only',
        'unavailable_10_12',
        'unavailable_12_3',
        'unavailable_3_630',
        'unavailable_630_9',
    )

    list_editable = (
        'subcategory',
        'food_type',
        'price',
        'unavailable_10_12',
        'unavailable_12_3',
        'unavailable_3_630',
        'unavailable_630_9',
    )

    list_filter = (
        'store',
        'category',
        'subcategory',
        'food_type',
        'is_active',
        'is_hero',
        'is_featured',
    )
    search_fields = ('name',)

    def get_urls(self):
        urls = super().get_urls()

        custom_urls = [
            path(
                'bulk-upload/',
                self.admin_site.admin_view(self.bulk_upload),
                name='product_bulk_upload'
            ),
        ]

        return custom_urls + urls

    def bulk_upload(self, request):

        try:

            if request.method == "POST":

                form = ProductUploadForm(
                    request.POST,
                    request.FILES
                )

                if form.is_valid():

                    file = request.FILES["excel_file"]

                    df = pd.read_excel(file)

                    count = 0

                    for index, row in df.iterrows():

                        try:

                            store = Store.objects.get(
                                name=str(row["store"]).strip()
                            )

                            category = Category.objects.get(
                                name=str(row["category"]).strip()
                            )

                            subcategory_name = get_optional_cell(
                                row,
                                "subcategory"
                            )

                            food_type_value = get_optional_cell(
                                row,
                                "food_type"
                            ).upper().replace("-", "_").replace(" ", "_")

                            subcategory = None

                            if subcategory_name:
                                subcategory = SubCategory.objects.get(
                                    name=subcategory_name,
                                    category=category,
                                    is_active=True
                                )

                            food_type_map = {
                                "": "",
                                "VEG": "VEG",
                                "NON_VEG": "NON_VEG",
                            }

                            if food_type_value not in food_type_map:
                                raise ValueError(
                                    "food_type must be Veg, Non-Veg, "
                                    "or blank."
                                )

                            product = Product(
                                name=str(row["name"]).strip(),
                                store=store,
                                category=category,
                                subcategory=subcategory,
                                food_type=food_type_map[food_type_value],
                                price=row["price"],
                                description=str(
                                    row.get("description", "")
                                ).strip(),
                                is_featured=row["is_featured"],
                                is_active=row["is_active"],
                                upi_only=row["upi_only"]
                            )

                            product.full_clean()

                            image_path = str(row.get("image_path", "")).strip()

                            if image_path:

                                filename = os.path.basename(image_path)

                                if os.path.exists(image_path):

                                    with open(image_path, "rb") as f:
                                        product.image.save(filename, File(f), save=False)

                                else:
                                    raise Exception(f"Image not found: {image_path}")

                            product.save()

                            count += 1

                        except Exception as row_error:

                            logger.exception(
                                f"ROW ERROR row {index+2}"
                            )

                            return HttpResponse(
                                f"<h2>Row Error {index+2}</h2><pre>{row_error}</pre>",
                                status=500
                            )

                    self.message_user(
                        request,
                        f"{count} products uploaded successfully."
                    )

                    return redirect("../")

            else:
                form = ProductUploadForm()

            return render(
                request,
                "admin/bulk_upload_products.html",
                {"form": form}
            )

        except Exception:

            logger.exception("MAIN BULK UPLOAD ERROR")

            return HttpResponse(
                f"<pre>{traceback.format_exc()}</pre>",
                status=500
            )
from django.contrib import admin
from django.urls import path, reverse
from django.utils.html import format_html
from django.http import HttpResponse
import traceback

from .models import Order, OrderItem

class OrderItemInline(admin.TabularInline):

    model = OrderItem

    extra = 1

    autocomplete_fields = (
        "product",
        "bundle",
    )

    fields = (
        "product",
        "bundle",
        "bundle_name",
        "quantity",
        "price",
        "store_price",
        "loka_extra",
        "original_price",
        "discount_amount",
    )

    readonly_fields = (
        "store_price",
        "loka_extra",
        "original_price",
        "discount_amount",
    )

def download_orders_csv(modeladmin, request, queryset):

    from django.core.exceptions import FieldDoesNotExist

    response = HttpResponse(
        content_type="text/csv; charset=utf-8"
    )

    response.write("\ufeff")

    response["Content-Disposition"] = (
        'attachment; filename="loka_all_orders.csv"'
    )

    writer = csv.writer(response)

    # Get all Order model fields
    order_fields = list(Order._meta.concrete_fields)

    # Get all OrderItem fields except its Order foreign key
    item_fields = [
        field
        for field in OrderItem._meta.concrete_fields
        if not (
            field.is_relation
            and field.remote_field.model == Order
        )
    ]

    # Identify OrderItem -> Order relationship
    order_fk = next(
        (
            field for field in OrderItem._meta.fields
            if field.is_relation
            and field.many_to_one
            and field.remote_field.model == Order
        ),
        None
    )

    if order_fk is None:
        raise FieldDoesNotExist(
            "OrderItem model has no ForeignKey to Order."
        )

    # CSV headers
    headers = (
        [f"Order - {field.name}" for field in order_fields]
        + [f"Item - {field.name}" for field in item_fields]
    )

    writer.writerow(headers)

    # Only export orders selected in admin
    orders = list(queryset.order_by("id"))

    order_ids = [order.pk for order in orders]

    # Fetch all associated items in one query
    items = OrderItem.objects.filter(
        **{f"{order_fk.name}__in": order_ids}
    ).order_by(order_fk.attname, "pk")

    # Group items by order ID
    items_by_order = {}

    for item in items:
        order_id = getattr(item, order_fk.attname)

        items_by_order.setdefault(order_id, []).append(item)

    # Generate CSV rows
    for order in orders:

        order_values = []

        for field in order_fields:

            value = getattr(order, field.name)

            if field.is_relation and value is not None:
                value = str(value)

            order_values.append(
                value if value is not None else ""
            )

        order_items = items_by_order.get(order.pk, [])

        # Preserve orders even if they have no items
        if not order_items:
            writer.writerow(order_values + [""] * len(item_fields))
            continue

        for item in order_items:

            item_values = []

            for field in item_fields:

                value = getattr(item, field.name)

                if field.is_relation and value is not None:
                    value = str(value)

                item_values.append(
                    value if value is not None else ""
                )

            writer.writerow(order_values + item_values)

    return response


download_orders_csv.short_description = (
    "Download selected orders (CSV)"
)

@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):

    actions = [
        download_customer_csv,
        download_orders_csv,
    ]

    inlines = [OrderItemInline]

    list_display = (
        "id",
        "store",
        "customer_name",
        "phone",
        "total",
        "store_sales_display",
        "total_loka_extra",
        "commission_amount",
        "payment_gateway_fee",
        "status",
        "payment_method",
        "created_at",
        "pdf_buttons",
    )

    @admin.display(description="Store Sales")
    def store_sales_display(self, obj):

        total = 0

        for item in obj.items.all():

            if item.store_price is not None:
                store_price = item.store_price

            elif item.original_price is not None:
                store_price = item.original_price

            else:
                store_price = item.price

            total += store_price * item.quantity

        return f"₹{total:.2f}"

    list_filter = ("status", "payment_method", "created_at")
    search_fields = ("customer_name", "phone", "id")
    readonly_fields = (
        "created_at",
        "pdf_buttons",
        "subtotal",
        "discount",
        "store_offer_discount",
        "loka_money_used",
        "final_subtotal",
        "total_before_loka_money",
        "total_loka_extra",
        "commission_percent",
        "commission_amount",
        "payment_gateway_fee",
        "total",
    )

    fieldsets = (
        ("Customer Info", {
            "fields": (
                "store",
                "customer_name",
                "phone",
                "address",
                "customer_note",
                "latitude",
                "longitude",
            )
        }),

        ("Payment & Accounting Info", {
            "fields": (
                "subtotal",
                "discount",
                "store_offer_discount",
                "loka_money_used",
                "final_subtotal",
                "total_before_loka_money",
                "delivery_fee",
                "handling_fee",
                "total",
                "payment_method",
                "payment_id",
                "commission_percent",
                "commission_amount",
                "total_loka_extra",
                "payment_gateway_fee",
            )
        }),

        ("Order Status", {
            "fields": (
                "status",
                "assigned_delivery",
                "accepted_at",
                "picked_at",
                "out_for_delivery_at",
                "delivered_at",
            )
        }),

        ("System Info", {
            "fields": ("created_at", "pdf_buttons")
        }),

        
    )

    def formfield_for_foreignkey(self, db_field, request, **kwargs):

        if db_field.name == "assigned_delivery":
            kwargs["queryset"] = User.objects.filter(
                deliverypartnerprofile__isnull=False,
                deliverypartnerprofile__is_active=True
            ).distinct()

        return super().formfield_for_foreignkey(
            db_field,
            request,
            **kwargs
        )

    # 🔥 CRITICAL DEBUG PART
    def get_queryset(self, request):
        try:
            qs = super().get_queryset(request).prefetch_related("items")

            # Force DB query (important)
            list(qs[:2])

            return qs

        except Exception as e:
            print("🔥 QUERY ERROR:", str(e))
            print(traceback.format_exc())
            return Order.objects.none()

    def changelist_view(self, request, extra_context=None):
        try:
            return super().changelist_view(request, extra_context)

        except Exception as e:
            error_trace = traceback.format_exc()

            return HttpResponse(
                f"""
                <h1 style='color:red;'>🔥 ADMIN LIST ERROR</h1>
                <pre>{error_trace}</pre>
                """,
                content_type="text/html"
            )

    def change_view(self, request, object_id, form_url='', extra_context=None):
        try:
            return super().change_view(request, object_id, form_url, extra_context)

        except Exception as e:
            error_trace = traceback.format_exc()

            return HttpResponse(
                f"""
                <h1 style='color:red;'>🔥 ORDER DETAIL ERROR</h1>
                <pre>{error_trace}</pre>
                """,
                content_type="text/html"
            )
    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                '<int:order_id>/delivery-pdf/',
                self.admin_site.admin_view(generate_delivery_pdf),
                name='order-delivery-pdf',
            ),
            path(
                '<int:order_id>/store-pdf/',
                self.admin_site.admin_view(generate_store_pdf),
                name='order-store-pdf',
            ),
        ]
        return custom_urls + urls

    @admin.display(description="Download PDFs")
    def pdf_buttons(self, obj):
        if not obj or not obj.pk:
            return "Save the order first to generate PDFs."

        delivery_url = reverse(
            "admin:order-delivery-pdf",
            args=[obj.pk]
        )

        store_url = reverse(
            "admin:order-store-pdf",
            args=[obj.pk]
        )

        return format_html(
            '<a class="button" href="{}">Delivery PDF</a>&nbsp;'
            '<a class="button" href="{}">Store PDF</a>',
            delivery_url,
            store_url
        )
    
    def send_otp_button(self, obj):

        url = reverse("send_delivery_otp", args=[obj.id])

        return format_html(
            '<a class="button" href="{}">Send Delivery OTP</a>',
            url
        )
    def add_view(self, request, form_url='', extra_context=None):

        try:
            return super().add_view(
                request,
                form_url,
                extra_context
            )

        except Exception:
            return HttpResponse(
                f"<pre>{traceback.format_exc()}</pre>"
            )
    def save_formset(self, request, form, formset, change):

        try:

            formset.save()

        except Exception:

            return HttpResponse(
                f"<pre>{traceback.format_exc()}</pre>"
            )

    send_otp_button.short_description = "Delivery OTP"

    pdf_buttons.short_description = "Download PDFs"



    def save_model(self, request, obj, form, change):

        if obj.status == "DELIVERED":

            from .views import calculate_distance

            if obj.latitude and obj.longitude:

                BUS_STAND_LAT = 16.5775
                BUS_STAND_LON = 74.3169

                distance = calculate_distance(
                    obj.latitude,
                    obj.longitude,
                    BUS_STAND_LAT,
                    BUS_STAND_LON
                )

                obj.delivery_distance = round(distance, 2)

            if obj.accepted_at and obj.delivered_at:

                minutes = (
                    obj.delivered_at - obj.accepted_at
                ).total_seconds() / 60

                obj.delivery_time_minutes = int(minutes)

            # Payment rule
            d = obj.delivery_distance or 0

            if d <= 2:
                obj.delivery_payout = 15
            elif d <= 3:
                obj.delivery_payout = 18
            elif d <= 4:
                obj.delivery_payout = 22
            else:
                obj.delivery_payout = 25

        super().save_model(request, obj, form, change)
    
    def add_view(self, request, form_url='', extra_context=None):

        try:

            return super().add_view(
                request,
                form_url,
                extra_context
            )

        except Exception as e:

            import traceback

            error_trace = traceback.format_exc()

            return HttpResponse(
                f"""
                <h1 style='color:red;'>
                    🔥 ORDER ADD PAGE ERROR
                </h1>

                <pre style='font-size:15px;'>
    {error_trace}
                </pre>
                """,
                content_type="text/html"
            )
    def save_formset(self, request, form, formset, change):

        try:

            formset.save()

        except Exception as e:

            import traceback

            error_trace = traceback.format_exc()

            return HttpResponse(
                f"""
                <h1 style='color:red;'>
                    🔥 ORDER ITEM SAVE ERROR
                </h1>

                <pre style='font-size:15px;'>
    {error_trace}
                </pre>
                """,
                content_type="text/html"
            )

from .models import Bundle, BundleItem

class BundleItemInline(admin.TabularInline):
    model = BundleItem
    extra = 1

    autocomplete_fields = ["product"]

    def formfield_for_foreignkey(
        self,
        db_field,
        request,
        **kwargs
    ):

        if db_field.name == "product":

            try:

                object_id = request.resolver_match.kwargs.get("object_id")

                if object_id:

                    bundle = Bundle.objects.get(id=object_id)

                    kwargs["queryset"] = Product.objects.filter(
                        store=bundle.store
                    )

                else:
                    kwargs["queryset"] = Product.objects.none()

            except Exception:

                kwargs["queryset"] = Product.objects.none()

        return super().formfield_for_foreignkey(
            db_field,
            request,
            **kwargs
        )

@admin.register(Bundle)
class BundleAdmin(admin.ModelAdmin):

    search_fields = ("name",)

    inlines = [BundleItemInline]
from .models import Coupon

from .models import DeliveryPartnerProfile

admin.site.register(DeliveryPartnerProfile)

from .models import Expense

admin.site.register(Expense)

class ComplaintPhotoInline(admin.TabularInline):
    model = ComplaintPhoto
    extra = 0

    readonly_fields = (
        "preview",
        "uploaded_at",
    )

    fields = (
        "preview",
        "image",
        "uploaded_at",
    )

    def preview(self, obj):
        if obj.image:
            return format_html(
                '''
                <a href="{0}" target="_blank">
                    <img src="{0}"
                        style="
                            width:90px;
                            height:90px;
                            object-fit:cover;
                            border-radius:10px;
                            border:1px solid #ddd;">
                </a>
                ''',
                obj.image.url
            )
        return "-"

    preview.short_description = "Photo"
    
@admin.register(Complaint)
class ComplaintAdmin(admin.ModelAdmin):

    list_display = (
        "complaint_number",
        "order",
        "customer_name",
        "category",
        "severity_badge",
        "status_badge",
        "created_at",
    )

    list_display_links = (
        "complaint_number",
    )

    list_filter = (
        "status",
        "severity",
        "category",
        "store",
        "created_at",
    )

    search_fields = (
        "customer_name",
        "phone",
        "order__id",
        "subcategory",
        "description",
    )

    autocomplete_fields = (
        "store",
        "delivery_partner",
    )

    readonly_fields = (
        "complaint_number",
        "order",
        "store",
        "customer_name",
        "phone",
        "delivery_partner",
        "created_at",
        "updated_at",
        "resolved_at",
    )

    inlines = [ComplaintPhotoInline]

    ordering = ("-created_at",)

    fieldsets = (

        ("Complaint", {
            "fields": (
                "complaint_number",
                "order",
                "store",
                "customer_name",
                "phone",
                "delivery_partner",
            )
        }),


        ("Issue", {
            "fields": (
                "severity",
                "category",
                "subcategory",
                "description",
            )
        }),

        ("Resolution", {
            "fields": (
                "status",
                "refund_amount",
                "coupon_code",
                "resolution_note",
                "internal_note",
                "resolved_at",
            )
        }),

        ("System", {
            "fields": (
                "created_at",
                "updated_at",
            )
        }),
    )

    actions = [
        "mark_under_review",
        "mark_resolved",
        "mark_closed",
    ]

    def mark_under_review(self, request, queryset):
        queryset.update(status="UNDER_REVIEW")

    mark_under_review.short_description = "Mark as Under Review"

    def mark_resolved(self, request, queryset):
        from django.utils import timezone

        queryset.update(
            status="RESOLVED",
            resolved_at=timezone.now()
        )

    mark_resolved.short_description = "Mark as Resolved"

    def mark_closed(self, request, queryset):
        from django.utils import timezone

        queryset.update(
            status="CLOSED",
            resolved_at=timezone.now()
        )

    mark_closed.short_description = "Close Complaints"

    def severity_badge(self, obj):

        colors = {
            "LOW": "#4CAF50",
            "MEDIUM": "#FF9800",
            "HIGH": "#F44336",
            "CRITICAL": "#8B0000",
        }

        return format_html(
            '<span style="background:{};color:white;padding:4px 10px;border-radius:20px;font-weight:600;">{}</span>',
            colors.get(obj.severity, "#777"),
            obj.get_severity_display()
        )

    severity_badge.short_description = "Severity"


    def status_badge(self, obj):

        colors = {
            "NEW":"#1976D2",
            "UNDER_REVIEW": "#1E88E5",
            "WAITING_RESTAURANT":"#9C27B0",
            "WAITING_DELIVERY":"#795548",
            "RESOLVED":"#4CAF50",
            "CLOSED":"#616161",
            "REJECTED":"#E53935",
        }

        return format_html(
            '<span style="background:{};color:white;padding:4px 10px;border-radius:20px;font-weight:600;">{}</span>',
            colors.get(obj.status, "#777"),
            obj.get_status_display()
        )

    status_badge.short_description = "Status"

    def save_model(self, request, obj, form, change):

        from django.utils import timezone

        if obj.status in ["RESOLVED", "CLOSED"] and not obj.resolved_at:
            obj.resolved_at = timezone.now()

        super().save_model(request, obj, form, change)

def download_customers_excel(modeladmin, request, queryset):

    from datetime import timedelta
    from django.utils import timezone
    from django.db.models import Count, Max

    today = timezone.localdate()

    # ----------------------------------
    # GET VALID ORDER STATISTICS
    # ----------------------------------

    valid_orders = (
        Order.objects
        .exclude(status__in=["FAILED", "CANCELLED"])
        .values("phone")
        .annotate(
            order_count=Count("id"),
            last_order_date=Max("created_at")
        )
    )

    order_data = {
        item["phone"]: {
            "order_count": item["order_count"],
            "last_order_date": item["last_order_date"]
        }
        for item in valid_orders
    }

    # ----------------------------------
    # GET ALL CUSTOMERS
    # ----------------------------------

    customers = Customer.objects.all().order_by("-created_at")

    rows = []

    for customer in customers:

        customer_orders = order_data.get(
            customer.phone,
            {}
        )

        order_count = customer_orders.get(
            "order_count", 0
        )

        last_order_date = customer_orders.get(
            "last_order_date"
        )

        # Registration date
        register_date = timezone.localtime(
            customer.created_at
        ).date()

        days_from_register = (
            today - register_date
        ).days

        # Days since last order
        if last_order_date:

            last_order_date = timezone.localtime(
                last_order_date
            ).date()

            days_from_last_order = (
                today - last_order_date
            ).days

        else:
            days_from_last_order = ""

        rows.append({
            "Customer Name": customer.name,
            "Phone Number": customer.phone,
            "Register Date": register_date,
            "Days From Register": days_from_register,
            "Number of Orders": order_count,
            "Days From Last Order": days_from_last_order,
        })

    # ----------------------------------
    # CREATE EXCEL
    # ----------------------------------

    df = pd.DataFrame(rows, columns=[
        "Customer Name",
        "Phone Number",
        "Register Date",
        "Days From Register",
        "Number of Orders",
        "Days From Last Order",
    ])

    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

    response["Content-Disposition"] = (
        'attachment; filename="loka_customer_analytics.xlsx"'
    )

    df.to_excel(
        response,
        index=False,
        engine="openpyxl"
    )

    return response

class CustomerAddressInline(admin.TabularInline):
    model = CustomerAddress
    extra = 0

    fields = (
        "label",
        "full_name",
        "phone",
        "address",
        "latitude",
        "longitude",
        "is_default",
    )

@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):

    change_list_template = "admin/customer_change_list.html"

    list_display = (
        "name",
        "phone",
        "email",
    )

    search_fields = (
        "name",
        "phone",
        "email",
    )

    list_filter = (
        "is_active",
        "is_verified",
    )

    ordering = (
        "-created_at",
    )

    actions = [
        download_customers_excel,
    ]

    inlines = [CustomerAddressInline]

    def get_urls(self):
        urls = super().get_urls()

        custom_urls = [
            path(
                "refresh-google-sheet/",
                self.admin_site.admin_view(
                    require_POST(self.refresh_google_sheet)
                ),
                name="marketplace_customer_refresh_google_sheet",
            ),

            path(
                "analytics/",
                self.admin_site.admin_view(
                    self.customer_analytics_view
                ),
                name="marketplace_customer_customer_analytics",
            ),
        ]

        return custom_urls + urls

    def refresh_google_sheet(self, request):

        import os
        import json
        import gspread

        from django.utils import timezone
        from django.db.models import Count, Max
        from django.contrib import messages
        from django.shortcuts import redirect

        try:

            # =====================================
            # GOOGLE SHEETS CONNECTION
            # =====================================

            credentials_json = os.environ.get(
                "GOOGLE_SERVICE_ACCOUNT_JSON"
            )

            spreadsheet_id = os.environ.get(
                "GOOGLE_SHEETS_ID"
            )

            if not credentials_json or not spreadsheet_id:
                raise Exception(
                    "Google Sheets environment variables are missing."
                )

            credentials = json.loads(credentials_json)

            client = gspread.service_account_from_dict(
                credentials
            )

            spreadsheet = client.open_by_key(
                spreadsheet_id
            )

            # =====================================
            # ORDER STATISTICS
            # =====================================

            today = timezone.localdate()

            valid_orders = (
                Order.objects
                .exclude(
                    status__in=["FAILED", "CANCELLED"]
                )
                .values("phone")
                .annotate(
                    order_count=Count("id"),
                    last_order_date=Max("created_at")
                )
            )

            order_data = {
                item["phone"]: {
                    "order_count": item["order_count"],
                    "last_order_date": item["last_order_date"]
                }
                for item in valid_orders
            }

            # =====================================
            # CUSTOMER DATA
            # =====================================

            customers = Customer.objects.all().order_by(
                "-created_at"
            )

            headers = [
                "Customer Name",
                "Phone Number",
                "Register Date",
                "Days From Register",
                "Number of Orders",
                "Days From Last Order",
            ]

            all_rows = []

            for customer in customers:

                stats = order_data.get(
                    customer.phone,
                    {}
                )

                order_count = stats.get(
                    "order_count", 0
                )

                last_order_date = stats.get(
                    "last_order_date"
                )

                register_date = timezone.localtime(
                    customer.created_at
                ).date()

                days_from_register = (
                    today - register_date
                ).days

                if last_order_date:

                    last_order_date = timezone.localtime(
                        last_order_date
                    ).date()

                    days_from_last_order = (
                        today - last_order_date
                    ).days

                else:

                    days_from_last_order = ""

                all_rows.append({
                    "Customer Name": customer.name or "",
                    "Phone Number": customer.phone or "",
                    "Register Date": str(register_date),
                    "Days From Register": days_from_register,
                    "Number of Orders": order_count,
                    "Days From Last Order": days_from_last_order,
                })

            # =====================================
            # CUSTOMER SEGMENTS
            # =====================================

            sheets_data = {
                "All Customers": all_rows,

                "Zero Orders": [
                    row for row in all_rows
                    if row["Number of Orders"] == 0
                ],

                "1 Order - Inactive": [
                    row for row in all_rows
                    if row["Number of Orders"] == 1
                    and row["Days From Last Order"] != ""
                    and row["Days From Last Order"] > 5
                ],

                "2 Orders - Inactive": [
                    row for row in all_rows
                    if row["Number of Orders"] == 2
                    and row["Days From Last Order"] != ""
                    and row["Days From Last Order"] > 5
                ],

                "3 Orders - Inactive": [
                    row for row in all_rows
                    if row["Number of Orders"] == 3
                    and row["Days From Last Order"] != ""
                    and row["Days From Last Order"] > 5
                ],

                "4 Orders - Inactive": [
                    row for row in all_rows
                    if row["Number of Orders"] == 4
                    and row["Days From Last Order"] != ""
                    and row["Days From Last Order"] > 5
                ],

                "5+ Orders - Inactive": [
                    row for row in all_rows
                    if row["Number of Orders"] >= 5
                    and row["Days From Last Order"] != ""
                    and row["Days From Last Order"] > 5
                ],

                "10+ Orders": [
                    row for row in all_rows
                    if row["Number of Orders"] >= 10
                ],
            }

            # =====================================
            # UPDATE GOOGLE WORKSHEETS
            # =====================================

            for sheet_name, rows in sheets_data.items():

                values = [headers]

                for row in rows:

                    values.append([
                        row[column]
                        for column in headers
                    ])

                try:

                    worksheet = spreadsheet.worksheet(
                        sheet_name
                    )

                except gspread.WorksheetNotFound:

                    worksheet = spreadsheet.add_worksheet(
                        title=sheet_name,
                        rows=max(len(values), 100),
                        cols=len(headers)
                    )

                # Remove previous data
                worksheet.clear()

                # Write latest data
                worksheet.update(
                    values,
                    "A1"
                )

            # =====================================
            # SUCCESS MESSAGE
            # =====================================

            self.message_user(
                request,
                (
                    f"Google Spreadsheet refreshed successfully! "
                    f"{len(all_rows)} total customers and "
                    f"{len(sheets_data)} sheets updated."
                ),
                level=messages.SUCCESS
            )

        except Exception as e:

            logger.exception(
                "Google Sheets customer refresh failed"
            )

            self.message_user(
                request,
                f"Google Sheets refresh failed: {str(e)}",
                level=messages.ERROR
            )

        return redirect(
            "admin:marketplace_customer_changelist"
        )

    def changelist_view(self, request, extra_context=None):

        extra_context = extra_context or {}

        # --------------------------------
        # ALL REGISTERED CUSTOMERS
        # --------------------------------

        total_registered = Customer.objects.count()

        # --------------------------------
        # QUALIFYING ORDERS
        # --------------------------------

        valid_orders = Order.objects.exclude(
            status__in=["FAILED", "CANCELLED"]
        )

        # --------------------------------
        # UNIQUE ORDERING CUSTOMERS
        # --------------------------------

        customer_order_counts = (
            valid_orders
            .values("phone")
            .annotate(total_orders=Count("id"))
        )

        ordering_phones = set()
        repeat_phones = set()

        for item in customer_order_counts:

            ordering_phones.add(item["phone"])

            if item["total_orders"] >= 2:
                repeat_phones.add(item["phone"])

        # --------------------------------
        # CUSTOMERS WITH DELIVERED ORDERS
        # --------------------------------

        completed_phones = set(
            Order.objects.filter(
                status="DELIVERED"
            ).values_list(
                "phone",
                flat=True
            ).distinct()
        )

        # --------------------------------
        # LAST 30 DAYS
        # --------------------------------

        thirty_days_ago = timezone.now() - timedelta(days=30)

        active_phones = set(
            valid_orders.filter(
                created_at__gte=thirty_days_ago
            ).values_list(
                "phone",
                flat=True
            ).distinct()
        )

        # --------------------------------
        # REFERRAL CUSTOMERS
        # --------------------------------

        referral_customers = CustomerReferral.objects.count()

        # --------------------------------
        # CUSTOMER VISIT ANALYTICS
        # --------------------------------

        today = timezone.localdate()

        month_start = today.replace(day=1)

        # Today's visits
        today_visits = CustomerVisit.objects.filter(
            started_at__date=today
        )

        visitors_today = today_visits.values(
            "customer_id"
        ).distinct().count()

        total_visits_today = today_visits.count()


        # This month's visits
        month_visits = CustomerVisit.objects.filter(
            started_at__date__gte=month_start,
            started_at__date__lte=today
        )

        visitors_month = month_visits.values(
            "customer_id"
        ).distinct().count()

        total_visits_month = month_visits.count()


        # Customers who visited but never placed a valid order
        visited_customer_ids = CustomerVisit.objects.values_list(
            "customer_id",
            flat=True
        ).distinct()

        browsers_without_orders = Customer.objects.filter(
            id__in=visited_customer_ids
        ).exclude(
            phone__in=ordering_phones
        ).count()

        # --------------------------------
        # TODAY'S CUSTOMER VISIT DETAILS
        # --------------------------------

        today_customer_visits = (
            today_visits
            .values(
                "customer_id",
                "customer__name",
                "customer__phone",
            )
            .annotate(
                visits_count=Count("id"),
                first_visit=Min("started_at"),
                last_visit=Max("last_seen_at"),
            )
            .order_by("-last_visit")
        )

        # --------------------------------
        # MONTHLY CUSTOMER VISIT DETAILS
        # --------------------------------

        monthly_customer_visits = list(
            month_visits
            .values(
                "customer_id",
                "customer__name",
                "customer__phone",
            )
            .annotate(
                visits_count=Count("id"),
                last_visit=Max("last_seen_at"),
            )
            .order_by("-visits_count")
        )

        # Monthly order counts by phone
        monthly_order_counts = dict(
            valid_orders.filter(
                created_at__date__gte=month_start,
                created_at__date__lte=today,
            )
            .values("phone")
            .annotate(total=Count("id"))
            .values_list("phone", "total")
        )

        # Attach monthly order counts to each customer
        for item in monthly_customer_visits:
            item["orders_this_month"] = monthly_order_counts.get(
                item["customer__phone"], 0
            )
        # --------------------------------
        # LOGGED IN BUT NEVER ORDERED
        # --------------------------------

        logged_in_no_order = Customer.objects.filter(
            last_login_at__isnull=False
        ).exclude(
            phone__in=ordering_phones
        ).count()

        # --------------------------------
        # DASHBOARD DATA
        # --------------------------------

        extra_context.update({

            "total_registered": total_registered,

            "total_ordering": len(ordering_phones),

            "completed_customers": len(completed_phones),

            "active_customers_30": len(active_phones),

            "repeat_customers": len(repeat_phones),

            "referral_customers": referral_customers,

            "today_customer_visits": today_customer_visits,

            "monthly_customer_visits": monthly_customer_visits,

            "logged_in_no_order": logged_in_no_order,

        })

        return super().changelist_view(
            request,
            extra_context=extra_context
        )

    def customer_analytics_view(self, request):

        now = timezone.localtime(timezone.now())
        today = now.date()
        month_start = today.replace(day=1)
        last_30_days = now - timedelta(days=30)

        # Valid orders only
        valid_orders = Order.objects.exclude(
            status__in=["FAILED", "CANCELLED"]
        )

        # Registered customers who have ordered
        ordering_phones = valid_orders.values("phone").distinct()

        ordered_customers = Customer.objects.filter(
            phone__in=ordering_phones
        )

        # Customers who ordered at least twice
        repeat_phones = (
            valid_orders
            .values("phone")
            .annotate(order_count=Count("id"))
            .filter(order_count__gte=2)
            .values("phone")
        )

        repeat_customers = Customer.objects.filter(
            phone__in=repeat_phones
        )

        # Customers who never ordered
        never_ordered = Customer.objects.exclude(
            phone__in=ordering_phones
        )

        # Customers who ordered in the last 30 days
        active_phones = (
            valid_orders
            .filter(created_at__gte=last_30_days)
            .values("phone")
            .distinct()
        )

        active_customers = Customer.objects.filter(
            phone__in=active_phones
        )

        # Referred customers
        referral_customers = Customer.objects.filter(
            id__in=CustomerReferral.objects.values("referred_customer_id")
        ).distinct()

        # Visit sessions today
        today_visits = CustomerVisit.objects.filter(
            started_at__date=today
        )

        # Visit sessions this month
        month_visits = CustomerVisit.objects.filter(
            started_at__date__gte=month_start,
            started_at__date__lte=today
        )

        # Unique visitors today and this month
        visitors_today = Customer.objects.filter(
            id__in=today_visits.values("customer_id")
        ).distinct()

        visitors_month = Customer.objects.filter(
            id__in=month_visits.values("customer_id")
        ).distinct()

        # Visitors who have never placed a valid order
        all_visitor_ids = CustomerVisit.objects.values_list(
            "customer_id",
            flat=True
        ).distinct()

        visitors_without_orders = Customer.objects.filter(
            id__in=all_visitor_ids
        ).exclude(
            phone__in=ordering_phones
        )

        # KPI cards
        kpis = [
            {
                "label": "Total Customers",
                "value": Customer.objects.count(),
                "segment": "all",
            },
            {
                "label": "Customers Ordered at Least Once",
                "value": ordered_customers.count(),
                "segment": "ordered",
            },
            {
                "label": "Customers Who Order Repeatedly",
                "value": repeat_customers.count(),
                "segment": "repeat",
            },
            {
                "label": "Customers Never Ordered",
                "value": never_ordered.count(),
                "segment": "never_ordered",
            },
            {
                "label": "Active Last 30 Days",
                "value": active_customers.count(),
                "segment": "active_30",
            },
            {
                "label": "Referral Customers",
                "value": referral_customers.count(),
                "segment": "referrals",
            },
            {
                "label": "Visitors Today",
                "value": visitors_today.count(),
                "segment": "visitors_today",
            },
            {
                "label": "Total Visits Today",
                "value": today_visits.count(),
                "segment": "visits_today",
            },
            {
                "label": "Unique Visitors This Month",
                "value": visitors_month.count(),
                "segment": "visitors_month",
            },
            {
                "label": "Total Visits This Month",
                "value": month_visits.count(),
                "segment": "visits_month",
            },
            {
                "label": "Visitors Without Orders",
                "value": visitors_without_orders.count(),
                "segment": "visitors_without_orders",
            },
        ]

        # Select customer segment when a KPI card is clicked
        segment = request.GET.get("segment", "all")

        segment_querysets = {
            "all": Customer.objects.all(),
            "ordered": ordered_customers,
            "repeat": repeat_customers,
            "never_ordered": never_ordered,
            "active_30": active_customers,
            "referrals": referral_customers,
            "visitors_today": visitors_today,
            "visits_today": Customer.objects.filter(
                id__in=today_visits.values("customer_id")
            ).distinct(),
            "visitors_month": visitors_month,
            "visits_month": Customer.objects.filter(
                id__in=month_visits.values("customer_id")
            ).distinct(),
            "visitors_without_orders": visitors_without_orders,
        }

        customers = segment_querysets.get(
            segment,
            Customer.objects.all()
        ).order_by("-created_at")

        # Search
        search_query = request.GET.get("q", "").strip()

        if search_query:
            customers = customers.filter(
                Q(name__icontains=search_query)
                | Q(phone__icontains=search_query)
                | Q(email__icontains=search_query)
            )

        # Pagination
        paginator = Paginator(customers, 25)
        page_number = request.GET.get("page")
        page_obj = paginator.get_page(page_number)

        # Additional information for customers on the current page
        page_customers = list(page_obj.object_list)
        page_phones = [customer.phone for customer in page_customers]
        page_ids = [customer.id for customer in page_customers]

        order_counts = dict(
            valid_orders
            .filter(phone__in=page_phones)
            .values("phone")
            .annotate(total=Count("id"))
            .values_list("phone", "total")
        )

        today_visit_counts = dict(
            today_visits
            .filter(customer_id__in=page_ids)
            .values("customer_id")
            .annotate(total=Count("id"))
            .values_list("customer_id", "total")
        )

        month_visit_counts = dict(
            month_visits
            .filter(customer_id__in=page_ids)
            .values("customer_id")
            .annotate(total=Count("id"))
            .values_list("customer_id", "total")
        )

        customer_rows = []

        for customer in page_customers:
            customer_rows.append({
                "customer": customer,
                "order_count": order_counts.get(customer.phone, 0),
                "visits_today": today_visit_counts.get(customer.id, 0),
                "visits_month": month_visit_counts.get(customer.id, 0),
            })

        context = {
            **self.admin_site.each_context(request),
            "title": "Customer Analytics",
            "kpis": kpis,
            "selected_segment": segment,
            "customer_rows": customer_rows,
            "page_obj": page_obj,
            "search_query": search_query,
        }

        return render(
            request,
            "admin/customer_analytics.html",
            context
        )

from django.contrib import admin
from .models import StorePartnerProfile, PartnerDeviceToken


@admin.register(StorePartnerProfile)
class StorePartnerProfileAdmin(admin.ModelAdmin):
    list_display = (
        "user",
        "store",
        "phone",
        "is_active",
        "created_at",
    )

    list_filter = (
        "store",
        "is_active",
    )

    search_fields = (
        "user__username",
        "user__first_name",
        "user__last_name",
        "phone",
        "store__name",
    )


@admin.register(PartnerDeviceToken)
class PartnerDeviceTokenAdmin(admin.ModelAdmin):
    list_display = (
        "user",
        "store",
        "is_active",
        "created_at",
        "updated_at",
    )

    list_filter = (
        "store",
        "is_active",
    )

    search_fields = (
        "user__username",
        "store__name",
        "token",
    )

from .models import RiderDeviceToken

@admin.register(RiderDeviceToken)
class RiderDeviceTokenAdmin(admin.ModelAdmin):

    list_display = (
        "user",
        "is_active",
        "created_at",
        "updated_at",
    )

    list_filter = ("is_active",)

    search_fields = (
        "user__username",
        "user__first_name",
        "token",
    )

    readonly_fields = (
        "created_at",
        "updated_at",
    )

@admin.register(Coupon)
class CouponAdmin(admin.ModelAdmin):

    list_display = (
        "code",
        "customer",
        "discount_display",
        "min_order_value",
        "used_count",
        "usage_limit",
        "valid_from",
        "valid_to",
        "is_active",
    )

    list_filter = (
        "discount_type",
        "is_active",
        "valid_from",
        "valid_to",
    )

    search_fields = (
        "code",
        "description",
        "customer__name",
        "customer__phone",
    )

    autocomplete_fields = (
        "customer",
    )

    readonly_fields = (
        "used_count",
        "created_at",
    )

    ordering = (
        "-created_at",
    )

    fieldsets = (
        (
            "Customer",
            {
                "fields": (
                    "customer",
                )
            }
        ),

        (
            "Coupon Details",
            {
                "fields": (
                    "code",
                    "description",
                    "is_active",
                )
            }
        ),

        (
            "Discount",
            {
                "fields": (
                    "discount_type",
                    "discount_value",
                    "min_order_value",
                    "max_discount",
                )
            }
        ),

        (
            "Usage",
            {
                "fields": (
                    "usage_limit",
                    "used_count",
                )
            }
        ),

        (
            "Validity",
            {
                "fields": (
                    "valid_from",
                    "valid_to",
                )
            }
        ),

        (
            "System",
            {
                "fields": (
                    "created_at",
                )
            }
        ),
    )

    def discount_display(self, obj):
        if obj.discount_type == "PERCENT":
            return f"{obj.discount_value}%"
        return f"₹{obj.discount_value}"

    discount_display.short_description = "Discount"

# =====================================================
# LOKA APP UPDATE SETTINGS
# =====================================================

@admin.register(AppUpdateSettings)
class AppUpdateSettingsAdmin(admin.ModelAdmin):

    fieldsets = (

        ("Android App Version", {
            "fields": (
                "latest_version_code",
                "latest_version_name",
                "minimum_supported_version",
                "is_enabled",
            )
        }),

        ("Android Website Download Popup", {
            "fields": (
                "show_download_popup",
                "download_popup_interval_days",
                "download_title",
                "download_message",
            )
        }),

        ("App Update Popup Content", {
            "fields": (
                "update_title",
                "update_message",
            )
        }),

        ("System Information", {
            "fields": (
                "updated_at",
            )
        }),

    )

    readonly_fields = ("updated_at",)

    def has_add_permission(self, request):
        return not AppUpdateSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):

        settings = AppUpdateSettings.objects.first()

        if settings:
            return redirect(
                reverse(
                    "admin:%s_%s_change" % (
                        self.model._meta.app_label,
                        self.model._meta.model_name
                    ),
                    args=[settings.pk]
                )
            )

        return super().changelist_view(
            request,
            extra_context
        )


@admin.register(CustomerSession)
class CustomerSessionAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "visitor_key",
        "customer",
        "phone",
        "started_at",
        "last_activity_at",
        "active_seconds",
    )

    search_fields = (
        "visitor_key",
        "phone",
        "session_key",
    )

    list_filter = ("device_type", "started_at")

    def get_urls(self):
        urls = super().get_urls()

        custom_urls = [
            path(
                "funnel-analytics/",
                self.admin_site.admin_view(
                    self.customer_funnel_analytics
                ),
                name="customer_funnel_analytics",
            ),
        ]

        return custom_urls + urls

    def customer_funnel_analytics(self, request):

        # Total browsing sessions
        total_sessions = CustomerSession.objects.count()

        # Unique browsers
        unique_visitors = (
            CustomerSession.objects
            .exclude(visitor_key="")
            .values("visitor_key")
            .distinct()
            .count()
        )

        # Funnel events
        activities = CustomerActivity.objects

        store_explorations = activities.filter(
            event_type="EXPLORE"
        ).count()

        product_views = activities.filter(
            event_type="PRODUCT_VIEW"
        ).count()

        add_to_cart = activities.filter(
            event_type="ADD_TO_CART"
        ).count()

        checkout_opened = activities.filter(
            event_type="CHECKOUT"
        ).count()

        orders_placed = activities.filter(
            event_type="ORDER_PLACED"
        ).count()

        context = {
            **self.admin_site.each_context(request),

            "title": "Customer Funnel Analytics",

            "unique_visitors": unique_visitors,
            "total_sessions": total_sessions,
            "store_explorations": store_explorations,
            "product_views": product_views,
            "add_to_cart": add_to_cart,
            "checkout_opened": checkout_opened,
            "orders_placed": orders_placed,
        }

        return render(
            request,
            "admin/customer_funnel_analytics.html",
            context
        )


@admin.register(CustomerActivity)
class CustomerActivityAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "session",
        "event_type",
        "store",
        "product",
        "created_at",
    )

    list_filter = ("event_type", "created_at")

    search_fields = (
        "session__visitor_key",
        "session__phone",
    )


# =====================================================
# BEHAVIOURAL NOTIFICATION ADMIN
# =====================================================

@admin.register(BehaviouralNotification)
class BehaviouralNotificationAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "customer",
        "trigger_type",
        "priority",
        "scheduled_at",
        "status",
        "attempts",
        "sent_at",
        "created_at",
    )

    list_filter = (
        "status",
        "trigger_type",
        "priority",
        "created_at",
        "scheduled_at",
    )

    search_fields = (
        "customer__phone",
        "customer__name",
        "session__phone",
        "title",
        "message",
    )

    readonly_fields = (
        "customer",
        "session",
        "activity",
        "trigger_type",
        "title",
        "message",
        "priority",
        "scheduled_at",
        "status",
        "attempts",
        "max_attempts",
        "sent_at",
        "cancelled_at",
        "locked_at",
        "error_message",
        "created_at",
        "updated_at",
    )

    date_hierarchy = "created_at"

    ordering = ("-created_at",)

    list_per_page = 50

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


# =====================================================
# BEHAVIOURAL ACTIVITY PROCESSING ADMIN
# =====================================================

@admin.register(BehaviouralActivityProcessing)
class BehaviouralActivityProcessingAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "activity",
        "get_event_type",
        "get_customer_phone",
        "status",
        "attempts",
        "processed_at",
        "created_at",
    )

    list_filter = (
        "status",
        "created_at",
        "processed_at",
    )

    search_fields = (
        "activity__session__phone",
        "activity__session__visitor_key",
        "activity__event_type",
        "error_message",
    )

    readonly_fields = (
        "activity",
        "status",
        "attempts",
        "error_message",
        "processed_at",
        "created_at",
        "updated_at",
    )

    ordering = ("-created_at",)

    list_per_page = 50

    @admin.display(description="Event")
    def get_event_type(self, obj):
        return obj.activity.event_type

    @admin.display(description="Customer Phone")
    def get_customer_phone(self, obj):
        return obj.activity.session.phone or "-"

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

@admin.register(StoreOffer)
class StoreOfferAdmin(admin.ModelAdmin):

    list_display = (
        "title",
        "store",
        "discount_percentage",
        "min_cart_value",
        "max_discount",
        "start_at",
        "end_at",
        "is_active",
    )

    list_filter = (
        "is_active",
        "store",
    )

    search_fields = (
        "title",
        "store__name",
    )

    autocomplete_fields = (
        "store",
    )

    def save_model(self, request, obj, form, change):
        obj.full_clean()
        super().save_model(request, obj, form, change)